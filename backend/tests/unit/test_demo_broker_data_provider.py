"""P.49 — DemoBroker prefers the Alpaca DATA feed, falls back to
yfinance, then synthetic — and reports which via `data_provider`.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from unittest.mock import AsyncMock

from app.modules.market_data.demo_broker import DemoBroker
from app.modules.market_data.models import Bar


def _bar(sym="AAPL"):
    return Bar(
        symbol=sym, timeframe="5Min", ts=datetime.now(UTC),
        open=1.0, high=1.1, low=0.9, close=1.05, volume=1000,
    )


def _yf_rows():
    return {
        "AAPL": [
            {
                "ts": datetime.now(UTC), "open": 1.0, "high": 1.1,
                "low": 0.9, "close": 1.05, "volume": 1000,
            }
        ]
    }


def test_prefers_alpaca_data(tmp_path):
    alpaca = AsyncMock()
    alpaca.bars = AsyncMock(return_value={"AAPL": [_bar()]})
    yf = AsyncMock()
    yf.intraday_bars = AsyncMock(return_value=_yf_rows())
    b = DemoBroker(cache_root=tmp_path, alpaca_data=alpaca, yfinance=yf)
    out = asyncio.run(b._fetch_real_bars(["AAPL"]))
    assert out and "AAPL" in out
    assert b.data_provider == "alpaca"
    # yfinance must NOT have been called when Alpaca succeeded.
    yf.intraday_bars.assert_not_awaited()


def test_falls_back_to_yfinance_on_alpaca_error(tmp_path):
    alpaca = AsyncMock()
    alpaca.bars = AsyncMock(side_effect=RuntimeError("429 rate limited"))
    yf = AsyncMock()
    yf.intraday_bars = AsyncMock(return_value=_yf_rows())
    b = DemoBroker(cache_root=tmp_path, alpaca_data=alpaca, yfinance=yf)
    out = asyncio.run(b._fetch_real_bars(["AAPL"]))
    assert out and "AAPL" in out
    assert b.data_provider == "yfinance"
    yf.intraday_bars.assert_awaited()


def test_falls_back_to_yfinance_on_empty_alpaca(tmp_path):
    alpaca = AsyncMock()
    alpaca.bars = AsyncMock(return_value={})
    yf = AsyncMock()
    yf.intraday_bars = AsyncMock(return_value=_yf_rows())
    b = DemoBroker(cache_root=tmp_path, alpaca_data=alpaca, yfinance=yf)
    out = asyncio.run(b._fetch_real_bars(["AAPL"]))
    assert b.data_provider == "yfinance"
    assert out


def test_no_sources_returns_empty(tmp_path):
    b = DemoBroker(cache_root=tmp_path, alpaca_data=None, yfinance=None)
    out = asyncio.run(b._fetch_real_bars(["AAPL"]))
    assert out == {}
    # provider stays at its synthetic default.
    assert b.data_provider == "synthetic"


def test_health_exposes_data_provider(tmp_path):
    b = DemoBroker(cache_root=tmp_path, alpaca_data=None, yfinance=None)
    h = asyncio.run(b.health())
    assert "data_provider" in h
    assert "data_source" in h


def test_fetch_forwards_lookback_window(tmp_path):
    # P.49.B — `_fetch_real_bars` forwards `lookback_days` to the Alpaca
    # data client `start`, so the 60s refresh can request a small window
    # instead of re-downloading 5 days of history every minute.
    alpaca = AsyncMock()
    alpaca.bars = AsyncMock(return_value={"AAPL": [_bar()]})
    b = DemoBroker(cache_root=tmp_path, alpaca_data=alpaca, yfinance=None)
    asyncio.run(b._fetch_real_bars(["AAPL"], lookback_days=2))
    _args, kwargs = alpaca.bars.call_args
    age_days = (datetime.now(UTC) - kwargs["start"]).total_seconds() / 86400.0
    assert 1.5 < age_days < 2.5  # ~2 days, not the 5-day warmup window


def test_prefill_keeps_wide_window(tmp_path):
    # The default (used by boot warmup + bars()) stays at 5 days.
    alpaca = AsyncMock()
    alpaca.bars = AsyncMock(return_value={"AAPL": [_bar()]})
    b = DemoBroker(cache_root=tmp_path, alpaca_data=alpaca, yfinance=None)
    asyncio.run(b._fetch_real_bars(["AAPL"]))  # default lookback
    _args, kwargs = alpaca.bars.call_args
    age_days = (datetime.now(UTC) - kwargs["start"]).total_seconds() / 86400.0
    assert 4.5 < age_days < 5.5  # ~5 days
