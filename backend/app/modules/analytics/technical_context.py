"""P.101 E — descriptive technical context for one symbol.

What the price has done, measured the way the strategies measure it: trend
versus the 50/200-session averages, RSI(2)/RSI(14), Wilder ATR, the 20-day
Donchian channel, distance from the 52-week high, relative volume and the
session VWAP.

It deliberately produces NO rating, direction, target or expected move —
those would be unvalidated trade signals. Every figure carries the number of
bars behind it and is `insufficient` (value None) when there aren't enough.
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from app.modules.analytics import indicators as ind
from app.modules.analytics.daily_bars import get_daily_bars

ET = ZoneInfo("America/New_York")

DISCLAIMER = (
    "Descriptive only — what the price has done. Not a signal, forecast or "
    "recommendation, and nothing here feeds the trading engine."
)


def _pct(a: float | None, b: float | None) -> float | None:
    if a is None or b is None or b == 0:
        return None
    return round((a / b - 1.0) * 100.0, 2)


def _r(x: float | None, nd: int = 4) -> float | None:
    return None if x is None else round(float(x), nd)


def _sma_block(closes: list[float], n: int, last: float | None) -> dict[str, Any]:
    v = ind.sma(closes, n)
    return {
        "value": _r(v),
        "n": n,
        "n_available": len(closes),
        "insufficient": v is None,
        "close_vs_pct": _pct(last, v),
    }


def _rsi_block(closes: list[float], period: int) -> dict[str, Any]:
    v = ind.wilder_rsi(closes, period)
    return {"value": _r(v, 2), "period": period, "insufficient": v is None}


def _intraday(state: Any, symbol: str) -> tuple[list[Any], list[Any]]:
    md = getattr(state, "market_data", None)
    if md is None:
        return [], []
    try:
        today = list(md.today_bars(symbol) or [])
    except Exception:  # noqa: BLE001
        today = []
    try:
        hist = list(md.historical_intraday_bars(symbol, 20) or [])
    except Exception:  # noqa: BLE001
        hist = []
    return today, hist


def _regime(state: Any) -> dict[str, Any]:
    hist = getattr(state, "regime_history", None)
    try:
        label = getattr(hist, "current", None)
    except Exception:  # noqa: BLE001
        label = None
    return {"label": label, "note": None if label else "No current regime reading."}


async def build_technical_context(state: Any, symbol: str) -> dict[str, Any]:
    sym = (symbol or "").strip().upper()
    daily = await get_daily_bars(state, sym, 260)
    bars = daily.bars
    now = datetime.now(UTC)
    if not bars:
        return {
            "status": "no_data",
            "symbol": sym,
            "daily_source": daily.source,
            "reason": "No daily price history is available for this symbol.",
            "disclaimer": DISCLAIMER,
        }

    closes = [float(b.close) for b in bars]
    last = closes[-1]
    last_bar = bars[-1]

    sma50 = _sma_block(closes, 50, last)
    sma200 = _sma_block(closes, 200, last)

    atr = ind.wilder_atr(bars, 14)
    don = ind.donchian(bars, 20)
    hi = ind.high_52w(bars, 252)

    today, hist = _intraday(state, sym)
    vwap = ind.session_vwap(today) if today else None
    intraday_last = float(today[-1].close) if today else None
    ref_price = intraday_last if intraday_last is not None else last

    rvol_value = None
    prior_sessions = len({b.ts.astimezone(ET).date() for b in hist if getattr(b, "ts", None)})
    if today and prior_sessions >= 5:
        try:
            from app.modules.strategies.relative_volume import compute_rvol

            v = compute_rvol(today, hist, now=now, min_days=5)
            rvol_value = round(v, 2) if v and v > 0 else None
        except Exception:  # noqa: BLE001
            rvol_value = None

    don_block: dict[str, Any] = {"n": 20, "insufficient": don is None}
    if don is not None:
        width = don[0] - don[1]
        don_block.update(
            high=_r(don[0]),
            low=_r(don[1]),
            position_pct=(round((ref_price - don[1]) / width * 100.0, 1) if width > 0 else None),
        )

    hi_block: dict[str, Any] = {"insufficient": hi is None}
    if hi is not None:
        hi_block.update(
            value=_r(hi[0]),
            n_sessions=hi[1],
            full_year=hi[1] >= 252,
            pct_below=round((1.0 - ref_price / hi[0]) * 100.0, 2) if hi[0] > 0 else None,
        )

    levels: list[dict[str, Any]] = []

    def _lvl(label: str, price: float | None, n: int | None = None) -> None:
        if price is not None:
            levels.append({"label": label, "price": _r(price), "n": n})

    _lvl("SMA 50", ind.sma(closes, 50), 50)
    _lvl("SMA 200", ind.sma(closes, 200), 200)
    if don is not None:
        _lvl("20-day high", don[0], 20)
        _lvl("20-day low", don[1], 20)
    if hi is not None:
        _lvl("52-week high" if hi[1] >= 252 else f"{hi[1]}-session high", hi[0], hi[1])
    _lvl("Session VWAP", vwap, len(today) or None)
    levels.sort(key=lambda x: x["price"], reverse=True)

    return {
        "status": "ok",
        "symbol": sym,
        "as_of": now.isoformat(),
        "daily_source": daily.source,
        "n_daily": len(bars),
        "price": {
            "last_close": _r(last),
            "last_close_date": last_bar.ts.astimezone(ET).date().isoformat()
            if isinstance(last_bar.ts, datetime) else str(last_bar.ts),
            "intraday_last": _r(intraday_last),
            "intraday_ts": today[-1].ts.isoformat() if today else None,
        },
        "trend": {"sma50": sma50, "sma200": sma200},
        "momentum": {"rsi2": _rsi_block(closes, 2), "rsi14": _rsi_block(closes, 14)},
        "volatility": {
            "atr14": {
                "value": _r(atr),
                "pct_of_close": round(atr / last * 100.0, 2) if (atr is not None and last > 0) else None,
                "method": "wilder",
                "insufficient": atr is None,
            }
        },
        "range": {"donchian20": don_block, "high_52w": hi_block},
        "volume": {
            "relative_volume": {
                "value": rvol_value,
                "basis": "Today's volume so far vs the average at the same time of day",
                "n_prior_sessions": prior_sessions,
                "insufficient": rvol_value is None,
            }
        },
        "session_vwap": {
            "value": _r(vwap),
            "n_bars": len(today),
            "price_vs_pct": _pct(intraday_last, vwap),
            "insufficient": vwap is None,
        },
        "regime": _regime(state),
        "levels": levels,
        "disclaimer": DISCLAIMER,
    }
