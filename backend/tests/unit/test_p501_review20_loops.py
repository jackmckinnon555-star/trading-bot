"""P.101 review 20 — loops and health (round-19 review findings).

- LOOPS19-1: the safety-loop watchdog judges rows only once the process has
  registered its loops (a DEMO / keyless relaunch paged every stale row).
- LOOPS19-4 / CLM19-LOOP-1: a LOOP_HEARTBEAT_DEAD incident closes after a
  relaunch once the loop beats in the new run; (the skeptic) a loop that
  was stopped on purpose is not audited as recovered.
- LOOPS19-5 / CLM19-TASKS-1: `in_grace` on /api/health/tasks (one spawn
  grace shared with the watchdog).
- LOOPS19-6: an auto-DEMO boot runs the learners and (the skeptic) the
  drawdown throttle for DEMO.
- LOOPS19-8: leaving LIVE clears the override loop's LIVE read error.
- LOOPS19-9: a rebuild wakes the equity writer; (the skeptic) a cycle whose
  engine changed during its reads records nothing.
- LOOPS19-10 / SD2: EDGAR and Finnhub failures reach the source's beat.
- CRIT19-2: an old safety-loop verdict is not trusted.
- CLM19-PAIRS-1: a rebuild's one-shot pairs rescan says it is not retried.
- CLM19-LOOP-3: two start beats keep the last run's error.

Every lifespan boot here uses `no_real_side_effects` (the keychain and the
alert channels are stubbed: no real key is read, nothing is sent).

Each test fails on the pre-round-20 code for the behavioural reason it
names, except CONTROL (passes on both) and PIN (a new field, attribute or
constant: fails on the old code only because it did not exist).
"""
from __future__ import annotations

import asyncio
import contextlib
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from app.api import health as health_api
from app.db.repos import heartbeat_repo as hb_mod
from app.db.repos.incident_repo import IncidentRepo
from app.modules.market_data.event_router import EventRouter
from app.modules.ops.incident_ingest import sweep_self_healed

_HB_KEY = "lifespan_task_heartbeats"
SAFETY = ("breaker_loop", "drawdown_throttle_loop", "equity_writer_loop",
          "override_expiry_loop", "reconciler")


# ═════════════════════════════ shared stubs ═════════════════════════════


class _FakeEngineState:
    def __init__(self) -> None:
        self.store: dict[str, object] = {}

    async def get(self, key: str):
        return self.store.get(key)

    async def set(self, key: str, value) -> None:
        self.store[key] = value


def _seed(fake, name, *, age_s, interval, last_error=None) -> float:
    ts = datetime.now(UTC) - timedelta(seconds=age_s)
    row: dict[str, object] = {
        "last_heartbeat_unix": ts.timestamp(),
        "last_heartbeat_iso": ts.isoformat(),
        "expected_interval_s": interval,
    }
    if last_error:
        row["last_error"] = last_error
    fake.store.setdefault(_HB_KEY, {})[name] = row  # type: ignore[index]
    return ts.timestamp()


def _request(state) -> SimpleNamespace:
    return SimpleNamespace(app=SimpleNamespace(state=state))


class _Audit:
    def __init__(self) -> None:
        self.rows: list[tuple[str, dict]] = []

    async def record(self, *, action, user="system", payload=None, **_kw):
        self.rows.append((action, dict(payload or {})))


async def _by_fingerprint(repo) -> dict[str, tuple[str, str]]:
    return {r.fingerprint: (r.severity, r.status) for r in await repo.list_recent()}


# ═══════════════ LOOPS19-5 / CLM19-TASKS-1 — one spawn grace ═══════════════


async def test_rows_started_this_session_that_have_not_beaten_yet_are_in_grace():
    """PIN (new field `in_grace`). The drawdown throttle's 5-min boot
    delay: a row the last process left 8 h ago, for a loop this process
    started a moment ago, is not alive but in grace; the same row for a loop
    started longer ago than its tolerance is dead; a row this process does
    not run is never in grace; an alive row is never in grace."""
    fake = _FakeEngineState()
    for n in ("drawdown_throttle_loop", "breaker_loop", "baseline_refresh"):
        _seed(fake, n, age_s=8 * 3600, interval=300)
    _seed(fake, "equity_writer_loop", age_s=5, interval=1800)
    repo = hb_mod.HeartbeatRepo(engine_state_repo=fake)
    repo.note_spawned("drawdown_throttle_loop", "breaker_loop", "equity_writer_loop")
    repo._spawned["breaker_loop"] -= 700  # started 700 s ago > tolerance 600
    rows = {r.name: r for r in await repo.list_all()}
    assert (rows["drawdown_throttle_loop"].alive, rows["drawdown_throttle_loop"].in_grace) == (False, True)
    assert (rows["breaker_loop"].alive, rows["breaker_loop"].in_grace) == (False, False)
    assert rows["baseline_refresh"].in_grace is False
    assert (rows["equity_writer_loop"].alive, rows["equity_writer_loop"].in_grace) == (True, False)

    body = await health_api.health_tasks(_request(SimpleNamespace(heartbeat_repo=repo)))
    by = {t["name"]: t for t in body["tasks"]}
    assert by["drawdown_throttle_loop"]["in_grace"] is True
    assert by["breaker_loop"]["in_grace"] is False


