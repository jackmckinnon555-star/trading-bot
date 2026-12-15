"""P.62 — monthly strategies persist `_last_rebalance` across restarts.

CROSS_ASSET_DUAL_MOM + LOW_VOL_FACTOR keep the (year, month) of their last
rotation in memory; a mid-month restart would reset it to None and re-emit a
rotation. These persist it to engine_state. The helpers live on StrategyBase
and no-op when there's no repo (so backtests are unaffected).
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.modules.strategies.cross_asset_dual_mom import CrossAssetDualMomStrategy
from app.modules.strategies.low_vol_factor import LowVolFactorStrategy


class _FakeEngineState:
    def __init__(self):
        self.store: dict[str, object] = {}

    async def get(self, key):
        return self.store.get(key)

    async def set(self, key, value):
        self.store[key] = value


@pytest.mark.asyncio
async def test_persist_then_load_round_trips_the_month():
    strat = CrossAssetDualMomStrategy()
    repo = _FakeEngineState()
    ctx = SimpleNamespace(engine_state_repo=repo)

    await strat._persist_last_rebalance(ctx, (2026, 6))
    # JSON-style storage round-trips a tuple as a list — the loader must coerce.
    assert repo.store["strategy_CROSS_ASSET_DUAL_MOM_last_rebalance"] == [2026, 6]
    assert await strat._load_last_rebalance(ctx) == (2026, 6)


@pytest.mark.asyncio
async def test_load_no_repo_returns_none():
    # Backtests pass a ctx without engine_state_repo → must be a clean no-op.
    strat = LowVolFactorStrategy()
    ctx = SimpleNamespace()  # no engine_state_repo attr
    assert await strat._load_last_rebalance(ctx) is None
    await strat._persist_last_rebalance(ctx, (2026, 6))  # must not raise


@pytest.mark.asyncio
async def test_load_ignores_malformed_value():
    strat = LowVolFactorStrategy()
    repo = _FakeEngineState()
    repo.store["strategy_LOW_VOL_FACTOR_last_rebalance"] = "garbage"
    ctx = SimpleNamespace(engine_state_repo=repo)
    assert await strat._load_last_rebalance(ctx) is None


@pytest.mark.asyncio
async def test_keys_are_per_strategy():
    a = CrossAssetDualMomStrategy()
    b = LowVolFactorStrategy()
    repo = _FakeEngineState()
    ctx = SimpleNamespace(engine_state_repo=repo)
    await a._persist_last_rebalance(ctx, (2026, 1))
    await b._persist_last_rebalance(ctx, (2026, 9))
    assert await a._load_last_rebalance(ctx) == (2026, 1)
    assert await b._load_last_rebalance(ctx) == (2026, 9)  # no cross-talk
