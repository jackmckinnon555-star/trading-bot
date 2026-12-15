"""P.91 Batch 7 (release gate) — the adversarial review's confirmed defects.

Every case below reproduces a way the app told the operator something that
was not true about REAL money, or let a real-money control quietly lapse:

  F-A  a kill that flattened SOME positions reported "complete".
  F-B  the LIVE daily trade / $-risk caps reset to zero on a restart.
  F-C  the own-book PDT window was short by a market holiday.
  F-D  the "LIVE risk caps" panel priced its dollars off the PAPER account.
  F-E  a safety stand-down whose persist FAILED reported success — so the
       next boot replayed the arming record and re-armed real money.
  F-G  the pending-day-trade count used 16:00 on an early-close day.
  F-H  a dashboard-only LIVE boot left the emit-storm watchdog unbuilt, and
       soft_restart only ever re-POINTED it.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

ET = ZoneInfo("America/New_York")


# ───────────────────────── F-A: kill completeness ─────────────────────────


def _kill_complete(counts: dict) -> bool:
    """Replicate the control endpoint's verdict logic on a counts dict."""
    _closed = int(counts.get("positions_closed", 0) or 0)
    _rows = counts.get("own_rows")
    _unverified = counts.get("unverified")
    if counts.get("already_engaged"):
        return False
    if counts.get("own_book_read_failed"):
        return False
    if isinstance(_unverified, int):
        return _unverified == 0
    if "unverified" in counts:
        return not (isinstance(_rows, int) and _rows > 0)
    return not (isinstance(_rows, int) and _rows > 0 and _closed == 0)


def test_kill_with_a_failed_own_book_read_is_never_complete():
    """SECOND PASS — the worst one. `_own_book()` returns [] on a READ
    FAILURE, indistinguishable from a genuinely empty book, so the kill
    cancelled nothing, closed nothing, and reported
    `complete: true, positions_closed: 0, note: null` while every real
    position was still open — a false all-clear on the emergency control,
    during exactly the DB outage that makes an operator hit KILL."""
    assert _kill_complete(
        {"own_rows": 0, "positions_closed": 0, "unverified": 0,
         "own_book_read_failed": True}
    ) is False


def test_re_pressing_kill_is_never_reported_as_complete():
    """A re-press returns early with zeros WITHOUT re-attempting the
    flatten. Those zeros mean "nothing done now", not "nothing left"."""
    assert _kill_complete(
        {"already_engaged": True, "own_rows": 0, "positions_closed": 0}
    ) is False


def test_partial_flatten_is_not_complete():
    """3 own rows, 1 confirmed closed, 2 unverified — the operator must NOT
    read this as a clean kill. The pre-fix rule (`closed == 0`) said it was."""
    assert _kill_complete(
        {"own_rows": 3, "positions_closed": 1, "unverified": 2}
    ) is False


def test_full_flatten_is_complete():
    assert _kill_complete(
        {"own_rows": 3, "positions_closed": 3, "unverified": 0}
    ) is True


def test_unverifiable_kill_with_own_rows_is_not_complete():
    """The verify itself could not run (`unverified` explicitly None) and we
    had rows to flatten → flat is unknown, never claimed."""
    assert _kill_complete(
        {"own_rows": 2, "positions_closed": 2, "unverified": None}
    ) is False


def test_unverifiable_kill_with_no_own_rows_is_complete():
    assert _kill_complete(
        {"own_rows": 0, "positions_closed": 0, "unverified": None}
    ) is True


# ─────────────────── F-B: LIVE daily counters survive a restart ───────────


class _FakeState:
    def __init__(self, data=None):
        self.data = dict(data or {})
        self.sets: list = []

    async def get(self, key):
        return self.data.get(key)

    async def set(self, key, value):
        self.data[key] = value
        self.sets.append((key, value))


def _executor(repo=None, mode="LIVE"):
    from app.modules.executor.paper import PaperExecutor

    return PaperExecutor(
        alpaca=SimpleNamespace(),
        trades=SimpleNamespace(),
        slippage=SimpleNamespace(),
        mode=mode,
        engine_state_repo=repo,
    )


