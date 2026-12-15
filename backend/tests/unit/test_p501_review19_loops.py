"""P.101 review 19 — loop liveness and the live checks (new-loops-a).

Round 19's heartbeat audit found real-money loops that could die or fail
every cycle while every indicator read green, and live-check reads that
lied in the safe-looking direction:

  * HeartbeatRepo rows now say whether THIS process started the loop behind
    them (`spawned`) and whether it is a real-money safety loop (`safety`);
    `record_error` records a failed cycle without refreshing the beat,
    `bump(keep_error=True)` keeps a prior error, `forget` drops a row.
  * `/api/health/summary` goes red on a dead safety loop in PAPER/LIVE
    (amber in DEMO) and red in LIVE on an erroring breaker / throttle /
    reconciler / override loop; it reports how old the clock-skew reading is.
  * `AlpacaClient.list_positions` maps each row on its own: a None price or
    P&L no longer fails the whole read; an underivable P&L is flagged
    `pl_known=False` (0.0 placeholder) and market value falls back to the
    cost basis, never 0.
  * `own_book_unrealized` never reports an own position's unknown P&L as a
    measured 0.0 (strict=True raises OwnPositionPnLUnknown for the breaker).
  * The wiring check measures a first trading-loop pass from
    `loop_started_at`, and watches the reconciler task, the breaker /
    throttle / override / conviction loops, the refine dispatcher's
    orchestrator and param_tuner / walk_forward_cv's mode.
  * EventRouter respawns a source whose task ended, reports it
    (`dead_sources`, `/api/events/health` 'degraded'), beats per source with
    its error, and an empty watchlist no longer spins the event loop.

FAILING-FIRST: every test not labelled a control fails on the pre-round-19
modules (r19_orig) for a behavioural reason. Controls say why in their
docstring: most are new API (a new method, keyword or field whose only
difference on the old code is its absence) or unchanged behaviour pinned
next to the change.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from app.api import events as events_api
from app.api import health as health_api
from app.db.repos import heartbeat_repo as hb_mod
from app.modules.market_data import alpaca_client as ac_mod
from app.modules.market_data.event_router import EventRouter
from app.modules.ops import wiring_check
from app.modules.risk import daily_loss_breaker as dlb

_HB_KEY = "lifespan_task_heartbeats"


# ═════════════════════════ 1. HeartbeatRepo ═════════════════════════


class _FakeEngineState:
    """In-memory engine_state_repo."""

    def __init__(self) -> None:
        self.store: dict[str, object] = {}

    async def get(self, key: str):
        return self.store.get(key)

    async def set(self, key: str, value) -> None:
        self.store[key] = value


def _seed(
    fake: _FakeEngineState,
    name: str,
    *,
    age_s: float,
    interval: int,
    last_error: str | None = None,
) -> float:
    ts = datetime.now(UTC) - timedelta(seconds=age_s)
    row: dict[str, object] = {
        "last_heartbeat_unix": ts.timestamp(),
        "last_heartbeat_iso": ts.isoformat(),
        "expected_interval_s": interval,
    }
    if last_error:
        row["last_error"] = last_error
        row["last_error_at"] = ts.isoformat()
    fake.store.setdefault(_HB_KEY, {})[name] = row  # type: ignore[index]
    return ts.timestamp()


def _by_name(rows) -> dict:
    return {r.name: r for r in rows}


async def test_hb_rows_carry_spawned_only_once_the_process_registers_loops():
    """CONTROL (new API: note_spawned / spawned_at / note_stopped and the
    row's `spawned` field do not exist on the pre-round-19 repo). Nothing
    registered -> spawned None (unit tests, old callers); once the process
    registers its loops a row for a loop it does not run reads False (not
    a dead loop), a registered one True; note_stopped turns a loop's row
    back to 'not running this session'."""
    repo = hb_mod.HeartbeatRepo(engine_state_repo=_FakeEngineState())
    for n in ("breaker_loop", "reconciler", "baseline_refresh"):
        await repo.bump(n, expected_interval_s=60)
    rows = _by_name(await repo.list_all())
    assert {n: r.spawned for n, r in rows.items()} == {
        "breaker_loop": None, "reconciler": None, "baseline_refresh": None,
    }

    before = datetime.now(UTC).timestamp()
    repo.note_spawned("breaker_loop", "reconciler")
    first = repo.spawned_at("breaker_loop")
    assert first is not None
    assert before - 1 <= first <= before + 5
    repo.note_spawned("breaker_loop")  # idempotent: keeps the first time
    assert repo.spawned_at("breaker_loop") == first
    assert repo.spawned_at("baseline_refresh") is None

    rows = _by_name(await repo.list_all())
    assert rows["breaker_loop"].spawned is True
    assert rows["reconciler"].spawned is True
    assert rows["baseline_refresh"].spawned is False

    # the reconciler stopped on purpose (a switch to DEMO)
    repo.note_stopped("reconciler")
    rows = _by_name(await repo.list_all())
    assert rows["reconciler"].spawned is False
    assert rows["breaker_loop"].spawned is True
    assert repo.spawned_at("reconciler") is None


async def test_hb_safety_flag_marks_exactly_the_real_money_loops():
    """CONTROL (new API: SAFETY_HEARTBEATS and the row's `safety` field are
    absent on the pre-round-19 repo)."""
    assert frozenset({
        "breaker_loop",
        "drawdown_throttle_loop",
        "reconciler",
        "override_expiry_loop",
        "equity_writer_loop",
    }) == hb_mod.SAFETY_HEARTBEATS
    repo = hb_mod.HeartbeatRepo(engine_state_repo=_FakeEngineState())
    names = sorted(hb_mod.SAFETY_HEARTBEATS | {"report_scheduler", "backup_loop"})
    for n in names:
        await repo.bump(n, expected_interval_s=60)
    rows = _by_name(await repo.list_all())
    assert {n: r.safety for n, r in rows.items()} == {
        n: n in hb_mod.SAFETY_HEARTBEATS for n in names
    }


async def test_hb_record_error_does_not_refresh_the_beat_so_the_row_still_dies():
    """CONTROL (new API: record_error is absent on the pre-round-19 repo).
    A failed cycle recorded with record_error says why but keeps the row
    ageing: a loop that skips its bump on failure still goes dead. (A bump
    with last_error refreshes the beat - the row would read alive.)"""
    fake = _FakeEngineState()
    beat = _seed(fake, "backup_loop", age_s=400, interval=60)
    repo = hb_mod.HeartbeatRepo(engine_state_repo=fake)
    assert (await repo.get("backup_loop")).alive is False

    await repo.record_error("backup_loop", "disk full")
    row = await repo.get("backup_loop")
    assert row.alive is False, "record_error must not refresh the beat"
    assert row.last_heartbeat_unix == pytest.approx(beat)
    assert row.last_error == "disk full"
    assert row.last_error_at
    # persisted, and a new repo reading the store sees the same
    stored = fake.store[_HB_KEY]["backup_loop"]  # type: ignore[index]
    assert stored["last_error"] == "disk full"
    assert stored["last_heartbeat_unix"] == pytest.approx(beat)

    # a loop that never beat and fails at once: a dead row with the reason
    await repo.record_error("never_beat", "x" * 1000)
    row = await repo.get("never_beat")
    assert row.alive is False
    assert row.last_heartbeat_unix == 0.0
    assert row.last_error == "x" * 400  # truncated like bump's

    # contrast: bump(last_error=...) is a beat
    await repo.bump("backup_loop", last_error="disk full")
    assert (await repo.get("backup_loop")).alive is True


async def test_hb_bump_keep_error_keeps_a_prior_error():
    """CONTROL (new API: the keep_error keyword is absent on the
    pre-round-19 bump). A boot / idle beat with keep_error=True says the
    loop is alive without wiping a failure no successful run has cleared;
    a plain bump still clears it and a new error still replaces it."""
    fake = _FakeEngineState()
    repo = hb_mod.HeartbeatRepo(engine_state_repo=fake)
    await repo.bump("breaker_loop", expected_interval_s=60,
                    last_error="realized_read_failed")
    first = await repo.get("breaker_loop")

    await repo.bump("breaker_loop", keep_error=True)
    row = await repo.get("breaker_loop")
    assert row.alive is True
    assert row.last_error == "realized_read_failed"
    assert row.last_error_at == first.last_error_at
    assert row.expected_interval_s == 60
    assert fake.store[_HB_KEY]["breaker_loop"]["last_error"] == (  # type: ignore[index]
        "realized_read_failed"
    )

    await repo.bump("breaker_loop", keep_error=True, last_error="no_starting_equity")
    assert (await repo.get("breaker_loop")).last_error == "no_starting_equity"

    await repo.bump("breaker_loop")  # a successful cycle clears it
    row = await repo.get("breaker_loop")
    assert row.last_error is None
    assert row.last_error_at is None

    # keep_error on a row without an error keeps it clean
    await repo.bump("breaker_loop", keep_error=True)
    assert (await repo.get("breaker_loop")).last_error is None


async def test_hb_forget_removes_a_row_and_persists_it():
    """CONTROL (new API: forget is absent on the pre-round-19 repo)."""
    fake = _FakeEngineState()
    repo = hb_mod.HeartbeatRepo(engine_state_repo=fake)
    await repo.bump("keep_me", expected_interval_s=60)
    await repo.bump("drop_me", expected_interval_s=60)
    await repo.forget("drop_me")
    assert [r.name for r in await repo.list_all()] == ["keep_me"]
    assert await repo.get("drop_me") is None
    assert "drop_me" not in fake.store[_HB_KEY]  # type: ignore[operator]
    fresh = hb_mod.HeartbeatRepo(engine_state_repo=fake)
    assert [r.name for r in await fresh.list_all()] == ["keep_me"]
    await repo.forget("never_there")  # no error
    assert [r.name for r in await repo.list_all()] == ["keep_me"]


# ═════════════════════════ 2. /api/health ═════════════════════════


def _request(state) -> SimpleNamespace:
    return SimpleNamespace(app=SimpleNamespace(state=state))


async def test_health_tasks_rows_carry_spawned_and_safety():
    """CONTROL (new keys: the pre-round-19 /api/health/tasks rows have no
    `spawned` / `safety`)."""
    fake = _FakeEngineState()
    _seed(fake, "baseline_refresh", age_s=3 * 86400, interval=3600)
    repo = hb_mod.HeartbeatRepo(engine_state_repo=fake)
    repo.note_spawned("breaker_loop")
    await repo.bump("breaker_loop", expected_interval_s=60)
    body = await health_api.health_tasks(
        _request(SimpleNamespace(heartbeat_repo=repo))
    )
    assert body["status"] == "ok"
    rows = {t["name"]: t for t in body["tasks"]}
    assert rows["breaker_loop"]["spawned"] is True
    assert rows["breaker_loop"]["safety"] is True
    assert rows["breaker_loop"]["alive"] is True
    assert rows["baseline_refresh"]["spawned"] is False
    assert rows["baseline_refresh"]["safety"] is False
    assert rows["baseline_refresh"]["alive"] is False

    unregistered = hb_mod.HeartbeatRepo(engine_state_repo=_FakeEngineState())
    await unregistered.bump("reconciler", expected_interval_s=120)
    body = await health_api.health_tasks(
        _request(SimpleNamespace(heartbeat_repo=unregistered))
    )
    assert body["tasks"][0]["spawned"] is None
    assert body["tasks"][0]["safety"] is True


async def _no_row(_key):
    return None


def _summary_state(mode: str, *, safety: dict | None = None, **extra):
    """A green app.state double: engine running, nothing killed, audit cache
    ready and quiet, wiring ok."""
    st = SimpleNamespace(
        settings=SimpleNamespace(mode=mode),
        engine=SimpleNamespace(
            running=True, paused=False, kill=SimpleNamespace(killed=False)
        ),
        engine_state_repo=SimpleNamespace(get=_no_row),
        audit_cache_ready=True,
        audit_errors_1h_cached=0,
        audit_warnings_1h_cached=0,
        audit_critical_1h_cached=0,
        last_trade_entry_ts_cached=None,
        wiring_report={"status": "ok", "gaps": [], "acknowledged": []},
        **extra,
    )
    if safety is not None:
        st.safety_loops_state = safety
    return st


@pytest.mark.parametrize("mode", ["DEMO", "PAPER", "LIVE"])
async def test_summary_baseline_is_green(mode):
    """CONTROL (baseline for the safety-loop tests below): the double is
    green with no safety-loop state and with an empty one, so a colour
    change below is the safety loop's."""
    body = await health_api.build_health_summary(_summary_state(mode))
    assert body["overall"] == "green", body["reasons"]
    body = await health_api.build_health_summary(_summary_state(
        mode, safety={"dead": [], "erroring": [], "ts": "t"},
    ))
    assert body["overall"] == "green", body["reasons"]


@pytest.mark.parametrize("mode", ["PAPER", "LIVE"])
async def test_summary_dead_safety_loop_is_red_where_money_trades(mode):
    """A dead daily-loss breaker loop in PAPER / LIVE: its control is not
    being enforced. The pre-round-19 summary ignored the safety-loop state
    and read green."""
    body = await health_api.build_health_summary(_summary_state(
        mode, safety={"dead": ["breaker_loop"], "erroring": [], "ts": "t"},
    ))
    assert body["overall"] == "red", body["reasons"]
    assert "safety_loops_dead_1" in body["reasons"]
    assert body["safety_loops"]["dead"] == ["breaker_loop"]
    assert body["safety_loops"]["ts"] == "t"


async def test_summary_dead_safety_loop_is_amber_in_demo():
    """DEMO trades no real or paper money: a dead safety loop degrades the
    badge to amber, not red (pre-round-19: green)."""
    body = await health_api.build_health_summary(_summary_state(
        "DEMO", safety={"dead": ["reconciler"], "erroring": [], "ts": "t"},
    ))
    assert body["overall"] == "amber", body["reasons"]
    assert body["reasons"] == ["safety_loops_dead_1"]


@pytest.mark.parametrize(
    ("mode", "loop", "expected"),
    [
        ("LIVE", "breaker_loop", "red"),
        ("LIVE", "drawdown_throttle_loop", "red"),
        ("LIVE", "reconciler", "red"),
        ("LIVE", "override_expiry_loop", "red"),
        # the equity writer feeds the throttle; its failure is amber
        ("LIVE", "equity_writer_loop", "amber"),
        ("PAPER", "breaker_loop", "amber"),
        ("DEMO", "breaker_loop", "amber"),
    ],
)
async def test_summary_erroring_safety_loop(mode, loop, expected):
    """A safety loop that keeps beating but fails every cycle: red in LIVE
    for the breaker / throttle / reconciler / override loops, amber
    otherwise (pre-round-19: green)."""
    body = await health_api.build_health_summary(_summary_state(
        mode,
        safety={
            "dead": [],
            "erroring": [{"name": loop, "error": "realized_read_failed"}],
            "ts": "t",
        },
    ))
    assert body["overall"] == expected, body["reasons"]
    assert "safety_loops_erroring_1" in body["reasons"]
    assert body["safety_loops"]["erroring"] == [
        {"name": loop, "error": "realized_read_failed"}
    ]


async def test_summary_reports_the_clock_skew_reading_age():
    """CONTROL (new key: `clock_skew_age_s` is absent from the pre-round-19
    summary). None when the skew was never measured this session (it used
    to read the same as 'no skew'); a naive stamp is read as UTC."""
    body = await health_api.build_health_summary(_summary_state("PAPER"))
    assert body["clock_skew_age_s"] is None

    stamp = (datetime.now(UTC) - timedelta(seconds=45)).isoformat()
    body = await health_api.build_health_summary(_summary_state(
        "PAPER", clock_skew_s=0, clock_skew_last_check=stamp,
    ))
    assert 40 <= body["clock_skew_age_s"] <= 60

    naive = (datetime.now(UTC) - timedelta(seconds=300)).replace(tzinfo=None)
    body = await health_api.build_health_summary(_summary_state(
        "PAPER", clock_skew_s=0, clock_skew_last_check=naive.isoformat(),
    ))
    assert 295 <= body["clock_skew_age_s"] <= 320

    body = await health_api.build_health_summary(_summary_state(
        "PAPER", clock_skew_last_check="not a timestamp",
    ))
    assert body["clock_skew_age_s"] is None


def test_loop_heartbeat_dead_is_a_critical_audit_action():
    """LOOP_HEARTBEAT_DEAD (a safety loop stopped beating) counts as a
    critical event - it turns the badge red for the hour and fans out like
    the other criticals. Pre-round-19 it was not critical. Its recovery
    row is not."""
    assert health_api.is_critical_audit_action("LOOP_HEARTBEAT_DEAD") is True
    assert health_api.is_critical_audit_action("LOOP_HEARTBEAT_RECOVERED") is False


# ═════════════════════ 3. AlpacaClient positions ═════════════════════


def _raw(symbol="AAPL", qty="10", avg="100", **fields):
    base = {
        "symbol": symbol,
        "qty": qty,
        "avg_entry_price": avg,
        "market_value": "1100",
        "unrealized_pl": "100",
        "unrealized_plpc": "0.1",
        "current_price": "110",
    }
    base.update(fields)
    return SimpleNamespace(**base)


def _client(rows):
    """AlpacaClient whose trading client returns `rows` without a network."""
    c = ac_mod.AlpacaClient.__new__(ac_mod.AlpacaClient)  # skip __init__
    c._trading_client = SimpleNamespace(get_all_positions=lambda: list(rows))

    async def _read(fn, *args, label=""):
        return fn(*args)

    c._read_to_thread = _read  # type: ignore[method-assign]
    c._check_circuit = lambda: None  # type: ignore[method-assign]
    return c


async def test_positions_with_no_price_or_pl_do_not_fail_the_read():
    """A row with no price, market value or P&L (the SDK marks them
    Optional; on the shared paper account it can be another install's)
    used to fail the WHOLE read with float(None). Now: P&L flagged unknown
    with a 0.0 placeholder, market value = the cost basis (never 0 - the
    LIVE exposure checks read it), price = the average entry."""
    bare = _raw(market_value=None, unrealized_pl=None, unrealized_plpc=None,
                current_price=None)
    [p] = await _client([bare]).list_positions()
    assert p.pl_known is False
    assert p.unrealized_pl == 0.0
    assert p.unrealized_plpc == 0.0
    assert p.market_value == pytest.approx(1000.0)
    assert p.current_price == pytest.approx(100.0)
    assert p.qty == 10
    assert p.side == "BUY"


async def test_one_bad_row_does_not_fail_the_other_positions():
    """list_positions maps each row on its own: a good row next to a bad
    one comes back intact, the bad one flagged (pre-round-19: the whole
    read raised TypeError)."""
    good = _raw("MSFT", qty="5", avg="400", market_value="2050",
                unrealized_pl="50", unrealized_plpc="0.025",
                current_price="410")
    bad = _raw("XYZ", unrealized_pl=None, market_value=None,
               current_price=None, unrealized_plpc=None)
    got = {p.symbol: p for p in await _client([good, bad]).list_positions()}
    assert set(got) == {"MSFT", "XYZ"}
    assert got["MSFT"].pl_known is True
    assert got["MSFT"].unrealized_pl == pytest.approx(50.0)
    assert got["MSFT"].market_value == pytest.approx(2050.0)
    assert got["XYZ"].pl_known is False


async def test_missing_price_and_pl_are_derived_where_they_can_be():
    """Price from market value / qty; P&L from market value - cost basis
    (with its percent); market value from price x qty - and a derived P&L
    is known (pre-round-19: each of these rows failed the read)."""
    no_px = _raw(current_price=None)
    no_pl = _raw(unrealized_pl=None, unrealized_plpc=None)
    no_mv = _raw(market_value=None, unrealized_pl=None, unrealized_plpc=None)
    # a short: price fell 100 -> 95 on -10 shares = +50
    short = _raw("TSLA", qty="-10", avg="100", market_value=None,
                 unrealized_pl=None, unrealized_plpc=None, current_price="95")
    p_px, p_pl, p_mv, p_short = await _client(
        [no_px, no_pl, no_mv, short]
    ).list_positions()

    assert p_px.current_price == pytest.approx(110.0)
    assert p_px.pl_known is True
    assert p_px.unrealized_pl == pytest.approx(100.0)

    assert p_pl.pl_known is True
    assert p_pl.unrealized_pl == pytest.approx(100.0)
    assert p_pl.unrealized_plpc == pytest.approx(0.1)

    assert p_mv.market_value == pytest.approx(1100.0)
    assert p_mv.unrealized_pl == pytest.approx(100.0)
    assert p_mv.pl_known is True

    assert p_short.side == "SELL"
    assert p_short.qty == -10
    assert p_short.market_value == pytest.approx(-950.0)
    assert p_short.unrealized_pl == pytest.approx(50.0)
    assert p_short.unrealized_plpc == pytest.approx(0.05)
    assert p_short.pl_known is True


async def test_a_complete_position_row_maps_as_before():
    """CONTROL (unchanged mapping; `pl_known` is read with a True default
    because the pre-round-19 Position has no such field)."""
    [p] = await _client([_raw()]).list_positions()
    assert (p.symbol, p.qty, p.side) == ("AAPL", 10, "BUY")
    assert p.avg_entry_price == pytest.approx(100.0)
    assert p.market_value == pytest.approx(1100.0)
    assert p.unrealized_pl == pytest.approx(100.0)
    assert p.unrealized_plpc == pytest.approx(0.1)
    assert p.current_price == pytest.approx(110.0)
    assert getattr(p, "pl_known", True) is True


# ═════════════════════ 4. own_book_unrealized ═════════════════════


def _pos(symbol, qty, upl, *, pl_known=True):
    return SimpleNamespace(
        symbol=symbol, qty=qty, unrealized_pl=upl, pl_known=pl_known
    )


def test_own_position_with_unknown_pl_is_not_reported_as_a_measured_zero():
    """An own position whose P&L the broker did not return (pl_known=False,
    0.0 placeholder) is left out of the display read, not counted as a
    measured $0.00 (pre-round-19: {'AAPL': 0.0} - a fabricated flat P&L
    that could hide a real loss)."""
    positions = [_pos("AAPL", 10, 0.0, pl_known=False), _pos("MSFT", 5, -40.0)]
    assert dlb.own_book_unrealized(positions, {"AAPL", "MSFT"}) == {
        "MSFT": -40.0
    }
    assert dlb.own_book_unrealized(positions, {"AAPL": 10, "MSFT": 5}) == {
        "MSFT": -40.0
    }


def test_own_position_with_unknown_pl_raises_when_strict():
    """CONTROL (new API: strict= and OwnPositionPnLUnknown are absent on the
    pre-round-19 breaker module). The breaker reads strict: an own position
    with no P&L makes the loss ladder unevaluable, so the cycle is skipped
    and reported instead of evaluated on a made-up 0.0."""
    positions = [_pos("MSFT", 5, -40.0), _pos("AAPL", 10, 0.0, pl_known=False)]
    with pytest.raises(dlb.OwnPositionPnLUnknown, match="AAPL"):
        dlb.own_book_unrealized(positions, {"AAPL", "MSFT"}, strict=True)
    with pytest.raises(dlb.OwnPositionPnLUnknown):
        dlb.own_book_unrealized(positions, {"AAPL": 10}, strict=True)
    # a known own book is read normally when strict, and another install's
    # row with no P&L does not raise
    foreign = [_pos("ZZZ", 100, 0.0, pl_known=False), _pos("MSFT", 5, -40.0)]
    assert dlb.own_book_unrealized(foreign, {"MSFT"}, strict=True) == {
        "MSFT": -40.0
    }
    assert dlb.own_book_unrealized(foreign, {"MSFT": 5}, strict=True) == {
        "MSFT": -40.0
    }


def test_foreign_position_with_unknown_pl_is_skipped():
    """CONTROL (foreign rows were already skipped): another install's row
    with no P&L does not count (its strict read is pinned above)."""
    positions = [_pos("ZZZ", 100, 0.0, pl_known=False), _pos("MSFT", 5, -40.0)]
    assert dlb.own_book_unrealized(positions, {"MSFT"}) == {"MSFT": -40.0}
    assert dlb.own_book_unrealized(positions, {"MSFT": 5}) == {"MSFT": -40.0}


def test_known_rows_pro_rate_as_before():
    """CONTROL (unchanged): a shared-symbol position is pro-rated by own
    qty / position qty; a plain set charges the full P&L."""
    positions = [_pos("AAPL", 20, -200.0), _pos("MSFT", -10, 30.0)]
    assert dlb.own_book_unrealized(positions, {"AAPL": 5, "MSFT": 10}) == {
        "AAPL": pytest.approx(-50.0),
        "MSFT": pytest.approx(30.0),
    }
    assert dlb.own_book_unrealized(positions, {"AAPL"}) == {"AAPL": -200.0}
    # own qty above the position qty never scales up
    assert dlb.own_book_unrealized(positions, {"AAPL": 50}) == {
        "AAPL": pytest.approx(-200.0)
    }


# ═════════════════════════ 5. Wiring check ═════════════════════════


def _healthy_state(mode: str = "LIVE") -> SimpleNamespace:
    """A fully-wired app.state double (the test_wiring_check pattern)."""
    orch = SimpleNamespace(
        conviction_gate=object(),
        adaptive_learner=object(),
        live_ramp=object(),
    )
    executor = SimpleNamespace(
        _live_lock=object(), _live_ceilings=object(), _intraday_margin=object()
    )
    ks = SimpleNamespace(executor=executor, trades_repo=object())
    return SimpleNamespace(
        settings=SimpleNamespace(mode=mode),
        orchestrator=orch,
        engine=orch,
        conviction_gate=orch.conviction_gate,
        adaptive_learner=orch.adaptive_learner,
        live_ramp=orch.live_ramp,
        drawdown_throttle=SimpleNamespace(orchestrator=orch),
        lifecycle_manager=SimpleNamespace(orchestrator=orch),
        lifecycle_loop_started=False,
        emit_watchdog_holder={"orchestrator": orch},
        executor=executor,
        live_lock=executor._live_lock,
        live_ceiling_config=executor._live_ceilings,
        intraday_margin=executor._intraday_margin,
        kill_switch=ks,
        alpaca=object(),
        reconciler=object() if mode in ("PAPER", "LIVE") else None,
        daily_loss_breaker=object(),
        audit_logger=SimpleNamespace(alert_hook=object()),
    )


def _gaps(state) -> dict[str, dict]:
    rep = wiring_check.evaluate_wiring(
        state, registry=wiring_check.build_registry()
    )
    return {g["key"]: g for g in rep.gaps}


@pytest.mark.parametrize("mode", ["PAPER", "LIVE"])
def test_wiring_healthy_double_has_no_gaps(mode):
    """CONTROL (baseline for the wiring tests below)."""
    assert _gaps(_healthy_state(mode)) == {}


def _first_pass(state, *, started_ago_s: float | None):
    orch = state.orchestrator
    orch.running = True
    orch.tick_seconds = 5.0
    orch.last_loop_at = None
    orch.last_tick_at = None
    if started_ago_s is not None:
        orch.loop_started_at = datetime.now(UTC) - timedelta(seconds=started_ago_s)
    return state


def test_engine_tick_fresh_reports_a_first_pass_that_never_finishes():
    """A trading loop started 10 minutes ago that has not completed its
    first pass (a hang in exit management right after a restart) is a gap
    - red in LIVE. Pre-round-19 a loop with no completed pass was exempt
    forever."""
    gaps = _gaps(_first_pass(_healthy_state("LIVE"), started_ago_s=600))
    assert "engine_tick_fresh" in gaps, gaps
    g = gaps["engine_tick_fresh"]
    assert g["severity"] == "red"
    assert "has not completed its first pass" in g["reason"]
    gaps = _gaps(_first_pass(_healthy_state("PAPER"), started_ago_s=600))
    assert gaps["engine_tick_fresh"]["severity"] == "amber"


def test_engine_tick_fresh_first_pass_within_budget_is_not_a_gap():
    """CONTROL (not a gap before or after the change): started 10 s ago
    with no pass yet has not had its budget; an orchestrator without the
    start stamp keeps the old exemption."""
    assert _gaps(_first_pass(_healthy_state("LIVE"), started_ago_s=10)) == {}
    assert _gaps(_first_pass(_healthy_state("LIVE"), started_ago_s=None)) == {}


async def test_wiring_reports_an_ended_or_never_started_reconciler():
    """The reconciler (the REST fill / close sync) whose task ended - or
    was never started - is a gap, red in LIVE. Pre-round-19 the check only
    asked whether a reconciler object existed, so a dead one read ok."""
    ended = asyncio.create_task(asyncio.sleep(0))
    await ended
    st = _healthy_state("LIVE")
    st.reconciler = SimpleNamespace(_task=ended)
    gaps = _gaps(st)
    assert set(gaps) == {"reconciler_task_alive"}, gaps
    assert gaps["reconciler_task_alive"]["severity"] == "red"
    assert "ended" in gaps["reconciler_task_alive"]["reason"]

    st.reconciler = SimpleNamespace(_task=None)
    gaps = _gaps(st)
    assert set(gaps) == {"reconciler_task_alive"}, gaps
    assert "never started" in gaps["reconciler_task_alive"]["reason"]

    st = _healthy_state("PAPER")
    st.reconciler = SimpleNamespace(_task=None)
    assert _gaps(st)["reconciler_task_alive"]["severity"] == "amber"


async def test_wiring_running_reconciler_is_not_a_gap():
    """CONTROL (no gap before or after): a live reconciler task."""
    t = asyncio.create_task(asyncio.sleep(3600))
    try:
        st = _healthy_state("LIVE")
        st.reconciler = SimpleNamespace(_task=t)
        assert _gaps(st) == {}
    finally:
        t.cancel()
        await asyncio.gather(t, return_exceptions=True)


_LOOPS = {
    "daily_loss_breaker": "breaker_loop_running",
    "drawdown_throttle": "drawdown_throttle_loop_running",
    "override_expiry": "override_expiry_loop_running",
    "conviction_loop": "conviction_loop_running",
}


async def test_wiring_reports_a_started_safety_loop_that_is_no_longer_running():
    """Lifespan started the breaker / throttle / override-expiry / conviction
    loops and none of them is running any more: each is a gap - red in LIVE
    for the three real-money ones, amber for the conviction evaluator; amber
    for all in PAPER. Pre-round-19 a dead loop reached nothing here."""
    st = _healthy_state("LIVE")
    st.lifespan_loops_started = set(_LOOPS)
    gaps = _gaps(st)
    assert set(gaps) == set(_LOOPS.values()), gaps
    assert {k: gaps[k]["severity"] for k in gaps} == {
        "breaker_loop_running": "red",
        "drawdown_throttle_loop_running": "red",
        "override_expiry_loop_running": "red",
        "conviction_loop_running": "amber",
    }
    assert gaps["breaker_loop_running"]["reason"] == (
        "task_daily_loss_breaker_not_running"
    )

    st = _healthy_state("PAPER")
    st.lifespan_loops_started = {"daily_loss_breaker"}
    gaps = _gaps(st)
    assert set(gaps) == {"breaker_loop_running"}
    assert gaps["breaker_loop_running"]["severity"] == "amber"


async def test_wiring_loop_expectations_are_gated_and_pass_when_running():
    """CONTROL (no gap before or after): a loop lifespan never started does
    not apply (unit tests, dashboard-only boots), and the loops running
    under their task names are not gaps."""
    assert _gaps(_healthy_state("LIVE")) == {}  # no lifespan_loops_started
    st = _healthy_state("LIVE")
    st.lifespan_loops_started = set()
    assert _gaps(st) == {}

    tasks = [
        asyncio.create_task(asyncio.sleep(3600), name=n) for n in _LOOPS
    ]
    try:
        st.lifespan_loops_started = set(_LOOPS)
        assert _gaps(st) == {}
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def test_wiring_reports_a_refine_dispatcher_on_a_torn_down_orchestrator():
    """soft_restart rebuilt the orchestrator but the self-refine dispatcher
    kept the torn-down one: a gap (pre-round-19: not checked)."""
    st = _healthy_state("LIVE")
    st.refine_dispatcher = SimpleNamespace(orchestrator=SimpleNamespace())
    gaps = _gaps(st)
    assert set(gaps) == {"refine_dispatcher_orchestrator"}, gaps
    assert "STALE" in gaps["refine_dispatcher_orchestrator"]["reason"]

    st.refine_dispatcher = SimpleNamespace(orchestrator=None)
    assert "orchestrator_is_None" in (
        _gaps(st)["refine_dispatcher_orchestrator"]["reason"]
    )


def test_wiring_reports_param_tuner_and_walk_forward_on_the_old_mode():
    """param_tuner / walk_forward_cv still built for the boot mode after a
    switch: each is a gap naming both modes (pre-round-19: not checked)."""
    st = _healthy_state("LIVE")
    st.param_tuner = SimpleNamespace(mode="PAPER")
    st.walk_forward_cv = SimpleNamespace(mode="demo")
    gaps = _gaps(st)
    assert set(gaps) == {"param_tuner_mode", "walk_forward_cv_mode"}, gaps
    assert gaps["param_tuner_mode"]["reason"] == (
        "param_tuner.mode='PAPER' but the app runs LIVE"
    )
    assert gaps["walk_forward_cv_mode"]["reason"] == (
        "walk_forward_cv.mode='demo' but the app runs LIVE"
    )


def test_wiring_current_refine_dispatcher_and_modes_are_not_gaps():
    """CONTROL (no gap before or after): the live orchestrator, and modes
    matching case-insensitively; an object with no mode is not checked."""
    st = _healthy_state("LIVE")
    st.refine_dispatcher = SimpleNamespace(orchestrator=st.orchestrator)
    st.param_tuner = SimpleNamespace(mode="live")
    st.walk_forward_cv = SimpleNamespace()  # no mode attribute
    assert _gaps(st) == {}


# ═════════════════════════ 6. EventRouter ═════════════════════════


async def _until(pred, timeout: float = 2.0) -> bool:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not pred():
        if loop.time() > end:
            return False
        await asyncio.sleep(0.01)
    return True


class _LeakyEdgar:
    """The first poll leaks a CancelledError out of the HTTP client (a
    BaseException the wrapper's `except Exception` does not catch): the
    source's task ends. Later polls return nothing."""

    def __init__(self) -> None:
        self.calls = 0

    async def poll_8k(self, since):
        self.calls += 1
        if self.calls == 1:
            raise asyncio.CancelledError("leaked from the HTTP client")
        return []


class _QuietFinnhub:
    available = True

    def __init__(self) -> None:
        self.calls = 0

    async def get_company_news(self, symbol, since):
        self.calls += 1
        return []


class _RecordingHB:
    def __init__(self) -> None:
        self.bumps: list[tuple[str, int, str | None]] = []

    async def bump(self, name, *, expected_interval_s=0, last_error=None,
                   keep_error=False):
        self.bumps.append((name, expected_interval_s, last_error))


async def _dead_edgar_router():
    edgar = _LeakyEdgar()
    router = EventRouter(edgar=edgar, finnhub=None, edgar_poll_seconds=60)
    await router.start()
    assert await _until(lambda: edgar.calls >= 1)
    assert await _until(lambda: all(t.done() for t in router._tasks))
    return router, edgar


async def test_start_respawns_a_source_whose_task_ended():
    """soft_restart calls start() again: a source whose task ended is
    respawned and polls again. Pre-round-19 start() returned at once
    ('already started') and the source stayed dead until a relaunch."""
    router, edgar = await _dead_edgar_router()
    try:
        await router.start()
        assert await _until(lambda: edgar.calls >= 2, 1.0), (
            "the dead edgar source was not respawned"
        )
        live = [t for t in router._tasks if not t.done()]
        assert len(live) == 1
        await router.start()  # a live source is not spawned twice
        await asyncio.sleep(0.05)
        assert len([t for t in router._tasks if not t.done()]) == 1
        assert edgar.calls == 2
    finally:
        await router.stop()


async def test_router_health_names_the_dead_source():
    """CONTROL (new API: dead_sources() and health()'s dead_sources /
    task_alive are absent on the pre-round-19 router; its health() said
    started with no error for a dead source). Not started -> nothing is
    dead; a disabled source is never dead but never task_alive either."""
    idle = EventRouter(edgar=_LeakyEdgar(), finnhub=None)
    assert idle.dead_sources() == []
    router, _edgar = await _dead_edgar_router()
    try:
        assert router.dead_sources() == ["edgar"]
        h = router.health()
        assert h["dead_sources"] == ["edgar"]
        assert h["sources"]["edgar"]["task_alive"] is False
        assert h["sources"]["finnhub_news"]["task_alive"] is False
        await router.start()
        assert await _until(lambda: _edgar.calls >= 2)
        h = router.health()
        assert h["dead_sources"] == []
        assert h["sources"]["edgar"]["task_alive"] is True
    finally:
        await router.stop()
    assert router.dead_sources() == []


async def test_events_health_endpoint_is_degraded_when_a_source_is_dead():
    """/api/events/health said status 'ok' with a source's task ended
    (pre-round-19); now 'degraded'."""
    router, _edgar = await _dead_edgar_router()
    try:
        body = await events_api.event_health(_request(SimpleNamespace(
            event_router=router, edgar=object(), finnhub=None,
        )))
        assert body["status"] == "degraded", body
        assert body["started"] is True
    finally:
        await router.stop()


async def test_events_health_endpoint_ok_while_sources_run():
    """CONTROL (unchanged): running sources read 'ok'."""
    router = EventRouter(
        edgar=None, finnhub=_QuietFinnhub(), watchlist=["AAPL"],
        news_poll_seconds=60,
    )
    await router.start()
    try:
        await asyncio.sleep(0.02)
        body = await events_api.event_health(_request(SimpleNamespace(
            event_router=router, edgar=None, finnhub=router.finnhub,
        )))
        assert body["status"] == "ok", body
    finally:
        await router.stop()


class _FlakyEdgar:
    def __init__(self) -> None:
        self.calls = 0

    async def poll_8k(self, since):
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("sec.gov answered 503")
        return []


async def test_each_source_beats_its_own_heartbeat_with_its_error():
    """Each source bumps `event_router.<source>` every cycle, with the
    cycle's error (and None once it recovers), at max(60, its interval).
    Pre-round-19 the router beat nothing: a dead or failing source was
    invisible on /api/health/tasks."""
    edgar = _FlakyEdgar()
    finnhub = _QuietFinnhub()
    router = EventRouter(
        edgar=edgar, finnhub=finnhub, watchlist=["AAPL"],
        edgar_poll_seconds=0.05, news_poll_seconds=0.05,
        cool_down_seconds=0.01,
    )
    hb = _RecordingHB()
    router.heartbeat_repo = hb
    await router.start()
    try:
        ok = await _until(lambda: (
            any(b == ("event_router.edgar", 60, None) for b in hb.bumps)
            and any(b[0] == "event_router.finnhub_news" for b in hb.bumps)
        ), 3.0)
    finally:
        await router.stop()
    assert ok, hb.bumps
    edgar_beats = [b for b in hb.bumps if b[0] == "event_router.edgar"]
    assert edgar_beats[0] == ("event_router.edgar", 60, "sec.gov answered 503")
    assert edgar_beats[1] == ("event_router.edgar", 60, None)
    news = [b for b in hb.bumps if b[0] == "event_router.finnhub_news"]
    assert news[0] == ("event_router.finnhub_news", 60, None)
    assert {b[0] for b in hb.bumps} == {
        "event_router.edgar", "event_router.finnhub_news"
    }


async def test_an_empty_watchlist_does_not_spin_the_event_loop():
    """finnhub wired with an empty watchlist: the poll returns without
    awaiting, and the pre-round-19 wrapper called it again at once, forever,
    without ever yielding the event loop (a busy spin that starves every
    other task). Now the poll reports idle and the wrapper waits one
    interval. The call counter stops a pre-fix spin so the test fails
    instead of hanging."""
    router = EventRouter(
        edgar=None, finnhub=_QuietFinnhub(), watchlist=[],
        news_poll_seconds=60,
    )
    real = router._poll_finnhub_news
    calls = 0
    results: list[object] = []

    async def counted():
        nonlocal calls
        calls += 1
        if calls >= 25:
            router._stop.set()  # break a pre-fix spin
        r = await real()
        results.append(r)
        return r

    task = asyncio.create_task(router._run_source(counted, "finnhub_news"))
    await asyncio.sleep(0.1)
    polled = calls
    router._stop.set()
    await asyncio.wait_for(task, 2.0)
    assert polled == 1, f"the idle poll ran {polled} times in 0.1 s"
    assert results[0] is True  # the idle signal the wrapper waits on
    assert router.finnhub.calls == 0


async def test_idle_polls_return_at_once():
    """CONTROL (unchanged: the poll fns never wait themselves when there is
    nothing to poll - the wrapper owns the wait)."""
    router = EventRouter(
        edgar=None, finnhub=_QuietFinnhub(), watchlist=[],
        edgar_poll_seconds=60, news_poll_seconds=60,
    )
    await asyncio.wait_for(router._poll_finnhub_news(), 0.5)
    await asyncio.wait_for(router._poll_edgar(), 0.5)
    assert router.finnhub.calls == 0
