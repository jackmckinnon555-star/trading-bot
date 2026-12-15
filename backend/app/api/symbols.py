"""Per-symbol bar history (P.20.2).

Surfaces the freshest bars from the in-process MarketData ring buffer so
the operator UI can draw price-action charts under each open position
without round-tripping through the broker. In DEMO mode the bars are
synthetic; in PAPER/LIVE they are the live Alpaca stream.

  GET /api/symbols/{symbol}/recent-bars?lookback_minutes=60
      → { status, symbol, bars: [{ts, open, high, low, close, volume}, ...] }
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Request

router = APIRouter(prefix="/api/symbols", tags=["symbols"])


def _serialize_bar(bar: Any) -> dict[str, Any]:
    return {
        "ts": bar.ts.isoformat() if bar.ts else None,
        "open": float(bar.open),
        "high": float(bar.high),
        "low": float(bar.low),
        "close": float(bar.close),
        "volume": float(bar.volume) if bar.volume is not None else 0.0,
    }


@router.get("/{symbol}/recent-bars")
async def recent_bars(
    request: Request,
    symbol: str,
    lookback_minutes: int = 60,
    timeframe: str = "5Min",
) -> dict[str, Any]:
    """Last `lookback_minutes` of bars for `symbol` from the ring buffer.

    Returns an empty bar list (status="no_data") when the symbol isn't
    subscribed — useful for graceful empty-state rendering.
    """
    md = getattr(request.app.state, "market_data", None)
    sym = symbol.upper()
    if md is None:
        return {"status": "no_market_data", "symbol": sym, "bars": []}

    rings = getattr(md, "rings", None)
    if rings is None:
        return {"status": "no_rings", "symbol": sym, "bars": []}

    ring = rings.get(sym) if hasattr(rings, "get") else None
    if ring is None:
        return {"status": "no_data", "symbol": sym, "bars": []}

    # Pull all bars at the requested timeframe + filter by lookback window.
    try:
        bar_deque = ring._select(timeframe)
    except Exception:
        return {"status": "bad_timeframe", "symbol": sym, "bars": []}
    bars = list(bar_deque)
    if not bars:
        return {"status": "no_data", "symbol": sym, "bars": []}

    cutoff = datetime.now(UTC) - timedelta(minutes=max(1, lookback_minutes))
    # Demo synthetic bars are stamped in the past; if NONE pass the cutoff,
    # fall back to the last N regardless of timestamp so the chart still
    # has something to draw.
    fresh = [b for b in bars if b.ts and b.ts >= cutoff]
    out = fresh if fresh else bars[-min(len(bars), 60):]
    return {
        "status": "ok",
        "symbol": sym,
        "timeframe": timeframe,
        "bars": [_serialize_bar(b) for b in out],
    }


@router.get("/active")
async def active_symbols(request: Request) -> dict[str, Any]:
    """List the symbols the bot has touched today (open positions + today's
    closed trades). Used by the dashboard's per-symbol-chart grid so it
    only renders the names that matter right now."""
    repo = getattr(request.app.state, "trades_repo", None)
    if repo is None:
        return {"status": "no_db", "symbols": []}
    try:
        rows = await repo.list_recent(limit=200)
    except Exception:
        return {"status": "error", "symbols": []}
    today_start = datetime.now(UTC).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    seen: dict[str, dict[str, Any]] = {}
    for r in rows:
        if not r.entry_time:
            continue
        # entry_time is timezone-naive in DB (UTC by convention).
        et = r.entry_time
        if et.tzinfo is None:
            et = et.replace(tzinfo=UTC)
        if et < today_start:
            continue
        sym = (r.symbol or "").upper()
        if not sym:
            continue
        cur = seen.get(sym, {"symbol": sym, "trades": 0, "open": 0})
        cur["trades"] += 1
        if r.status == "OPEN":
            cur["open"] += 1
        seen[sym] = cur
    return {"status": "ok", "symbols": list(seen.values())}


@router.get("/{symbol}/daily-bars")
async def daily_bars(request: Request, symbol: str, n: int = 260) -> dict[str, Any]:
    """P.101 D5 — daily OHLCV for analytics (cache first; a bounded,
    analytics-only yfinance fallback that never writes the strategy cache)."""
    from app.modules.analytics.daily_bars import get_daily_bars

    got = await get_daily_bars(request.app.state, symbol, n)
    return {"status": "ok" if got.bars else "no_data", **got.to_dict()}


@router.get("/{symbol}/technical-context")
async def technical_context(request: Request, symbol: str) -> dict[str, Any]:
    """P.101 E — descriptive technical context (no rating, no signal)."""
    from app.modules.analytics.technical_context import build_technical_context

    return await build_technical_context(request.app.state, symbol)