# ═══════════════ LOOPS19-4 / CLM19-LOOP-1 — self-heal across a relaunch ═══════


def _sweep_state(repo, hb, audit=None):
    return SimpleNamespace(
        incident_repo=repo, trades_repo=None, reconciler=None,
        heartbeat_repo=hb, audit_logger=audit, open_incidents=None,
    )


async def _dead_incident(repo, loop: str, *, hours_ago: float) -> None:
    await repo.upsert_occurrence(
        action="LOOP_HEARTBEAT_DEAD",
        payload={"key": loop, "loop": loop, "age_s": 900},
        ts=datetime.now(UTC) - timedelta(hours=hours_ago),
    )


async def test_the_sweep_closes_a_dead_loop_incident_once_this_process_loop_beats(db):
    """The breaker loop died last session (LOOP_HEARTBEAT_DEAD open, 3 h ago);
    after the relaunch this process's breaker loop has beaten: the sweep
    resolves that incident and audits INCIDENT_AUTO_RESOLVED. The throttle's
    incident stays open: its row is still the last process's (boot delay).
    Round 19's sweep never looked at LOOP_HEARTBEAT_DEAD: both stayed open."""
    repo = IncidentRepo(db)
    await _dead_incident(repo, "breaker_loop", hours_ago=3)
    await _dead_incident(repo, "drawdown_throttle_loop", hours_ago=3)
    fake = _FakeEngineState()
    _seed(fake, "drawdown_throttle_loop", age_s=8 * 3600, interval=300)
    hb = hb_mod.HeartbeatRepo(engine_state_repo=fake)
    hb.note_spawned("breaker_loop", "drawdown_throttle_loop")
    await hb.bump("breaker_loop", expected_interval_s=420)
    audit = _Audit()
    state = _sweep_state(repo, hb, audit)
    assert await sweep_self_healed(state) == 1
    assert await _by_fingerprint(repo) == {
        "LOOP_HEARTBEAT_DEAD:key=breaker_loop": ("CRITICAL", "RESOLVED"),
        "LOOP_HEARTBEAT_DEAD:key=drawdown_throttle_loop": ("CRITICAL", "OPEN"),
    }
    assert [(a, p.get("incident_action"), p.get("loop")) for a, p in audit.rows] == [
        ("INCIDENT_AUTO_RESOLVED", "LOOP_HEARTBEAT_DEAD", "breaker_loop"),
    ]
    assert state.open_incidents == 1


@pytest.mark.parametrize(
    "case",
    ["not_run_this_session", "beat_is_the_last_process", "beat_before_incident",
     "row_dead", "no_heartbeat_repo", "no_row"],
)
async def test_the_sweep_keeps_a_dead_loop_incident_open_without_a_beat_from_this_process(db, case):
    """CONTROL (passes on both). No beat from THIS process's loop after the
    incident: it stays open."""
    repo = IncidentRepo(db)
    hours = 0.01 if case == "beat_before_incident" else 3
    await _dead_incident(repo, "reconciler", hours_ago=hours)
    fake = _FakeEngineState()
    hb = hb_mod.HeartbeatRepo(engine_state_repo=fake)
    hb.note_spawned("breaker_loop")  # the registry is not empty
    if case == "not_run_this_session":
        await hb.bump("reconciler", expected_interval_s=120)  # a row, not spawned
    elif case == "beat_is_the_last_process":
        _seed(fake, "reconciler", age_s=30, interval=120)
        hb.note_spawned("reconciler")  # spawned AFTER that beat
    elif case == "beat_before_incident":
        _seed(fake, "reconciler", age_s=60, interval=120)
        hb._spawned["reconciler"] = time.time() - 120
    elif case == "row_dead":
        _seed(fake, "reconciler", age_s=900, interval=120)
        hb._spawned["reconciler"] = time.time() - 3600
    elif case == "no_row":
        hb.note_spawned("reconciler")
    state = _sweep_state(repo, None if case == "no_heartbeat_repo" else hb)
    assert await sweep_self_healed(state) == 0, case
    assert await _by_fingerprint(repo) == {
        "LOOP_HEARTBEAT_DEAD:key=reconciler": ("CRITICAL", "OPEN"),
    }


# ═══════════════ LOOPS19-8 — override expiry error outside LIVE ═══════════════


class _ES:
    def __init__(self) -> None:
        self.fail = False

    async def get(self, key):
        if self.fail:
            raise RuntimeError("engine_state unreadable")
        return {}

    async def set(self, key, value):
        pass


