"""portfolio_state pure-helper tests.

Per pivot plan §P.12.1 T1.A acceptance: extracted helpers must produce
correct values for SmartSizer at runtime.
"""
from __future__ import annotations
import pytest

from app.modules.risk.portfolio_state import (
    compute_book_correlation,
    compute_dd_from_peak,
    realized_vol_annualized,
)


# ───────────────────────── drawdown ─────────────────────────


def test_dd_from_peak_zero_when_curve_at_high():
    assert compute_dd_from_peak([100, 105, 110, 115]) == 0.0


def test_dd_from_peak_returns_positive_fraction():
    # Peak 120, current 100 → dd = (120-100)/120 = 0.1666...
    assert compute_dd_from_peak([100, 120, 110, 100]) == pytest.approx(
        20 / 120, abs=1e-6
    )


def test_dd_from_peak_handles_empty_curve():
    assert compute_dd_from_peak([]) == 0.0


def test_dd_from_peak_handles_single_point():
    assert compute_dd_from_peak([100]) == 0.0


def test_dd_from_peak_clamps_negative_peak():
    """All-zero / negative peak → 0.0 (no division by ≤ 0)."""
    assert compute_dd_from_peak([0, 0, 0]) == 0.0


# ───────────────────────── correlation ─────────────────────────


def test_book_correlation_zero_when_book_empty():
    assert compute_book_correlation(
        candidate_closes=[100, 101, 102, 103],
        book_closes={},
    ) == 0.0


def test_book_correlation_perfect_positive_when_identical():
    closes = [100, 102, 104, 106, 108]
    corr = compute_book_correlation(
        candidate_closes=closes,
        book_closes={"X": closes},
    )
    assert corr == pytest.approx(1.0, abs=1e-6)


def test_book_correlation_picks_max_pair():
    """Returns the maximum absolute correlation across the book."""
    cand = [100, 101, 102, 103, 104]  # monotonic up
    weak_neg = [100, 99, 98, 97, 96]  # monotonic down → corr ≈ -1
    noisy = [100, 101, 100, 101, 100]  # zig-zag → corr ≈ 0
    corr = compute_book_correlation(
        candidate_closes=cand,
        book_closes={"NEG": weak_neg, "NOISY": noisy},
    )
    # |corr(cand, weak_neg)| ≈ 1.0 (not exactly 1 because returns aren't
    # perfectly anti-symmetric in pct-change space), beats |corr(cand, noisy)|.
    assert corr == pytest.approx(1.0, abs=0.005)


def test_book_correlation_zero_for_constant_series():
    cand = [100, 101, 102]
    flat = [50, 50, 50]
    corr = compute_book_correlation(
        candidate_closes=cand,
        book_closes={"FLAT": flat},
    )
    assert corr == 0.0


def test_book_correlation_short_series_returns_zero():
    assert compute_book_correlation(
        candidate_closes=[100],  # not enough returns
        book_closes={"X": [100, 101, 102, 103]},
    ) == 0.0


# ───────────────────────── realized vol ─────────────────────────


def test_realized_vol_zero_for_constant_series():
    assert realized_vol_annualized([100, 100, 100, 100]) == 0.0


def test_realized_vol_increases_with_volatility():
    calm = [100 + 0.01 * i for i in range(20)]
    wild = [100 * (1 + 0.05 * (-1) ** i) for i in range(20)]
    assert realized_vol_annualized(wild) > realized_vol_annualized(calm)


def test_realized_vol_zero_when_too_few_points():
    assert realized_vol_annualized([100]) == 0.0
    assert realized_vol_annualized([]) == 0.0


def test_realized_vol_scales_with_sqrt_252_and_bars_per_day():
    """A series with constant 1% step changes has stdev ~1% per bar.
    Annualized = 0.01 × sqrt(78 × 252) ≈ 1.40."""
    closes = [100.0]
    for i in range(40):
        closes.append(closes[-1] * (1.01 if i % 2 == 0 else 1 / 1.01))
    vol = realized_vol_annualized(closes)
    # Each return ≈ ±1%; pstdev ≈ 0.01; annualized ≈ 0.01 × sqrt(78*252) ≈ 1.40
    assert 1.2 <= vol <= 1.6
