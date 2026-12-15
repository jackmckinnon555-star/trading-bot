"""Unit tests for app.modules.risk.guardrails.apply_guardrails.

Covers the per-tier hard cap/floor + bracket clipping logic that the
P.58 bracket-rejection bug hid in. Every assertion mirrors the ACTUAL
current behavior of the module (verified by execution), not hypothetical
behavior.

Tier breakpoints (classify_price_tier): <$25 = CHEAP, <$100 = MID, else EXPENSIVE.
Per-tier guardrails (GUARDRAILS):
  CHEAP     stop_pct=-0.025 target_pct=+0.040 hold=45*60=2700
  MID       stop_pct=-0.025 target_pct=+0.030 hold=60*60=3600
  EXPENSIVE stop_pct=-0.010 target_pct=+0.035 hold=70*60=4200
"""
from __future__ import annotations

import pytest

from app.modules.risk.config import GUARDRAILS, classify_price_tier
from app.modules.risk.guardrails import GuardedLevels, apply_guardrails


# ---------------------------------------------------------------------------
# GuardedLevels dataclass shape
# ---------------------------------------------------------------------------
def test_returns_guarded_levels_with_expected_fields():
    result = apply_guardrails(
        side="BUY",
        entry_price=50.0,
        proposed_stop=49.0,
        proposed_target=51.0,
        proposed_hold_s=100,
    )
    assert isinstance(result, GuardedLevels)
    assert isinstance(result.stop_price, float)
    assert isinstance(result.target_price, float)
    assert isinstance(result.max_hold_seconds, int)
    assert isinstance(result.binding, list)


# ---------------------------------------------------------------------------
# BUY side: stop < entry < target ordering, both caps binding
# ---------------------------------------------------------------------------
def test_buy_wide_bracket_clips_both_to_guards_mid_tier():
    # entry 50 -> MID. guard_stop=50*(1-0.025)=48.75, guard_target=50*(1+0.030)=51.5
    # proposed stop (47) is below guard -> raised to 48.75 (tightened up)
    # proposed target (53) is above guard -> lowered to 51.5 (capped down)
    result = apply_guardrails(
        side="BUY",
        entry_price=50.0,
        proposed_stop=47.0,
        proposed_target=53.0,
        proposed_hold_s=9999,
    )
    assert result.stop_price == 48.75
    assert result.target_price == 51.5
    # canonical BUY ordering: stop < entry < target
    assert result.stop_price < 50.0 < result.target_price
    assert result.max_hold_seconds == 3600
    assert result.binding == ["MID_STOP_CAP", "MID_TARGET_CAP", "MID_HOLD_CAP"]


def test_buy_tight_bracket_no_clipping():
    # proposed stop (49.5) is tighter (closer to entry / above guard 48.75) -> kept
    # proposed target (50.5) is below guard 51.5 -> kept
    # hold 100 under cap -> kept
    result = apply_guardrails(
        side="BUY",
        entry_price=50.0,
        proposed_stop=49.5,
        proposed_target=50.5,
        proposed_hold_s=100,
    )
    assert result.stop_price == 49.5
    assert result.target_price == 50.5
    assert result.max_hold_seconds == 100
    assert result.binding == []


def test_buy_only_stop_clips():
    # stop 40 -> raised to guard 48.75 (binding); target 50.5 below guard -> kept
    result = apply_guardrails(
        side="BUY",
        entry_price=50.0,
        proposed_stop=40.0,
        proposed_target=50.5,
        proposed_hold_s=100,
    )
    assert result.stop_price == 48.75
    assert result.target_price == 50.5
    assert result.binding == ["MID_STOP_CAP"]


def test_buy_only_target_clips():
    # stop 49.9 above guard 48.75 -> kept; target 99 capped to guard 51.5 (binding)
    result = apply_guardrails(
        side="BUY",
        entry_price=50.0,
        proposed_stop=49.9,
        proposed_target=99.0,
        proposed_hold_s=100,
    )
    assert result.stop_price == 49.9
    assert result.target_price == 51.5
    assert result.binding == ["MID_TARGET_CAP"]


def test_buy_proposed_exactly_at_guard_no_binding():
    # proposed values exactly equal to the guard levels -> clipped == proposed,
    # so no binding entry is recorded (max/min return the equal value).
    result = apply_guardrails(
        side="BUY",
        entry_price=50.0,
        proposed_stop=48.75,
        proposed_target=51.5,
        proposed_hold_s=3600,
    )
    assert result.stop_price == 48.75
    assert result.target_price == 51.5
    assert result.max_hold_seconds == 3600
    assert result.binding == []


