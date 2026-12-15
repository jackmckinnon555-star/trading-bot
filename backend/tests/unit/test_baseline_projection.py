"""BaselineProjection — multi-capital scaling (P.41.H Phase C)."""
from __future__ import annotations

import pytest

from app.modules.baseline.projection import (
    project_strategy,
    project_to_capital,
)
from app.modules.risk.cost_model import CostModel


def _t(symbol, entry, qty, pnl):
    return {
        "symbol": symbol,
        "entry_price": entry,
        "qty": qty,
        "pnl": pnl,
        "side": "BUY",
        "spread_bps_p50_5min": 4.0,
        "adv_5d_dollars": 50_000_000.0,
        "holding_days_estimate": 1.0,
    }


def test_project_to_same_capital_is_identity():
    """At target=sleeve, projected_pnl ≈ realized sum (incremental cost = 0)."""
    trades = [_t("AAPL", 195.0, 10, 42.50), _t("MSFT", 405.0, 5, -12.10)]
    row = project_to_capital(
        trades=trades, sleeve=10_000.0, target_capital=10_000.0,
    )
    assert row.n_trades == 2
    # Scale = 1.0, so target_qty == sleeve_qty → delta_costs == 0.
    assert row.cost_drag_dollars == 0.0
    assert row.projected_pnl == pytest.approx(42.50 - 12.10, abs=1e-6)


def test_project_linear_doubling():
    """At target = 2× sleeve, P&L roughly doubles (minus tiny added impact)."""
    trades = [_t("AAPL", 195.0, 10, 100.00)]
    row = project_to_capital(
        trades=trades, sleeve=10_000.0, target_capital=20_000.0,
    )
    # Linear gross would be exactly 200; expect very close (tiny impact on
    # a 50M ADV liquid name).
    assert row.projected_pnl > 190.0
    assert row.projected_pnl <= 200.0


def test_project_capacity_drag_grows_with_target():
    """At higher capital, cost drag increases monotonically (market impact)."""
    # A thin-ADV symbol so impact scales meaningfully.
    trades = [
        {
            "symbol": "THIN",
            "entry_price": 50.0,
            "qty": 100,
            "pnl": 500.0,
            "side": "BUY",
            "spread_bps_p50_5min": 8.0,
            "adv_5d_dollars": 1_000_000.0,  # thin
            "holding_days_estimate": 1.0,
        },
    ]
    rows = project_strategy(
        trades=trades,
        sleeve=5_000.0,
        capital_tiers=[5_000.0, 25_000.0, 100_000.0, 500_000.0],
    )
    drags = [r.cost_drag_bps for r in rows]
    # Identity tier has zero incremental drag; higher tiers have growing drag.
    assert drags[0] == 0.0
    assert drags[1] > drags[0]
    assert drags[2] > drags[1]
    assert drags[3] > drags[2]


def test_project_empty_trade_list_returns_zero_row():
    row = project_to_capital(
        trades=[], sleeve=10_000.0, target_capital=100_000.0,
    )
    assert row.n_trades == 0
    assert row.projected_pnl == 0.0
    assert row.cost_drag_dollars == 0.0


def test_project_invalid_sleeve_returns_zero_with_note():
    row = project_to_capital(
        trades=[_t("AAPL", 195.0, 10, 42.50)],
        sleeve=0.0,
        target_capital=10_000.0,
    )
    assert row.n_trades == 0
    assert "invalid_sleeve_or_target" in row.notes


def test_project_skips_invalid_rows_recording_note():
    trades = [
        _t("AAPL", 195.0, 10, 42.50),
        {"symbol": "MISSING", "qty": 5, "pnl": 1.0},  # no entry_price → skip
    ]
    row = project_to_capital(
        trades=trades, sleeve=10_000.0, target_capital=20_000.0,
    )
    assert row.n_trades == 1
    assert any("skipped" in n for n in row.notes)


def test_project_strategy_fans_out_all_tiers():
    trades = [_t("AAPL", 195.0, 10, 42.50)]
    rows = project_strategy(
        trades=trades,
        sleeve=10_000.0,
        capital_tiers=[5_000.0, 25_000.0, 100_000.0, 500_000.0],
    )
    assert [r.capital for r in rows] == [5_000.0, 25_000.0, 100_000.0, 500_000.0]
    # 5k tier projects to half realized P&L; rest scale linearly upward.
    assert rows[0].projected_pnl <= rows[1].projected_pnl
    assert rows[1].projected_pnl <= rows[2].projected_pnl


def test_project_custom_cost_model_changes_drag():
    """Bumping CostModel.market_impact_bps_per_pct_adv raises projected drag."""
    cm_baseline = CostModel()
    cm_aggressive = CostModel(market_impact_bps_per_pct_adv=20.0)
    trades = [
        {
            "symbol": "THIN",
            "entry_price": 50.0,
            "qty": 100,
            "pnl": 500.0,
            "side": "BUY",
            "spread_bps_p50_5min": 8.0,
            "adv_5d_dollars": 1_000_000.0,
            "holding_days_estimate": 1.0,
        },
    ]
    base = project_to_capital(
        trades=trades, sleeve=5_000.0, target_capital=100_000.0,
        cost_model=cm_baseline,
    )
    aggressive = project_to_capital(
        trades=trades, sleeve=5_000.0, target_capital=100_000.0,
        cost_model=cm_aggressive,
    )
    assert aggressive.cost_drag_dollars > base.cost_drag_dollars
