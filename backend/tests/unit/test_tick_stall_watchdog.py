"""P.95 A2/A3 — a hung strategy must not silently kill exit management.

Two findings from the pre-real-money audit, coupled:

A2. `_tick()` awaits every enabled strategy under `asyncio.gather` with NO
    timeout. Anything that hangs inside `executor.submit` therefore hangs
    the tick, so `_loop()` never iterates again — and `_run_exit_management()`
    runs at the TOP of the tick. The max-hold sweep and the 15:55 EOD
    flatten stop for the life of the process. The `try/except Exception`
    around submit cannot catch a hang, so it is silent.

A3. Nothing anywhere would notice. `heartbeat_repo.bump` has ~30 call
    sites and EVERY one is in `lifespan.py`; the orchestrator never bumps
    one and exposed no `last_tick_at`. `/api/health/tasks` covers every
    auxiliary loop and not the loop that trades. Tray green, health green,
    wiring green, engine dead.

Deliberate design note — `asyncio.wait`, NOT `wait_for`:
cancelling a hung `_run_strategy_tick` can raise `CancelledError` inside
`_submit_inner` between `submit_bracket` returning and `trades.insert`
succeeding, leaving a real broker order with no book row and skipping the
`_note_untracked_order` bookkeeping that exists for exactly that window.
Trading a silent hang for a silent orphan is not an improvement. So a
stalled task is LEFT RUNNING and skipped on subsequent ticks.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest


from types import SimpleNamespace

from app.modules.strategies.orchestrator import StrategyOrchestrator


class _StubOrch(SimpleNamespace):
    """A stub `self` for the unbound `_tick`, matching the pattern already
    used by `test_orchestrator_tick_reset_order.py`.

    The REAL watchdog helpers are bound here so the tests exercise the
    shipped implementations, not re-implementations of them. Anything the
    fixture passes to `__init__` becomes an instance attribute and shadows
    these (that is how `_run_strategy_tick` is stubbed).
    """

    _tick = StrategyOrchestrator._tick
    _strategy_tick_timeout_s = StrategyOrchestrator._strategy_tick_timeout_s
    _stamp_tick = StrategyOrchestrator._stamp_tick
    _note_tick_stalled = StrategyOrchestrator._note_tick_stalled
    _note_tick_recovered = StrategyOrchestrator._note_tick_recovered
    _audit_action = StrategyOrchestrator._audit_action


@pytest.fixture
def orchestrator_with_hang(monkeypatch):
    """Two enabled strategies: FAST returns immediately, SLOW never does."""
    # Keep the suite fast: the real default is a deliberately generous
    # stall detector (>=30s), which is right in production and useless in
    # a unit test.
    monkeypatch.setenv("TRA_STRATEGY_TICK_TIMEOUT_S", "0.25")
    hang = asyncio.Event()
    entered: dict[str, int] = {"FAST": 0, "SLOW": 0}
    state = {"exit_mgmt": 0}

    async def _run_strategy_tick(slot, _ctx):
        sid = slot.strategy.id
        entered[sid] += 1
        if sid == "SLOW":
            await hang.wait()
        return None

    async def _exit_mgmt():
        state["exit_mgmt"] += 1

    async def _noop():
        return None

    async def _build_ctx():
        return SimpleNamespace(open_positions={}, regime="BULL", market_data=None)

    def _mk_slot(sid):
        return SimpleNamespace(
            strategy=SimpleNamespace(id=sid),
            enabled=True,
            error_count=0,
            last_error=None,
        )

    orch = _StubOrch(
        paused=False,
        kill=None,
        rth_only=False,
        last_tick_at=None,
        _think_engine_state=lambda *a, **kw: None,
        _refresh_market_clock=_noop,
        _run_exit_management=_exit_mgmt,
        _refresh_account_cache=_noop,
        _symbol_proposal_dedupe={},
        _pending_open_symbols=set(),
        executor=SimpleNamespace(reset_tick_pending=lambda: None),
        _dispatch_approved_reviews=_noop,
        _build_ctx=_build_ctx,
        slots={"FAST": _mk_slot("FAST"), "SLOW": _mk_slot("SLOW")},
        _run_strategy_tick=_run_strategy_tick,
        _record_tick_latency=lambda *a, **kw: None,
        audit=None,
        audit_logger=None,
    )
    # expose the counters the tests read
    orch._entered = entered
    orch.__dict__["_exit_mgmt_calls"] = 0

    # keep _exit_mgmt_calls in sync with the closure counter
    class _Proxy:
        def __get__(self, obj, _t=None):
            return state["exit_mgmt"]

    type(orch)._exit_mgmt_calls = property(lambda _self: state["exit_mgmt"])
    return orch, hang


@pytest.mark.asyncio
async def test_tick_returns_when_one_strategy_hangs(orchestrator_with_hang):
    orch, hang = orchestrator_with_hang
    await asyncio.wait_for(orch._tick(), timeout=5.0)
    hang.set()  # let the stalled task finish so the loop closes cleanly


@pytest.mark.asyncio
async def test_exit_management_still_runs_on_the_tick_after_a_hang(
    orchestrator_with_hang,
):
    """The actual harm. A hung strategy used to stop the max-hold sweep and
    the EOD flatten forever; they must keep running."""
    orch, hang = orchestrator_with_hang
    await asyncio.wait_for(orch._tick(), timeout=5.0)
    await asyncio.wait_for(orch._tick(), timeout=5.0)
    assert orch._exit_mgmt_calls >= 2, (
        f"exit management ran {orch._exit_mgmt_calls}x across two ticks — a "
        "hung strategy is still killing the sweep + EOD flatten"
    )
    hang.set()


@pytest.mark.asyncio
async def test_hung_slot_is_not_re_entered_on_the_next_tick(
    orchestrator_with_hang,
):
    """Otherwise a permanently-stalled strategy accrues one task per tick."""
    orch, hang = orchestrator_with_hang
    await asyncio.wait_for(orch._tick(), timeout=5.0)
    first = orch._entered["SLOW"]
    await asyncio.wait_for(orch._tick(), timeout=5.0)
    assert orch._entered["SLOW"] == first, (
        "the stalled strategy was entered again while still in flight"
    )
    hang.set()


@pytest.mark.asyncio
async def test_healthy_strategies_still_run_while_one_is_stalled(
    orchestrator_with_hang,
):
    orch, hang = orchestrator_with_hang
    await asyncio.wait_for(orch._tick(), timeout=5.0)
    await asyncio.wait_for(orch._tick(), timeout=5.0)
    assert orch._entered["FAST"] >= 2, "a stall starved the healthy strategy"
    hang.set()


@pytest.mark.asyncio
async def test_last_tick_at_is_stamped_and_advances(orchestrator_with_hang):
    """A3 — the liveness signal the whole app lacked."""
    orch, hang = orchestrator_with_hang
    assert getattr(orch, "last_tick_at", None) is None
    await asyncio.wait_for(orch._tick(), timeout=5.0)
    first = orch.last_tick_at
    assert isinstance(first, datetime)
    assert first.tzinfo is not None, "last_tick_at must be tz-aware"
    await asyncio.sleep(0.01)
    await asyncio.wait_for(orch._tick(), timeout=5.0)
    assert orch.last_tick_at > first
    hang.set()


@pytest.mark.asyncio
async def test_last_tick_at_is_stamped_even_when_a_strategy_stalls(
    orchestrator_with_hang,
):
    """The signal must mean "the loop is alive", not "everything went
    well" — otherwise a stall makes the loop look dead and vice versa."""
    orch, hang = orchestrator_with_hang
    before = datetime.now(UTC)
    await asyncio.wait_for(orch._tick(), timeout=5.0)
    assert orch.last_tick_at >= before
    hang.set()
