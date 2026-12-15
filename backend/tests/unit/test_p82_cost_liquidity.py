"""P.82 — liquidity-aware cost floor + per-symbol reference table.

Pins: the flat base+latency floor scales with ADV tier (evidence-based —
measured IEX spreads July 20 2026 + standard microstructure); the default
tier is UNCHANGED from the pre-P.82 model (mid/small-caps pay the full
floor); the reference table never makes an unlisted symbol cheaper.
"""
from __future__ import annotations

import pytest

from app.modules.risk.cost_model import CostModel, CostModelInputs
from app.modules.risk.liquidity_ref import (
    DEFAULT_ADV_DOLLARS,
    DEFAULT_SPREAD_BPS,
    LIQUIDITY_REF,
    adv_dollars_for,
    spread_bps_for,
)


def _est(adv: float, spread: float = 4.0):
    m = CostModel()
    return m.estimate(
        CostModelInputs(
            symbol="X",
            qty=100,
            entry_price=100.0,
            spread_bps_p50_5min=spread,
            adv_5d_dollars=adv,
        )
    )


def test_default_tier_floor_unchanged_from_pre_p82() -> None:
    """Mid-cap default ADV ($50M) pays the full 5+3 floor — the pre-P.82
    behavior is preserved for everything that isn't demonstrably liquid."""
    out = _est(50_000_000.0)
    b = out.cost_breakdown
    assert b["slippage_base_bps"] == pytest.approx(5.0)
    assert b["slippage_iex_latency_bps"] == pytest.approx(3.0)
    assert b["slippage_liquidity_floor_scale"] == pytest.approx(1.0)


def test_ultra_liquid_tier_scales_floor_down() -> None:
    """$1B+ ADV (SPY-class) pays 0.2× the floor: 1.0 + 0.6 bps."""
    out = _est(30e9, spread=1.5)
    b = out.cost_breakdown
    assert b["slippage_liquidity_floor_scale"] == pytest.approx(0.2)
    assert b["slippage_base_bps"] == pytest.approx(1.0)
    assert b["slippage_iex_latency_bps"] == pytest.approx(0.6)
    # Whole round-trip for SPY-class: 1.0 + 0.6 + 0.75 (spread) + ~0 impact.
    assert out.expected_slippage_bps_round_trip < 3.0


def test_liquid_tier_scales_floor_partially() -> None:
    out = _est(200_000_000.0)
    assert out.cost_breakdown["slippage_liquidity_floor_scale"] == pytest.approx(0.6)


def test_tier_boundaries() -> None:
    assert CostModel._liquidity_floor_scale(1e9) == pytest.approx(0.2)
    assert CostModel._liquidity_floor_scale(1e9 - 1) == pytest.approx(0.6)
    assert CostModel._liquidity_floor_scale(1e8) == pytest.approx(0.6)
    assert CostModel._liquidity_floor_scale(1e8 - 1) == pytest.approx(1.0)
    assert CostModel._liquidity_floor_scale(0.0) == pytest.approx(1.0)


def test_reference_table_lookup_and_conservative_fallback() -> None:
    assert spread_bps_for("SPY") == pytest.approx(1.5)
    assert adv_dollars_for("spy") == pytest.approx(30e9)  # case-insensitive
    # Unlisted symbols keep the conservative defaults — never cheaper.
    assert spread_bps_for("ZZZZ") == pytest.approx(DEFAULT_SPREAD_BPS)
    assert adv_dollars_for("ZZZZ") == pytest.approx(DEFAULT_ADV_DOLLARS)


def test_reference_spreads_are_at_or_above_measurement() -> None:
    """The table rounds measured spreads UP (conservative): every listed
    spread must be >= 0.5 bps and every ADV >= $1B (all listed names are
    ultra-liquid by construction)."""
    for sym, (spread, adv) in LIQUIDITY_REF.items():
        assert spread >= 0.5, sym
        assert adv >= 1e9, sym


def test_small_cap_unknown_liquidity_still_conservative() -> None:
    """No-ADV-info names keep the impact-cap fallback (unchanged)."""
    out = _est(0.0)
    assert out.cost_breakdown["slippage_market_impact_bps"] == pytest.approx(75.0)
    assert out.cost_breakdown["slippage_liquidity_floor_scale"] == pytest.approx(1.0)
