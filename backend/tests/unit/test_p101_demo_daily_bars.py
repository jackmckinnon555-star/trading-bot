"""P.101 launch-verify finding — DEMO's "daily" bars were 5-minute bars.

`DemoBroker.daily()` asked its own `bars(timeframe="1Day")`, and `bars()`
ignores the timeframe whenever a real data source is wired (every DEMO
install since the bundled data key): it returned the last five days of
5-minute bars. The per-symbol daily cache behind every daily strategy (RSI2,
IBS, turn-of-month, the 52-week-high and cross-asset strategies), the regime
loop and the analytics panels therefore read 5-minute bars as sessions.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.modules.market_data.demo_broker import DemoBroker
from app.modules.market_data.models import Bar


def _bar(sym, ts, tf, px):
    return Bar(symbol=sym, timeframe=tf, ts=ts, open=px, high=px, low=px, close=px, volume=1000)


class _AlpacaData:
    """A data-only client: honours the timeframe it is asked for."""

    def __init__(self):
        self.calls = []

    async def bars(self, symbols, *, timeframe="5Min", start=None, end=None, limit=None):
        self.calls.append(timeframe)
        now = datetime(2026, 9, 14, 18, 0, tzinfo=UTC)
        out = {}
        for s in symbols:
            if timeframe == "1Day":
                out[s] = [_bar(s, now - timedelta(days=i), "1Day", 100 + i) for i in range(30, 0, -1)]
            else:
                out[s] = [_bar(s, now - timedelta(minutes=5 * i), "5Min", 200 + i) for i in range(60, 0, -1)]
        return out

    async def daily(self, symbols, lookback_days=30):
        return await self.bars(symbols, timeframe="1Day")


@pytest.mark.asyncio
async def test_demo_daily_bars_are_daily_not_intraday(tmp_path):
    src = _AlpacaData()
    broker = DemoBroker(cache_root=tmp_path, alpaca_data=src)
    out = await broker.daily(["SPY"], lookback_days=30)
    bars = out.get("SPY") or []
    assert bars, "the real daily source should serve daily bars"
    assert {b.timeframe for b in bars} == {"1Day"}
    assert len({b.ts.date() for b in bars}) == len(bars)      # one bar per session
    assert "1Day" in src.calls


@pytest.mark.asyncio
async def test_bars_asked_for_1day_never_returns_intraday(tmp_path):
    broker = DemoBroker(cache_root=tmp_path, alpaca_data=_AlpacaData())
    end = datetime(2026, 9, 14, 18, 0, tzinfo=UTC)
    out = await broker.bars(["SPY"], timeframe="1Day", start=end - timedelta(days=40), end=end)
    assert {b.timeframe for b in out.get("SPY") or []} <= {"1Day"}


@pytest.mark.asyncio
async def test_no_daily_source_returns_nothing_rather_than_intraday(tmp_path):
    class _IntradayOnly:
        async def bars(self, symbols, *, timeframe="5Min", start=None, end=None, limit=None):
            now = datetime(2026, 9, 14, 18, 0, tzinfo=UTC)
            return {s: [_bar(s, now - timedelta(minutes=5 * i), "5Min", 1.0) for i in range(10)]
                    for s in symbols} if timeframe != "1Day" else {}

    broker = DemoBroker(cache_root=tmp_path, alpaca_data=_IntradayOnly())
    out = await broker.daily(["SPY"], lookback_days=30)
    assert not any(out.values())    # MarketData then falls back to yfinance daily
