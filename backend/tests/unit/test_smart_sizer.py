"""SmartSizer unit tests — vol-target, drawdown haircut, correlation kill,
cost-vs-edge gate.

Pivot plan §P.11.41 step 3 acceptance:
> Vol-target + DD-haircut + correlation-kill round-trip tested
"""
from __future__ import annotations
import pytest

from app.modules.risk.cost_model import CostModel, CostModelInputs
from app.modules.risk.sizing import HistoricalStats
from app.modules.risk.smart_sizer import SmartSizer, SmartSizerInputs


def _inp(**overrides) -> SmartSizerInputs:
    base = dict(
        symbol="AAPL",
        side="BUY",
        entry_price=50.0,  # MID tier (range [25, 100))
        atr14=1.0,
        equity=100_000.0,
        five_day_adv_shares=1_000_000.0,
        history=HistoricalStats(),
        realized_vol_20d_pct=0.20,  # 20% annualized — typical large-cap
        portfolio_dd_from_peak_pct=0.0,
        correlation_with_book=0.0,
        cost_inputs=None,
        expected_edge_dollars=0.0,
    )
    base.update(overrides)
    return SmartSizerInputs(**base)


# ─────────────────────────── vol-target ───────────────────────────


def test_vol_target_multiplier_at_typical_largecap():
    """20% annualized → daily ≈ 1.26%. Target 0.5% → mult ≈ 0.397."""
    s = SmartSizer()
    diag = s.estimate(_inp(realized_vol_20d_pct=0.20))
    assert diag["vol_mult"] == pytest.approx(0.397, abs=0.01)


def test_vol_target_clips_high_vol_names():
    """45% annualized (NVDA-like) → daily ≈ 2.83% → raw mult ≈ 0.176.
    With our floor of 0.25, the engaged mult is 0.25."""
    s = SmartSizer(vol_mult_clip_lo=0.25)
    diag = s.estimate(_inp(realized_vol_20d_pct=0.45))
    # Raw would be 0.5% / 2.83% ≈ 0.177 → clipped to 0.25
    assert diag["vol_mult"] == pytest.approx(0.25, abs=0.001)


def test_vol_target_clips_low_vol_names():
    """5% annualized (bond-like ETF) → daily ≈ 0.315% → raw ≈ 1.59. Within
    [0.25, 4.0] band so no clipping."""
    s = SmartSizer()
    diag = s.estimate(_inp(realized_vol_20d_pct=0.05))
    assert diag["vol_mult"] == pytest.approx(1.59, abs=0.05)


def test_vol_target_unknown_returns_neutral_one():
    """Zero / NaN realized vol → multiplier 1.0 (don't double-penalize)."""
    s = SmartSizer()
    assert s.estimate(_inp(realized_vol_20d_pct=0.0))["vol_mult"] == 1.0
    assert s.estimate(_inp(realized_vol_20d_pct=float("nan")))["vol_mult"] == 1.0


# ─────────────────────────── drawdown haircut ───────────────────────────


def test_drawdown_haircut_full_size_when_no_dd():
    s = SmartSizer()
    assert s.estimate(_inp(portfolio_dd_from_peak_pct=0.0))[
        "drawdown_haircut"
    ] == pytest.approx(1.0)


def test_drawdown_haircut_halves_at_10pct():
    """Per P.11 default breakpoints: 10% DD → 0.5× sizing."""
    s = SmartSizer()
    assert s.estimate(_inp(portfolio_dd_from_peak_pct=0.10))[
        "drawdown_haircut"
    ] == pytest.approx(0.5, abs=0.001)


def test_drawdown_haircut_quarters_at_15pct():
    s = SmartSizer()
    assert s.estimate(_inp(portfolio_dd_from_peak_pct=0.15))[
        "drawdown_haircut"
    ] == pytest.approx(0.25, abs=0.001)


def test_drawdown_haircut_interpolates_smoothly_between_breakpoints():
    """Halfway between 5% (1.0) and 10% (0.5) → 0.75."""
    s = SmartSizer()
    assert s.estimate(_inp(portfolio_dd_from_peak_pct=0.075))[
        "drawdown_haircut"
    ] == pytest.approx(0.75, abs=0.01)


def test_drawdown_haircut_floors_past_deepest_point():
    """Past 20% DD, hold at 0.10× (don't refuse to size at all)."""
    s = SmartSizer()
    assert s.estimate(_inp(portfolio_dd_from_peak_pct=0.50))[
        "drawdown_haircut"
    ] == pytest.approx(0.10, abs=0.001)


# ─────────────────────────── correlation kill ───────────────────────────


def test_correlation_kill_above_threshold_returns_none():
    s = SmartSizer(correlation_kill=0.85)
    plan = s.size(_inp(correlation_with_book=0.90))
    assert plan is None


