"""P.95 review — two confirmed HIGH defects in the P.95 A2/A3 tick work.

1. `_stamp_tick` was reached only AFTER the paused / kill-switch /
   outside-RTH early returns, so `last_tick_at` stopped advancing in
   states where the loop is perfectly alive. `engine_tick_fresh` then
   reported a CRITICAL "dead trading loop" every night, every weekend,
   and — worst — about two minutes after the daily-loss breaker calls
   `orchestrator.pause()`, i.e. during the one incident where the
   operator most needs a truthful picture. The alert's claim that exit
   management had stopped was actively FALSE: P.90 A5 deliberately runs
   `_run_exit_management()` ABOVE those gates.

   It also burned the alert budget. The email rate limit is per TITLE and
   every red wiring gap shares the title `WIRING_GAP_CRITICAL`, so a
   false nightly gap consumed the slot a GENUINE red gap (kill switch
   detached, executor off the shared live lock) would need within the
   next 30 minutes.

   Fix: `last_loop_at` (loop liveness, stamped on every completed pass
   including idle ones) is separate from `last_tick_at` (last pass that
   evaluated strategies, which the unclean-shutdown record uses to report
   how much exit management was missed).

2. The in-flight done-callback popped `_inflight_ticks[sid]`
   unconditionally. Callbacks are queued via `call_soon`, so a STALLED
   task's callback can fire after a later tick already installed a
   replacement — deleting the NEWER task's entry, defeating the guard
   (the slot stacks a task per tick again) and retracting the stall
   CRITICAL with a false STRATEGY_TICK_RECOVERED.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.modules.strategies.orchestrator import StrategyOrchestrator


class _StubOrch(SimpleNamespace):
    """Same pattern as `test_tick_stall_watchdog.py`: bind the REAL
    methods so the tests exercise shipped code."""

    _tick = StrategyOrchestrator._tick
    _strategy_tick_timeout_s = StrategyOrchestrator._strategy_tick_timeout_s
    _stamp_tick = StrategyOrchestrator._stamp_tick
    _stamp_loop = StrategyOrchestrator._stamp_loop
    _note_tick_stalled = StrategyOrchestrator._note_tick_stalled
    _note_tick_recovered = StrategyOrchestrator._note_tick_recovered
    _audit_action = StrategyOrchestrator._audit_action


async def _noop():
    return None


def _mk_slot(sid: str):
    return SimpleNamespace(
        strategy=SimpleNamespace(id=sid), enabled=True, error_count=0,
        last_error=None,
    )


def _orch(**over):
    async def _build_ctx():
        return SimpleNamespace(open_positions={}, regime="BULL", market_data=None)

    base = dict(
        paused=False,
        kill=None,
        rth_only=False,
        last_tick_at=None,
        last_loop_at=None,
        _think_engine_state=lambda *a, **kw: None,
        _refresh_market_clock=_noop,
        _run_exit_management=_noop,
        _refresh_account_cache=_noop,
        _symbol_proposal_dedupe={},
        _pending_open_symbols=set(),
        executor=SimpleNamespace(reset_tick_pending=lambda: None),
        _dispatch_approved_reviews=_noop,
        _build_ctx=_build_ctx,
        slots={},
        _run_strategy_tick=lambda _s, _c: _noop(),
        _record_tick_latency=lambda *a, **kw: None,
        audit=None,
        audit_logger=None,
    )
    base.update(over)
    return _StubOrch(**base)


# ═════════════ 1. idle paths are LIVE, not dead ═════════════


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "state,over",
    [
        ("paused", {"paused": True}),
        ("killed", {"kill": SimpleNamespace(killed=True)}),
        ("outside_rth", {"rth_only": True, "_is_rth": lambda: False}),
    ],
)
async def test_idle_tick_still_stamps_loop_liveness(state, over):
    """THE regression: an idle pass is a COMPLETED pass."""
    orch = _orch(**over)
    await asyncio.wait_for(orch._tick(), timeout=5.0)

    assert orch.last_loop_at is not None, (
        f"loop liveness was not stamped while {state} — engine_tick_fresh "
        "will report a CRITICAL dead trading loop"
    )
    # ...and the TRADING-tick stamp deliberately does NOT advance, so the
    # unclean-shutdown record keeps meaning "how much exit management was
    # missed".
    assert orch.last_tick_at is None, (
        "an idle pass must not claim strategies were evaluated"
    )


@pytest.mark.asyncio
async def test_a_trading_tick_stamps_both():
    orch = _orch(slots={"S": _mk_slot("S")})
    await asyncio.wait_for(orch._tick(), timeout=5.0)
    assert orch.last_tick_at is not None
    assert orch.last_loop_at is not None


def test_wiring_check_is_green_while_paused_overnight():
    """A paused engine whose last TRADING tick was 17 hours ago must not
    read as a dead loop, as long as the loop itself is passing."""
    from app.modules.ops.wiring_check import build_registry

    now = datetime.now(UTC)
    orch = SimpleNamespace(
        last_tick_at=now - timedelta(hours=17),   # stale by design
        last_loop_at=now - timedelta(seconds=5),  # loop alive
        tick_seconds=5.0,
    )
    state = SimpleNamespace(orchestrator=orch)
    exp = next(e for e in build_registry() if e.key == "engine_tick_fresh")
    assert exp.check(state) is True


def test_wiring_check_still_catches_a_genuinely_hung_loop():
    """The A1 deadlock class must still be detected: a tick that hangs
    part-way stamps NEITHER attribute."""
    from app.modules.ops.wiring_check import build_registry

    now = datetime.now(UTC)
    orch = SimpleNamespace(
        last_tick_at=now - timedelta(hours=17),
        last_loop_at=now - timedelta(hours=17),
        tick_seconds=5.0,
    )
    state = SimpleNamespace(orchestrator=orch)
    exp = next(e for e in build_registry() if e.key == "engine_tick_fresh")
    res = exp.check(state)
    assert res is not True and isinstance(res, str)
    assert "has not completed a pass" in res


# ═════════════ 2. the done-callback must not evict a newer task ═════════


@pytest.mark.asyncio
async def test_stalled_task_callback_does_not_evict_its_replacement():
    """THE regression: A stalls, a later tick installs B, then A finishes
    and its callback must NOT delete B's entry."""
    monkey_timeout = "0.05"
    import os

    os.environ["TRA_STRATEGY_TICK_TIMEOUT_S"] = monkey_timeout
    try:
        hang = asyncio.Event()

        async def _run_strategy_tick(slot, _ctx):
            if slot.strategy.id == "SLOW":
                await hang.wait()
            return None

        orch = _orch(
            slots={"SLOW": _mk_slot("SLOW")},
            _run_strategy_tick=_run_strategy_tick,
        )
        # Tick 1: SLOW stalls and is left running.
        await asyncio.wait_for(orch._tick(), timeout=5.0)
        task_a = orch._inflight_ticks["SLOW"]
        assert not task_a.done()

        # A later tick installs a replacement for the same slot.
        async def _placeholder():
            await asyncio.sleep(3600)

        task_b = asyncio.ensure_future(_placeholder())
        orch._inflight_ticks["SLOW"] = task_b

        # Now let the STALLED task finish; its callback fires.
        hang.set()
        await asyncio.wait_for(task_a, timeout=5.0)
        await asyncio.sleep(0)  # let call_soon callbacks drain
        await asyncio.sleep(0)

        assert orch._inflight_ticks.get("SLOW") is task_b, (
            "the stalled task's callback evicted its replacement — the "
            "in-flight guard is defeated and the slot will stack a task "
            "per tick"
        )
        task_b.cancel()
    finally:
        os.environ.pop("TRA_STRATEGY_TICK_TIMEOUT_S", None)


@pytest.mark.asyncio
async def test_a_normal_completion_still_clears_its_own_entry():
    """The guard must not leak: a task that IS the mapped one clears."""
    orch = _orch(slots={"S": _mk_slot("S")})
    await asyncio.wait_for(orch._tick(), timeout=5.0)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert "S" not in orch._inflight_ticks, "in-flight entry leaked"
