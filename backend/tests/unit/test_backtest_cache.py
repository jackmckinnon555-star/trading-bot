"""Unit tests for the P.27.B BacktestCache."""
from __future__ import annotations
import pytest

from app.modules.strategies.backtest_cache import BacktestCache, _key
from app.modules.strategies.backtest_validator import BacktestVerdict


class _FakeStateRepo:
    def __init__(self) -> None:
        self.store: dict[str, object] = {}

    async def get(self, key: str):
        return self.store.get(key)

    async def set(self, key: str, value):
        self.store[key] = value


def _verdict(strategy_id="X", param="p", current=1.0, proposed=2.0):
    return BacktestVerdict(
        verdict="PASS",
        strategy_id=strategy_id,
        param=param,
        current_value=current,
        proposed_value=proposed,
        sharpe_current=0.4,
        sharpe_proposed=0.5,
        calmar_current=1.0,
        calmar_proposed=1.2,
        max_dd_current_pct=0.05,
        max_dd_proposed_pct=0.04,
        n_trades_current=40,
        n_trades_proposed=35,
        window_days=60,
        ts="2026-04-30T15:00:00+00:00",
    )


def test_key_is_deterministic():
    k1 = _key(strategy_id="X", param="p", current=1.0, proposed=2.0, window_days=60)
    k2 = _key(strategy_id="X", param="p", current=1.0, proposed=2.0, window_days=60)
    assert k1 == k2


def test_key_differs_on_value_change():
    k1 = _key(strategy_id="X", param="p", current=1.0, proposed=2.0, window_days=60)
    k2 = _key(strategy_id="X", param="p", current=1.0, proposed=2.5, window_days=60)
    assert k1 != k2


@pytest.mark.asyncio
async def test_put_then_get_round_trips():
    cache = BacktestCache(engine_state_repo=None)
    v = _verdict()
    await cache.put(
        strategy_id="X",
        param="p",
        current=1.0,
        proposed=2.0,
        window_days=60,
        verdict=v,
    )
    out = await cache.get(
        strategy_id="X",
        param="p",
        current=1.0,
        proposed=2.0,
        window_days=60,
    )
    assert out is v


@pytest.mark.asyncio
async def test_get_miss_returns_none():
    cache = BacktestCache(engine_state_repo=None)
    out = await cache.get(
        strategy_id="MISSING",
        param="p",
        current=1.0,
        proposed=2.0,
        window_days=60,
    )
    assert out is None


@pytest.mark.asyncio
async def test_lru_eviction_at_max():
    cache = BacktestCache(engine_state_repo=None, max_in_memory=3)
    for i in range(5):
        await cache.put(
            strategy_id=f"S{i}",
            param="p",
            current=1.0,
            proposed=2.0,
            window_days=60,
            verdict=_verdict(strategy_id=f"S{i}"),
        )
    # Only the last 3 should remain.
    assert (
        await cache.get(
            strategy_id="S0", param="p", current=1.0, proposed=2.0, window_days=60
        )
    ) is None
    assert (
        await cache.get(
            strategy_id="S4", param="p", current=1.0, proposed=2.0, window_days=60
        )
    ) is not None


@pytest.mark.asyncio
async def test_persist_round_trips_through_repo():
    repo = _FakeStateRepo()
    cache = BacktestCache(engine_state_repo=repo)
    await cache.put(
        strategy_id="X",
        param="p",
        current=1.0,
        proposed=2.0,
        window_days=60,
        verdict=_verdict(),
    )
    # Build a fresh cache pointing at the same repo — should pre-load.
    cache2 = BacktestCache(engine_state_repo=repo)
    out = await cache2.get(
        strategy_id="X", param="p", current=1.0, proposed=2.0, window_days=60
    )
    assert out is not None
    assert out.strategy_id == "X"


@pytest.mark.asyncio
async def test_history_returns_recent_first():
    cache = BacktestCache(engine_state_repo=None)
    for i in range(3):
        await cache.put(
            strategy_id=f"S{i}",
            param="p",
            current=1.0,
            proposed=2.0,
            window_days=60,
            verdict=BacktestVerdict(
                verdict="PASS",
                strategy_id=f"S{i}",
                param="p",
                current_value=1.0,
                proposed_value=2.0,
                sharpe_current=0.0,
                sharpe_proposed=0.1,
                calmar_current=None,
                calmar_proposed=None,
                max_dd_current_pct=None,
                max_dd_proposed_pct=None,
                n_trades_current=30,
                n_trades_proposed=30,
                window_days=60,
                ts=f"2026-04-30T1{i}:00:00+00:00",
            ),
        )
    out = await cache.history(limit=10)
    assert len(out) == 3
    # Most recent ts first.
    assert out[0].strategy_id == "S2"