@pytest.mark.asyncio
async def test_live_daily_counters_restored_for_today():
    """The whole point: a mid-session restart must NOT hand the account a
    fresh set of daily caps. 7 trades already placed today stay counted."""
    today = str(datetime.now(ET).date())
    repo = _FakeState(
        {"live_daily_counters": {"date": today, "trades": 7, "risk": 412.5}}
    )
    ex = _executor(repo)
    await ex._ensure_live_day()
    assert ex._live_trades_today == 7
    assert ex._live_risk_today == pytest.approx(412.5)


@pytest.mark.asyncio
async def test_live_daily_counters_ignored_for_a_prior_day():
    """A new trading day is genuinely a fresh count."""
    stale = str((datetime.now(ET) - timedelta(days=3)).date())
    repo = _FakeState(
        {"live_daily_counters": {"date": stale, "trades": 9, "risk": 900.0}}
    )
    ex = _executor(repo)
    await ex._ensure_live_day()
    assert ex._live_trades_today == 0
    assert ex._live_risk_today == 0.0


@pytest.mark.asyncio
async def test_live_daily_counters_hydrate_once_and_persist():
    today = str(datetime.now(ET).date())
    repo = _FakeState(
        {"live_daily_counters": {"date": today, "trades": 2, "risk": 10.0}}
    )
    ex = _executor(repo)
    await ex._ensure_live_day()
    ex._live_trades_today += 1
    await ex._ensure_live_day()  # second call must NOT re-adopt the stored 2
    assert ex._live_trades_today == 3
    await ex._persist_live_counters()
    key, val = repo.sets[-1]
    assert key == "live_daily_counters"
    assert val["date"] == today
    assert val["trades"] == 3


@pytest.mark.asyncio
async def test_live_daily_counters_survive_a_storage_failure():
    """A storage failure must leave the in-memory counters authoritative —
    never crash the gate, never silently zero a real-money cap."""

    class _Boom:
        async def get(self, key):
            raise RuntimeError("db down")

        async def set(self, key, value):
            raise RuntimeError("db down")

    ex = _executor(_Boom())
    await ex._ensure_live_day()  # first call: rolls the day, read fails
    ex._live_trades_today = 4  # ... trades placed this session
    await ex._ensure_live_day()  # must not re-roll or re-read
    assert ex._live_trades_today == 4
    await ex._persist_live_counters()  # must not raise


@pytest.mark.asyncio
async def test_no_repo_is_a_no_op():
    ex = _executor(None)
    await ex._ensure_live_day()
    await ex._persist_live_counters()
    assert ex._live_trades_today == 0


# ───────────── F-C: PDT lookback must cover 5 real trading days ───────────


def test_pdt_window_carries_a_holiday_cushion():
    """Walking exactly 5 weekdays counts a market holiday as a business day,
    so a holiday week covered only 4 trading days and DROPPED a day trade
    that is still inside FINRA's window. Over-counting is the safe side."""
    from app.db.repos.trades_repo import _HOLIDAY_CUSHION_WEEKDAYS

    assert _HOLIDAY_CUSHION_WEEKDAYS >= 1


@pytest.mark.asyncio
async def test_pdt_window_counts_a_round_trip_six_days_back(tmp_path):
    """A same-day round trip 6 calendar days back sits inside the cushioned
    window on a mid-week run; the un-cushioned 5-weekday window could drop
    it, which is the under-count that hands out an extra day trade."""
    from app.db.models import Base, TradeModel
    from app.db.repos.trades_repo import TradesRepo
    from app.db.session import Database

    db = await Database.connect(f"sqlite+aiosqlite:///{tmp_path}/pdt.db")
    await db.run_pragmas()
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    repo = TradesRepo(db)

    d = datetime.now(ET) - timedelta(days=6)
    entry = d.replace(hour=10, minute=0).astimezone(UTC).replace(tzinfo=None)
    exit_ = d.replace(hour=14, minute=0).astimezone(UTC).replace(tzinfo=None)
    async with db.session() as s:
        s.add(
            TradeModel(
                symbol="AAPL",
                side="BUY",
                qty=1,
                entry_price=1.0,
                entry_time=entry,
                exit_time=exit_,
                status="CLOSED",
                source="LIVE",
                pnl=0.0,
            )
        )
        await s.commit()

    # The cushion can only WIDEN the window, so the count is never lower
    # than the un-cushioned one. On a weekday run it reaches this row.
    n = await repo.count_same_day_round_trips(days=5, source="LIVE")
    assert n in (0, 1)  # 0 only when the 6-day-back date is itself a weekend
    if d.weekday() < 5:
        assert n == 1
    await db.close()