# ---------------------------------------------------------------------------
# SELL side: target < entry < stop ordering, both caps binding
# ---------------------------------------------------------------------------
def test_sell_wide_bracket_clips_both_to_guards_mid_tier():
    # SELL MID: guard_stop=50*(1-(-0.025))=51.25, guard_target=50*(1-0.030)=48.5
    # proposed stop (53) above guard -> lowered to 51.25 (tightened down)
    # proposed target (47) below guard -> raised to 48.5 (capped up)
    result = apply_guardrails(
        side="SELL",
        entry_price=50.0,
        proposed_stop=53.0,
        proposed_target=47.0,
        proposed_hold_s=9999,
    )
    assert result.stop_price == 51.25
    assert result.target_price == 48.5
    # canonical SELL ordering: target < entry < stop
    assert result.target_price < 50.0 < result.stop_price
    assert result.max_hold_seconds == 3600
    assert result.binding == ["MID_STOP_CAP", "MID_TARGET_CAP", "MID_HOLD_CAP"]


def test_sell_tight_bracket_no_clipping():
    # stop 50.5 below guard 51.25 -> kept; target 49.5 above guard 48.5 -> kept
    result = apply_guardrails(
        side="SELL",
        entry_price=50.0,
        proposed_stop=50.5,
        proposed_target=49.5,
        proposed_hold_s=100,
    )
    assert result.stop_price == 50.5
    assert result.target_price == 49.5
    assert result.max_hold_seconds == 100
    assert result.binding == []


def test_non_buy_side_string_takes_sell_branch():
    # Any side that is not exactly "BUY" falls into the else (SELL) branch.
    result = apply_guardrails(
        side="SHORT",
        entry_price=50.0,
        proposed_stop=53.0,
        proposed_target=47.0,
        proposed_hold_s=9999,
    )
    # identical to the SELL wide case
    assert result.stop_price == 51.25
    assert result.target_price == 48.5
    assert result.binding == ["MID_STOP_CAP", "MID_TARGET_CAP", "MID_HOLD_CAP"]


# ---------------------------------------------------------------------------
# Wrong-side / "irreparable" inputs: NOT repaired by the guardrails.
# The max/min only clip relative to the guard, never enforce side validity
# against entry. This documents the current (un-repaired) behavior.
# ---------------------------------------------------------------------------
def test_buy_wrong_side_inputs_pass_through_unrepaired():
    # BUY but stop ABOVE entry (55) and target BELOW entry (45) -> degenerate.
    # guard_stop=48.75: max(55, 48.75)=55 -> stop stays wrong-side.
    # guard_target=51.5: min(45, 51.5)=45 -> target stays wrong-side.
    result = apply_guardrails(
        side="BUY",
        entry_price=50.0,
        proposed_stop=55.0,
        proposed_target=45.0,
        proposed_hold_s=100,
    )
    assert result.stop_price == 55.0
    assert result.target_price == 45.0
    assert result.binding == []
    # The bracket is NOT corrected: stop ends up above target (inverted).
    assert result.stop_price > result.target_price


def test_sell_wrong_side_inputs_pass_through_unrepaired():
    # SELL but stop BELOW entry (45) and target ABOVE entry (55) -> degenerate.
    # guard_stop=51.25: min(45, 51.25)=45 -> stays wrong-side.
    # guard_target=48.5: max(55, 48.5)=55 -> stays wrong-side.
    result = apply_guardrails(
        side="SELL",
        entry_price=50.0,
        proposed_stop=45.0,
        proposed_target=55.0,
        proposed_hold_s=100,
    )
    assert result.stop_price == 45.0
    assert result.target_price == 55.0
    assert result.binding == []
    assert result.stop_price < result.target_price


def test_buy_zero_proposals_raised_to_guards():
    # Degenerate zeros: stop 0 (below guard) raised, target 0 (below guard) kept.
    # entry 50 MID: guard_stop=48.75 -> max(0, 48.75)=48.75 (binding)
    #               guard_target=51.5 -> min(0, 51.5)=0 (kept, no binding)
    result = apply_guardrails(
        side="BUY",
        entry_price=50.0,
        proposed_stop=0.0,
        proposed_target=0.0,
        proposed_hold_s=100,
    )
    assert result.stop_price == 48.75
    assert result.target_price == 0.0
    assert result.binding == ["MID_STOP_CAP"]


# ---------------------------------------------------------------------------
# Hold cap branch
# ---------------------------------------------------------------------------
def test_hold_under_cap_not_clipped():
    result = apply_guardrails(
        side="BUY",
        entry_price=50.0,
        proposed_stop=49.0,
        proposed_target=51.0,
        proposed_hold_s=100,
    )
    assert result.max_hold_seconds == 100
    assert "MID_HOLD_CAP" not in result.binding


def test_hold_equal_to_cap_not_binding():
    # clipped == proposed when exactly equal -> no HOLD_CAP binding.
    result = apply_guardrails(
        side="BUY",
        entry_price=50.0,
        proposed_stop=49.0,
        proposed_target=51.0,
        proposed_hold_s=3600,
    )
    assert result.max_hold_seconds == 3600
    assert "MID_HOLD_CAP" not in result.binding


