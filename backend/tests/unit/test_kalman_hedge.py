"""Kalman hedge filter tests (P.E.2)."""
from __future__ import annotations
import random

import pytest

from app.modules.signals.factors.kalman_hedge import KalmanHedge


# ─────────────────────────── bootstrap ───────────────────────────


def test_bootstrap_recovers_ols_beta():
    """Synthetic data with β=0.7 + noise → bootstrap recovers ~0.7."""
    rng = random.Random(11)
    x = [100.0 + i + rng.gauss(0, 0.5) for i in range(60)]
    y = [0.7 * xi + rng.gauss(0, 0.2) for xi in x]
    kf = KalmanHedge.bootstrap_from_ols(y, x)
    assert kf.beta == pytest.approx(0.7, abs=0.05)
    assert kf.n_seen == 60


def test_bootstrap_short_history_uses_default():
    kf = KalmanHedge.bootstrap_from_ols([1.0, 2.0], [1.0, 2.0])
    assert kf.beta == 1.0
    assert kf.alpha == 0.0


# ─────────────────────────── update ───────────────────────────


def test_update_drift_tracking():
    """Generate y where β changes from 0.7 to 1.2 mid-stream — Kalman
    should track the new β within ~50 ticks."""
    rng = random.Random(5)
    x_hist = [100.0 + i + rng.gauss(0, 0.5) for i in range(60)]
    y_hist = [0.7 * xi + rng.gauss(0, 0.2) for xi in x_hist]
    kf = KalmanHedge.bootstrap_from_ols(
        y_hist, x_hist, Q=1e-3,  # higher Q → faster tracking
    )
    # Now feed a regime where β=1.2.
    for i in range(200):
        new_x = x_hist[-1] + i + rng.gauss(0, 0.5)
        new_y = 1.2 * new_x + rng.gauss(0, 0.2)
        x_hist.append(new_x)
        y_hist.append(new_y)
        kf.update(new_y, new_x)

    # After 200 ticks at β=1.2, Kalman should be much closer to 1.2 than 0.7.
    assert kf.beta > 1.0, f"expected β > 1.0 after drift, got {kf.beta}"


def test_update_changes_state():
    kf = KalmanHedge(beta=1.0, P=0.1, Q=1e-4, R=1e-2)
    before = kf.beta
    kf.update(y=110.0, x=100.0)
    # State must change after an observation.
    assert kf.beta != before
    assert kf.n_seen == 1


# ─────────────────────────── spread + zscore ───────────────────────────


def test_spread_zero_at_perfect_fit():
    x = [100.0 + i for i in range(50)]
    y = [0.5 * xi for xi in x]
    kf = KalmanHedge.bootstrap_from_ols(y, x)
    # Perfect linear relation → spread ≈ 0.
    s = kf.spread(y[-1], x[-1])
    assert abs(s) < 0.5


def test_zscore_zero_when_no_variance():
    kf = KalmanHedge(beta=1.0, P=0.1, Q=1e-4, R=1e-2,
                     spread_mean=0.0, spread_var=0.0, n_seen=0)
    assert kf.zscore(0.5) == 0.0


def test_zscore_positive_for_positive_excursion():
    rng = random.Random(31)
    x = [100.0 + i + rng.gauss(0, 0.5) for i in range(60)]
    y = [0.7 * xi + rng.gauss(0, 0.2) for xi in x]
    kf = KalmanHedge.bootstrap_from_ols(y, x)
    # Large positive spread → positive z.
    z = kf.zscore(spread=kf.spread_mean + 3 * (kf.spread_var ** 0.5))
    assert z > 2.5


# ─────────────────────────── snapshot ───────────────────────────


def test_snapshot_keys():
    kf = KalmanHedge(beta=1.0)
    snap = kf.snapshot()
    for key in ("beta", "alpha", "P", "spread_mean", "spread_stdev", "n_seen"):
        assert key in snap
