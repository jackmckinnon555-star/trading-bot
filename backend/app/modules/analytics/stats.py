"""Performance-stats battery for per-strategy evaluation (P.22.1).

The right tests for trading-strategy performance — researched against
the financial-statistics literature, not blindly copied from generic
"correlation + regression" templates.

Each test answers a specific operator question:

  PSR             — "Is the headline Sharpe credible given fat tails?"
  Bootstrap CI    — "What's a non-parametric confidence range on Sharpe?"
  Wilcoxon        — "Is the per-trade P&L distribution centered above zero?"
  Ljung-Box       — "Are wins clustered (alpha or overfitting)?"
  Jarque-Bera     — "Are returns normal — or is the Sharpe lying?"
  Mann-Whitney U  — "Does the strategy work in all regimes or just BULL?"
  CAPM alpha      — "Is my edge just market beta?"
  Pair correlation— "Which strategies covary (drives diversification)?"

Pure functional. Inputs are list[float] (or list[Trade]) so we can unit-test
each test in isolation. A thin wrapper assembles the per-strategy report.

References:
  Bailey & López de Prado (2014), "The Deflated Sharpe Ratio"
  Politis & Romano (1994), "The Stationary Bootstrap"
  Magdon-Ismail & Atiya (2004), "Maximum Drawdown"
  Ljung & Box (1978), "On a Measure of Lack of Fit in Time Series Models"
  Jarque & Bera (1980), "Efficient Tests for Normality, Homoscedasticity..."
"""
from __future__ import annotations

import math
import random
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import statsmodels.api as sm  # type: ignore[import-untyped]
from scipy import stats as sp_stats  # type: ignore[import-untyped]

from app.modules.optimizer.dsr import _moments, _normal_cdf

# ────────────────────────── core dataclasses ──────────────────────────


@dataclass(slots=True)
class StatResult:
    """A single test's result with operator-facing verdict."""
    name: str
    value: float
    p_value: float | None
    verdict: str
    detail: str


@dataclass(slots=True)
class StatsReport:
    """Full per-strategy statistical evaluation."""
    strategy_id: str
    window: str
    n_trades: int
    sharpe_observed: float
    sharpe_ci_low: float
    sharpe_ci_high: float
    psr: float                       # P(true SR > 0) given higher moments
    psr_verdict: str
    wilcoxon: StatResult
    ljung_box: StatResult
    jarque_bera: StatResult
    regime_pvalues: dict[str, dict[str, float]]   # pairwise MWU
    capm_alpha: float
    capm_alpha_p: float
    capm_beta: float
    capm_verdict: str
    rolling_sharpe: list[float]
    rolling_sharpe_dates: list[str]


# ────────────────────────── primitive tests ──────────────────────────


def sharpe_ratio(returns: Sequence[float]) -> float:
    """Plain Sharpe (per-period). Caller annualizes."""
    if len(returns) < 2:
        return 0.0
    mean = sum(returns) / len(returns)
    var = sum((x - mean) ** 2 for x in returns) / (len(returns) - 1)
    sd = math.sqrt(var) if var > 0 else 0.0
    return mean / sd if sd > 0 else 0.0


def probabilistic_sharpe_ratio(
    returns: Sequence[float], *, sr_benchmark: float = 0.0
) -> float:
    """Bailey-de-Prado PSR: P[true SR > sr_benchmark | sample SR, skew, kurt].

    Closed-form, no resampling. Adjusts for fat-tailed return distributions
    by penalizing the variance of the SR estimator with skew + kurtosis.

    PSR(SR*) = Φ((SR_hat - SR*) * sqrt(T-1) / sqrt(1 - skew*SR_hat + ((kurt-1)/4)*SR_hat^2))
    """
    n = len(returns)
    if n < 4:
        return 0.0
    _, sd, skew, kurt = _moments(list(returns))
    if sd == 0:
        return 0.0
    sr_hat = sharpe_ratio(returns)
    denom_sq = 1.0 - skew * sr_hat + ((kurt - 1.0) / 4.0) * sr_hat * sr_hat
    if denom_sq <= 0:
        # The estimator's variance has gone negative — can happen on
        # heavy-tailed micro-samples. Conservative: return 0.5 (no info).
        return 0.5
    z = (sr_hat - sr_benchmark) * math.sqrt(n - 1) / math.sqrt(denom_sq)
    return _normal_cdf(z)


