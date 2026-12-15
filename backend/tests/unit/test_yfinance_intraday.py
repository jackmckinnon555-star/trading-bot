"""P.44 — YFinanceClient.intraday_bars() shape test.

Verifies the keyless intraday-bar fetch parses a yfinance DataFrame
into the platform's {ts, open, high, low, close, volume} row shape.
No live network: the yfinance `download` call is replaced with a
stub returning a hand-built pandas DataFrame.
"""
from __future__ import annotations
from datetime import datetime

import pandas as pd
import pytest

from app.modules.market_data.yfinance_client import YFinanceClient


def _fake_single_symbol_df() -> pd.DataFrame:
    idx = pd.to_datetime(
        ["2026-05-21 13:30:00", "2026-05-21 13:35:00"], utc=True
    )
    return pd.DataFrame(
        {
            "Open": [100.0, 100.5],
            "High": [101.0, 101.2],
            "Low": [99.5, 100.1],
            "Close": [100.5, 100.9],
            "Volume": [12000, 9000],
        },
        index=idx,
    )


@pytest.mark.asyncio
async def test_intraday_bars_parses_rows():
    client = YFinanceClient()
    client._available = True

    class _FakeYF:
        @staticmethod
        def download(*_args, **_kwargs):
            return _fake_single_symbol_df()

    client._yf = _FakeYF()  # type: ignore[assignment]

    out = await client.intraday_bars(["AAPL"], interval="5m", lookback_days=5)
    assert "AAPL" in out
    rows = out["AAPL"]
    assert len(rows) == 2
    first = rows[0]
    for key in ("ts", "open", "high", "low", "close", "volume"):
        assert key in first
    assert isinstance(first["ts"], datetime)
    assert first["close"] == 100.5
    assert rows[1]["close"] == 100.9


@pytest.mark.asyncio
async def test_intraday_bars_empty_on_unavailable():
    """When yfinance isn't importable, intraday_bars returns {} so
    callers fall back to synthetic prices."""
    client = YFinanceClient()
    client._available = False
    client._yf = None
    out = await client.intraday_bars(["AAPL"])
    assert out == {}


@pytest.mark.asyncio
async def test_intraday_bars_empty_on_download_error():
    """A yfinance failure must degrade to {} — never raise."""
    client = YFinanceClient()
    client._available = True

    class _BoomYF:
        @staticmethod
        def download(*_args, **_kwargs):
            raise RuntimeError("yahoo rate-limited")

    client._yf = _BoomYF()  # type: ignore[assignment]
    out = await client.intraday_bars(["AAPL", "MSFT"])
    assert out == {}
