"""Unit tests for SleeveAllocator (P.B.5)."""
from __future__ import annotations
import pytest

from app.modules.strategies.sleeve_allocator import (
    SleeveAllocator,
    SleeveAllocatorConfig,
    StrategyMetrics,
    max_drawdown_pct,
    profit_factor,
    rolling_sharpe,
)


def _metric(sid: str, *, n_trades: int = 50, sharpe: float = 0.0,
            pf: float = 1.0, dd: float = 0.05, pnl: float = 0.0) -> StrategyMetrics:
    return StrategyMetrics(
        strategy_id=sid,
        n_trades=n_trades,
        sharpe=sharpe,
        profit_factor=pf,
        max_drawdown_pct=dd,
        last_30d_pnl=pnl,
    )


def test_equal_weight_when_all_below_min_trades():
    alloc = SleeveAllocator(config=SleeveAllocatorConfig(min_trades_per_strategy=30))
    metrics = [_metric("A", n_trades=10), _metric("B", n_trades=20)]
    out = alloc.recompute(metrics)
    # Both should land on min_pct floor since neither passes min_trades.
    for m in metrics:
        a = out[m.strategy_id]
        assert a.sleeve_pct == pytest.approx(alloc.config.min_pct_per_strategy)


def test_proportional_to_sharpe():
    # Permissive max_pct so the proportional ratio isn't compressed by the
    # per-strategy cap (the cap is the right behavior in production but
    # this test isolates the pure-proportionality semantic).
    alloc = SleeveAllocator(
        config=SleeveAllocatorConfig(
            min_trades_per_strategy=10,
            min_pct_per_strategy=0.0,
            max_pct_per_strategy=0.99,
        )
    )
    metrics = [
        _metric("LOW", n_trades=50, sharpe=0.5, pf=1.2),
        _metric("HIGH", n_trades=50, sharpe=2.0, pf=1.5),
    ]
    out = alloc.recompute(metrics)
    # HIGH should get more capital than LOW.
    assert out["HIGH"].sleeve_pct > out["LOW"].sleeve_pct
    # Ratio should approximately match Sharpe ratio (modulo PF/DD adjustments
    # — both PF >= 1, both DD < 0.20, so no extra scaling).
    ratio = out["HIGH"].sleeve_pct / max(1e-9, out["LOW"].sleeve_pct)
    assert ratio == pytest.approx(2.0 / 0.5, rel=0.1)


def test_negative_sharpe_clamped_to_floor():
    alloc = SleeveAllocator(
        config=SleeveAllocatorConfig(min_trades_per_strategy=10)
    )
    metrics = [
        _metric("LOSER", n_trades=50, sharpe=-1.0, pf=0.5, dd=0.15),
        _metric("WINNER", n_trades=50, sharpe=1.5, pf=1.3),
    ]
    out = alloc.recompute(metrics)
    # Loser should be at floor (or near it); winner should dominate.
    assert out["LOSER"].sleeve_pct <= alloc.config.min_pct_per_strategy + 1e-6
    assert out["WINNER"].sleeve_pct > out["LOSER"].sleeve_pct


def test_max_pct_per_strategy_caps_winners():
    alloc = SleeveAllocator(
        config=SleeveAllocatorConfig(
            min_trades_per_strategy=10,
            max_pct_per_strategy=0.50,
            min_pct_per_strategy=0.05,
        )
    )
    metrics = [
        _metric("A", n_trades=50, sharpe=10.0),
        _metric("B", n_trades=50, sharpe=0.1),
    ]
    out = alloc.recompute(metrics)
    assert out["A"].sleeve_pct <= 0.50 + 1e-6


def test_operator_lock_overrides_performance():
    alloc = SleeveAllocator(
        config=SleeveAllocatorConfig(min_trades_per_strategy=10)
    )
    alloc.lock("A", 0.40)
    metrics = [
        _metric("A", n_trades=50, sharpe=0.0),  # would score nothing
        _metric("B", n_trades=50, sharpe=2.0),
    ]
    out = alloc.recompute(metrics)
    assert out["A"].sleeve_pct == pytest.approx(0.40)
    assert out["A"].locked
    assert out["A"].reason == "operator_lock"


def test_exploration_strategies_get_floor_only():
    alloc = SleeveAllocator(
        config=SleeveAllocatorConfig(
            min_trades_per_strategy=10,
            exploration_floor_pct=0.05,
        )
    )
    metrics = [
        _metric("EXPLORE", n_trades=50, sharpe=10.0),  # would otherwise dominate
        _metric("PROD", n_trades=50, sharpe=1.0),
    ]
    out = alloc.recompute(metrics, exploration_strategies={"EXPLORE"})
    # Explore is fixed at floor regardless of its high Sharpe.
    assert out["EXPLORE"].sleeve_pct == pytest.approx(0.05)
    assert out["EXPLORE"].reason == "exploration_floor"


def test_get_returns_default_for_unknown_strategy():
    alloc = SleeveAllocator()
    # No allocations yet → returns min_pct fallback.
    assert alloc.get("NEVER_REGISTERED") == pytest.approx(
        alloc.config.min_pct_per_strategy
    )


def test_rolling_sharpe_helper():
    assert rolling_sharpe([]) == 0.0
    assert rolling_sharpe([1.0, 1.0]) == 0.0  # not enough samples
    # All same value → stdev 0 → 0 sharpe.
    assert rolling_sharpe([1.0] * 10) == 0.0
    # Positive expected value with variance → positive sharpe.
    assert rolling_sharpe([1, 1, 1, -0.5, 1, 1, 1, -0.5]) > 0


def test_profit_factor_helper():
    assert profit_factor([1, 1, -0.5, -0.5]) == pytest.approx(2.0)
    assert profit_factor([1, 1, 1]) == float("inf")
    assert profit_factor([-1, -1]) == 0.0


def test_max_drawdown_helper():
    pnls = [+10, -5, -10, +2, +20]
    dd = max_drawdown_pct(pnls, starting_equity=100.0)
    # Cum: 10, 5, -5, -3, 17. Peak = 10. Max DD = 10 - (-5) = 15. 15/100 = 0.15.
    assert dd == pytest.approx(0.15)
