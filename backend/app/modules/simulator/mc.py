"""Monte Carlo bootstrap.

Per plan Step 41:
  - block bootstrap with block_size=5 to preserve time-series correlation
  - 1000 runs default
  - returns 5/95 percentile bands on Sharpe, total PnL, max drawdown
"""
from __future__ import annotations

import math
import random
import statistics
from collections.abc import Sequence

from app.modules.simulator.results import MonteCarloStats


def _block_bootstrap(pnls: Sequence[float], *, block: int, rng: random.Random) -> list[float]:
    if not pnls:
        return []
    n = len(pnls)
    out: list[float] = []
    while len(out) < n:
        start = rng.randrange(0, max(1, n - block))
        out.extend(pnls[start : start + block])
    return out[:n]


def _sharpe(pnls: list[float]) -> float:
    if len(pnls) < 4:
        return 0.0
    m = statistics.mean(pnls)
    s = statistics.pstdev(pnls)
    return (m / s) if s > 0 else 0.0


def _max_dd(pnls: list[float]) -> float:
    cum = 0.0
    peak = 0.0
    mdd = 0.0
    for p in pnls:
        cum += p
        peak = max(peak, cum)
        mdd = min(mdd, cum - peak)
    return abs(mdd)


def run_monte_carlo(
    pnls: Sequence[float],
    *,
    runs: int = 1_000,
    block: int = 5,
    seed: int | None = None,
) -> MonteCarloStats:
    rng = random.Random(seed)
    if not pnls:
        return MonteCarloStats(0, 0, 0, 0, 0, 0, 0, 0, 0)

    sharpes: list[float] = []
    pnl_totals: list[float] = []
    dds: list[float] = []
    for _ in range(runs):
        sample = _block_bootstrap(pnls, block=block, rng=rng)
        sharpes.append(_sharpe(sample))
        pnl_totals.append(sum(sample))
        dds.append(_max_dd(sample))

    sharpes.sort()
    pnl_totals.sort()
    dds.sort()

    def pct(xs: list[float], p: float) -> float:
        if not xs:
            return 0.0
        idx = max(0, min(len(xs) - 1, int(p * len(xs))))
        return xs[idx]

    return MonteCarloStats(
        sharpe_mean=statistics.mean(sharpes),
        sharpe_p05=pct(sharpes, 0.05),
        sharpe_p95=pct(sharpes, 0.95),
        pnl_mean=statistics.mean(pnl_totals),
        pnl_p05=pct(pnl_totals, 0.05),
        pnl_p95=pct(pnl_totals, 0.95),
        max_dd_mean=statistics.mean(dds),
        max_dd_p05=pct(dds, 0.05),
        max_dd_p95=pct(dds, 0.95),
    )


def summary_stats(pnls: list[float], *, starting_equity: float) -> tuple[float, float, float, float, float, float]:
    """Return (sharpe, sortino, calmar, max_dd_pct, ann_return, profit_factor)."""
    if not pnls:
        return 0, 0, 0, 0, 0, 0

    mean = statistics.mean(pnls)
    std = statistics.pstdev(pnls)
    downside = [p for p in pnls if p < 0]
    down_std = statistics.pstdev(downside) if len(downside) >= 2 else 0.0

    sharpe = (mean / std) if std > 0 else 0.0
    sortino = (mean / down_std) if down_std > 0 else 0.0
    mdd = _max_dd(pnls)
    mdd_pct = mdd / starting_equity if starting_equity > 0 else 0.0
    total = sum(pnls)
    ann_ret = (total / starting_equity) if starting_equity > 0 else 0.0
    calmar = (ann_ret / mdd_pct) if mdd_pct > 0 else 0.0

    wins = sum(p for p in pnls if p > 0)
    losses = abs(sum(p for p in pnls if p < 0))
    pf = (wins / losses) if losses > 0 else (math.inf if wins > 0 else 0.0)

    return sharpe, sortino, calmar, mdd_pct, ann_ret, (2.0 if pf == math.inf else pf)
