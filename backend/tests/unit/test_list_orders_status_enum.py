"""P.54 — `AlpacaClient.list_orders` enum mapping.

alpaca-py's `QueryOrderStatus` enum VALUES are lowercase ("open" /
"closed" / "all"); the old `QueryOrderStatus(status.upper())` raised
`ValueError: 'ALL' is not a valid QueryOrderStatus` on EVERY call —
silently breaking the Reconciler's order sync 24/7 (observed every
30s in the operator's live log).
"""
from __future__ import annotations

import asyncio
from unittest.mock import MagicMock, patch

import pytest

import app.modules.market_data.alpaca_client as ac


def _make_client():
    with patch.object(ac, "_ALPACA_AVAILABLE", True), \
         patch.object(ac, "TradingClient", MagicMock()), \
         patch.object(ac, "StockHistoricalDataClient", MagicMock()):
        return ac.AlpacaClient(api_key="PKx", secret_key="s")


@pytest.mark.parametrize("status", ["all", "ALL", "open", "closed"])
def test_list_orders_accepts_status_casing(status):
    c = _make_client()
    captured: dict = {}

    def fake_get_orders(filter):
        captured["req"] = filter
        return []

    c._trading_client.get_orders = fake_get_orders
    out = asyncio.run(c.list_orders(status=status))
    assert out == []
    from alpaca.trading.enums import QueryOrderStatus

    assert captured["req"].status == QueryOrderStatus(status.lower())


def test_list_orders_all_does_not_trip_circuit():
    """The repeated ValueError used to feed `_note_failure` — three
    Reconciler cycles opened the shared REST circuit. The fixed call
    must record a SUCCESS instead."""
    c = _make_client()
    c._trading_client.get_orders = lambda filter: []
    asyncio.run(c.list_orders(status="all"))
    assert c._cb_failures == 0
