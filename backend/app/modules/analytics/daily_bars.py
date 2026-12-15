"""P.101 D5 — daily bars for the analytics features.

Reads the strategies' daily cache (`MarketData.daily_bars_cached`, ~290
sessions for every tradable symbol, SPY and the sector ETFs). A symbol the
cache doesn't hold (e.g. one a foreign install trades on the shared account)
falls back to a bounded, analytics-only yfinance fetch kept in THIS module's
own small cache — it never writes the strategy cache, so nothing a strategy
reads can change because someone opened a chart.
"""
from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from app.modules.market_data.models import Bar

MAX_N = 400
_FALLBACK_TTL_S = 3600.0
_FALLBACK_MAX_SYMBOLS = 64
_FALLBACK_TIMEOUT_S = 15.0

_fallback: OrderedDict[str, tuple[float, list[Bar]]] = OrderedDict()


@dataclass(slots=True)
class DailyBars:
    symbol: str
    bars: list[Bar]
    source: str            # "cache" | "yfinance" | "none"

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "source": self.source,
            "n": len(self.bars),
            "bars": [
                {
                    "ts": b.ts.isoformat() if isinstance(b.ts, datetime) else str(b.ts),
                    "open": float(b.open), "high": float(b.high), "low": float(b.low),
                    "close": float(b.close), "volume": float(b.volume or 0.0),
                }
                for b in self.bars
            ],
        }


def _as_bar(symbol: str, row: Any) -> Bar | None:
    if isinstance(row, Bar):
        return row
    try:
        ts = row["ts"]
        if isinstance(ts, str):
            ts = datetime.fromisoformat(ts)
        if isinstance(ts, datetime) and ts.tzinfo is None:
            ts = ts.replace(tzinfo=UTC)
        return Bar(
            symbol=symbol, timeframe="1Day", ts=ts,
            open=float(row["open"]), high=float(row["high"]), low=float(row["low"]),
            close=float(row["close"]), volume=float(row.get("volume") or 0.0),
        )
    except Exception:  # noqa: BLE001
        return None


def reset_fallback_cache() -> None:
    _fallback.clear()


async def get_daily_bars(state: Any, symbol: str, n: int = 260) -> DailyBars:
    """Never raises. Oldest → newest, at most `n` (capped at MAX_N)."""
    sym = (symbol or "").strip().upper()
    n = max(1, min(int(n), MAX_N))
    md = getattr(state, "market_data", None)
    if md is not None:
        try:
            cached = list(md.daily_bars_cached(sym, n) or [])
        except Exception:  # noqa: BLE001
            cached = []
        bars = [b for b in (_as_bar(sym, r) for r in cached) if b is not None]
        if bars:
            return DailyBars(sym, bars[-n:], "cache")

    hit = _fallback.get(sym)
    if hit is not None and (time.monotonic() - hit[0]) < _FALLBACK_TTL_S:
        _fallback.move_to_end(sym)
        return DailyBars(sym, hit[1][-n:], "yfinance")

    yf = getattr(state, "yfinance", None)
    if yf is None or not getattr(yf, "_available", False):
        return DailyBars(sym, [], "none")
    try:
        # P.101 review A5 — the cache is keyed by symbol, so always fetch the
        # full MAX_N window: sizing the fetch by THIS request let a 5-bar call
        # fill the cache with 11 bars that a 260-bar call then got for an hour.
        rows = await asyncio.wait_for(
            yf.daily([sym], lookback_days=int(MAX_N * 1.5) + 10), _FALLBACK_TIMEOUT_S
        )
    except Exception:  # noqa: BLE001
        return DailyBars(sym, [], "none")
    bars = [b for b in (_as_bar(sym, r) for r in (rows or {}).get(sym, []) or []) if b is not None]
    if not bars:
        return DailyBars(sym, [], "none")
    _fallback[sym] = (time.monotonic(), bars)
    _fallback.move_to_end(sym)
    while len(_fallback) > _FALLBACK_MAX_SYMBOLS:
        _fallback.popitem(last=False)
    return DailyBars(sym, bars[-n:], "yfinance")
