"""P.28.D3 — Multi-broker protocol stub tests."""
from __future__ import annotations

import pytest

from app.modules.market_data.broker_protocol import (
    BrokerProtocol,
    SchwabBroker,
    TradierBroker,
)


def test_broker_protocol_is_runtime_checkable() -> None:
    """Protocol decorated with @runtime_checkable so isinstance works."""
    # Negative case: a plain object doesn't satisfy the protocol
    assert not isinstance(object(), BrokerProtocol)


@pytest.mark.asyncio
async def test_tradier_broker_raises_not_implemented() -> None:
    broker = TradierBroker(api_key="x", account_id="y")
    with pytest.raises(NotImplementedError):
        await broker.submit_bracket(
            symbol="AAPL",
            qty=1,
            side="BUY",
            entry_price=100.0,
            stop_price=99.0,
            target_price=101.0,
        )
    with pytest.raises(NotImplementedError):
        await broker.cancel_all_orders()
    with pytest.raises(NotImplementedError):
        await broker.close_all_positions()
    with pytest.raises(NotImplementedError):
        await broker.list_positions()
    with pytest.raises(NotImplementedError):
        await broker.get_account()


@pytest.mark.asyncio
async def test_tradier_health_returns_stub_marker() -> None:
    broker = TradierBroker()
    h = await broker.health()
    assert h["status"] == "STUB"
    assert h["broker"] == "tradier"
    assert h["implemented"] is False


@pytest.mark.asyncio
async def test_schwab_broker_raises_not_implemented() -> None:
    broker = SchwabBroker(api_key="x", account_id="y")
    with pytest.raises(NotImplementedError):
        await broker.submit_bracket(
            symbol="AAPL",
            qty=1,
            side="BUY",
            entry_price=100.0,
            stop_price=99.0,
            target_price=101.0,
        )


@pytest.mark.asyncio
async def test_schwab_health_returns_stub_marker() -> None:
    broker = SchwabBroker()
    h = await broker.health()
    assert h["status"] == "STUB"
    assert h["broker"] == "schwab"
    assert h["implemented"] is False
