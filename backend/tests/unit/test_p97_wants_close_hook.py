"""P.97 C2 — the orchestrator's `wants_close` strategy hook.

A bracket platform has no in-place position resize, so VOL_MANAGED_SPY
expresses a weight change by CLOSING its row and re-entering at the new
size. The hook is deliberately narrow: `_run_intraday_ticks` consults it
only for the OWNING strategy's open trades, and it can only close
(risk-reducing) — never open or amend.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.modules.strategies.orchestrator import (
    StrategyOrchestrator,
    StrategySlot,
)


class _Closer:
    def __init__(self, ok: bool = True) -> None:
        self.closed: list[tuple[int, str]] = []
        self.ok = ok

    async def close(self, tid, *, reason="MANUAL"):
        self.closed.append((int(tid), reason))
        return self.ok


class _Repo:
    def __init__(self, trades) -> None:
        self._trades = {t.id: t for t in trades}

    async def list_by_ids(self, ids):
        return [self._trades[i] for i in ids if i in self._trades]

    async def get(self, tid):
        return self._trades.get(tid)


def _trade(tid, *, symbol="SPY", age_s=60, max_hold=None):
    return SimpleNamespace(
        id=tid,
        symbol=symbol,
        status="OPEN",
        max_hold_seconds=max_hold,
        signal_tags=[],
        entry_time=(
            datetime.now(UTC).replace(tzinfo=None)
            - timedelta(seconds=age_s)
        ),
    )


def _self_with(closer, trades):
    return SimpleNamespace(
        executor=SimpleNamespace(close=closer.close, trades=_Repo(trades)),
    )


class _ResizeStrategy:
    id = "VMS_TEST"

    def __init__(self, reason=None, raise_hook=False) -> None:
        self._reason = reason
        self._raise = raise_hook
        self.ticked: list[int] = []

    async def on_intraday_tick(self, trade, ctx) -> None:
        self.ticked.append(trade.id)

    async def wants_close(self, trade, ctx):
        if self._raise:
            raise RuntimeError("hook exploded")
        return self._reason


def _slot(strategy, open_ids):
    slot = StrategySlot(strategy=strategy)
    slot.open_trade_ids = set(open_ids)
    return slot


@pytest.mark.asyncio
async def test_wants_close_reason_closes_the_trade():
    closer = _Closer()
    strat = _ResizeStrategy(reason="VMS_RESIZE")
    slot = _slot(strat, {42})
    trade = _trade(42)
    me = _self_with(closer, [trade])

    await StrategyOrchestrator._run_intraday_ticks(me, slot, ctx=None)

    assert closer.closed == [(42, "VMS_RESIZE")]
    assert 42 not in slot.open_trade_ids
    assert strat.ticked == [42]  # on_intraday_tick still ran first


@pytest.mark.asyncio
async def test_wants_close_none_leaves_the_trade_open():
    closer = _Closer()
    strat = _ResizeStrategy(reason=None)
    slot = _slot(strat, {42})
    me = _self_with(closer, [_trade(42)])

    await StrategyOrchestrator._run_intraday_ticks(me, slot, ctx=None)

    assert closer.closed == []
    assert 42 in slot.open_trade_ids


@pytest.mark.asyncio
async def test_hook_exception_never_blocks_the_tick_or_max_hold():
    closer = _Closer()
    strat = _ResizeStrategy(raise_hook=True)
    slot = _slot(strat, {42})
    # Aged past its horizon: max-hold must STILL enforce after the
    # broken hook.
    me = _self_with(closer, [_trade(42, age_s=120, max_hold=60)])

    await StrategyOrchestrator._run_intraday_ticks(me, slot, ctx=None)

    assert closer.closed == [(42, "MAX_HOLD")]


@pytest.mark.asyncio
async def test_strategy_without_the_hook_is_unchanged():
    closer = _Closer()

    class _Plain:
        id = "PLAIN"

        async def on_intraday_tick(self, trade, ctx) -> None:
            return None

    slot = _slot(_Plain(), {42})
    me = _self_with(closer, [_trade(42)])

    await StrategyOrchestrator._run_intraday_ticks(me, slot, ctx=None)
    assert closer.closed == []
    assert 42 in slot.open_trade_ids