def test_correlation_kill_at_threshold_passes():
    """Threshold is exclusive — at exactly 0.85 the trade still goes through."""
    s = SmartSizer(correlation_kill=0.85)
    plan = s.size(_inp(correlation_with_book=0.85))
    assert plan is not None


# ─────────────────────────── full size() integration ───────────────────────────


def test_size_returns_orderplan_at_baseline():
    s = SmartSizer()
    plan = s.size(_inp())
    assert plan is not None
    assert plan.qty >= 1
    assert plan.symbol == "AAPL"


def test_size_returns_smaller_qty_when_in_drawdown():
    s = SmartSizer()
    # DD=0 baseline
    base_plan = s.size(_inp(portfolio_dd_from_peak_pct=0.0))
    # DD=10% halves sizing
    dd_plan = s.size(_inp(portfolio_dd_from_peak_pct=0.10))
    assert base_plan is not None and dd_plan is not None
    assert dd_plan.qty < base_plan.qty
    # Should be roughly half (allowing for floor + integer rounding)
    assert 0.4 <= (dd_plan.qty / base_plan.qty) <= 0.6


def test_risk_mult_shrinks_size_on_smartsizer_path():
    # P.66 — the sleeve × micro-throttle multiplier must reduce the actual
    # SmartSizer position size (it was previously dropped, leaving every
    # sleeve-based de-risk decorative on the production path).
    s = SmartSizer()
    full = s.size(_inp(risk_mult=1.0))
    half = s.size(_inp(risk_mult=0.5))
    assert full is not None and half is not None
    assert half.qty < full.qty
    assert 0.4 <= (half.qty / full.qty) <= 0.6


def test_risk_mult_zero_places_nothing():
    # A strategy whose sleeve has been cut to 0 (DrawdownThrottle tier-3 /
    # PerStrategyThrottle) must size to nothing, not a full position.
    s = SmartSizer()
    assert s.size(_inp(risk_mult=0.0)) is None


def test_risk_mult_default_is_a_no_op():
    s = SmartSizer()
    assert s.size(_inp()).qty == s.size(_inp(risk_mult=1.0)).qty


def test_size_returns_smaller_qty_for_high_vol_name():
    s = SmartSizer()
    calm = s.size(_inp(realized_vol_20d_pct=0.10))
    wild = s.size(_inp(realized_vol_20d_pct=0.50))
    assert calm is not None and wild is not None
    # Calm name gets larger position than the wild one (vol-targeted)
    assert calm.qty > wild.qty


# ─────────────────────────── cost-vs-edge gate ───────────────────────────


def test_cost_gate_skipped_when_no_cost_inputs():
    """Backtests / replays without CostModelInputs go through unchanged."""
    s = SmartSizer()
    plan = s.size(_inp(cost_inputs=None, expected_edge_dollars=0.0))
    assert plan is not None


def test_cost_gate_blocks_when_edge_below_costs():
    s = SmartSizer(min_edge_to_cost_ratio=2.0, cost_model=CostModel())
    cost_inputs = CostModelInputs(
        symbol="AAPL",
        qty=0,  # filled by sizer
        entry_price=50.0,
        side="BUY",
        spread_bps_p50_5min=4.0,
        adv_5d_dollars=50_000_000.0,
    )
    plan = s.size(
        _inp(
            cost_inputs=cost_inputs,
            expected_edge_dollars=1.0,  # vanishingly small expected edge
        )
    )
    assert plan is None  # refused — edge does not clear 2× costs


def test_cost_gate_passes_when_edge_clears_costs():
    s = SmartSizer(min_edge_to_cost_ratio=2.0, cost_model=CostModel())
    cost_inputs = CostModelInputs(
        symbol="AAPL",
        qty=0,
        entry_price=50.0,
        side="BUY",
        spread_bps_p50_5min=4.0,
        adv_5d_dollars=50_000_000.0,
    )
    plan = s.size(
        _inp(
            cost_inputs=cost_inputs,
            expected_edge_dollars=10_000.0,  # huge edge — clears any reasonable cost
        )
    )
    assert plan is not None


# ─────────────────────────── interaction sanity ───────────────────────────


def test_compounded_haircuts_all_apply():
    """20% DD + high vol + correlation 0.5 → compounded reductions."""
    s = SmartSizer()
    base = s.size(_inp())
    stressed = s.size(
        _inp(
            realized_vol_20d_pct=0.50,  # higher vol
            portfolio_dd_from_peak_pct=0.10,  # halved
            correlation_with_book=0.50,  # below kill, no effect
        )
    )
    assert base is not None and stressed is not None
    assert stressed.qty < base.qty


def test_estimate_diagnostic_returns_all_fields():
    s = SmartSizer()
    diag = s.estimate(_inp(correlation_with_book=0.95))
    assert "vol_mult" in diag
    assert "drawdown_haircut" in diag
    assert "effective_risk_per_trade_pct" in diag
    assert diag["correlation_kill_engaged"] is True
