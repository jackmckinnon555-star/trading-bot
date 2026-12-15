"""Engle-Granger cointegration tests (P.E.1)."""
from __future__ import annotations
import random

import pytest

from app.modules.signals.factors.cointegration import (
    CointResult,
    engle_granger_test,
    is_cointegrated,
)


# ─────────────────────────── well-formed inputs ───────────────────────────


def test_cointegrated_series_passes_threshold():
    """Construct y_t = 0.7 · x_t + ε_t with stationary ε.

    Engle-Granger should detect cointegration with p < 0.05.
    """
    rng = random.Random(42)
    x = [100.0]
    for _ in range(300):
        x.append(x[-1] + rng.gauss(0, 1))  # random walk
    # y mirrors x with stationary noise (cointegrated).
    y = [0.7 * xi + rng.gauss(0, 0.3) for xi in x]

    res = engle_granger_test(y, x)
    assert res.ok
    assert res.p_value < 0.05
    assert is_cointegrated(res)
    # Hedge ratio should recover ~0.7
    assert res.hedge_ratio == pytest.approx(0.7, abs=0.05)


def test_uncointegrated_series_fails_threshold():
    """Two independent random walks must not be cointegrated."""
    rng_a = random.Random(101)
    rng_b = random.Random(202)
    x = [100.0]
    y = [50.0]
    for _ in range(300):
        x.append(x[-1] + rng_a.gauss(0, 1))
        y.append(y[-1] + rng_b.gauss(0, 1))

    res = engle_granger_test(y, x)
    assert res.ok
    # Independent random walks — p-value typically high (>0.10).
    assert not is_cointegrated(res, threshold=0.05)


# ─────────────────────────── degenerate inputs ───────────────────────────


def test_short_series_returns_not_ok():
    res = engle_granger_test([1.0, 2.0, 3.0], [1.0, 2.0, 3.0])
    assert not res.ok
    assert "insufficient_obs" in (res.error or "")


def test_constant_series_returns_not_ok():
    """Variance(x) = 0 → degenerate OLS."""
    n = 60
    res = engle_granger_test([100.0] * n, [50.0] * n)
    assert not res.ok
    assert "constant_series" in (res.error or "")


def test_mismatched_lengths_truncated():
    rng = random.Random(7)
    x = [100.0 + i + rng.gauss(0, 0.5) for i in range(200)]
    y = [0.5 * xi + rng.gauss(0, 0.5) for xi in x]
    # Pass an extra-long y → function truncates to len(x).
    longer_y = y + [y[-1] + rng.gauss(0, 0.5) for _ in range(50)]
    res = engle_granger_test(longer_y, x)
    assert res.ok
    assert res.n_obs == len(x)


# ─────────────────────────── threshold + helper ───────────────────────────


def test_is_cointegrated_respects_threshold():
    fake_pass = CointResult(
        ok=True, t_stat=-3.5, p_value=0.02,
        hedge_ratio=1.0, intercept=0.0, n_obs=100,
    )
    fake_fail = CointResult(
        ok=True, t_stat=-2.0, p_value=0.20,
        hedge_ratio=1.0, intercept=0.0, n_obs=100,
    )
    assert is_cointegrated(fake_pass, threshold=0.05)
    assert not is_cointegrated(fake_fail, threshold=0.05)
    # Lower threshold → stricter test.
    assert not is_cointegrated(fake_pass, threshold=0.01)


def test_is_cointegrated_false_when_not_ok():
    bad = CointResult(
        ok=False, t_stat=0.0, p_value=0.0,
        hedge_ratio=0.0, intercept=0.0, n_obs=10,
        error="bad",
    )
    assert not is_cointegrated(bad)