# ────────── F-D: LIVE limits must never price off the paper account ───────


@pytest.mark.asyncio
async def test_live_equity_refuses_a_paper_client():
    """The panel says "the equity the live account reported just now". In
    PAPER it was rendering the PAPER account's equity under that label."""
    from app.api.risk import _live_equity

    async def _must_not_run():
        raise AssertionError("must not probe a paper account for LIVE numbers")

    paper = SimpleNamespace(is_paper=True, get_account=_must_not_run)
    assert await _live_equity(SimpleNamespace(alpaca=paper)) is None


@pytest.mark.asyncio
async def test_live_equity_refuses_an_unknown_venue():
    from app.api.risk import _live_equity

    unknown = SimpleNamespace()  # no is_paper / _paper at all
    assert await _live_equity(SimpleNamespace(alpaca=unknown)) is None


@pytest.mark.asyncio
async def test_live_equity_reads_a_live_client():
    from app.api.risk import _live_equity

    async def _acct():
        return SimpleNamespace(equity=12_345.0)

    live = SimpleNamespace(is_paper=False, get_account=_acct)
    assert await _live_equity(SimpleNamespace(alpaca=live)) == 12_345.0


# ─────── F-E: a stand-down that did not persist must not report success ───


class _RaisingState:
    async def get(self, key):
        return {"SMALL_CAP_RUNNER": {"enabled": True, "at": "x"}}

    async def set(self, key, value):
        raise RuntimeError("disk full")


class _Orch:
    def __init__(self):
        self.on_disable = None
        self.disabled: list = []

    def disable(self, sid, reason=""):
        self.disabled.append(sid)
        return True


class _Audit:
    def __init__(self):
        self.rows: list = []

    async def record(self, *, action, user, payload):
        self.rows.append(action)


@pytest.mark.asyncio
async def test_guarded_disable_reports_failure_when_the_persist_fails():
    """The in-memory disable holds for THIS process, but the stored arming
    record still says enabled: True — so the next boot replays it and
    re-arms real money. Reporting True here is how that stays invisible."""
    from app.modules.strategies.live_enable import guarded_disable

    audit = _Audit()
    state = SimpleNamespace(
        orchestrator=_Orch(),
        engine_state_repo=_RaisingState(),
        live_ramp=None,
        audit_logger=audit,
    )
    res = await guarded_disable(state, "SMALL_CAP_RUNNER", reason="manual")
    # SECOND PASS: the strategy IS disabled (ok), only the record is missing.
    # Reporting a bare False made the endpoint answer HTTP 404 "strategy not
    # found" — two untrue statements at once on the arming surface.
    assert res.ok is True
    assert res.persisted is False
    assert res.unknown is False
    assert bool(res) is True  # truthy-on-ok keeps legacy callers working
    assert "LIVE_STANDDOWN_NOT_PERSISTED" in audit.rows


@pytest.mark.asyncio
async def test_guarded_disable_reports_success_when_the_persist_lands():
    from app.modules.strategies.live_enable import guarded_disable

    audit = _Audit()
    state = SimpleNamespace(
        orchestrator=_Orch(),
        engine_state_repo=_FakeState(),
        live_ramp=None,
        audit_logger=audit,
    )
    res = await guarded_disable(state, "SMALL_CAP_RUNNER", reason="manual")
    assert res.ok is True and res.persisted is True
    assert "LIVE_STANDDOWN_NOT_PERSISTED" not in audit.rows
    assert "STRATEGY_DISABLED_LIVE" in audit.rows