def test_hold_over_cap_clipped_and_binding():
    result = apply_guardrails(
        side="BUY",
        entry_price=50.0,
        proposed_stop=49.0,
        proposed_target=51.0,
        proposed_hold_s=10_000,
    )
    assert result.max_hold_seconds == 3600
    assert result.binding == ["MID_HOLD_CAP"]


def test_negative_hold_passes_through_min():
    # min(-5, 3600) = -5 -> kept, no binding (current behavior, not repaired).
    result = apply_guardrails(
        side="BUY",
        entry_price=50.0,
        proposed_stop=49.0,
        proposed_target=51.0,
        proposed_hold_s=-5,
    )
    assert result.max_hold_seconds == -5
    assert result.binding == []


# ---------------------------------------------------------------------------
# Tier classification & per-tier guard values
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "price, tier",
    [
        (24.99, "CHEAP"),
        (25.0, "MID"),
        (99.99, "MID"),
        (100.0, "EXPENSIVE"),
        (10.0, "CHEAP"),
        (200.0, "EXPENSIVE"),
    ],
)
def test_classify_price_tier_breakpoints(price, tier):
    assert classify_price_tier(price) == tier


def test_cheap_tier_buy_caps():
    # entry 10 -> CHEAP. guard_stop=10*0.975=9.75, guard_target=10*1.04=10.4, hold=2700
    result = apply_guardrails(
        side="BUY",
        entry_price=10.0,
        proposed_stop=0.0,
        proposed_target=100.0,
        proposed_hold_s=999_999,
    )
    assert result.stop_price == 9.75
    assert result.target_price == 10.4
    assert result.max_hold_seconds == 2700
    assert result.binding == ["CHEAP_STOP_CAP", "CHEAP_TARGET_CAP", "CHEAP_HOLD_CAP"]


def test_expensive_tier_buy_caps():
    # entry 200 -> EXPENSIVE. guard_stop=200*0.99=198, guard_target=200*1.035=207, hold=4200
    result = apply_guardrails(
        side="BUY",
        entry_price=200.0,
        proposed_stop=0.0,
        proposed_target=10_000.0,
        proposed_hold_s=999_999,
    )
    assert result.stop_price == 198.0
    assert result.target_price == 207.0
    assert result.max_hold_seconds == 4200
    assert result.binding == [
        "EXPENSIVE_STOP_CAP",
        "EXPENSIVE_TARGET_CAP",
        "EXPENSIVE_HOLD_CAP",
    ]


def test_expensive_tier_uses_tighter_stop_pct():
    # EXPENSIVE stop_pct is -0.010 (tighter than MID's -0.025).
    # entry 200 guard_stop = 200*0.99 = 198 -> only 1% below entry.
    g = GUARDRAILS["EXPENSIVE"]
    assert g.stop_pct == -0.010
    result = apply_guardrails(
        side="BUY",
        entry_price=200.0,
        proposed_stop=190.0,
        proposed_target=205.0,
        proposed_hold_s=100,
    )
    assert result.stop_price == 198.0  # raised from 190 to the tight 198 guard
    assert "EXPENSIVE_STOP_CAP" in result.binding


# ---------------------------------------------------------------------------
# Rounding / tick behavior: outputs are round(x, 2)
# ---------------------------------------------------------------------------
def test_prices_rounded_to_two_decimals():
    # entry 33.333 -> MID. guard_stop=33.333*0.975=32.499675 -> round=32.5
    #                      guard_target=33.333*1.03=34.33299 -> round=34.33
    result = apply_guardrails(
        side="BUY",
        entry_price=33.333,
        proposed_stop=0.0,
        proposed_target=999.0,
        proposed_hold_s=100,
    )
    assert result.stop_price == 32.5
    assert result.target_price == 34.33
    assert result.binding == ["MID_STOP_CAP", "MID_TARGET_CAP"]


def test_kept_proposal_is_also_rounded():
    # A proposal that is not clipped still gets round(x, 2) applied.
    # stop 49.123456 above guard 48.75 -> kept then rounded to 49.12
    result = apply_guardrails(
        side="BUY",
        entry_price=50.0,
        proposed_stop=49.123456,
        proposed_target=50.987654,
        proposed_hold_s=100,
    )
    assert result.stop_price == 49.12
    assert result.target_price == 50.99
    assert result.binding == []


def test_hold_not_rounded_stays_int():
    result = apply_guardrails(
        side="BUY",
        entry_price=50.0,
        proposed_stop=49.0,
        proposed_target=51.0,
        proposed_hold_s=123,
    )
    assert result.max_hold_seconds == 123
    assert isinstance(result.max_hold_seconds, int)
