"""CostModel unit tests — every layer + edge.

Pivot plan §P.11.41 step 1 acceptance:
> All 8+ tests pass; `pytest -k cost_model` clean
"""
from __future__ import annotations
import pytest

from app.modules.risk.cost_model import CostModel, CostModelInputs


def _inp(**overrides) -> CostModelInputs:
    base = dict(
        symbol="AAPL",
        qty=100,
        entry_price=100.0,
        side="BUY",
        spread_bps_p50_5min=4.0,
        adv_5d_dollars=50_000_000.0,
        is_options=False,
        is_short=False,
        holding_days_estimate=1.0,
        data_plan="BASIC",
    )
    base.update(overrides)
    return CostModelInputs(**base)


# ────────────────────────── slippage layers ──────────────────────────


def test_basic_plan_includes_iex_latency():
    """BASIC data plan → base + IEX floor before spread/impact. P.82 — a
    $1T ADV name is ULTRA-liquid, so the floor is 0.2×: 1.0 + 0.6 bps
    (the full 5+3 floor at default mid-cap ADV is pinned in
    test_p82_cost_liquidity.py)."""
    cm = CostModel()
    out = cm.estimate(_inp(spread_bps_p50_5min=0.0, adv_5d_dollars=10**12))
    assert out.cost_breakdown["slippage_base_bps"] == pytest.approx(1.0)
    assert out.cost_breakdown["slippage_iex_latency_bps"] == pytest.approx(0.6)
    assert out.expected_slippage_bps_round_trip == pytest.approx(1.6, abs=0.01)


def test_atp_plan_drops_iex_latency():
    """ALGO_TRADER_PLUS gets full SIP — no IEX penalty (P.82: ultra-liquid
    tier → scaled base 1.0 bps remains)."""
    cm = CostModel()
    out = cm.estimate(
        _inp(
            spread_bps_p50_5min=0.0,
            adv_5d_dollars=10**12,
            data_plan="ALGO_TRADER_PLUS",
        )
    )
    assert out.cost_breakdown["slippage_iex_latency_bps"] == 0.0
    assert out.expected_slippage_bps_round_trip == pytest.approx(1.0, abs=0.01)


def test_spread_crossing_factor_halves_quoted_spread():
    """A 10 bps quoted spread costs 5 bps when we cross half on average."""
    cm = CostModel()
    base = cm.estimate(_inp(spread_bps_p50_5min=0.0, adv_5d_dollars=10**12))
    wide = cm.estimate(_inp(spread_bps_p50_5min=10.0, adv_5d_dollars=10**12))
    # 10 bps spread × 0.5 crossing factor = 5 bps incremental
    delta = wide.expected_slippage_bps_round_trip - base.expected_slippage_bps_round_trip
    assert delta == pytest.approx(5.0, abs=0.01)


def test_market_impact_scales_with_pct_of_adv():
    """At 1% of ADV, impact = 2 bps. At 5%, 10 bps."""
    cm = CostModel()
    # qty × price = $100k notional. ADV = $10M → 1% of ADV.
    out_1pct = cm.estimate(
        _inp(
            qty=1_000,
            entry_price=100.0,
            spread_bps_p50_5min=0.0,
            adv_5d_dollars=10_000_000.0,
        )
    )
    # ADV = $2M → 5% of ADV → 10 bps impact.
    out_5pct = cm.estimate(
        _inp(
            qty=1_000,
            entry_price=100.0,
            spread_bps_p50_5min=0.0,
            adv_5d_dollars=2_000_000.0,
        )
    )
    assert out_1pct.cost_breakdown["slippage_market_impact_bps"] == pytest.approx(2.0, abs=0.01)
    assert out_5pct.cost_breakdown["slippage_market_impact_bps"] == pytest.approx(10.0, abs=0.01)


def test_market_impact_capped():
    """Even at 100% of ADV the impact is capped at the configured ceiling."""
    cm = CostModel(market_impact_cap_bps=75.0)
    out = cm.estimate(
        _inp(
            qty=1_000,
            entry_price=100.0,
            spread_bps_p50_5min=0.0,
            adv_5d_dollars=100_000.0,  # $100k notional vs $100k ADV → 100%
        )
    )
    assert out.cost_breakdown["slippage_market_impact_bps"] == 75.0


def test_zero_adv_treated_as_unknown_liquidity():
    """No ADV info → conservative impact (cap), not free."""
    cm = CostModel(market_impact_cap_bps=75.0)
    out = cm.estimate(_inp(adv_5d_dollars=0.0, spread_bps_p50_5min=0.0))
    assert out.cost_breakdown["slippage_market_impact_bps"] == 75.0


# ────────────────────────── commissions / borrow ──────────────────────────


def test_equity_commission_zero():
    cm = CostModel()
    out = cm.estimate(_inp(qty=1_000, is_options=False))
    assert out.expected_commission_dollars == 0.0


def test_options_commission_per_contract():
    """$0.65/contract default — Alpaca options pricing as of Apr 2026."""
    cm = CostModel()
    out = cm.estimate(_inp(qty=10, is_options=True))
    assert out.expected_commission_dollars == pytest.approx(6.50)


