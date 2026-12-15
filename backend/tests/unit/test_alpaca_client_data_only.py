"""P.49 — AlpacaClient data_only guard.

A data-only client (the bundled paper DATA key) must build NO
TradingClient and hard-raise on every trading/account method, while
data methods stay usable. This is defense-in-depth: even if the data
key were somehow handed to a trading path, it physically cannot place
an order.
"""
from __future__ import annotations

import asyncio
from unittest.mock import MagicMock, patch

import pytest

import app.modules.market_data.alpaca_client as ac


def _make(data_only: bool):
    with patch.object(ac, "_ALPACA_AVAILABLE", True), \
         patch.object(ac, "TradingClient", MagicMock()), \
         patch.object(ac, "StockHistoricalDataClient", MagicMock()):
        return ac.AlpacaClient(
            api_key="PKx", secret_key="s", data_only=data_only
        )


def test_data_only_builds_no_trading_client():
    c = _make(True)
    assert c._trading_client is None
    assert c._data is not None
    assert c._data_only is True


def test_data_only_trading_property_raises():
    c = _make(True)
    with pytest.raises(RuntimeError, match="data-only"):
        _ = c._trading


def test_data_only_get_account_raises():
    c = _make(True)
    with pytest.raises(RuntimeError, match="data-only"):
        asyncio.run(c.get_account())


def test_data_only_health_skips_account_probe():
    c = _make(True)
    h = asyncio.run(c.health())
    assert h["data_only"] is True
    assert h["status"] == "OK"
    assert "equity" not in h


def test_non_data_only_has_trading_client():
    c = _make(False)
    assert c._trading_client is not None
    assert c._trading is c._trading_client
    assert c._data_only is False
