"""Analytics stats battery — input validation + edge / null fixtures (P.22)."""
from __future__ import annotations
import random

import pytest

from app.modules.analytics.stats import (
    capm_alpha,
    jarque_bera,
    ljung_box,
    pair_correlation_matrix,
    probabilistic_sharpe_ratio,
    rolling_sharpe,
    sharpe_ratio,
    stationary_bootstrap_sharpe_ci,
    wilcoxon_signed_rank,
    psr_verdict,
)


def _seeded_returns(seed: int, *, n: int, edge: float = 0.0) -> list[float]:
    rng = random.Random(seed)
    return [rng.gauss(edge, 0.01) for _ in range(n)]


# ─────────────────────────── primitives ───────────────────────────


def test_sharpe_zero_on_constant_series() -> None:
    assert sharpe_ratio([0.01] * 50) == 0.0


def test_sharpe_positive_on_edge_series() -> None:
    rets = _seeded_returns(1, n=200, edge=0.002)
    assert sharpe_ratio(rets) > 0.05


def test_psr_high_when_edge_real() -> None:
    rets = _seeded_returns(2, n=300, edge=0.003)
    psr = probabilistic_sharpe_ratio(rets)
    assert 0.9 <= psr <= 1.0


def test_psr_low_when_no_edge() -> None:
    """Random noise → PSR should NOT cross the 0.95 "real edge" threshold.

    A specific seed can land anywhere in [0, 1]; the contract we care
    about is "no random walk fakes high confidence", not a tight band.
    """
    rets = _seeded_returns(3, n=200, edge=0.0)
    psr = probabilistic_sharpe_ratio(rets)
    assert 0.0 <= psr <= 0.95


def test_psr_handles_tiny_input() -> None:
    assert probabilistic_sharpe_ratio([0.01, 0.02]) == 0.0


def test_stationary_bootstrap_returns_ordered_ci() -> None:
    rets = _seeded_returns(4, n=200, edge=0.001)
    lo, hi = stationary_bootstrap_sharpe_ci(rets, n_resamples=500)
    assert lo <= hi


def test_wilcoxon_detects_positive_median() -> None:
    rets = _seeded_returns(5, n=150, edge=0.005)
    res = wilcoxon_signed_rank(rets)
    assert res.p_value is not None
    assert res.p_value < 0.05


def test_wilcoxon_no_edge_when_zero_mean() -> None:
    rets = _seeded_returns(6, n=150, edge=0.0)
    res = wilcoxon_signed_rank(rets)
    assert res.p_value is not None
    # Half of seeds will fail to reject — accept either, but the verdict
    # must NOT claim "edge confirmed" with random data + p > 0.05.
    if res.p_value > 0.05:
        assert "no statistically-significant edge" in res.verdict.lower()


def test_wilcoxon_returns_na_for_short_input() -> None:
    res = wilcoxon_signed_rank([0.01, -0.01])
    assert res.p_value is None
    assert "need" in res.verdict.lower()


def test_ljung_box_short_series_na() -> None:
    res = ljung_box([0.01] * 8, lags=10)
    assert res.p_value is None


def test_jarque_bera_detects_fat_tails() -> None:
    # Mix a normal core with rare large outliers to fake fat tails.
    rng = random.Random(7)
    rets = [rng.gauss(0, 0.01) for _ in range(400)]
    rets += [0.20, -0.20, 0.18, -0.18, 0.25]
    jb = jarque_bera(rets)
    assert jb.p_value is not None
    assert jb.p_value < 0.05


def test_capm_alpha_zero_inputs() -> None:
    a, p, b = capm_alpha([0.0] * 30, [0.0] * 30)
    assert a == pytest.approx(0.0, abs=1e-9)


def test_capm_alpha_recovers_known_alpha() -> None:
    rng = random.Random(8)
    bench = [rng.gauss(0.0005, 0.01) for _ in range(252)]
    # Strategy = 1.5 beta + 0.001 alpha + small noise
    strat = [1.5 * b + 0.001 + rng.gauss(0, 0.005) for b in bench]
    a, p, b = capm_alpha(strat, bench)
    assert a == pytest.approx(0.001, abs=5e-4)
    assert b == pytest.approx(1.5, abs=0.1)


def test_pair_correlation_matrix_skips_short_series() -> None:
    series = {
        "A": [0.1] * 12,
        "B": [0.2] * 12,
        "C": [0.3] * 5,  # too short
    }
    out = pair_correlation_matrix(series, min_obs=10)
    # C should not appear as a key.
    assert "C" not in out


def test_rolling_sharpe_window_consistency() -> None:
    rets = _seeded_returns(9, n=80, edge=0.001)
    dates = [f"2026-01-{i+1:02d}" for i in range(80)]
    series, ds = rolling_sharpe(rets, dates, window=20)
    assert len(series) == len(ds) == 80 - 20 + 1


def test_rolling_sharpe_empty_when_insufficient() -> None:
    series, ds = rolling_sharpe([0.01] * 10, ["2026-01-01"] * 10, window=20)
    assert series == [] and ds == []


def test_psr_verdict_thresholds() -> None:
    assert "Insufficient" in psr_verdict(0.99, n_trades=5)
    assert "Strong" in psr_verdict(0.96, n_trades=50)
    assert "Moderate" in psr_verdict(0.85, n_trades=50)
    assert "Weak" in psr_verdict(0.55, n_trades=50)
    assert "No edge" in psr_verdict(0.30, n_trades=50)