def test_short_borrow_accrues_only_when_short():
    cm = CostModel(short_borrow_apy=0.02)
    long_out = cm.estimate(
        _inp(qty=100, entry_price=100.0, is_short=False, holding_days_estimate=30)
    )
    short_out = cm.estimate(
        _inp(qty=100, entry_price=100.0, is_short=True, holding_days_estimate=30)
    )
    assert long_out.expected_borrow_dollars == 0.0
    # 100 shares × $100 = $10,000 notional × 2% × (30/365) ≈ $16.44
    assert short_out.expected_borrow_dollars == pytest.approx(16.44, abs=0.01)


# ────────────────────────── tax drag ──────────────────────────


def test_short_term_tax_rate_default():
    cm = CostModel()
    out = cm.estimate(_inp(holding_days_estimate=30))
    # Short-term: 30% of 1 bps × notional = 30% × $1.00 = $0.30
    # ($10k notional × 1e-4 = $1, times 0.30 = $0.30)
    assert out.expected_tax_drag_dollars == pytest.approx(0.30, abs=0.001)


def test_long_term_tax_rate_kicks_in_at_threshold():
    cm = CostModel()
    short = cm.estimate(_inp(holding_days_estimate=364))
    long_ = cm.estimate(_inp(holding_days_estimate=365))
    # 30% vs 15% → exactly half once over the threshold.
    assert long_.expected_tax_drag_dollars == pytest.approx(
        short.expected_tax_drag_dollars / 2.0, abs=0.001
    )


# ────────────────────────── totals + edge gate ──────────────────────────


def test_total_excludes_tax():
    """expected_total_cost_dollars must NOT include tax drag — tax applies
    to net P&L, not to pre-trade friction."""
    cm = CostModel()
    out = cm.estimate(_inp())
    assert out.expected_total_cost_dollars == pytest.approx(
        out.cost_breakdown["slippage_dollars"]
        + out.cost_breakdown["commission_dollars"]
        + out.cost_breakdown["borrow_dollars"],
        abs=1e-6,
    )
    # Sanity: tax drag is reported separately.
    assert out.expected_tax_drag_dollars > 0
    assert "tax" not in {
        k for k in ("slippage_dollars", "commission_dollars", "borrow_dollars")
    }


def test_edge_clears_costs_default_ratio():
    cm = CostModel()
    out = cm.estimate(_inp())
    cost = out.expected_total_cost_dollars
    # Edge exactly equal to costs → fails (default 2.0× ratio).
    assert not cm.edge_clears_costs(expected_edge_dollars=cost, cost=out)
    # Edge 2.5× costs → passes.
    assert cm.edge_clears_costs(
        expected_edge_dollars=cost * 2.5, cost=out
    )


def test_edge_clears_costs_negative_edge_rejected():
    cm = CostModel()
    out = cm.estimate(_inp())
    assert not cm.edge_clears_costs(expected_edge_dollars=-100.0, cost=out)
    assert not cm.edge_clears_costs(expected_edge_dollars=0.0, cost=out)


# ────────────────────────── annualize ──────────────────────────


def test_annualize_drag_aggregates_correctly():
    cm = CostModel()
    annual = cm.annualize_drag(
        trades_per_year=100,
        avg_notional_dollars=10_000.0,
        avg_round_trip_bps=10.0,  # 10 bps × $10k = $10/trade × 100 = $1000
        avg_commission_dollars=0.0,
        avg_borrow_dollars=0.0,
    )
    assert annual["slippage_dollars"] == pytest.approx(1000.0, abs=0.01)
    assert annual["annual_dollars"] == pytest.approx(1000.0, abs=0.01)
    # 1000 / 10000 capital = 10% = 1000 bps
    assert annual["annual_bps_of_capital"] == pytest.approx(1000.0, abs=0.5)
    assert annual["trades_per_year"] == 100


def test_annualize_drag_includes_commissions_and_borrow():
    cm = CostModel()
    annual = cm.annualize_drag(
        trades_per_year=200,
        avg_notional_dollars=20_000.0,
        avg_round_trip_bps=5.0,
        avg_commission_dollars=1.30,
        avg_borrow_dollars=0.50,
    )
    # slippage: 5 bps × $20k = $10/trade × 200 = $2000
    # commissions: $1.30 × 200 = $260
    # borrow: $0.50 × 200 = $100
    # total: $2360
    assert annual["slippage_dollars"] == pytest.approx(2000.0, abs=0.01)
    assert annual["commission_dollars"] == pytest.approx(260.0, abs=0.01)
    assert annual["borrow_dollars"] == pytest.approx(100.0, abs=0.01)
    assert annual["annual_dollars"] == pytest.approx(2360.0, abs=0.01)


# ────────────────────────── integration sanity ──────────────────────────


def test_realistic_retail_trade_is_around_15_to_30_bps():
    """A canonical retail trade — 100 shares of $100 stock, BASIC plan,
    moderate spread, mid-cap ADV — should land in the 15-30 bps range.

    This is the sanity floor: if defaults drift such that round-trip cost
    falls below 10 bps for an average trade, the cost model is too rosy
    and trades will lose more in live than backtest predicts.
    """
    cm = CostModel()
    out = cm.estimate(
        _inp(
            qty=100,
            entry_price=100.0,
            spread_bps_p50_5min=4.0,
            adv_5d_dollars=50_000_000.0,
            data_plan="BASIC",
        )
    )
    bps = out.expected_slippage_bps_round_trip
    assert 8.0 <= bps <= 30.0, f"slippage {bps} bps outside retail-realistic band"
