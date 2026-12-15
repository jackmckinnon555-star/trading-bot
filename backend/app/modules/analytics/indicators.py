"""P.101 D1 — pure, read-only price indicators for the analytics features
(technical context, portfolio stress).

Formulas mirror the copies the strategies use, pinned by parity tests, so a
number the dashboard shows is the number a strategy would compute. The
strategies are deliberately NOT refactored onto this module in p50.1.

Every function takes plain data (floats, or objects with `.high/.low/.close/
.volume/.ts`), never raises on short input, and returns None when there is
not enough data — callers show "insufficient", never a made-up value.
"""
from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime
from typing import Any, TypeVar

from app.modules.risk.atr import atr as _wilder_atr_series

K = TypeVar("K")


def _f(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def sma(values: Sequence[float], n: int) -> float | None:
    """Simple mean of the last `n` values (the strategies' inline form)."""
    if n <= 0 or len(values) < n:
        return None
    window = values[-n:]
    return sum(window) / n


def wilder_rsi(closes: Sequence[float], period: int) -> float | None:
    """Wilder RSI — same seed and recurrence as `rsi2_reversion._wilder_rsi`."""
    if period < 1 or len(closes) < period + 1:
        return None
    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains = [d if d > 0 else 0.0 for d in deltas]
    losses = [-d if d < 0 else 0.0 for d in deltas]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(deltas)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - 100.0 / (1.0 + rs)


def wilder_atr(bars: Sequence[Any], period: int = 14) -> float | None:
    """Wilder-smoothed ATR (last value) — delegates to `risk.atr.atr`."""
    if period < 1 or len(bars) < period:
        return None
    highs = [float(b.high) for b in bars]
    lows = [float(b.low) for b in bars]
    closes = [float(b.close) for b in bars]
    v = _wilder_atr_series(highs, lows, closes, period)[-1]
    return v if math.isfinite(v) else None


def tr_mean_atr(bars: Sequence[Any], period: int = 14) -> float | None:
    """Simple mean of the last `period` true ranges — the form every daily
    strategy uses (`rsi2_reversion._daily_atr`)."""
    if len(bars) < 2:
        return None
    trs: list[float] = []
    for i in range(1, len(bars)):
        h, lo, pc = float(bars[i].high), float(bars[i].low), float(bars[i - 1].close)
        trs.append(max(h - lo, abs(h - pc), abs(lo - pc)))
    window = trs[-period:]
    return sum(window) / len(window) if window else None


def donchian(bars: Sequence[Any], n: int = 20) -> tuple[float, float] | None:
    """(highest high, lowest low) of the `n` bars BEFORE the last one —
    the channel today's bar breaks, as in `donchian_swing`."""
    if n < 1 or len(bars) < n + 1:
        return None
    window = bars[-(n + 1):-1]
    return max(float(b.high) for b in window), min(float(b.low) for b in window)


def high_52w(bars: Sequence[Any], lookback: int = 252) -> tuple[float, int] | None:
    """(highest high over the last `lookback` bars, bars actually used).
    Uses fewer bars when fewer exist — the count is returned so callers can
    say "52-week high over 180 sessions" honestly."""
    if not bars:
        return None
    window = bars[-lookback:]
    return max(float(b.high) for b in window), len(window)


def _bar_date(ts: Any) -> date | None:
    if isinstance(ts, datetime):
        return ts.date()
    if isinstance(ts, date):
        return ts
    if isinstance(ts, str) and len(ts) >= 10:
        try:
            return date.fromisoformat(ts[:10])
        except ValueError:
            return None
    return None


def daily_returns_by_date(bars: Sequence[Any]) -> dict[date, float]:
    """Close-to-close simple returns keyed by the LATER bar's date. A pair
    with a missing/non-positive close is skipped — never zero-filled."""
    out: dict[date, float] = {}
    prev: float | None = None
    for b in bars:
        close = _f(getattr(b, "close", None) if not isinstance(b, Mapping) else b.get("close"))
        ts = getattr(b, "ts", None) if not isinstance(b, Mapping) else b.get("ts")
        d = _bar_date(ts)
        if close is None or close <= 0 or d is None:
            prev = None
            continue
        if prev is not None and prev > 0:
            out[d] = close / prev - 1.0
        prev = close
    return out


def aligned(a: Mapping[K, float], b: Mapping[K, float]) -> tuple[list[K], list[float], list[float]]:
    """Keys present in BOTH series (sorted), with their values."""
    keys = sorted(set(a) & set(b))
    return keys, [a[k] for k in keys], [b[k] for k in keys]


def session_vwap(bars: Iterable[Any]) -> float | None:
    """Volume-weighted typical price over the given (same-session) bars."""
    num = den = 0.0
    for b in bars:
        h, lo, c, v = _f(b.high), _f(b.low), _f(b.close), _f(getattr(b, "volume", None))
        if None in (h, lo, c, v) or v <= 0:
            continue
        num += v * (h + lo + c) / 3.0
        den += v
    return num / den if den > 0 else None


def pearson(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    n = min(len(xs), len(ys))
    if n < 3:
        return None
    mx, my = sum(xs[:n]) / n, sum(ys[:n]) / n
    sxy = sum((xs[i] - mx) * (ys[i] - my) for i in range(n))
    sxx = sum((xs[i] - mx) ** 2 for i in range(n))
    syy = sum((ys[i] - my) ** 2 for i in range(n))
    if sxx <= 0 or syy <= 0:
        return None
    return sxy / math.sqrt(sxx * syy)
