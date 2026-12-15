"""P.100 P0.4 + P0.5 — two fail-open holes on the real-money path.

P0.4. `_hydrate_live_counters_locked` set `_live_counters_loaded = True` on
its EXCEPTION path ("one attempt, success or not"), so a DB read error
priced the LIVE daily caps against zero: a fresh $500 of stop-distance risk
and ten more entries, silently, on a day that had already spent them. The
counters now stay UNLOADED on a read error and the gate refuses.

P0.5. The FLATTEN tier (-5%) engaged the kill switch and paused the engine
but wrote NO kill flag — and the six-gate lock reads the FILE. A
`soft_restart`, or one press of Start, cleared the in-memory kill while
every gate still reported green. Two halves: a short-dated flag at FLATTEN,
and a SEVENTH gate fed by the in-memory kill state (order-time only —
connecting with the engine killed is harmless).
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.modules.executor.live_trading_lock import (
    GATE_ENGINE_KILL,
    REQUIRED_FOR_CONNECT,
    LiveTradingLock,
)


# ─────────────────── P0.4 — the daily counters fail CLOSED ────────────────


class _BoomState:
    """engine_state repo whose reads fail."""

    def __init__(self):
        self.writes: list = []

    async def get(self, key):
        raise RuntimeError("db is down")

    async def set(self, key, value):
        self.writes.append((key, value))


class _OkState:
    def __init__(self, stored=None):
        self.stored = stored

    async def get(self, key):
        return self.stored

    async def set(self, key, value):
        self.stored = value


def _executor(state_repo):
    from app.modules.executor.paper import PaperExecutor

    return PaperExecutor(
        alpaca=SimpleNamespace(),
        trades=SimpleNamespace(),
        slippage=SimpleNamespace(),
        broadcaster=None,
        mode="LIVE",
        engine_state_repo=state_repo,
    )


@pytest.mark.asyncio
async def test_a_failed_counter_read_does_not_mark_them_loaded():
    ex = _executor(_BoomState())
    async with ex._live_counters_lock:
        await ex._ensure_live_day_locked()
    assert ex._live_counters_loaded is False
    assert ex._live_counters_err is not None


@pytest.mark.asyncio
async def test_unknown_counters_refuse_the_order():
    ex = _executor(_BoomState())
    blocked = await ex._live_counters_block()
    assert blocked is not None
    assert blocked.startswith("daily_counters_unavailable(")


@pytest.mark.asyncio
async def test_a_successful_read_allows_the_order():
    ex = _executor(_OkState(None))
    assert await ex._live_counters_block() is None
    assert ex._live_counters_loaded is True


@pytest.mark.asyncio
async def test_no_state_repo_keeps_todays_behaviour():
    """The six direct unit tests construct an executor without a repo —
    they must be unaffected."""
    ex = _executor(None)
    assert await ex._live_counters_block() is None


@pytest.mark.asyncio
async def test_the_refusal_is_audited_once_per_et_day():
    rows: list[str] = []

    class _Ex:
        pass

    ex = _executor(_BoomState())

    async def _audit(action, payload):
        rows.append(action)

    ex._audit = _audit  # type: ignore[method-assign]
    await ex._live_counters_block()
    await ex._live_counters_block()
    await ex._live_counters_block()
    assert rows == ["LIVE_DAILY_COUNTERS_UNAVAILABLE"]


def test_counters_unavailable_is_a_critical_audit_action():
    from app.api.health import is_critical_audit_action

    assert is_critical_audit_action("LIVE_DAILY_COUNTERS_UNAVAILABLE") is True


@pytest.mark.asyncio
async def test_the_counters_recover_once_the_read_succeeds():
    """A transient DB blip must not halt LIVE entries for the rest of the
    day — the next gate call retries the hydrate."""

    class _Flaky:
        def __init__(self):
            self.n = 0

        async def get(self, key):
            self.n += 1
            if self.n == 1:
                raise RuntimeError("transient")
            return None

        async def set(self, key, value):
            return None

    ex = _executor(_Flaky())
    assert (await ex._live_counters_block()) is not None
    assert (await ex._live_counters_block()) is None


# ──────────── P0.5a — a -5% FLATTEN writes a short-dated kill flag ────────


@pytest.mark.asyncio
async def test_flatten_writes_a_kill_flag_expiring_at_the_next_session_open(
    tmp_path, monkeypatch
):
    import app.modules.executor.live_trading_lock as ltl
    from app.modules.risk.daily_loss_breaker import DailyLossBreaker

    flag = tmp_path / "live_trading_kill.flag"
    monkeypatch.setattr(ltl, "kill_flag_file", lambda: flag)

    killed: list[str] = []

    async def _engage(reason):
        killed.append(reason)

    async def _pause():
        return None

    b = DailyLossBreaker(
        engage_kill=_engage, pause=_pause, mode="LIVE"
    )
    await b.evaluate(
        starting_equity=100_000.0,
        realized_pnl_today=-5_100.0,
        unrealized_pnl_today=0.0,
    )
    assert killed == ["DAILY_LOSS_5PCT"]
    assert flag.exists(), "FLATTEN wrote no persistent kill flag"
    body = flag.read_text()
    assert "tier=FLATTEN" in body
    until = datetime.fromisoformat(body.splitlines()[0].split("=", 1)[1])
    # Self-clearing: strictly in the future, and inside ~4 days (the next
    # session open, even across a long weekend) — never a 7-day lockout.
    now = datetime.now(UTC)
    assert now < until < now + timedelta(days=4)


@pytest.mark.asyncio
async def test_demo_flatten_still_writes_no_flag(tmp_path, monkeypatch):
    import app.modules.executor.live_trading_lock as ltl
    from app.modules.risk.daily_loss_breaker import DailyLossBreaker

    flag = tmp_path / "live_trading_kill.flag"
    monkeypatch.setattr(ltl, "kill_flag_file", lambda: flag)

    async def _engage(reason):
        raise AssertionError("DEMO must not engage the kill switch")

    async def _pause():
        return None

    b = DailyLossBreaker(engage_kill=_engage, pause=_pause, mode="DEMO")
    await b.evaluate(
        starting_equity=100_000.0,
        realized_pnl_today=-5_100.0,
        unrealized_pnl_today=0.0,
    )
    assert not flag.exists()


# ─────────── P0.5b — the seventh gate reads the in-memory kill ────────────


def _lock(*, killed: bool):
    return LiveTradingLock(
        live_enabled=lambda: True,
        key_verified=lambda: {"at": "2026-09-13T00:00:00+00:00"},
        account_check=lambda: (True, "ok"),
        engine_killed=lambda: killed,
    )


def _gate(rep, key):
    for g in rep.gates:
        if g.key == key:
            return g
    raise AssertionError(f"gate {key} missing")


@pytest.mark.asyncio
async def test_an_engaged_kill_fails_the_lock_with_no_flag_present(tmp_path, monkeypatch):
    import app.modules.executor.live_trading_lock as ltl

    monkeypatch.setattr(ltl, "kill_flag_file", lambda: tmp_path / "nope.flag")
    rep = await _lock(killed=True).is_unlocked()
    assert _gate(rep, GATE_ENGINE_KILL).passing is False
    assert rep.unlocked is False


@pytest.mark.asyncio
async def test_the_seventh_gate_is_not_required_to_connect(tmp_path, monkeypatch):
    """Connecting with the engine killed is harmless — it is placing an
    ORDER that must be refused."""
    import app.modules.executor.live_trading_lock as ltl

    monkeypatch.setattr(ltl, "kill_flag_file", lambda: tmp_path / "nope.flag")
    assert GATE_ENGINE_KILL not in REQUIRED_FOR_CONNECT
    rep = await _lock(killed=True).is_unlocked()
    assert _gate(rep, GATE_ENGINE_KILL).required_for_connect is False
    assert "Engine kill" not in " ".join(rep.connect_blockers())


@pytest.mark.asyncio
async def test_a_clear_engine_passes_the_seventh_gate(tmp_path, monkeypatch):
    import app.modules.executor.live_trading_lock as ltl

    monkeypatch.setattr(ltl, "kill_flag_file", lambda: tmp_path / "nope.flag")
    rep = await _lock(killed=False).is_unlocked()
    assert _gate(rep, GATE_ENGINE_KILL).passing is True


@pytest.mark.asyncio
async def test_no_probe_wired_leaves_the_gate_passing(tmp_path, monkeypatch):
    """Back-compat: a lock built without the probe (every existing test)
    must not suddenly fail a gate it cannot evaluate."""
    import app.modules.executor.live_trading_lock as ltl

    monkeypatch.setattr(ltl, "kill_flag_file", lambda: tmp_path / "nope.flag")
    lock = LiveTradingLock(
        live_enabled=lambda: True,
        key_verified=lambda: {"at": "x"},
        account_check=lambda: (True, "ok"),
    )
    rep = await lock.is_unlocked()
    assert _gate(rep, GATE_ENGINE_KILL).passing is True


@pytest.mark.asyncio
async def test_a_kill_engaged_behind_a_cached_report_drops_the_cache(
    tmp_path, monkeypatch
):
    """Same rule the kill FILE already gets: a real-money order must never
    ride a 30-second-old 'unlocked' report past a fresh kill."""
    import app.modules.executor.live_trading_lock as ltl

    monkeypatch.setattr(ltl, "kill_flag_file", lambda: tmp_path / "nope.flag")
    state = {"killed": False}
    lock = LiveTradingLock(
        live_enabled=lambda: True,
        key_verified=lambda: {"at": "x"},
        account_check=lambda: (True, "ok"),
        engine_killed=lambda: state["killed"],
    )
    first = await lock.report_cached()
    assert _gate(first, GATE_ENGINE_KILL).passing is True
    state["killed"] = True
    second = await lock.report_cached()
    assert _gate(second, GATE_ENGINE_KILL).passing is False


# ───────── P0.5c — a soft_restart must not lift an engaged kill ───────────


@pytest.mark.asyncio
async def test_soft_restart_rehydrates_the_persisted_kill():
    """`soft_restart` builds a FRESH KillSwitch (starts un-killed). Nothing
    read the persisted kill back, so a mode switch — or a credential save,
    which also soft-restarts — silently resumed entries, and gate 7 would
    have gone green with it."""
    from app.api.settings import _restore_kill_state

    class _Repo:
        async def get(self, key):
            return {"killed": True, "reason": "DAILY_LOSS_5PCT", "ts": "t"}

    class _KS:
        def __init__(self):
            self.killed = False

        def restore_killed_state(self, v):
            self.killed = bool(v)

    class _Orch:
        def __init__(self):
            self.paused = False

        async def pause(self):
            self.paused = True

    ks, orch = _KS(), _Orch()
    await _restore_kill_state(SimpleNamespace(engine_state_repo=_Repo()), ks, orch)
    assert ks.killed is True
    assert orch.paused is True


@pytest.mark.asyncio
async def test_soft_restart_leaves_a_clear_engine_alone():
    from app.api.settings import _restore_kill_state

    class _Repo:
        async def get(self, key):
            return {"killed": False}

    class _KS:
        killed = False

        def restore_killed_state(self, v):
            raise AssertionError("must not restore a kill that is not set")

    await _restore_kill_state(
        SimpleNamespace(engine_state_repo=_Repo()), _KS(), None
    )


@pytest.mark.asyncio
async def test_a_failed_kill_state_read_does_not_break_the_restart():
    from app.api.settings import _restore_kill_state

    class _Repo:
        async def get(self, key):
            raise RuntimeError("db down")

    await _restore_kill_state(SimpleNamespace(engine_state_repo=_Repo()), object(), None)
