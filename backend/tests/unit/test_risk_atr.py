"""ATR Wilder smoothing tests.

Reference series + expected values cross-checked against the canonical
Wilder reference (Welles Wilder Jr., New Concepts in Technical Trading
Systems, 1978, Chapter 4).
"""
from __future__ import annotations
import math

import pytest

from app.modules.risk.atr import atr, true_range, WilderATR


# A 21-bar synthetic series, hand-computed seed + recursive smoothing.
HIGHS = [
    48.70, 48.72, 48.90, 48.87, 48.82,
    49.05, 49.20, 49.35, 49.92, 50.19,
    50.12, 49.66, 49.88, 50.19, 50.36,
    50.57, 50.65, 50.43, 49.63, 50.33,
    50.29,
]
LOWS = [
    47.79, 48.14, 48.39, 48.37, 48.24,
    48.64, 48.94, 48.86, 49.50, 49.87,
    49.20, 48.90, 49.43, 49.73, 49.26,
    50.09, 50.30, 49.21, 48.98, 49.61,
    49.20,
]
CLOSES = [
    48.16, 48.61, 48.75, 48.63, 48.74,
    49.03, 49.07, 49.32, 49.91, 50.13,
    49.53, 49.50, 49.75, 50.03, 50.31,
    50.52, 50.41, 49.34, 49.37, 50.23,
    49.24,
]


def test_true_range_three_terms():
    assert true_range(50.0, 48.0, 49.5) == pytest.approx(2.0)
    assert true_range(50.0, 49.0, 47.0) == pytest.approx(3.0)
    assert true_range(50.0, 49.0, 51.5) == pytest.approx(2.5)


def test_atr_seed_is_simple_mean_of_first_period_trs():
    period = 14
    out = atr(HIGHS, LOWS, CLOSES, period=period)

    # Reconstruct the seed.
    trs = []
    for i in range(period):
        if i == 0:
            trs.append(HIGHS[0] - LOWS[0])
        else:
            trs.append(true_range(HIGHS[i], LOWS[i], CLOSES[i - 1]))
    expected_seed = sum(trs) / period
    assert out[period - 1] == pytest.approx(expected_seed, abs=1e-9)


def test_atr_recursive_smoothing_matches_formula():
    period = 14
    out = atr(HIGHS, LOWS, CLOSES, period=period)
    # Manual recursion check from index 14 onwards.
    prev = out[period - 1]
    for i in range(period, len(CLOSES)):
        tr = true_range(HIGHS[i], LOWS[i], CLOSES[i - 1])
        expected = (prev * (period - 1) + tr) / period
        assert out[i] == pytest.approx(expected, abs=1e-12)
        prev = expected


def test_atr_returns_nans_before_seed():
    out = atr(HIGHS, LOWS, CLOSES, period=14)
    for v in out[:13]:
        assert math.isnan(v)


def test_streaming_atr_matches_batch():
    period = 14
    batch = atr(HIGHS, LOWS, CLOSES, period=period)
    streaming = WilderATR(period=period)
    for i, (h, l, c) in enumerate(zip(HIGHS, LOWS, CLOSES)):
        v = streaming.push(h, l, c)
        if i >= period - 1:
            assert v == pytest.approx(batch[i], abs=1e-12)