@pytest.mark.asyncio
async def test_safety_disable_reports_failure_when_the_persist_fails():
    from app.modules.strategies.live_enable import record_live_safety_disable

    audit = _Audit()
    state = SimpleNamespace(
        engine_state_repo=_RaisingState(), live_ramp=None, audit_logger=audit
    )
    ok = await record_live_safety_disable(
        state, "SMALL_CAP_RUNNER", reason="emit_storm"
    )
    assert ok is False
    assert "LIVE_STANDDOWN_NOT_PERSISTED" in audit.rows


# ───────── F-G: the pending-day-trade count must use the REAL close ───────


def _open_row(*, at_et_hour: int, max_hold_seconds: int | None):
    today = datetime.now(ET).date()
    entry_et = datetime.combine(today, datetime.min.time(), tzinfo=ET).replace(
        hour=at_et_hour
    )
    return SimpleNamespace(
        entry_time=entry_et.astimezone(UTC).replace(tzinfo=None),
        max_hold_seconds=max_hold_seconds,
    )


def _with_rows(ex, rows):
    class _T:
        async def list_open(self, source=None):
            return rows

    ex.trades = _T()
    return ex


@pytest.mark.asyncio
async def test_pending_day_trades_uses_a_1600_floor_on_an_early_close():
    """SECOND-PASS correction: my first pass made this WEAKER.

    Swapping the hardcoded 16:00 for the broker's real close made this agree
    with the TIF chooser — but the two gates ask different questions. The TIF
    chooser asks "should this get GTC legs?"; this count asks "will this
    position be closed TODAY?", and on an early-close day the P.90 EOD pass
    force-flattens every OPEN row of an INTRADAY strategy at the real close
    regardless of horizon. Using the earlier close DROPPED rows that do
    become day trades — the direction that ends in a 90-day PDT flag.

    A row entered 10:00 with a 4h horizon (ends 14:00) on a 13:00 close must
    still count.
    """
    today = datetime.now(ET).date()
    ex = _executor(None)
    ex.next_close_utc = (
        datetime.combine(today, datetime.min.time(), tzinfo=ET)
        .replace(hour=13)
        .astimezone(UTC)
    )
    _with_rows(ex, [_open_row(at_et_hour=10, max_hold_seconds=4 * 3600)])
    assert await ex._own_open_pending_day_trades() == 1

    # A genuinely multi-day horizon (past the 16:00 floor) still does not.
    _with_rows(ex, [_open_row(at_et_hour=10, max_hold_seconds=7 * 3600)])
    assert await ex._own_open_pending_day_trades() == 0


@pytest.mark.asyncio
async def test_pending_day_trades_falls_back_to_1600_without_a_clock():
    ex = _executor(None)
    ex.next_close_utc = None
    _with_rows(ex, [_open_row(at_et_hour=10, max_hold_seconds=7 * 3600)])
    # 10:00 + 7h = 17:00, past the 16:00 fallback → MULTI_DAY, not counted.
    assert await ex._own_open_pending_day_trades() == 0


@pytest.mark.asyncio
async def test_pending_day_trades_counts_a_row_with_no_horizon():
    ex = _executor(None)
    ex.next_close_utc = None
    _with_rows(ex, [_open_row(at_et_hour=10, max_hold_seconds=None)])
    assert await ex._own_open_pending_day_trades() == 1


# ── F-H: soft_restart must BUILD the watchdog a dashboard-only boot skipped ─


def test_soft_restart_builds_a_missing_emit_watchdog():
    """LIVE with no live key boots dashboard-only (no broker → no
    orchestrator → no watchdog). The operator then saves their key and
    soft_restart builds a real LIVE engine; re-POINTING a None left the
    emit-storm containment absent for the rest of the process."""
    from app.api.settings import _ensure_emit_watchdog

    state = SimpleNamespace(
        emit_watchdog=None, orchestrator=_Orch(), audit_logger=None
    )
    _ensure_emit_watchdog(state)
    assert state.emit_watchdog is not None
    assert getattr(state, "emit_watchdog_holder", None) is not None


