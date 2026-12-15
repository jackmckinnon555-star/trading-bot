"""P.57 — centralized max-hold enforcement in the orchestrator.

`_run_intraday_ticks` now closes any open trade whose age exceeds its own
`max_hold_seconds` via `executor.close(reason="MAX_HOLD")`. This protects
PAPER/LIVE positions that hit neither stop nor target: the Alpaca bracket
legs are day-TIF (they cancel at the close), so such a position would
otherwise ride past its horizon — overnight, unprotected.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.modules.strategies.orchestrator import StrategyOrchestrator, StrategySlot


class _Closer:
    def __init__(self) -> None:
        self.closed: list[tuple[int, str]] = []

    async def close(self, tid, *, reason="MANUAL"):
        self.closed.append((int(tid), reason))
        return True


def _self_with(closer):
    return SimpleNamespace(executor=SimpleNamespace(close=closer.close))


def _slot(open_ids):
    slot = StrategySlot(strategy=SimpleNamespace(id="TEST"))
    slot.open_trade_ids = set(open_ids)
    return slot


def _trade(tid, *, max_hold, age_s):
    return SimpleNamespace(
        id=tid,
        max_hold_seconds=max_hold,
        entry_time=datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=age_s),
    )


@pytest.mark.asyncio
async def test_aged_trade_is_closed():
    closer = _Closer()
    slot = _slot({7})
    trade = _trade(7, max_hold=60, age_s=120)  # 2× past horizon
    await StrategyOrchestrator._enforce_max_hold(_self_with(closer), slot, trade)
    assert closer.closed == [(7, "MAX_HOLD")]
    assert 7 not in slot.open_trade_ids


@pytest.mark.asyncio
async def test_fresh_trade_is_not_closed():
    closer = _Closer()
    slot = _slot({7})
    trade = _trade(7, max_hold=3600, age_s=30)  # well within horizon
    await StrategyOrchestrator._enforce_max_hold(_self_with(closer), slot, trade)
    assert closer.closed == []
    assert 7 in slot.open_trade_ids


@pytest.mark.asyncio
async def test_no_max_hold_is_skipped():
    closer = _Closer()
    slot = _slot({7})
    trade = _trade(7, max_hold=None, age_s=10_000)
    await StrategyOrchestrator._enforce_max_hold(_self_with(closer), slot, trade)
    assert closer.closed == []


@pytest.mark.asyncio
async def test_close_failure_does_not_raise():
    class _Boom:
        async def close(self, tid, *, reason="MANUAL"):
            raise RuntimeError("broker down")

    slot = _slot({7})
    trade = _trade(7, max_hold=60, age_s=120)
    # Must swallow the error (best-effort) and never block the tick loop.
    await StrategyOrchestrator._enforce_max_hold(
        SimpleNamespace(executor=SimpleNamespace(close=_Boom().close)), slot, trade
    )


@pytest.mark.asyncio
async def test_missing_close_method_is_a_noop():
    slot = _slot({7})
    trade = _trade(7, max_hold=60, age_s=120)
    # Executor with no close() (duck-typed test repo) — no crash.
    await StrategyOrchestrator._enforce_max_hold(
        SimpleNamespace(executor=SimpleNamespace()), slot, trade
    )
    assert slot.open_trade_ids == {7}