def stationary_bootstrap_sharpe_ci(
    returns: Sequence[float],
    *,
    confidence: float = 0.95,
    n_resamples: int = 5000,
    seed: int = 42,
) -> tuple[float, float]:
    """Politis-Romano stationary bootstrap CI on the Sharpe ratio.

    Resampling preserves the serial dependence structure of the returns
    by drawing geometrically-distributed block lengths. Block size is
    chosen as roughly sqrt(N) per the original paper's heuristic.

    Returns (lower, upper) at the given two-sided confidence level.
    """
    n = len(returns)
    if n < 8:
        sr = sharpe_ratio(returns)
        return (sr, sr)
    rng = random.Random(seed)
    block_p = 1.0 / max(2, int(math.sqrt(n)))  # geometric mean ≈ sqrt(n)
    samples: list[float] = []
    arr = list(returns)
    for _ in range(n_resamples):
        out: list[float] = []
        i = rng.randrange(n)
        while len(out) < n:
            out.append(arr[i])
            i = rng.randrange(n) if rng.random() < block_p else (i + 1) % n
        samples.append(sharpe_ratio(out))
    samples.sort()
    alpha = (1.0 - confidence) / 2.0
    lo_idx = max(0, int(alpha * n_resamples))
    hi_idx = min(n_resamples - 1, int((1.0 - alpha) * n_resamples) - 1)
    return (samples[lo_idx], samples[hi_idx])


def wilcoxon_signed_rank(returns: Sequence[float]) -> StatResult:
    """One-sample Wilcoxon: H0 = median per-trade return is zero."""
    arr = [x for x in returns if x != 0.0]  # zeros are dropped per scipy default
    if len(arr) < 6:
        return StatResult(
            name="Wilcoxon signed-rank",
            value=0.0,
            p_value=None,
            verdict="N/A — need ≥ 6 non-zero trades",
            detail="Adds resilience to fat tails vs the t-test.",
        )
    res = sp_stats.wilcoxon(arr, alternative="greater")
    p = float(res.pvalue)
    verdict = (
        "Edge confirmed (p < 0.05)"
        if p < 0.05
        else "No statistically-significant edge yet"
    )
    return StatResult(
        name="Wilcoxon signed-rank",
        value=float(res.statistic),
        p_value=p,
        verdict=verdict,
        detail=(
            "Non-parametric one-sided test that median trade P&L > 0. "
            "Robust to outliers; no normality assumption."
        ),
    )


def ljung_box(returns: Sequence[float], *, lags: int = 10) -> StatResult:
    """Tests for serial autocorrelation in the trade-return series."""
    n = len(returns)
    if n < lags + 5:
        return StatResult(
            name="Ljung-Box",
            value=0.0,
            p_value=None,
            verdict=f"N/A — need ≥ {lags + 5} trades",
            detail="Detects whether wins/losses cluster (alpha or overfitting).",
        )
    res = sm.stats.acorr_ljungbox(returns, lags=[lags], return_df=True)
    p = float(res["lb_pvalue"].iloc[0])
    stat = float(res["lb_stat"].iloc[0])
    if p < 0.05:
        verdict = (
            "Autocorrelation detected — investigate. "
            "Could be real trend-following alpha OR overfitting / lookahead bias."
        )
    else:
        verdict = "No autocorrelation — trades are independent."
    return StatResult(
        name=f"Ljung-Box (lag {lags})",
        value=stat,
        p_value=p,
        verdict=verdict,
        detail=(
            "Q-statistic on autocorrelation. Significant p-value flags "
            "either momentum/persistence (good) or lookahead bias (bad)."
        ),
    )


def jarque_bera(returns: Sequence[float]) -> StatResult:
    """Jarque-Bera: are returns normal? Reject = fat-tailed → Sharpe lies."""
    if len(returns) < 8:
        return StatResult(
            name="Jarque-Bera",
            value=0.0,
            p_value=None,
            verdict="N/A — need ≥ 8 trades",
            detail="Diagnoses whether headline Sharpe is reliable.",
        )
    stat, p = sp_stats.jarque_bera(list(returns))
    verdict = (
        "Returns NOT normal — fat tails / skew. "
        "Headline Sharpe overstates true edge; rely on PSR + bootstrap CI."
        if p < 0.05
        else "Returns plausibly normal — Sharpe is reliable."
    )
    return StatResult(
        name="Jarque-Bera",
        value=float(stat),
        p_value=float(p),
        verdict=verdict,
        detail=(
            "Joint test for skew + excess kurtosis. Reject H0 (p<0.05) "
            "means returns are fat-tailed and the headline Sharpe overstates."
        ),
    )


