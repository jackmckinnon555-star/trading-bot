"""P.100 P0.1 — /api/health surfaces whether the SDK timeouts got installed.

alpaca-py builds its own `requests.Session` and passes NO timeout, so a
hung close or cancel could block forever. `AlpacaClient` wraps
`client._session.request` at construction to fill one in — but that wrap
reaches into a PRIVATE attribute, so an SDK rename has to degrade to
today's behaviour rather than break the constructor.

Which means the only honest way to know the injection took effect against
real endpoints is to read it back. `/api/health` now reports it as
`broker_session_timeouts`; before this it was computed inside
`AlpacaClient.health()` and thrown away (the endpoint kept only `status`).
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.api.health import health


def _request(state) -> SimpleNamespace:
    return SimpleNamespace(app=SimpleNamespace(state=state))


def _market_data(alpaca_health: dict) -> SimpleNamespace:
    return SimpleNamespace(
        alpaca=SimpleNamespace(health=AsyncMock(return_value=alpaca_health)),
        anthropic=None,
        finnhub=None,
        flexis=SimpleNamespace(enabled=False),
    )


@pytest.mark.asyncio
async def test_session_timeouts_reach_the_health_payload():
    state = SimpleNamespace(
        market_data=_market_data(
            {"status": "OK", "session_timeouts": {"trading": True, "data": True}}
        )
    )
    body = await health(_request(state))
    assert body["providers"]["alpaca"] == "OK"
    assert body["broker_session_timeouts"] == {"trading": True, "data": True}


@pytest.mark.asyncio
async def test_a_failed_injection_is_visible_not_hidden():
    """The whole point: if the private-attribute wrap silently degraded,
    the operator must be able to SEE that before trusting a LIVE flatten."""
    state = SimpleNamespace(
        market_data=_market_data(
            {"status": "OK", "session_timeouts": {"trading": False, "data": True}}
        )
    )
    body = await health(_request(state))
    assert body["broker_session_timeouts"]["trading"] is False


@pytest.mark.asyncio
async def test_a_broker_with_no_such_report_is_none_not_a_guess():
    """DemoBroker (and any older client) reports no `session_timeouts`.
    None means 'not reported', never a fabricated True."""
    state = SimpleNamespace(market_data=_market_data({"status": "OK"}))
    body = await health(_request(state))
    assert body["broker_session_timeouts"] is None


@pytest.mark.asyncio
async def test_a_non_dict_report_is_refused():
    state = SimpleNamespace(
        market_data=_market_data({"status": "OK", "session_timeouts": "yes"})
    )
    body = await health(_request(state))
    assert body["broker_session_timeouts"] is None


@pytest.mark.asyncio
async def test_unwired_market_data_still_answers():
    body = await health(_request(SimpleNamespace()))
    assert body["providers"] == {"alpaca": "UNWIRED"}
    assert body["broker_session_timeouts"] is None
