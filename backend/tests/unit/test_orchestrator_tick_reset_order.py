"""P.62.E1 — _tick must reset the per-tick pending-open accumulators BEFORE it
dispatches APPROVED HITL reviews.

_dispatch_approved_reviews() can submit a LIVE order (incrementing the
executor's same-tick pending-open count/value). If reset_tick_pending() ran
AFTER dispatch, that order's pending count was wiped, so a strategy proposal
later in the same tick under-counted the book and could breach the LIVE
concurrent / margin cap by 1. This pins the ordering with a stub `self`.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.modules.strategies.orchestrator import StrategyOrchestrator


class _TickStub(SimpleNamespace):
    """P.95 — `_tick` gained tick-liveness + stall-watchdog helpers. Bind
    the REAL ones so these ordering tests keep exercising shipped code
    instead of drifting from it."""

    _strategy_tick_timeout_s = StrategyOrchestrator._strategy_tick_timeout_s
    _stamp_tick = StrategyOrchestrator._stamp_tick
    _note_tick_stalled = StrategyOrchestrator._note_tick_stalled
    _note_tick_recovered = StrategyOrchestrator._note_tick_recovered
    _audit_action = StrategyOrchestrator._audit_action


def _stub(**kw) -> _TickStub:
    kw.setdefault("last_tick_at", None)
    kw.setdefault("audit_logger", None)
    kw.setdefault("_refresh_market_clock", _anoop)
    kw.setdefault("_run_exit_management", _anoop)
    return _TickStub(**kw)


async def _anoop():
    return None



@pytest.mark.asyncio
async def test_tick_resets_pending_before_hitl_dispatch():
    order: list[str] = []

    def _reset():
        order.append("reset")

    async def _dispatch():
        order.append("dispatch")

    async def _refresh():
        return None

    async def _build_ctx():
        return SimpleNamespace(open_positions={}, regime="BULL", market_data=None)

    stub = _stub(
        paused=False,
        kill=None,
        rth_only=False,
        _think_engine_state=lambda *a, **kw: None,
        _refresh_account_cache=_refresh,
        _symbol_proposal_dedupe={},
        _pending_open_symbols=set(),
        executor=SimpleNamespace(reset_tick_pending=_reset),
        _dispatch_approved_reviews=_dispatch,
        _build_ctx=_build_ctx,
        slots={},  # no enabled strategies → tick ends after dispatch + build_ctx
        _record_tick_latency=lambda *a, **kw: None,
    )

    await StrategyOrchestrator._tick(stub)

    # reset_tick_pending must come FIRST, before the HITL dispatch.
    assert order == ["reset", "dispatch"], order


@pytest.mark.asyncio
async def test_tick_skips_reset_when_executor_lacks_it():
    # DEMO / test executors may not implement reset_tick_pending — the
    # getattr-guard must no-op, not raise.
    async def _dispatch():
        pass

    async def _refresh():
        return None

    async def _build_ctx():
        return SimpleNamespace(open_positions={}, regime="BULL", market_data=None)

    stub = _stub(
        paused=False,
        kill=None,
        rth_only=False,
        _think_engine_state=lambda *a, **kw: None,
        _refresh_account_cache=_refresh,
        _symbol_proposal_dedupe={},
        _pending_open_symbols=set(),
        executor=SimpleNamespace(),  # no reset_tick_pending attr
        _dispatch_approved_reviews=_dispatch,
        _build_ctx=_build_ctx,
        slots={},
        _record_tick_latency=lambda *a, **kw: None,
    )

    await StrategyOrchestrator._tick(stub)  # must not raise