def mann_whitney_by_regime(
    pnls: Sequence[float], regimes: Sequence[str | None]
) -> dict[str, dict[str, float]]:
    """Pairwise Mann-Whitney U comparing trade P&L distributions across regimes.

    Returns a nested dict: {regime_a: {regime_b: p_value}}.
    Self-comparison and rare regimes (< 5 trades) are skipped.
    """
    by_regime: dict[str, list[float]] = {}
    for p, r in zip(pnls, regimes, strict=False):
        if r is None:
            continue
        by_regime.setdefault(r, []).append(p)
    out: dict[str, dict[str, float]] = {}
    keys = sorted(k for k, v in by_regime.items() if len(v) >= 5)
    for a in keys:
        out[a] = {}
        for b in keys:
            if a == b:
                continue
            try:
                res = sp_stats.mannwhitneyu(by_regime[a], by_regime[b], alternative="two-sided")
                out[a][b] = float(res.pvalue)
            except Exception:
                out[a][b] = 1.0
    return out


def capm_alpha(
    strategy_daily_returns: Sequence[float],
    benchmark_daily_returns: Sequence[float],
) -> tuple[float, float, float]:
    """Newey-West-corrected OLS regression: r_strat = α + β * r_spy + ε.

    Returns (alpha, alpha_p_value, beta). Alpha is the per-period excess
    return after stripping market beta. p-value < 0.05 = strategy has
    statistically distinguishable alpha vs SPY.
    """
    n = min(len(strategy_daily_returns), len(benchmark_daily_returns))
    if n < 10:
        return (0.0, 1.0, 0.0)
    y = list(strategy_daily_returns[:n])
    x = list(benchmark_daily_returns[:n])
    X = sm.add_constant(x)
    try:
        # Newey-West HAC with lag = floor(4 * (n/100)^(2/9)) per Newey-West heuristic.
        lag = max(1, int(4 * (n / 100) ** (2.0 / 9.0)))
        model = sm.OLS(y, X).fit(cov_type="HAC", cov_kwds={"maxlags": lag})
        alpha = float(model.params[0])
        beta = float(model.params[1])
        alpha_p = float(model.pvalues[0])
        return (alpha, alpha_p, beta)
    except Exception:
        return (0.0, 1.0, 0.0)


def _strategy_tag_of(t: Any) -> str | None:
    for tag in getattr(t, "signal_tags", None) or []:
        if isinstance(tag, str) and tag.startswith("strat:"):
            return tag.split(":", 1)[1]
    return None


def daily_pnl_by_et_exit_date(
    trades: Sequence[Any],
    *,
    strategy_of: Any = None,
) -> dict[str, dict[Any, float]]:
    """P.101 B2 — per-strategy realized P&L summed by the America/New_York
    date each trade EXITED on.

    Only real, attributable closes count: CLOSED rows with a P&L, not booked
    from an estimated mark (`_EST`), not an orphan re-adoption
    (`ORPHAN_RECOVERED`, which says nothing about the strategy's edge), and
    with an exit timestamp. Days a strategy did not trade are ABSENT, never
    zero — see `aligned_pair_correlations`."""
    from datetime import datetime as _dt

    from app.modules.analytics.own_book_daily import (
        et_session_date,
        is_estimated_exit,
    )

    sid_of = strategy_of or _strategy_tag_of
    out: dict[str, dict[Any, float]] = {}
    for t in trades:
        if str(getattr(t, "status", "") or "").upper() != "CLOSED":
            continue
        pnl = getattr(t, "pnl", None)
        if pnl is None:
            continue
        reason = str(getattr(t, "reason", "") or "")
        if is_estimated_exit(reason) or reason.upper().startswith("ORPHAN_RECOVERED"):
            continue
        ts = getattr(t, "exit_time", None)
        if not isinstance(ts, _dt):
            continue
        sid = sid_of(t)
        if not sid:
            continue
        d = et_session_date(ts)
        bucket = out.setdefault(str(sid), {})
        bucket[d] = bucket.get(d, 0.0) + float(pnl)
    return out


