"""P.101 C10 — SPY/QQQ closes for the equity-curve snapshot.

`equity_curve_snapshots.spy_close` / `qqq_close` exist (and are read by the
report's SPY-move line, the CAPM beta/alpha and the why-P&L benchmark move)
but the equity writer never wrote them, so every one of those readers was
silently empty.

Source order, freshest first, never invented:
  1. the live 5-minute ring's last bar, when it is a regular-session bar at
     most `ring_max_age_s` old;
  2. otherwise the most recent close we actually have — the last
     regular-session bar in the ring, or the latest cached daily close,
     whichever belongs to the LATER session — when it is at most
     `daily_max_age_days` old (covers nights, weekends and holidays);
  3. otherwise None — a missing benchmark stays missing.

P.101 review A6 — step 2 used to be the daily cache alone, which refreshes
once a day from boot, so every evening snapshot recorded an earlier session's
close (or a mid-session partial) while the ring already held today's close.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from datetime import time as dtime
from typing import Any
from zoneinfo import ZoneInfo

_ET = ZoneInfo("America/New_York")
_RTH_OPEN, _RTH_CLOSE = dtime(9, 30), dtime(16, 0)

BENCHMARK_SYMBOLS: tuple[str, str] = ("SPY", "QQQ")


def _as_utc(ts: Any) -> datetime | None:
    from datetime import UTC

    if isinstance(ts, datetime):
        return ts if ts.tzinfo is not None else ts.replace(tzinfo=UTC)
    if isinstance(ts, date):
        return datetime(ts.year, ts.month, ts.day, tzinfo=UTC)
    return None


def _close_of(bar: Any) -> float | None:
    raw = bar.get("close") if isinstance(bar, dict) else getattr(bar, "close", None)
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def _ts_of(bar: Any) -> datetime | None:
    raw = bar.get("ts") if isinstance(bar, dict) else getattr(bar, "ts", None)
    if isinstance(raw, date) and not isinstance(raw, datetime):
        # A bare session date means that session; anchor it at ET midnight.
        return datetime(raw.year, raw.month, raw.day, tzinfo=_ET)
    return _as_utc(raw)


def _is_rth(ts: datetime) -> bool:
    t = ts.astimezone(_ET)
    return t.weekday() < 5 and _RTH_OPEN <= t.time() < _RTH_CLOSE


def _last_rth_bar(market_data: Any, symbol: str) -> tuple[datetime, float] | None:
    getter = getattr(market_data, "recent_bars", None)
    bars: list[Any] = []
    if callable(getter):
        try:
            bars = list(getter(symbol, 240))
        except Exception:
            bars = []
    if not bars:
        try:
            one = market_data.last_bar(symbol, timeframe="5Min")
        except Exception:
            one = None
        bars = [one] if one is not None else []
    for bar in reversed(bars):
        ts, close = _ts_of(bar), _close_of(bar)
        if ts is not None and close is not None and _is_rth(ts):
            return ts, close
    return None


def benchmark_close(
    market_data: Any,
    symbol: str,
    *,
    now: datetime,
    ring_max_age_s: float = 900.0,
    daily_max_age_days: int = 4,
) -> float | None:
    """The freshest trustworthy close for `symbol`, or None. Never raises."""
    if market_data is None:
        return None
    now = _as_utc(now) or now
    try:
        bar = market_data.last_bar(symbol, timeframe="5Min")
    except Exception:
        bar = None
    if bar is not None:
        ts, close = _ts_of(bar), _close_of(bar)
        # a 5-minute bar's ts is its OPEN, so allow one bar of width
        if ts is not None and close is not None and _is_rth(ts) and (
            now - ts
        ).total_seconds() <= ring_max_age_s + 300:
            return close
    max_age = timedelta(days=daily_max_age_days)
    candidates: list[tuple[date, int, float]] = []   # (session date, priority, close)
    ring = _last_rth_bar(market_data, symbol)
    if ring is not None and now - ring[0] <= max_age:
        candidates.append((ring[0].astimezone(_ET).date(), 1, ring[1]))
    try:
        daily = market_data.daily_bars_cached(symbol, 1)
    except Exception:
        daily = []
    if daily:
        last = daily[-1]
        ts, close = _ts_of(last), _close_of(last)
        if ts is not None and close is not None and now - ts <= max_age:
            candidates.append((ts.astimezone(_ET).date(), 0, close))
    if not candidates:
        return None
    # The later session wins; on the same session the ring's last regular
    # bar wins over a daily bar that may have been cached mid-session.
    return max(candidates)[2]


def benchmark_closes(market_data: Any, *, now: datetime) -> tuple[float | None, float | None]:
    spy, qqq = BENCHMARK_SYMBOLS
    return (
        benchmark_close(market_data, spy, now=now),
        benchmark_close(market_data, qqq, now=now),
    )
