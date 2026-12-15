"""Cointegration tests for pairs trading.

Per pivot plan §P.13.6 / §P.E. Two helpers:

  - `engle_granger_test(s1, s2)` — single-equation test via statsmodels;
    returns p-value + hedge ratio + intercept.
  - `is_cointegrated(...)` — convenience wrapper with a configurable
    p-value threshold (default 0.05).

Engle-Granger is sufficient for 2-asset pairs trading. Johansen's
multi-equation test only matters when scanning N>2 assets simultaneously
(a future generalization).

Reference: Krauss (2017) "Statistical Arbitrage Pairs Trading Strategies"
J. Economic Surveys; Chen & Velu (2023) replication on Russell 2000.

Returns are robust to:
  - Mismatched series lengths (truncates to shorter).
  - Insufficient data (< 30 observations) → `ok=False`.
  - statsmodels failures → `ok=False` with structured error.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

import structlog

log = structlog.get_logger("factors.cointegration")


@dataclass(slots=True, frozen=True)
class CointResult:
    """Engle-Granger output. `ok=False` when the test couldn't run."""
    ok: bool
    t_stat: float
    p_value: float
    hedge_ratio: float       # β in: y = α + β·x + ε
    intercept: float         # α
    n_obs: int
    error: str | None = None


# ─────────────────────────── Engle-Granger ───────────────────────────


def engle_granger_test(
    y: Iterable[float],
    x: Iterable[float],
    *,
    min_obs: int = 30,
) -> CointResult:
    """Run a 2-step Engle-Granger cointegration test.

    Step 1: OLS regression y = α + β·x + ε (gets hedge ratio).
    Step 2: ADF test on residuals ε (statsmodels.tsa.stattools.coint).

    The `coint` function returns (t_stat, p_value, critical_values).
    We parallel-run an OLS to extract the hedge ratio because `coint`
    doesn't expose it.
    """
    y_arr = _to_list(y)
    x_arr = _to_list(x)
    n = min(len(y_arr), len(x_arr))
    if n < min_obs:
        return CointResult(
            ok=False, t_stat=0.0, p_value=1.0,
            hedge_ratio=0.0, intercept=0.0, n_obs=n,
            error=f"insufficient_obs: {n} < {min_obs}",
        )
    y_arr = y_arr[-n:]
    x_arr = x_arr[-n:]

    # Need numpy + statsmodels; both shipped per plan §2.7.
    try:
        import numpy as np
        from statsmodels.tsa.stattools import coint
    except ImportError as e:
        return CointResult(
            ok=False, t_stat=0.0, p_value=1.0,
            hedge_ratio=0.0, intercept=0.0, n_obs=n,
            error=f"deps_missing: {e}",
        )

    y_np = np.asarray(y_arr, dtype=float)
    x_np = np.asarray(x_arr, dtype=float)

    # Guard against constant series (degenerate OLS).
    if float(np.std(x_np)) < 1e-12 or float(np.std(y_np)) < 1e-12:
        return CointResult(
            ok=False, t_stat=0.0, p_value=1.0,
            hedge_ratio=0.0, intercept=0.0, n_obs=n,
            error="constant_series",
        )

    # OLS hedge ratio via closed-form (avoids pulling all of statsmodels.api).
    x_mean = float(np.mean(x_np))
    y_mean = float(np.mean(y_np))
    cov = float(np.mean((x_np - x_mean) * (y_np - y_mean)))
    var_x = float(np.mean((x_np - x_mean) ** 2))
    if var_x <= 0:
        return CointResult(
            ok=False, t_stat=0.0, p_value=1.0,
            hedge_ratio=0.0, intercept=0.0, n_obs=n,
            error="var_x_zero",
        )
    beta = cov / var_x
    alpha = y_mean - beta * x_mean

    # statsmodels' coint() also runs its own OLS internally and returns
    # the ADF t-stat + p-value on the residuals. Use it as the canonical
    # significance test.
    try:
        t_stat, p_value, _crit = coint(y_np, x_np)
    except Exception as e:
        log.debug("cointegration.coint_err", err=str(e))
        return CointResult(
            ok=False, t_stat=0.0, p_value=1.0,
            hedge_ratio=beta, intercept=alpha, n_obs=n,
            error=f"coint_err: {e}",
        )

    return CointResult(
        ok=True,
        t_stat=float(t_stat),
        p_value=float(p_value),
        hedge_ratio=float(beta),
        intercept=float(alpha),
        n_obs=n,
    )


def is_cointegrated(
    result: CointResult, *, threshold: float = 0.05
) -> bool:
    return result.ok and result.p_value <= threshold


def _to_list(seq: Iterable[float]) -> list[float]:
    return [float(v) for v in seq]