def aligned_pair_correlations(
    series: dict[str, dict[Any, float]],
    *,
    min_days: int,
) -> dict[str, dict[str, dict[str, float]]]:
    """P.101 B2 — pairwise Pearson correlation over each pair's SHARED days.

    `pair_correlation_matrix` pairs two lists by POSITION, so two strategies'
    per-trade P&L were correlated trade #1 with trade #1 regardless of when
    each happened — a number that measures nothing about co-movement, and
    the lifecycle manager halved sleeves on it. Here each pair is correlated
    over the intersection of the days BOTH strategies closed a trade on
    (never zero-filled), and a pair with fewer than `min_days` shared days
    is omitted rather than shown with false precision.

    Returns {a: {b: {rho, ci_low, ci_high, n_days}}}."""
    keys = sorted(k for k, v in series.items() if len(v) >= min_days)
    out: dict[str, dict[str, dict[str, float]]] = {k: {} for k in keys}
    for i, a in enumerate(keys):
        for b in keys[i + 1:]:
            days = sorted(set(series[a]) & set(series[b]))
            if len(days) < min_days:
                continue
            xs = [series[a][d] for d in days]
            ys = [series[b][d] for d in days]
            rho = _pearson(xs, ys)
            lo, hi = _bootstrap_corr_ci(xs, ys)
            cell = {"rho": rho, "ci_low": lo, "ci_high": hi, "n_days": float(len(days))}
            out[a][b] = dict(cell)
            out[b][a] = dict(cell)
    return out


def pair_correlation_matrix(
    series_by_strategy: dict[str, Sequence[float]],
    *,
    min_obs: int = 10,
) -> dict[str, dict[str, dict[str, float]]]:
    """Pairwise Pearson correlation matrix with bootstrap 95% CIs.

    Returns: {strat_a: {strat_b: {rho, ci_low, ci_high, n}}}.

    Strategies with fewer than `min_obs` overlapping observations are
    omitted from each pair so we don't show false-precision rho on
    short series.
    """
    keys = sorted(k for k, v in series_by_strategy.items() if len(v) >= min_obs)
    out: dict[str, dict[str, dict[str, float]]] = {k: {} for k in keys}
    for i, a in enumerate(keys):
        for b in keys[i + 1:]:
            sa = list(series_by_strategy[a])
            sb = list(series_by_strategy[b])
            n = min(len(sa), len(sb))
            if n < min_obs:
                continue
            sa = sa[:n]
            sb = sb[:n]
            rho = _pearson(sa, sb)
            lo, hi = _bootstrap_corr_ci(sa, sb)
            out[a][b] = {"rho": rho, "ci_low": lo, "ci_high": hi, "n": float(n)}
            out[b][a] = {"rho": rho, "ci_low": lo, "ci_high": hi, "n": float(n)}
    return out


def rolling_sharpe(
    daily_returns: Sequence[float],
    dates: Sequence[str],
    *,
    window: int = 20,
    annualization: float = 252.0,
) -> tuple[list[float], list[str]]:
    """Rolling Sharpe over a fixed-window pivot. Annualized."""
    n = len(daily_returns)
    if n < window or n != len(dates):
        return ([], [])
    out: list[float] = []
    out_dates: list[str] = []
    for i in range(window, n + 1):
        slice_ = daily_returns[i - window:i]
        sr = sharpe_ratio(slice_) * math.sqrt(annualization)
        out.append(round(sr, 4))
        out_dates.append(dates[i - 1])
    return (out, out_dates)


# ────────────────────────── helpers ──────────────────────────


def _pearson(a: Sequence[float], b: Sequence[float]) -> float:
    n = len(a)
    if n < 2:
        return 0.0
    ma = sum(a) / n
    mb = sum(b) / n
    da = [x - ma for x in a]
    db = [x - mb for x in b]
    cov = sum(x * y for x, y in zip(da, db, strict=False)) / max(1, n - 1)
    va = sum(x * x for x in da) / max(1, n - 1)
    vb = sum(x * x for x in db) / max(1, n - 1)
    if va <= 0 or vb <= 0:
        return 0.0
    return cov / (math.sqrt(va) * math.sqrt(vb))


def _bootstrap_corr_ci(
    a: Sequence[float],
    b: Sequence[float],
    *,
    confidence: float = 0.95,
    n_resamples: int = 2000,
    seed: int = 7,
) -> tuple[float, float]:
    n = len(a)
    if n < 8:
        rho = _pearson(a, b)
        return (rho, rho)
    rng = random.Random(seed)
    samples: list[float] = []
    for _ in range(n_resamples):
        idx = [rng.randrange(n) for _ in range(n)]
        samples.append(_pearson([a[i] for i in idx], [b[i] for i in idx]))
    samples.sort()
    alpha = (1.0 - confidence) / 2.0
    lo = samples[max(0, int(alpha * n_resamples))]
    hi = samples[min(n_resamples - 1, int((1.0 - alpha) * n_resamples) - 1)]
    return (lo, hi)


