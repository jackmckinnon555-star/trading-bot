"""Unit tests for app.modules.risk.entry_gates.

Covers every branch of `evaluate_entry_gates` (all 10 gates, each passing and
each blocking with the exact reason string the code emits) plus the three
helpers `is_within_earnings_window`, `starting_equity_floor`, and
`correlation_proxy` across their edge cases.

All assertions track the CURRENT behavior of the module — including its
boundary (strict `<` / `>` / `>=`) semantics.
"""
from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import pytest

from app.modules.risk.config import (
    COOLDOWN_SECONDS,
    CORRELATION_CAP,
    DAILY_LOSS_PCT,
    EARNINGS_WINDOW_HOURS,
    MAX_CONCURRENT_POSITIONS,
    MAX_PER_SECTOR,
    MAX_SPREAD_BPS,
)
from app.modules.risk.entry_gates import (
    EntryGateInputs,
    EntryGateResult,
    correlation_proxy,
    evaluate_entry_gates,
    is_within_earnings_window,
    starting_equity_floor,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def make_inputs(**overrides) -> EntryGateInputs:
    """An all-gates-pass baseline; override individual fields per test."""
    base = dict(
        symbol="AAPL",
        sector="TECH",
        score=2.0,
        min_score_required=1.5,
        has_existing_open=False,
        seconds_since_last_attempt=600.0,
        open_position_count=0,
        sector_open_position_count=0,
        max_correlation_with_book=0.10,
        starting_equity=100_000.0,
        realized_pnl_today=0.0,
        unrealized_pnl_today=0.0,
        bracket_distance_dollars=0.50,
        quote_spread_bps=3.0,
        earnings_within_window_h=None,
    )
    base.update(overrides)
    return EntryGateInputs(**base)


# ---------------------------------------------------------------------------
# Baseline: everything passes
# ---------------------------------------------------------------------------
def test_all_gates_pass_returns_clean_result() -> None:
    result = evaluate_entry_gates(make_inputs())
    assert isinstance(result, EntryGateResult)
    assert result.passed is True
    assert result.failed == []
    assert result.primary_reason is None


# ---------------------------------------------------------------------------
# Gate 1: score threshold
# ---------------------------------------------------------------------------
def test_score_below_min_blocks() -> None:
    result = evaluate_entry_gates(make_inputs(score=1.40, min_score_required=1.50))
    assert result.passed is False
    assert result.failed == ["score_below_min(1.40<1.50)"]
    assert result.primary_reason == "score_below_min(1.40<1.50)"


def test_score_equal_to_min_passes() -> None:
    # Comparison is strict `<`, so equality is allowed through.
    result = evaluate_entry_gates(make_inputs(score=1.50, min_score_required=1.50))
    assert result.passed is True
    assert result.failed == []


def test_score_above_min_passes() -> None:
    result = evaluate_entry_gates(make_inputs(score=3.0, min_score_required=1.5))
    assert result.passed is True


# ---------------------------------------------------------------------------
# Gate 2: existing open position
# ---------------------------------------------------------------------------
def test_existing_open_position_blocks() -> None:
    result = evaluate_entry_gates(make_inputs(has_existing_open=True))
    assert result.passed is False
    assert result.failed == ["existing_open_position"]
    assert result.primary_reason == "existing_open_position"


def test_no_existing_open_passes() -> None:
    result = evaluate_entry_gates(make_inputs(has_existing_open=False))
    assert result.passed is True


# ---------------------------------------------------------------------------
# Gate 3: cooldown
# ---------------------------------------------------------------------------
def test_cooldown_not_elapsed_blocks() -> None:
    result = evaluate_entry_gates(make_inputs(seconds_since_last_attempt=299.0))
    assert result.passed is False
    assert result.failed == [f"cooldown(299s<{COOLDOWN_SECONDS}s)"]
    assert result.primary_reason == f"cooldown(299s<{COOLDOWN_SECONDS}s)"


def test_cooldown_exactly_elapsed_passes() -> None:
    # Strict `<`: exactly COOLDOWN_SECONDS is allowed.
    result = evaluate_entry_gates(
        make_inputs(seconds_since_last_attempt=float(COOLDOWN_SECONDS))
    )
    assert result.passed is True


def test_cooldown_well_past_passes() -> None:
    result = evaluate_entry_gates(make_inputs(seconds_since_last_attempt=10_000.0))
    assert result.passed is True


# ---------------------------------------------------------------------------
# Gate 4: concurrency cap
# ---------------------------------------------------------------------------
def test_concurrency_cap_blocks_at_limit() -> None:
    result = evaluate_entry_gates(
        make_inputs(open_position_count=MAX_CONCURRENT_POSITIONS)
    )
    assert result.passed is False
    assert result.failed == [
        f"concurrency_cap({MAX_CONCURRENT_POSITIONS}>={MAX_CONCURRENT_POSITIONS})"
    ]


def test_concurrency_cap_blocks_above_limit() -> None:
    result = evaluate_entry_gates(
        make_inputs(open_position_count=MAX_CONCURRENT_POSITIONS + 2)
    )
    assert result.passed is False
    assert result.failed == [
        f"concurrency_cap({MAX_CONCURRENT_POSITIONS + 2}>={MAX_CONCURRENT_POSITIONS})"
    ]


def test_concurrency_below_limit_passes() -> None:
    result = evaluate_entry_gates(
        make_inputs(open_position_count=MAX_CONCURRENT_POSITIONS - 1)
    )
    assert result.passed is True


# ---------------------------------------------------------------------------
# Gate 5: sector cap (reason string embeds the sector name)
# ---------------------------------------------------------------------------
def test_sector_cap_blocks_at_limit() -> None:
    result = evaluate_entry_gates(
        make_inputs(sector="HEALTH", sector_open_position_count=MAX_PER_SECTOR)
    )
    assert result.passed is False
    assert result.failed == [
        f"sector_cap_HEALTH({MAX_PER_SECTOR}>={MAX_PER_SECTOR})"
    ]
    assert result.primary_reason == f"sector_cap_HEALTH({MAX_PER_SECTOR}>={MAX_PER_SECTOR})"


def test_sector_below_limit_passes() -> None:
    result = evaluate_entry_gates(
        make_inputs(sector_open_position_count=MAX_PER_SECTOR - 1)
    )
    assert result.passed is True


# ---------------------------------------------------------------------------
# Gate 6: correlation cap
# ---------------------------------------------------------------------------
def test_correlation_cap_blocks_when_above() -> None:
    result = evaluate_entry_gates(make_inputs(max_correlation_with_book=0.90))
    assert result.passed is False
    assert result.failed == [f"correlation_cap(0.90>{CORRELATION_CAP:.2f})"]


def test_correlation_equal_to_cap_passes() -> None:
    # Strict `>`: a correlation exactly at the cap is allowed.
    result = evaluate_entry_gates(make_inputs(max_correlation_with_book=CORRELATION_CAP))
    assert result.passed is True


def test_correlation_below_cap_passes() -> None:
    result = evaluate_entry_gates(make_inputs(max_correlation_with_book=0.20))
    assert result.passed is True


# ---------------------------------------------------------------------------
# Gate 7: daily loss cap
# ---------------------------------------------------------------------------
def test_daily_loss_cap_blocks_at_threshold() -> None:
    # -5000 / 100000 = 0.05 == DAILY_LOSS_PCT, comparison is `>=` so it blocks.
    result = evaluate_entry_gates(make_inputs(realized_pnl_today=-5_000.0))
    assert result.passed is False
    assert result.failed == [f"daily_loss_cap(5.00%>={DAILY_LOSS_PCT:.0%})"]
    assert result.primary_reason == f"daily_loss_cap(5.00%>={DAILY_LOSS_PCT:.0%})"


def test_daily_loss_cap_combines_realized_and_unrealized() -> None:
    # -2000 realized + -3000 unrealized = -5000 -> 5% loss.
    result = evaluate_entry_gates(
        make_inputs(realized_pnl_today=-2_000.0, unrealized_pnl_today=-3_000.0)
    )
    assert result.passed is False
    assert result.failed == [f"daily_loss_cap(5.00%>={DAILY_LOSS_PCT:.0%})"]


def test_daily_loss_just_under_threshold_passes() -> None:
    result = evaluate_entry_gates(make_inputs(realized_pnl_today=-4_999.0))
    assert result.passed is True


def test_daily_loss_gate_skipped_when_equity_zero() -> None:
    # starting_equity must be > 0 for the gate to evaluate; otherwise skipped.
    result = evaluate_entry_gates(
        make_inputs(starting_equity=0.0, realized_pnl_today=-50_000.0)
    )
    assert result.passed is True
    assert result.failed == []


def test_daily_loss_gate_skipped_when_equity_negative() -> None:
    result = evaluate_entry_gates(
        make_inputs(starting_equity=-100.0, realized_pnl_today=-99_999.0)
    )
    assert result.passed is True
    assert result.failed == []


def test_daily_gain_does_not_block() -> None:
    # A profitable day yields a negative loss_frac, well below the cap.
    result = evaluate_entry_gates(
        make_inputs(realized_pnl_today=5_000.0, unrealized_pnl_today=2_000.0)
    )
    assert result.passed is True


# ---------------------------------------------------------------------------
# Gate 8: bracket sanity (stop distance)
# ---------------------------------------------------------------------------
def test_bracket_too_close_blocks() -> None:
    result = evaluate_entry_gates(make_inputs(bracket_distance_dollars=0.005))
    assert result.passed is False
    assert result.failed == ["stop_too_close($0.0050)"]
    assert result.primary_reason == "stop_too_close($0.0050)"


def test_bracket_exactly_one_cent_passes() -> None:
    # Strict `<` against 0.01, so exactly 0.01 is allowed.
    result = evaluate_entry_gates(make_inputs(bracket_distance_dollars=0.01))
    assert result.passed is True


def test_bracket_wide_passes() -> None:
    result = evaluate_entry_gates(make_inputs(bracket_distance_dollars=1.25))
    assert result.passed is True


# ---------------------------------------------------------------------------
# Gate 9: spread cap
# ---------------------------------------------------------------------------
def test_spread_wide_blocks() -> None:
    result = evaluate_entry_gates(make_inputs(quote_spread_bps=12.0))
    assert result.passed is False
    assert result.failed == [f"spread_wide(12.0bps>{MAX_SPREAD_BPS:.0f}bps)"]


def test_spread_equal_to_cap_passes() -> None:
    # Strict `>`: a spread exactly at the cap is allowed.
    result = evaluate_entry_gates(make_inputs(quote_spread_bps=MAX_SPREAD_BPS))
    assert result.passed is True


def test_spread_none_skips_gate() -> None:
    result = evaluate_entry_gates(make_inputs(quote_spread_bps=None))
    assert result.passed is True
    assert result.failed == []


# ---------------------------------------------------------------------------
# Gate 10: earnings window
# ---------------------------------------------------------------------------
def test_earnings_within_window_blocks_future() -> None:
    result = evaluate_entry_gates(make_inputs(earnings_within_window_h=10.0))
    assert result.passed is False
    assert result.failed == [f"earnings_window(10.0h<={EARNINGS_WINDOW_HOURS}h)"]


def test_earnings_within_window_blocks_past_negative_hours() -> None:
    # abs() is applied, so a negative (past) value within the window also blocks.
    result = evaluate_entry_gates(make_inputs(earnings_within_window_h=-10.0))
    assert result.passed is False
    assert result.failed == [f"earnings_window(-10.0h<={EARNINGS_WINDOW_HOURS}h)"]


def test_earnings_exactly_at_window_edge_blocks() -> None:
    # Comparison is `<=`, so exactly the window boundary still blocks.
    result = evaluate_entry_gates(
        make_inputs(earnings_within_window_h=float(EARNINGS_WINDOW_HOURS))
    )
    assert result.passed is False
    assert result.failed == [
        f"earnings_window({EARNINGS_WINDOW_HOURS}.0h<={EARNINGS_WINDOW_HOURS}h)"
    ]


def test_earnings_outside_window_passes() -> None:
    result = evaluate_entry_gates(
        make_inputs(earnings_within_window_h=EARNINGS_WINDOW_HOURS + 1.0)
    )
    assert result.passed is True


def test_earnings_none_skips_gate() -> None:
    result = evaluate_entry_gates(make_inputs(earnings_within_window_h=None))
    assert result.passed is True
    assert result.failed == []


# ---------------------------------------------------------------------------
# Multi-gate failures: ordering & primary_reason
# ---------------------------------------------------------------------------
def test_multiple_gates_fail_primary_is_first_in_gate_order() -> None:
    result = evaluate_entry_gates(
        make_inputs(
            score=1.0,
            has_existing_open=True,
            open_position_count=MAX_CONCURRENT_POSITIONS,
        )
    )
    assert result.passed is False
    # Gate order is: score (1), existing_open (2), ... concurrency (4).
    assert result.failed == [
        "score_below_min(1.00<1.50)",
        "existing_open_position",
        f"concurrency_cap({MAX_CONCURRENT_POSITIONS}>={MAX_CONCURRENT_POSITIONS})",
    ]
    assert result.primary_reason == "score_below_min(1.00<1.50)"


def test_primary_reason_falls_to_second_gate_when_first_passes() -> None:
    result = evaluate_entry_gates(
        make_inputs(has_existing_open=True, seconds_since_last_attempt=10.0)
    )
    assert result.passed is False
    assert result.primary_reason == "existing_open_position"
    assert result.failed == [
        "existing_open_position",
        f"cooldown(10s<{COOLDOWN_SECONDS}s)",
    ]


def test_all_gates_fail_collects_every_reason() -> None:
    result = evaluate_entry_gates(
        make_inputs(
            score=0.5,
            min_score_required=1.5,
            has_existing_open=True,
            seconds_since_last_attempt=0.0,
            open_position_count=MAX_CONCURRENT_POSITIONS,
            sector="ENERGY",
            sector_open_position_count=MAX_PER_SECTOR,
            max_correlation_with_book=0.99,
            realized_pnl_today=-50_000.0,
            bracket_distance_dollars=0.0,
            quote_spread_bps=50.0,
            earnings_within_window_h=1.0,
        )
    )
    assert result.passed is False
    # Every one of the 10 gates should have a reason, in gate order.
    assert result.failed == [
        "score_below_min(0.50<1.50)",
        "existing_open_position",
        f"cooldown(0s<{COOLDOWN_SECONDS}s)",
        f"concurrency_cap({MAX_CONCURRENT_POSITIONS}>={MAX_CONCURRENT_POSITIONS})",
        f"sector_cap_ENERGY({MAX_PER_SECTOR}>={MAX_PER_SECTOR})",
        f"correlation_cap(0.99>{CORRELATION_CAP:.2f})",
        f"daily_loss_cap(50.00%>={DAILY_LOSS_PCT:.0%})",
        "stop_too_close($0.0000)",
        f"spread_wide(50.0bps>{MAX_SPREAD_BPS:.0f}bps)",
        f"earnings_window(1.0h<={EARNINGS_WINDOW_HOURS}h)",
    ]
    assert result.primary_reason == "score_below_min(0.50<1.50)"
    assert len(result.failed) == 10


# ---------------------------------------------------------------------------
# Helper: is_within_earnings_window
# ---------------------------------------------------------------------------
def test_is_within_earnings_window_none_returns_false() -> None:
    assert is_within_earnings_window(earnings_at=None) is False


def test_is_within_earnings_window_future_within_default() -> None:
    now = datetime(2026, 6, 30, 12, 0, 0, tzinfo=UTC)
    earnings = now + timedelta(hours=10)
    assert is_within_earnings_window(earnings_at=earnings, now=now) is True


def test_is_within_earnings_window_past_within_default() -> None:
    # abs() is applied, so an event 10h in the past is still "within".
    now = datetime(2026, 6, 30, 12, 0, 0, tzinfo=UTC)
    earnings = now - timedelta(hours=10)
    assert is_within_earnings_window(earnings_at=earnings, now=now) is True


def test_is_within_earnings_window_outside_default() -> None:
    now = datetime(2026, 6, 30, 12, 0, 0, tzinfo=UTC)
    earnings = now + timedelta(hours=48)
    assert is_within_earnings_window(earnings_at=earnings, now=now) is False


def test_is_within_earnings_window_exactly_at_edge_is_within() -> None:
    # `<=` comparison: exactly window_hours away is within.
    now = datetime(2026, 6, 30, 12, 0, 0, tzinfo=UTC)
    earnings = now + timedelta(hours=EARNINGS_WINDOW_HOURS)
    assert is_within_earnings_window(earnings_at=earnings, now=now) is True


def test_is_within_earnings_window_custom_window_excludes() -> None:
    now = datetime(2026, 6, 30, 12, 0, 0, tzinfo=UTC)
    earnings = now + timedelta(hours=5)
    assert is_within_earnings_window(earnings_at=earnings, now=now, window_hours=4) is False


def test_is_within_earnings_window_custom_window_includes() -> None:
    now = datetime(2026, 6, 30, 12, 0, 0, tzinfo=UTC)
    earnings = now + timedelta(hours=5)
    assert is_within_earnings_window(earnings_at=earnings, now=now, window_hours=6) is True


def test_is_within_earnings_window_defaults_now_to_utc_now() -> None:
    # When `now` is omitted it uses datetime.now(UTC); an event ~1h out is within.
    near = datetime.now(UTC) + timedelta(hours=1)
    assert is_within_earnings_window(earnings_at=near) is True
    far = datetime.now(UTC) + timedelta(hours=72)
    assert is_within_earnings_window(earnings_at=far) is False


# ---------------------------------------------------------------------------
# Helper: starting_equity_floor
# ---------------------------------------------------------------------------
def test_starting_equity_floor_default_pct() -> None:
    assert starting_equity_floor(100_000.0) == pytest.approx(100_000.0 * (1.0 - DAILY_LOSS_PCT))
    assert starting_equity_floor(100_000.0) == pytest.approx(95_000.0)


def test_starting_equity_floor_custom_pct() -> None:
    assert starting_equity_floor(100_000.0, 0.10) == pytest.approx(90_000.0)


def test_starting_equity_floor_zero_equity() -> None:
    assert starting_equity_floor(0.0) == pytest.approx(0.0)


def test_starting_equity_floor_full_loss_pct() -> None:
    # A 100% loss pct floors equity at zero.
    assert starting_equity_floor(50_000.0, 1.0) == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# Helper: correlation_proxy
# ---------------------------------------------------------------------------
def test_correlation_proxy_too_few_points_returns_zero() -> None:
    # n < 5 short-circuits to 0.0.
    assert correlation_proxy([1.0, 2.0, 3.0], [1.0, 2.0, 3.0]) == 0.0
    assert correlation_proxy([1.0, 2.0, 3.0, 4.0], [4.0, 3.0, 2.0, 1.0]) == 0.0


def test_correlation_proxy_empty_lists_returns_zero() -> None:
    assert correlation_proxy([], []) == 0.0


def test_correlation_proxy_perfect_positive() -> None:
    rho = correlation_proxy([1.0, 2.0, 3.0, 4.0, 5.0], [1.0, 2.0, 3.0, 4.0, 5.0])
    assert rho == pytest.approx(1.0, abs=1e-9)


def test_correlation_proxy_perfect_negative() -> None:
    rho = correlation_proxy([1.0, 2.0, 3.0, 4.0, 5.0], [5.0, 4.0, 3.0, 2.0, 1.0])
    assert rho == pytest.approx(-1.0, abs=1e-9)


def test_correlation_proxy_constant_series_returns_zero() -> None:
    # var_a == 0 -> returns 0.0 (avoids division by zero).
    assert correlation_proxy([2.0, 2.0, 2.0, 2.0, 2.0], [1.0, 2.0, 3.0, 4.0, 5.0]) == 0.0
    assert correlation_proxy([1.0, 2.0, 3.0, 4.0, 5.0], [7.0, 7.0, 7.0, 7.0, 7.0]) == 0.0


def test_correlation_proxy_mixed_known_value() -> None:
    a = [0.1, -0.2, 0.3, 0.05, -0.1, 0.2]
    b = [0.2, 0.1, -0.3, 0.4, -0.05, 0.15]
    assert correlation_proxy(a, b) == pytest.approx(-0.29059707503679416, abs=1e-9)


def test_correlation_proxy_uses_trailing_tail_for_unequal_lengths() -> None:
    # n = min(7, 5) = 5; both series' last 5 elements are identical -> +1.0.
    a = [9.9, 9.9, 1.0, 2.0, 3.0, 4.0, 5.0]
    b = [1.0, 2.0, 3.0, 4.0, 5.0]
    assert correlation_proxy(a, b) == pytest.approx(1.0, abs=1e-9)


def test_correlation_proxy_result_is_clipped_to_unit_range() -> None:
    rho = correlation_proxy([1.0, 2.0, 3.0, 4.0, 5.0, 6.0], [2.0, 4.0, 6.0, 8.0, 10.0, 12.0])
    assert -1.0 <= rho <= 1.0
    assert not math.isnan(rho)
