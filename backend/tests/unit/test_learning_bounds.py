"""Unit tests for the P.26 learning_bounds single-source-of-truth.

These tests are the safety net that prevents any tier from silently
writing a value outside its declared bound. Cover:

  * tier lookups by string + alias
  * Tier 2 band intersects absolute floor/ceiling
  * `clamp_to_tier2` actually clamps
  * `assert_tier_can_write` raises on every illegal action
  * No tier can promote to LIVE
  * Tier 1/2 cannot disable/enable; Tier 3 can disable but not enable
"""
from __future__ import annotations
import pytest

from app.modules.strategies.learning_bounds import (
    HARD,
    TIER_1,
    TIER_2,
    TIER_3,
    TIER_4,
    TUNABLE_PARAMS,
    assert_tier_can_write,
    bounds_for_tier,
    clamp_to_tier2,
    in_tier2_band,
    lookup_param,
    tier2_band,
)


# ─────────────────────────── lookups ───────────────────────────


def test_bounds_for_tier_lookup_by_alias():
    assert bounds_for_tier("TIER_1") is TIER_1
    assert bounds_for_tier("1") is TIER_1
    assert bounds_for_tier("TIER_2_PARAM_TUNING") is TIER_2
    assert bounds_for_tier("3") is TIER_3
    assert bounds_for_tier("TIER_4_META_LLM") is TIER_4


def test_bounds_for_tier_unknown_raises():
    with pytest.raises(ValueError):
        bounds_for_tier("TIER_99")


def test_lookup_param_returns_spec():
    p = lookup_param("MOMENTUM_V2", "min_score")
    assert p is not None
    assert p.default == 1.5
    assert p.band_pct == 0.20


def test_lookup_param_returns_none_for_unknown():
    assert lookup_param("MOMENTUM_V2", "totally_made_up_param") is None
    assert lookup_param("UNKNOWN_STRAT", "min_score") is None


# ─────────────────────────── tier 2 band ───────────────────────────


def test_tier2_band_centred_on_default():
    p = lookup_param("MOMENTUM_V2", "max_spread_bps")
    assert p is not None
    lo, hi = tier2_band(p)
    # P.50 — default moved 8.0 → 10.0 in lockstep with the dataclass.
    # 10.0 ± 20% = [8.0, 12.0]; absolute bounds [4.0, 15.0] → unchanged.
    assert lo == pytest.approx(8.0)
    assert hi == pytest.approx(12.0)


def test_tier2_band_intersects_absolute_floor():
    """If the absolute floor is tighter than (1-band)*default, the
    floor wins. Verified by constructing a synthetic ParamSpec."""
    from app.modules.strategies.learning_bounds import ParamSpec

    p = ParamSpec(
        strategy_id="X",
        name="y",
        default=1.0,
        band_pct=0.50,           # band wants [0.5, 1.5]
        min_value=0.8,           # but absolute floor is 0.8
        max_value=2.0,
        desc="",
    )
    lo, hi = tier2_band(p)
    assert lo == 0.8  # floor wins
    assert hi == 1.5


def test_in_tier2_band():
    p = lookup_param("MOMENTUM_V2", "min_score")
    assert p is not None
    assert in_tier2_band(p, 1.5)        # at default → in band
    assert in_tier2_band(p, 1.5 * 1.20)  # at upper edge
    assert not in_tier2_band(p, 1.5 * 1.30)  # 30% over → out of band


def test_clamp_to_tier2_clamps():
    p = lookup_param("MOMENTUM_V2", "min_score")
    assert p is not None
    # Above hi → clamped down.
    assert clamp_to_tier2(p, 999.0) == pytest.approx(1.5 * 1.20)
    # Below lo → clamped up.
    assert clamp_to_tier2(p, 0.0) == pytest.approx(1.5 * 0.80)
    # In band → unchanged.
    assert clamp_to_tier2(p, 1.5) == pytest.approx(1.5)


# ─────────────────────────── safety asserts ───────────────────────────