# ────────────────────────── PSR verdict helpers ──────────────────────────


def psr_verdict(psr: float, n_trades: int) -> str:
    if n_trades < 8:
        return "Insufficient data — need ≥ 8 trades"
    if psr >= 0.95:
        return "Strong evidence of edge (PSR ≥ 0.95)"
    if psr >= 0.80:
        return "Moderate evidence — investigate before sizing up"
    if psr >= 0.50:
        return "Weak evidence — likely noise"
    return "No edge — distribution is consistent with luck"


def capm_verdict(alpha: float, alpha_p: float, n: int) -> str:
    if n < 10:
        return "Insufficient daily observations"
    if alpha_p < 0.05 and alpha > 0:
        return "Statistically distinguishable positive alpha vs SPY"
    if alpha_p < 0.05 and alpha < 0:
        return "Statistically negative alpha — strategy underperforms market"
    return "Alpha not distinguishable from zero — edge may be market beta"


# ────────────────────────── top-level assembler ──────────────────────────


def build_report(
    *,
    strategy_id: str,
    window: str,
    per_trade_pnls: Sequence[float],
    per_trade_returns: Sequence[float],   # pnl / capital, scaled per-trade
    regimes: Sequence[str | None],
    daily_returns: Sequence[float],
    daily_dates: Sequence[str],
    benchmark_daily_returns: Sequence[float],
) -> StatsReport:
    n = len(per_trade_returns)
    sr = sharpe_ratio(per_trade_returns)
    ci = stationary_bootstrap_sharpe_ci(per_trade_returns)
    psr = probabilistic_sharpe_ratio(per_trade_returns)
    wilcoxon = wilcoxon_signed_rank(per_trade_pnls)
    lb = ljung_box(per_trade_returns)
    jb = jarque_bera(per_trade_returns)
    regime_p = mann_whitney_by_regime(per_trade_pnls, regimes)
    alpha, alpha_p, beta = capm_alpha(daily_returns, benchmark_daily_returns)
    rs, rsd = rolling_sharpe(daily_returns, daily_dates)
    return StatsReport(
        strategy_id=strategy_id,
        window=window,
        n_trades=n,
        sharpe_observed=round(sr, 4),
        sharpe_ci_low=round(ci[0], 4),
        sharpe_ci_high=round(ci[1], 4),
        psr=round(psr, 4),
        psr_verdict=psr_verdict(psr, n),
        wilcoxon=wilcoxon,
        ljung_box=lb,
        jarque_bera=jb,
        regime_pvalues=regime_p,
        capm_alpha=round(alpha, 6),
        capm_alpha_p=round(alpha_p, 4),
        capm_beta=round(beta, 4),
        capm_verdict=capm_verdict(alpha, alpha_p, len(daily_returns)),
        rolling_sharpe=rs,
        rolling_sharpe_dates=rsd,
    )


def beta_with_ci(
    asset_returns: Sequence[float],
    market_returns: Sequence[float],
    *,
    min_n: int = 60,
) -> dict[str, Any]:
    """P.101 F — OLS beta of an asset's daily returns on the market's, with a
    Newey-West (HAC) 95% interval. Inputs must already be date-ALIGNED
    (`indicators.aligned`); nothing is zero-filled here.

    Returns {beta, ci_low, ci_high, n, reason}; beta and the interval are None
    below `min_n` observations — a 20-day beta is noise, not a measurement."""
    n = min(len(asset_returns), len(market_returns))
    out: dict[str, Any] = {"beta": None, "ci_low": None, "ci_high": None, "n": n, "reason": None}
    if n < min_n:
        out["reason"] = f"only {n} overlapping trading days (needs {min_n})"
        return out
    y = list(asset_returns[:n])
    x = list(market_returns[:n])
    try:
        lag = max(1, int(4 * (n / 100) ** (2.0 / 9.0)))
        model = sm.OLS(y, sm.add_constant(x)).fit(cov_type="HAC", cov_kwds={"maxlags": lag})
        beta = float(model.params[1])
        se = float(model.bse[1])
    except Exception as e:  # noqa: BLE001
        out["reason"] = f"regression failed: {type(e).__name__}"
        return out
    if not (math.isfinite(beta) and math.isfinite(se)):
        out["reason"] = "regression produced a non-finite estimate"
        return out
    out.update(beta=beta, ci_low=beta - 1.96 * se, ci_high=beta + 1.96 * se)
    return out