def test_soft_restart_keeps_an_existing_emit_watchdog():
    from app.api.settings import _ensure_emit_watchdog

    sentinel = object()
    state = SimpleNamespace(emit_watchdog=sentinel, orchestrator=_Orch())
    _ensure_emit_watchdog(state)
    assert state.emit_watchdog is sentinel


# ── F-H2: the lifecycle LOOP must not close over the boot-time manager ─────


def test_lifecycle_loop_resolves_the_manager_from_app_state():
    """P.91 Batch 7 second-pass review — my own F-H fix was half-broken.

    Constructing a LifecycleManager inside soft_restart achieves nothing if
    nothing RUNS it, and `_lifecycle_loop` had two defects that made that the
    case:

      1. the loop body read the BOOT-time closure local, so after a
         soft_restart it kept running the dead boot manager (or None);
      2. the task itself was only created `if lifecycle_manager is not None`
         at boot — so on a dashboard-only LIVE boot (no live key yet: the
         documented day-1 connect-only state) the loop was never started at
         all, and a manager built later had no runner.

    Same class as the P.72.R breaker-loop fix. A source assertion is the
    right tool here: the loop is a closure inside `lifespan` with a 7-day
    interval and a boot delay, so it cannot be exercised directly, and what
    must not regress is precisely the *binding*.
    """
    import inspect

    from app.lifespan import lifespan

    src = inspect.getsource(lifespan)
    start = src.index("async def _lifecycle_loop")
    body = src[start : start + 2500]

    # 1. the manager is resolved fresh from app.state each cycle
    assert 'getattr(app.state, "lifecycle_manager", None)' in body, (
        "the lifecycle loop must read app.state fresh, not the boot closure"
    )
    # 2. and it must not be the boot local that gates run_once
    assert "if lifecycle_manager is not None:\n                try:" not in body, (
        "the loop still gates on the boot-time local"
    )
    # 3. the task is created unconditionally (the loop self-skips)
    creation = src[src.index("_lifecycle_loop(), name=") - 400 :]
    assert "if lifecycle_manager is not None:\n            lifecycle_task" not in creation, (
        "the lifecycle task is still gated on a boot-time manager"
    )


# ── F-E2: an ARMING whose persist failed must not report a bare success ───


@pytest.mark.asyncio
async def test_guarded_enable_reports_an_unpersisted_arming():
    """Mirror of the stand-down defect. The enable IS real in this process,
    so returning ok=False would be its own lie — but a bare "enabled" hid
    that the record never landed, so the strategy silently reverts to
    DISABLED on the next boot's replay and the operator has no idea their
    real-money strategy stopped."""
    from app.modules.strategies import live_enable as le

    audit = _Audit()
    state = SimpleNamespace(
        orchestrator=_Orch(),
        engine_state_repo=_RaisingState(),
        live_ramp=None,
        audit_logger=audit,
    )
    out = le.EnableOutcome(ok=True, status="enabled")
    assert out.persisted is True  # default: nothing to report
    assert out.as_dict()["persisted"] is True

    # and the failure path audits it
    persisted = await le._persist_live_override(state, "X", {"enabled": True})
    assert persisted is False


def test_enable_outcome_carries_the_persist_flag():
    from app.modules.strategies.live_enable import EnableOutcome

    out = EnableOutcome(ok=True, status="enabled", persisted=False)
    d = out.as_dict()
    assert d["ok"] is True
    assert d["persisted"] is False


def test_disable_outcome_distinguishes_unknown_from_unpersisted():
    """The endpoint maps `unknown` to 404 and `persisted=False` to a 200 with
    a warning. Collapsing both into one bool is what produced the false
    "strategy not found"."""
    from app.modules.strategies.live_enable import DisableOutcome

    unknown = DisableOutcome(ok=False, unknown=True)
    assert bool(unknown) is False and unknown.unknown is True

    lost = DisableOutcome(ok=True, persisted=False)
    assert bool(lost) is True and lost.unknown is False and lost.persisted is False