def test_no_tier_can_promote_to_live():
    for tier in (TIER_1, TIER_2, TIER_3, TIER_4):
        with pytest.raises(ValueError, match="cannot promote to LIVE"):
            assert_tier_can_write(tier, is_live_promotion=True)


def test_tier1_cannot_disable_or_enable():
    with pytest.raises(ValueError, match="cannot disable"):
        assert_tier_can_write(TIER_1, is_disable=True)
    with pytest.raises(ValueError, match="cannot enable"):
        assert_tier_can_write(TIER_1, is_enable=True)


def test_tier3_can_disable_not_enable():
    # Should not raise.
    assert_tier_can_write(TIER_3, is_disable=True)
    with pytest.raises(ValueError, match="cannot enable"):
        assert_tier_can_write(TIER_3, is_enable=True)


def test_tier4_can_propose_disable_and_enable():
    # Tier 4 emits HITL proposals — its bounds describe what proposals
    # it's allowed to suggest. Both should pass.
    assert_tier_can_write(TIER_4, is_disable=True)
    assert_tier_can_write(TIER_4, is_enable=True)


def test_tier1_cannot_change_strategy_params():
    p = lookup_param("MOMENTUM_V2", "min_score")
    assert p is not None
    with pytest.raises(ValueError, match="cannot change strategy params"):
        assert_tier_can_write(TIER_1, spec=p, proposed=1.5)


def test_tier2_within_band_passes():
    p = lookup_param("MOMENTUM_V2", "min_score")
    assert p is not None
    # In band — should not raise.
    assert_tier_can_write(TIER_2, spec=p, proposed=1.5 * 1.10)


def test_tier2_outside_band_raises():
    p = lookup_param("MOMENTUM_V2", "min_score")
    assert p is not None
    # +50% from default — way outside ±20% Tier-2 band.
    with pytest.raises(ValueError, match="exceeds.*max_delta|> max_delta"):
        assert_tier_can_write(TIER_2, spec=p, proposed=1.5 * 1.50)


def test_tier2_below_absolute_floor_raises():
    p = lookup_param("MOMENTUM_V2", "min_score")
    assert p is not None
    # Below absolute floor (1.0).
    with pytest.raises(ValueError, match="outside absolute"):
        assert_tier_can_write(TIER_2, spec=p, proposed=0.5)


def test_tier2_above_absolute_ceiling_raises():
    p = lookup_param("MOMENTUM_V2", "min_score")
    assert p is not None
    with pytest.raises(ValueError, match="outside absolute"):
        assert_tier_can_write(TIER_2, spec=p, proposed=10.0)


def test_tier3_sleeve_within_bound_passes():
    # ±50% sleeve change is the Tier-3 max.
    assert_tier_can_write(TIER_3, sleeve_change_pct=-0.50)


def test_tier3_sleeve_above_bound_raises():
    with pytest.raises(ValueError, match="sleeve change"):
        assert_tier_can_write(TIER_3, sleeve_change_pct=-0.80)


# ─────────────────────────── hard ceilings ───────────────────────────


def test_hard_ceilings_are_what_we_documented():
    """Pivot plan §P.26.6 lists these explicitly. If anyone changes
    them by accident, this test fails loudly."""
    assert HARD.max_per_trade_risk_pct_live == 0.01
    assert HARD.max_per_trade_risk_pct_paper == 0.01
    assert HARD.max_concurrent_positions_live == 3
    assert HARD.max_concurrent_positions_paper == 5
    assert HARD.kill_flag_overridable is False


# ─────────────────────────── registry sanity ───────────────────────────


def test_tunable_params_have_defended_defaults():
    """Every entry in TUNABLE_PARAMS must have band, floor, ceiling
    such that the band fits inside the absolute bounds."""
    for spec in TUNABLE_PARAMS:
        assert spec.band_pct > 0, f"{spec.name} has zero band"
        assert spec.min_value < spec.default < spec.max_value, (
            f"{spec.strategy_id}.{spec.name}: default {spec.default} "
            f"not strictly inside [{spec.min_value}, {spec.max_value}]"
        )