@pytest.mark.parametrize("to_mode", ["PAPER", "DEMO"])
async def test_leaving_live_clears_the_override_loop_read_error(to_mode):
    """One unreadable overrides read in LIVE, then a switch out of LIVE: the
    stale error no longer describes the loop and is cleared (round 19 kept
    it, and the loop's heartbeat read 'erroring' until back in LIVE)."""
    from app.modules.strategies.live_enable import enforce_live_override_expiry

    es = _ES()
    es.fail = True
    st = SimpleNamespace(settings=SimpleNamespace(mode="LIVE"), engine_state_repo=es,
                         orchestrator=SimpleNamespace(slots={}))
    await enforce_live_override_expiry(st)
    assert st.override_expiry_last_error == "overrides record unreadable: RuntimeError"
    st.settings.mode = to_mode
    assert await enforce_live_override_expiry(st) == {}
    assert st.override_expiry_last_error is None


async def test_live_without_an_engine_keeps_the_override_read_error():
    """CONTROL (passes on both): in LIVE with no orchestrator enforcement did
    not run, so an earlier read error is kept."""
    from app.modules.strategies.live_enable import enforce_live_override_expiry

    st = SimpleNamespace(settings=SimpleNamespace(mode="LIVE"), engine_state_repo=_ES(),
                         orchestrator=None, override_expiry_last_error="x")
    assert await enforce_live_override_expiry(st) == {}
    assert st.override_expiry_last_error == "x"


# ═══════════════ LOOPS19-10 / SD2 — event router soft errors ═══════════════


async def _until(pred, timeout: float = 3.0) -> bool:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not pred():
        if loop.time() > end:
            return False
        await asyncio.sleep(0.01)
    return True


class _RecordingHB:
    def __init__(self) -> None:
        self.bumps: list[tuple[str, int, str | None]] = []

    async def bump(self, name, *, expected_interval_s=0, last_error=None, keep_error=False):
        self.bumps.append((name, expected_interval_s, last_error))


class _BackingOffEdgar:
    """What the real client reports after the 10th SEC 403 in a row: poll_8k
    returned [] (it never raises) and backed off 300 s."""

    last_error = "SEC answered HTTP 403 (10 in a row) - no 8-K filings are being read"
    last_backoff_s = 300.0

    def __init__(self) -> None:
        self.calls = 0

    async def poll_8k(self, since):
        self.calls += 1
        return []


async def test_a_backing_off_edgar_beats_alive_with_its_error():
    """EDGAR answering 403: the beat carries the client's reason and a
    cadence covering its 300 s back-off, so the row reads 'alive, erroring'
    (round 19 beat last_error None at 60 s: the row read dead ~60% of the
    time with no reason)."""
    edgar = _BackingOffEdgar()
    router = EventRouter(edgar=edgar, finnhub=None, edgar_poll_seconds=0.05)
    hb = _RecordingHB()
    router.heartbeat_repo = hb
    await router.start()
    try:
        ok = await _until(lambda: any(b[0] == "event_router.edgar" for b in hb.bumps))
        health = router.health()
    finally:
        await router.stop()
    assert ok, hb.bumps
    assert hb.bumps[0] == ("event_router.edgar", 300, _BackingOffEdgar.last_error)
    assert health["sources"]["edgar"]["last_error"] == _BackingOffEdgar.last_error


_SECRET_KEY = "fh-secret-key-123"


def _real_finnhub(status_for):
    """The real FinnhubClient over a mock transport (it never raises: a 4xx
    is logged and [] returned)."""
    import httpx

    from app.modules.market_data.finnhub_client import FinnhubClient

    def handler(request):
        sym = request.url.params.get("symbol")
        code = status_for(sym)
        if code != 200:
            return httpx.Response(code, text="denied")
        return httpx.Response(200, json=[])

    client = FinnhubClient(api_key=_SECRET_KEY, calls_per_minute=1000)
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return client


@pytest.mark.parametrize(
    ("status_for", "expected"),
    [
        (lambda sym: 401,
         "news fetch failed for 2 of 2 symbols: Finnhub answered HTTP 401 for /company-news"),
        (lambda sym: 429 if sym == "MSFT" else 200,
         "news fetch failed for 1 of 2 symbols: Finnhub answered HTTP 429 for /company-news"),
    ],
    ids=["revoked", "half"],
)
async def test_failed_news_fetches_reach_the_beat(status_for, expected):
    """SD2 (the skeptic: the real client) — a revoked (401) or rate-limited
    (429) key: the real client logs and returns [], so the router's
    per-symbol except never fired and the source beat healthy. Now the
    client's own error reaches the beat, without the api key (httpx puts the
    full URL, token included, in its error text)."""
    fh = _real_finnhub(status_for)
    router = EventRouter(edgar=None, finnhub=fh, watchlist=["AAPL", "MSFT"],
                         news_poll_seconds=0.05)
    hb = _RecordingHB()
    router.heartbeat_repo = hb
    await router.start()
    try:
        ok = await _until(lambda: any(b[0] == "event_router.finnhub_news" for b in hb.bumps))
        health = router.health()
    finally:
        await router.stop()
        await fh.aclose()
    assert ok, hb.bumps
    assert hb.bumps[0] == ("event_router.finnhub_news", 60, expected)
    assert _SECRET_KEY not in repr(hb.bumps)
    assert _SECRET_KEY not in repr(health)


