"""Portfolio state helpers for SmartSizer.

Per pivot plan §P.12.1 T1.A. Pure functions extracted so the orchestrator
can compute SmartSizerInputs without growing additional couplings, and
so the math is trivially unit-testable without booting the broker stack.

Three things SmartSizer needs that the orchestrator doesn't have native:

  1. **Drawdown from peak** — given a sequence of equity snapshots, what
     is the maximum-peak-to-now drawdown as a positive fraction (0.07 =
     7% drawdown)? Used to dial sizing down via SmartSizer's haircut.

  2. **Book correlation** — given a candidate symbol and the symbols of
     currently-open trades, what is the largest pairwise rolling-return
     correlation we'd be adding to the book? SmartSizer refuses trades
     that would push concentration past `correlation_kill` (default 0.85).

  3. **Realized 20d vol (annualized)** — given a recent close series,
     what is the daily-stdev × sqrt(252)? Used by vol-targeting.

All three are pure: no IO, no DB, no globals. Caller passes the data in.
"""
from __future__ import annotations

import math
import statistics
from collections.abc import Sequence

# ───────────────────────── drawdown ─────────────────────────


def compute_dd_from_peak(equity_curve: Sequence[float]) -> float:
    """Return the maximum peak-to-current drawdown as a positive fraction.

    `equity_curve` is the sequence of equity snapshots (oldest first; most
    recent last). The peak is the running max; we return the depth of the
    *current* drawdown from the running peak observed so far. So the
    return value is 0.0 when the curve has just hit a new high; 0.10
    when the curve is 10% below its peak; etc.

    Empty / single-point series return 0.0.
    """
    if not equity_curve:
        return 0.0
    peak = equity_curve[0]
    for v in equity_curve:
        if v > peak:
            peak = v
    last = equity_curve[-1]
    if peak <= 0:
        return 0.0
    dd = (peak - last) / peak
    return max(0.0, dd)


# ───────────────────────── correlation ─────────────────────────


def _pearson(a: Sequence[float], b: Sequence[float]) -> float:
    """Pearson correlation. Returns 0 on degenerate inputs (constant series,
    length mismatch, < 2 points)."""
    n = min(len(a), len(b))
    if n < 2:
        return 0.0
    a = a[-n:]
    b = b[-n:]
    ma = sum(a) / n
    mb = sum(b) / n
    var_a = sum((x - ma) ** 2 for x in a)
    var_b = sum((x - mb) ** 2 for x in b)
    if var_a <= 0 or var_b <= 0:
        return 0.0
    cov = sum((x - ma) * (y - mb) for x, y in zip(a, b, strict=False))
    return cov / math.sqrt(var_a * var_b)


def _to_returns(closes: Sequence[float]) -> list[float]:
    out: list[float] = []
    for i in range(1, len(closes)):
        prev = closes[i - 1]
        if prev > 0:
            out.append((closes[i] - prev) / prev)
    return out


def compute_book_correlation(
    *,
    candidate_closes: Sequence[float],
    book_closes: dict[str, Sequence[float]],
) -> float:
    """Maximum pairwise return correlation between candidate symbol and
    any currently-open book position.

    Inputs are recent close series (e.g. last 20 5-min bars per symbol).
    Returns 0.0 when the book is empty or no overlapping data exists.

    Caller is responsible for excluding the candidate symbol from
    `book_closes` if the candidate already appears in the book — this
    function does NOT special-case that (a self-correlation of 1.0
    against the same symbol is a meaningful "this is a duplicate"
    signal SmartSizer can act on).
    """
    if not book_closes:
        return 0.0
    cand_returns = _to_returns(candidate_closes)
    if len(cand_returns) < 2:
        return 0.0
    max_corr = 0.0
    for _sym, closes in book_closes.items():
        rets = _to_returns(closes)
        if len(rets) < 2:
            continue
        c = abs(_pearson(cand_returns, rets))
        if c > max_corr:
            max_corr = c
    return max_corr


# ───────────────────────── realized vol ─────────────────────────


def realized_vol_annualized(
    closes: Sequence[float], *, bars_per_day: float = 78.0
) -> float:
    """Convert intraday-bar closes to an annualized realized-vol estimate.

    Uses pstdev of consecutive log-equivalents (close-to-close pct
    returns), then scales by sqrt(bars_per_day * 252). Default
    `bars_per_day=78` matches 5-min bars over 6.5h RTH.

    Returns 0.0 when fewer than 2 returns are available; callers that
    want a neutral multiplier should treat 0.0 as "no info" and not
    apply the haircut (SmartSizer already does this).
    """
    rets = _to_returns(closes)
    if len(rets) < 2:
        return 0.0
    try:
        stdev_per_bar = statistics.pstdev(rets)
    except statistics.StatisticsError:
        return 0.0
    return stdev_per_bar * math.sqrt(bars_per_day * 252.0)
