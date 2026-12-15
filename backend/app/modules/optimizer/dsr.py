"""Deflated Sharpe Ratio (Bailey & López de Prado, 2014).

Acceptance gate: DSR >= 0.95 (i.e. probability that the observed Sharpe
exceeds 0 is ≥ 95% AFTER correcting for selection bias from running N
independent backtests).

Formula (from "The Deflated Sharpe Ratio: Correcting for Selection Bias..."):

    SR* = sqrt(V[SR_n] * ((1 - γ) * Z^{-1}(1 - 1/N) + γ * Z^{-1}(1 - 1/(N*e))))

    DSR = Z[ (SR_obs - SR*) * sqrt(T - 1) /
              sqrt(1 - skew * SR_obs + ((kurt - 1)/4) * SR_obs^2) ]

Where:
    γ        = Euler-Mascheroni constant ≈ 0.5772156649
    N        = number of independent trials
    V[SR_n]  = variance of trial Sharpes
    SR_obs   = observed Sharpe of the chosen trial
    T        = number of return observations
    skew     = sample skewness of returns
    kurt     = sample kurtosis of returns
    Z        = standard normal CDF
    Z^{-1}   = standard normal quantile
"""
from __future__ import annotations

import math
import statistics
from dataclasses import dataclass

EULER_MASCHERONI = 0.5772156649015329


def _normal_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _normal_ppf(p: float) -> float:
    """Inverse normal CDF via Acklam's approximation (good to ~1e-9)."""
    if p <= 0 or p >= 1:
        raise ValueError("p must be in (0, 1)")
    a = (
        -39.69683028665376, 220.9460984245205, -275.9285104469687,
        138.3577518672690, -30.66479806614716, 2.506628277459239,
    )
    b = (
        -54.47609879822406, 161.5858368580409, -155.6989798598866,
        66.80131188771972, -13.28068155288572,
    )
    c = (
        -0.007784894002430293, -0.3223964580411365,
        -2.400758277161838, -2.549732539343734,
        4.374664141464968, 2.938163982698783,
    )
    d = (
        0.007784695709041462, 0.3224671290700398,
        2.445134137142996, 3.754408661907416,
    )
    plow = 0.02425
    phigh = 1 - plow
    if p < plow:
        q = math.sqrt(-2 * math.log(p))
        return (
            (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5])
            / ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1)
        )
    if p <= phigh:
        q = p - 0.5
        r = q * q
        return (
            (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q
            / (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1)
        )
    q = math.sqrt(-2 * math.log(1 - p))
    return -(
        (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5])
        / ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1)
    )


def _moments(rets: list[float]) -> tuple[float, float, float, float]:
    """Returns mean, stdev, skew, kurtosis (Pearson, NOT excess)."""
    n = len(rets)
    if n < 4:
        return 0.0, 0.0, 0.0, 3.0
    m = sum(rets) / n
    s2 = sum((x - m) ** 2 for x in rets) / max(1, n - 1)
    s = math.sqrt(s2) if s2 > 0 else 0.0
    if s == 0:
        return m, 0.0, 0.0, 3.0
    skew = sum((x - m) ** 3 for x in rets) / (n * s ** 3)
    kurt = sum((x - m) ** 4 for x in rets) / (n * s ** 4)
    return m, s, skew, kurt


@dataclass(slots=True)
class DsrResult:
    dsr: float                # P[true SR > 0]
    expected_max_sr: float    # SR* — expected max SR under null
    observed_sharpe: float
    n_trials: int
    t_obs: int
    skew: float
    kurtosis: float


def deflated_sharpe(
    chosen_returns: list[float],
    *,
    trial_sharpes: list[float],
) -> DsrResult:
    n_trials = len(trial_sharpes)
    t_obs = len(chosen_returns)
    if n_trials < 2 or t_obs < 4:
        return DsrResult(
            dsr=0.0,
            expected_max_sr=0.0,
            observed_sharpe=0.0,
            n_trials=n_trials,
            t_obs=t_obs,
            skew=0.0,
            kurtosis=3.0,
        )

    mean_ret, std_ret, skew, kurt = _moments(chosen_returns)
    sharpe_obs = (mean_ret / std_ret) if std_ret > 0 else 0.0

    var_sharpe = statistics.pvariance(trial_sharpes) if n_trials >= 2 else 0.0
    expected_max_sr = math.sqrt(max(0.0, var_sharpe)) * (
        (1.0 - EULER_MASCHERONI) * _normal_ppf(1.0 - 1.0 / n_trials)
        + EULER_MASCHERONI * _normal_ppf(1.0 - 1.0 / (n_trials * math.e))
    )

    denom = math.sqrt(
        max(
            1e-12,
            1.0 - skew * sharpe_obs + ((kurt - 1.0) / 4.0) * sharpe_obs ** 2,
        )
    )
    z = (sharpe_obs - expected_max_sr) * math.sqrt(t_obs - 1) / denom
    dsr = _normal_cdf(z)

    return DsrResult(
        dsr=dsr,
        expected_max_sr=expected_max_sr,
        observed_sharpe=sharpe_obs,
        n_trials=n_trials,
        t_obs=t_obs,
        skew=skew,
        kurtosis=kurt,
    )


def neighbor_robustness(
    best_fitness: float,
    neighbor_fitnesses: list[float],
    *,
    floor_pct: float = 0.90,
) -> float:
    """Returns share of neighbors with fitness >= floor_pct * best_fitness."""
    if not neighbor_fitnesses:
        return 0.0
    floor = floor_pct * best_fitness
    return sum(1 for f in neighbor_fitnesses if f >= floor) / len(neighbor_fitnesses)