async def test_the_edgar_client_reports_its_http_error_and_clears_it():
    """PIN (new attributes). A 403 sets last_error / last_backoff_s (and
    poll_8k still returns []); a clean answer clears both."""
    import httpx

    from app.modules.market_data.edgar_client import EdgarClient

    status = {"code": 403}

    def handler(request):
        if status["code"] != 200:
            return httpx.Response(status["code"], text="denied")
        return httpx.Response(200, text='<feed xmlns="http://www.w3.org/2005/Atom"></feed>')

    client = EdgarClient(user_agent="probe test@example.com",
                         client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    try:
        assert await client.poll_8k(since=datetime.now(UTC)) == []
        assert client.last_error == (
            "SEC answered HTTP 403 (1 in a row) - no 8-K filings are being read; "
            "SEC answers 403 to a User-Agent it does not accept or to an IP over "
            "its request-rate limit"
        )
        assert client.last_backoff_s == 30.0
        client._rate._backoff_until = 0.0  # skip the real back-off sleep
        status["code"] = 200
        await client.poll_8k(since=datetime.now(UTC))
        assert (client.last_error, client.last_backoff_s) == (None, 0.0)
    finally:
        await client.aclose()


# ═══════════════ CRIT19-2 — the watchdog's own freshness ═══════════════


async def _no_row(_key):
    return None


def _summary_state(mode: str, *, safety: dict | None = None):
    st = SimpleNamespace(
        settings=SimpleNamespace(mode=mode),
        engine=SimpleNamespace(running=True, paused=False, kill=SimpleNamespace(killed=False)),
        engine_state_repo=SimpleNamespace(get=_no_row),
        audit_cache_ready=True, audit_errors_1h_cached=0, audit_warnings_1h_cached=0,
        audit_critical_1h_cached=0, last_trade_entry_ts_cached=None,
        wiring_report={"status": "ok", "gaps": [], "acknowledged": []},
    )
    if safety is not None:
        st.safety_loops_state = safety
    return st


def _ago(s: float) -> str:
    return (datetime.now(UTC) - timedelta(seconds=s)).isoformat()


@pytest.mark.parametrize(
    ("mode", "expected"), [("LIVE", "red"), ("PAPER", "amber"), ("DEMO", "amber")]
)
@pytest.mark.parametrize("which", ["last_check_old", "never_checked"])
async def test_an_old_safety_loop_verdict_is_not_trusted(mode, expected, which):
    """The watchdog's verdict 'nothing dead' is 10 minutes old (its loop died
    or its check raised every cycle), or it never ran since the loops were
    registered 10 minutes ago: red in LIVE, amber otherwise, with
    `safety_loops_unverified`. Round 19 kept showing the old verdict: green."""
    safety = (
        {"dead": [], "erroring": [], "ts": _ago(600)}
        if which == "last_check_old"
        else {"dead": [], "erroring": [], "ts": None, "armed_at": _ago(600)}
    )
    body = await health_api.build_health_summary(_summary_state(mode, safety=safety))
    assert body["overall"] == expected, body["reasons"]
    assert "safety_loops_unverified" in body["reasons"]
    assert body["safety_loops"]["unverified"] is True
    if which == "last_check_old":
        assert 595 <= body["safety_loops"]["age_s"] <= 620
    else:
        assert body["safety_loops"]["age_s"] is None


@pytest.mark.parametrize(
    "safety",
    [
        {"dead": [], "erroring": [], "ts": 30},
        {"dead": [], "erroring": [], "ts": None, "armed_at": 30},
        {"dead": [], "erroring": [], "ts": None},
        {"dead": [], "erroring": [], "ts": "t"},
        None,
    ],
    ids=["fresh", "armed_recently", "boot_not_armed", "unreadable_stamp", "no_state"],
)
async def test_a_fresh_or_unknown_safety_verdict_stays_green(safety):
    """CONTROL (passes on both): a recent check, a recently armed watchdog,
    the boot before arming, and an unreadable stamp do not colour the badge.
    (An int stamp is seconds ago, turned into a timestamp here.)"""
    if safety is not None:
        safety = {k: (_ago(v) if isinstance(v, int) and k in ("ts", "armed_at") else v)
                  for k, v in safety.items()}
    body = await health_api.build_health_summary(_summary_state("LIVE", safety=safety))
    assert body["overall"] == "green", body["reasons"]


# ═══════════════ LOOPS19-9 — soft_restart wakes the equity writer ═══════════════


class _FlagSeenWake(asyncio.Event):
    def __init__(self, state) -> None:
        super().__init__()
        self.state = state
        self.flag_at_set: list[Any] = []

    def set(self) -> None:
        self.flag_at_set.append(getattr(self.state, "soft_restart_in_progress", None))
        super().set()


@pytest.mark.parametrize("fails", [False, True])
async def test_soft_restart_wakes_the_equity_writer_after_the_flag_clears(monkeypatch, fails):
    """A rebuild (successful or not) ends by waking the equity writer, after
    `soft_restart_in_progress` is cleared (the writer skips a cycle during a
    rebuild). Round 19 never woke it: up to 30 min without a row for the new
    mode, and after a switch into LIVE a red badge from the throttle."""
    from starlette.datastructures import State

    import app.api.settings as settings_mod

    async def _inner(request, state, settings):
        assert state.soft_restart_in_progress is True
        if fails:
            raise RuntimeError("rebuild failed")
        return {"ok": True}

    monkeypatch.setattr(settings_mod, "_soft_restart_inner", _inner)
    st = State()
    st.settings = SimpleNamespace()
    st.equity_writer_wake = _FlagSeenWake(st)
    req = SimpleNamespace(app=SimpleNamespace(state=st))
    if fails:
        with pytest.raises(RuntimeError):
            await settings_mod.soft_restart(req)
    else:
        assert (await settings_mod.soft_restart(req)) == {"ok": True}
    assert st.equity_writer_wake.flag_at_set == [False]
    assert st.equity_writer_wake.is_set()


# ═══════════════ lifespan boots (keyless, nothing real read or sent) ═══════════════


# `no_real_side_effects` lives in tests/conftest.py (P.103 T0).


async def _keyless_app(monkeypatch, tmp_path, *, mode_env: str | None):
    monkeypatch.setenv("ALPACA_KEY", "")
    monkeypatch.setenv("ALPACA_SECRET", "")
    if mode_env is None:
        monkeypatch.delenv("MODE", raising=False)
    else:
        monkeypatch.setenv("MODE", mode_env)
    monkeypatch.setenv("DEMO_REPLAY_LOOP", "0")
    url = f"sqlite+aiosqlite:///{tmp_path / 'app.db'}"
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.chdir(tmp_path)
    import app.modules.executor.live_trading_lock as ltl

    monkeypatch.setattr(ltl, "DATA_DIR", tmp_path, raising=False)
    monkeypatch.setattr(ltl, "KILL_FLAG", tmp_path / "live_trading_kill.flag", raising=False)
    from app.config import Settings
    from app.db.models import Base
    from app.db.session import Database
    from app.main import create_app

    pre = await Database.connect(url)
    await pre.run_pragmas()
    async with pre.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await pre.close()
    app = create_app()
    kw: dict[str, Any] = {} if mode_env is None else {"mode": mode_env}
    app.state.settings = Settings(alpaca_key="", alpaca_secret="", demo_replay_loop=False,
                                  database_url=url, **kw)
    return app


def _stale_safety_rows(monkeypatch, hours: float = 14.0):
    orig = hb_mod.HeartbeatRepo.__init__

    def init(self, *a, **k):
        orig(self, *a, **k)
        old = time.time() - hours * 3600
        self._cache = {
            n: {"last_heartbeat_unix": old, "last_heartbeat_iso": "",
                "expected_interval_s": 300}
            for n in SAFETY
        }

    monkeypatch.setattr(hb_mod.HeartbeatRepo, "__init__", init)


@pytest.mark.timeout(180)
async def test_a_keyless_demo_relaunch_does_not_report_its_stale_safety_rows_dead(
    monkeypatch, tmp_path, no_real_side_effects,
):
    """LOOPS19-1 — relaunch in DEMO after 14 h off: the watchdog's first pass
    runs before the loops are registered (the baseline-config read is slowed
    so it always does). Nothing is audited LOOP_HEARTBEAT_DEAD, no incident
    opens, and the verdict stays 'not checked yet'. Round 19: five
    LOOP_HEARTBEAT_DEAD audits (reconciler included, which DEMO never runs),
    five open incidents, five pages."""
    from app.db.repos.engine_state_repo import EngineStateRepo
    from app.lifespan import lifespan as lifespan_cm

    _stale_safety_rows(monkeypatch)
    orig_get = EngineStateRepo.get

    async def slow_get(self, key):
        if key == "baseline_config":
            await asyncio.sleep(1.5)
        return await orig_get(self, key)

    monkeypatch.setattr(EngineStateRepo, "get", slow_get)
    seen: dict[str, Any] = {}
    orig_note = hb_mod.HeartbeatRepo.note_spawned

    def note_spawned(self, *names):
        if len(names) > 3 and "cache_ready_at_registration" not in seen:
            seen["cache_ready_at_registration"] = getattr(app.state, "audit_cache_ready", None)
        return orig_note(self, *names)

    monkeypatch.setattr(hb_mod.HeartbeatRepo, "note_spawned", note_spawned)
    app = await _keyless_app(monkeypatch, tmp_path, mode_env="DEMO")
    async with lifespan_cm(app):
        await asyncio.sleep(0.5)
        # the scenario: the audit-cache loop's first pass ran before registration
        assert seen.get("cache_ready_at_registration") is True, seen
        rows = await app.state.audit_repo.recent(limit=300)
        dead = [r.action for r in rows if r.action == "LOOP_HEARTBEAT_DEAD"]
        open_dead = await app.state.incident_repo.open_by_action("LOOP_HEARTBEAT_DEAD")
        state = dict(app.state.safety_loops_state)
    assert dead == []
    assert open_dead == []
    assert state["ts"] is None
    assert state["dead"] == []
    assert state.get("armed_at")


@pytest.mark.timeout(180)
async def test_an_auto_demo_boot_runs_the_learning_loops_for_demo(
    monkeypatch, tmp_path, no_real_side_effects,
):
    """LOOPS19-6 — no keys, no MODE, nothing persisted (Settings default
    PAPER): the boot resolves DEMO and the param tuner / walk-forward CV run
    for DEMO, so the wiring check reports no mode gap. Round 19: both stayed
    PAPER, two amber gaps for the whole run on every keyless boot."""
    from app.lifespan import lifespan as lifespan_cm
    from app.modules.ops.wiring_check import run_wiring_check

    app = await _keyless_app(monkeypatch, tmp_path, mode_env=None)
    assert app.state.settings.mode == "PAPER"
    async with lifespan_cm(app):
        assert app.state.settings.mode == "DEMO"
        modes = (app.state.param_tuner.mode, app.state.walk_forward_cv.mode)
        rep = await run_wiring_check(app.state, source="test", force=True)
        keys = {g.get("key") for g in rep.gaps}
        persisted = await app.state.engine_state_repo.get("mode")
    assert modes == ("DEMO", "DEMO")
    assert not keys & {"param_tuner_mode", "walk_forward_cv_mode"}, keys
    assert persisted is None  # unchanged: auto-DEMO is not persisted


async def _equity_rows(app) -> int:
    return len(await app.state.equity_curve_repo.list_recent(limit=50, mode="DEMO"))


@pytest.mark.timeout(300)
async def test_a_restart_records_the_new_engines_equity_at_once(
    monkeypatch, tmp_path, no_real_side_effects,
):
    """LOOPS19-9 end to end (DEMO): the writer recorded its boot row; a
    Restart rebuilds the engine and a new row lands within seconds, not at
    the writer's next 30-min (here 1 h) cycle. Round 19: no new row."""
    from tests.unit.test_p501_review8_soft_restart_wiring import _restart

    from app.lifespan import lifespan as lifespan_cm

    monkeypatch.setenv("TRA_EQUITY_WRITER_BOOT_DELAY_S", "0")
    monkeypatch.setenv("TRA_EQUITY_WRITER_INTERVAL_S", "3600")
    app = await _keyless_app(monkeypatch, tmp_path, mode_env="DEMO")
    async with lifespan_cm(app):
        n0 = 0
        for _ in range(100):
            n0 = await _equity_rows(app)
            if n0:
                break
            await asyncio.sleep(0.1)
        assert n0 >= 1, "the writer's boot row never landed (precondition)"
        await _restart(app)
        n1 = n0
        for _ in range(100):
            n1 = await _equity_rows(app)
            if n1 > n0:
                break
            await asyncio.sleep(0.1)
    assert n1 > n0


@pytest.mark.timeout(180)
async def test_a_failed_rebuild_rescan_says_it_is_not_retried(
    monkeypatch, tmp_path, no_real_side_effects,
):
    """CLM19-PAIRS-1 — the rescan a rebuild starts is a one-shot. When it
    fails its heartbeat says nothing retries it before the weekly scan or the
    next Restart, at a cadence that keeps the row alive. Round 19 wrote
    'retries in 15 min' (cadence 1800 s): the row read dead after an hour
    while nothing retried."""
    from app.modules.market_data.yfinance_client import YFinanceClient

    from app.lifespan import lifespan as lifespan_cm

    async def thin_daily(self, symbols, lookback_days=30, **_kw):
        return {}

    monkeypatch.setattr(YFinanceClient, "daily", thin_daily)
    app = await _keyless_app(monkeypatch, tmp_path, mode_env="DEMO")
    from tests.unit.test_p501_review8_soft_restart_wiring import _restart

    async with lifespan_cm(app):
        orch = app.state.orchestrator
        assert "PAIRS_STAT_ARB" in getattr(orch, "slots", {}), "precondition: PAIRS registered"
        # only the rebuild's one-shot writes the row here (the weekly loop's
        # own first scan would race it at boot + 20 s)
        loop_task = app.state._demo_pairs_scan_task
        loop_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await loop_task
        await _restart(app)
        ok = await asyncio.wait_for(app.state._pairs_rescan_task, 60)
        row = await app.state.heartbeat_repo.get("demo_pairs_scan")
    assert ok is False
    assert row.expected_interval_s >= 7 * 86_400
    assert "not retried" in (row.last_error or "")
    assert "thin daily data" in row.last_error


async def test_a_403_with_the_shipped_placeholder_names_it():
    """PIN (new attribute) — the app's own placeholder User-Agent (SEC
    refuses it): the 403 text names it and the setting to change."""
    import httpx

    from app.modules.market_data.edgar_client import (
        _SHIPPED_PLACEHOLDER_UA,
        EdgarClient,
    )

    def handler(request):
        return httpx.Response(403, text="denied")

    client = EdgarClient(user_agent=_SHIPPED_PLACEHOLDER_UA,
                         client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    try:
        await client.poll_8k(since=datetime.now(UTC))
        assert client.last_error == (
            "SEC answered HTTP 403 (1 in a row) - no 8-K filings are being read; "
            "SEC requires a User-Agent with a real contact email - this app is "
            "sending its placeholder (set EDGAR_USER_AGENT)"
        )
    finally:
        await client.aclose()


def test_the_shipped_placeholder_is_the_config_default():
    """PIN (new constant) — the constant the 403 text keys on is the
    config default."""
    from app.config import Settings
    from app.modules.market_data.edgar_client import _SHIPPED_PLACEHOLDER_UA

    assert Settings.model_fields["edgar_user_agent"].default == _SHIPPED_PLACEHOLDER_UA


# ═══════════════ the skeptics' lifespan cases ═══════════════


def _audit_payload(row) -> dict:
    """The event payload of an audit row (stored inside the hash-chain
    envelope)."""
    pj = row.payload_json or {}
    inner = pj.get("payload") if isinstance(pj, dict) else None
    return inner if isinstance(inner, dict) else pj


@pytest.mark.timeout(180)
async def test_a_loop_stopped_on_purpose_is_not_audited_recovered(
    monkeypatch, tmp_path, no_real_side_effects,
):
    """LOOPS19-4 (the skeptic) — a reconciler that died (LOOP_HEARTBEAT_DEAD,
    incident open) and was then stopped on purpose (a switch to DEMO stops
    it) left the dead set: round 19 audited LOOP_HEARTBEAT_RECOVERED, whose
    recovery pair closed the incident although the loop never beat again.
    Now nothing is audited and the incident stays open (the sweep closes it
    once the reconciler beats in a later run).

    The watchdog is reached through `app.state.check_safety_heartbeats`, a
    hook added in round 20, so on the old code this test fails at the hook
    rather than at the audit (round 19 audited RECOVERED for every name that
    left the dead set, beating or not)."""
    from app.lifespan import lifespan as lifespan_cm

    app = await _keyless_app(monkeypatch, tmp_path, mode_env="DEMO")
    async with lifespan_cm(app):
        hb = app.state.heartbeat_repo
        check = app.state.check_safety_heartbeats
        cache = await hb._load()
        old = time.time() - 3600
        cache["reconciler"] = {"last_heartbeat_unix": old, "last_heartbeat_iso": "",
                               "expected_interval_s": 30}
        hb.note_spawned("reconciler")
        hb._spawned["reconciler"] = old  # started long ago: past its grace
        await check()
        dead = [r for r in await app.state.audit_repo.recent(limit=300)
                if r.action == "LOOP_HEARTBEAT_DEAD"]
        assert [_audit_payload(r).get("key") for r in dead] == ["reconciler"]
        hb.note_stopped("reconciler")
        await check()
        recovered = [r for r in await app.state.audit_repo.recent(limit=300)
                     if r.action == "LOOP_HEARTBEAT_RECOVERED"]
        open_dead = await app.state.incident_repo.open_by_action("LOOP_HEARTBEAT_DEAD")
    assert recovered == []
    assert [i.last_payload_json.get("key") for i in open_dead] == ["reconciler"]


@pytest.mark.timeout(180)
async def test_an_auto_demo_boot_runs_the_drawdown_throttle_for_demo(
    monkeypatch, tmp_path, no_real_side_effects,
):
    """LOOPS19-6 (the skeptic) — the throttle was built before the boot
    resolved DEMO and stayed on PAPER: its equity read found no PAPER rows
    (DEMO rows only), so it returned NO_DATA every cycle and never
    evaluated, while the wiring check had no expectation for it. Now it runs
    for DEMO (levels and anchor too), evaluates once a DEMO row exists, and
    the wiring check covers its mode."""
    from app.lifespan import lifespan as lifespan_cm
    from app.modules.ops.wiring_check import run_wiring_check
    from app.modules.risk.drawdown_throttle import levels_for_mode

    monkeypatch.setenv("TRA_EQUITY_WRITER_BOOT_DELAY_S", "0")
    app = await _keyless_app(monkeypatch, tmp_path, mode_env=None)
    async with lifespan_cm(app):
        thr = app.state.drawdown_throttle
        mode, levels, anchor = thr.mode, tuple(thr.levels), thr.starting_equity
        for _ in range(100):
            if await _equity_rows(app):
                break
            await asyncio.sleep(0.1)
        assert await _equity_rows(app) >= 1, "precondition: a DEMO equity row"
        decision = await thr.run_once()
        rep = await run_wiring_check(app.state, source="test", force=True)
        keys = {g.get("key") for g in rep.gaps}
        thr.mode = "PAPER"
        rep2 = await run_wiring_check(app.state, source="test", force=True)
        keys2 = {g.get("key") for g in rep2.gaps}
        thr.mode = "DEMO"
    assert mode == "DEMO"
    assert levels == tuple(levels_for_mode("DEMO"))
    assert anchor == pytest.approx(float(app.state.settings.demo_starting_equity))
    assert decision.kind != "NO_DATA"
    assert "drawdown_throttle_mode" not in keys
    assert "drawdown_throttle_mode" in keys2


class _GateBroker:
    """A broker whose get_account waits on a gate, then reports 5000."""

    def __init__(self, real) -> None:
        self.real = real
        self.entered = asyncio.Event()
        self.gate = asyncio.Event()

    async def list_positions(self):
        return []

    async def get_account(self):
        self.entered.set()
        await self.gate.wait()
        return SimpleNamespace(equity=5000.0, last_equity=5000.0)

    def __getattr__(self, name):
        return getattr(self.real, name)


async def _rows_with_equity(app, value: float) -> list:
    out = []
    for m in ("DEMO", "PAPER", "LIVE"):
        for r in await app.state.equity_curve_repo.list_recent(limit=200, mode=m):
            if r.account_equity is not None and abs(float(r.account_equity) - value) < 1e-6:
                out.append((m, r))
    return out


@pytest.mark.timeout(180)
async def test_a_cycle_whose_mode_changed_during_its_reads_records_nothing(
    monkeypatch, tmp_path, no_real_side_effects,
):
    """LOOPS19-9 (the skeptic) — the writer's reads span awaits; the mode
    changes while it waits on the broker (a LIVE switch the post-rebuild
    probe reverts, here DEMO -> PAPER). The reads were the old engine's: no
    row is recorded for that cycle. Round 19 wrote a PAPER-stamped row
    carrying the other engine's equity (5000)."""
    from app.lifespan import lifespan as lifespan_cm

    monkeypatch.setenv("TRA_EQUITY_WRITER_BOOT_DELAY_S", "0")
    monkeypatch.setenv("TRA_EQUITY_WRITER_INTERVAL_S", "1")
    app = await _keyless_app(monkeypatch, tmp_path, mode_env="DEMO")
    async with lifespan_cm(app):
        for _ in range(100):
            if await _equity_rows(app):
                break
            await asyncio.sleep(0.1)
        assert await _equity_rows(app) >= 1, "precondition: the boot row"
        gb = _GateBroker(app.state.alpaca)
        app.state.alpaca = gb
        await asyncio.wait_for(gb.entered.wait(), 10)
        app.state.settings.mode = "PAPER"
        gb.gate.set()
        await asyncio.sleep(0.3)
        rows = await _rows_with_equity(app, 5000.0)
        app.state.alpaca = gb.real
        app.state.settings.mode = "DEMO"
    assert rows == []


@pytest.mark.timeout(180)
async def test_the_start_beats_keep_the_last_runs_error(
    monkeypatch, tmp_path, no_real_side_effects,
):
    """CLM19-LOOP-3 (the skeptic) — the walk-forward and sleeve-reallocation
    loops beat before their long boot sleep with no error, which cleared the
    last run's failure at every relaunch (hidden for at least 30 min). Their
    start beats now keep it."""
    from app.lifespan import lifespan as lifespan_cm

    orig = hb_mod.HeartbeatRepo.__init__

    def init(self, *a, **k):
        orig(self, *a, **k)
        self._cache = {
            n: {"last_heartbeat_unix": time.time() - 3600, "last_heartbeat_iso": "",
                "expected_interval_s": 3600, "last_error": f"{n} failed last run",
                "last_error_at": ""}
            for n in ("walk_forward_loop", "sleeve_realloc")
        }

    monkeypatch.setattr(hb_mod.HeartbeatRepo, "__init__", init)
    app = await _keyless_app(monkeypatch, tmp_path, mode_env="DEMO")
    async with lifespan_cm(app):
        await asyncio.sleep(0.5)
        rows = {r.name: r for r in await app.state.heartbeat_repo.list_all()}
    assert rows["walk_forward_loop"].last_error == "walk_forward_loop failed last run"
    assert rows["sleeve_realloc"].last_error == "sleeve_realloc failed last run"
