"""P.50.B4 — `_run_intraday_ticks` batch-fetches open trades.

Was N × `trades_repo.get(trade_id)` per strategy per tick (~17k
queries/day at 10 open trades); now ONE `list_by_ids` batch with a
duck-typed fallback to the per-id path for fake/legacy repos.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.modules.strategies.orchestrator import (
    StrategyOrchestrator,
    StrategySlot,
)


class _Trade:
    def __init__(self, tid: int, status: str = "OPEN"):
        self.id = tid
        self.status = status


class _Strategy:
    id = "TEST_STRAT"

    def __init__(self):
        self.ticked: list[int] = []

    async def on_intraday_tick(self, trade, ctx):
        self.ticked.append(trade.id)


def _orch_self(repo) -> SimpleNamespace:
    # _run_intraday_ticks only touches self.executor.trades.
    return SimpleNamespace(executor=SimpleNamespace(trades=repo))


@pytest.mark.asyncio
async def test_batch_path_one_call_for_n_trades():
    calls = {"batch": 0, "get": 0}

    class _Repo:
        async def list_by_ids(self, ids):
            calls["batch"] += 1
            return [_Trade(i) for i in ids if i != 3]  # 3 vanished

        async def get(self, tid):  # must NOT be used when batch exists
            calls["get"] += 1
            return _Trade(tid)

    strat = _Strategy()
    slot = StrategySlot(strategy=strat)
    slot.open_trade_ids = {1, 2, 3}

    await StrategyOrchestrator._run_intraday_ticks(
        _orch_self(_Repo()), slot, ctx=SimpleNamespace()
    )

    assert calls["batch"] == 1
    assert calls["get"] == 0
    assert sorted(strat.ticked) == [1, 2]
    # The vanished trade was dropped from the slot's open set.
    assert 3 not in slot.open_trade_ids


@pytest.mark.asyncio
async def test_fallback_per_id_when_no_batch_method():
    calls = {"get": 0}

    class _LegacyRepo:
        # No list_by_ids — duck-typed fallback must use get().
        async def get(self, tid):
            calls["get"] += 1
            return _Trade(tid)

    strat = _Strategy()
    slot = StrategySlot(strategy=strat)
    slot.open_trade_ids = {10, 11}

    await StrategyOrchestrator._run_intraday_ticks(
        _orch_self(_LegacyRepo()), slot, ctx=SimpleNamespace()
    )

    assert calls["get"] == 2
    assert sorted(strat.ticked) == [10, 11]


@pytest.mark.asyncio
async def test_non_open_trades_discarded():
    class _Repo:
        async def list_by_ids(self, ids):
            return [_Trade(1, status="CLOSED"), _Trade(2, status="OPEN")]

    strat = _Strategy()
    slot = StrategySlot(strategy=strat)
    slot.open_trade_ids = {1, 2}

    await StrategyOrchestrator._run_intraday_ticks(
        _orch_self(_Repo()), slot, ctx=SimpleNamespace()
    )

    assert strat.ticked == [2]
    assert slot.open_trade_ids == {2}
