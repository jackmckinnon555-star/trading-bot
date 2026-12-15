"""P.70.D — the paid-intraday source is INERT without a key (no purchase)."""
from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.modules.market_data.intraday_source import (
    DatabentoClient,
    IntradayBarSource,
    IntradaySourceNotConfigured,
    PolygonClient,
    build_intraday_source,
)


def test_inert_without_key():
    c = PolygonClient(api_key=None)
    assert c.enabled is False
    assert isinstance(c, IntradayBarSource)  # satisfies the protocol


def test_enabled_with_key():
    assert DatabentoClient(api_key="dummy").enabled is True


@pytest.mark.asyncio
async def test_inert_fetch_raises_not_configured():
    c = PolygonClient(api_key=None)
    with pytest.raises(IntradaySourceNotConfigured):
        await c.intraday_bars(
            "AAPL", start=datetime(2026, 1, 1, tzinfo=UTC),
            end=datetime(2026, 1, 2, tzinfo=UTC),
        )


@pytest.mark.asyncio
async def test_keyed_fetch_is_scaffold_not_implemented():
    # With a key it is configured, but the real HTTP fetch is deliberately
    # unimplemented (funding a vendor is the operator's call).
    c = PolygonClient(api_key="dummy")
    with pytest.raises(NotImplementedError):
        await c.intraday_bars(
            "AAPL", start=datetime(2026, 1, 1, tzinfo=UTC),
            end=datetime(2026, 1, 2, tzinfo=UTC),
        )


def test_factory_resolves_vendor():
    assert isinstance(build_intraday_source("polygon"), PolygonClient)
    assert isinstance(build_intraday_source("databento"), DatabentoClient)


def test_factory_unknown_vendor_is_none():
    assert build_intraday_source("") is None
    assert build_intraday_source("nope") is None


def test_factory_reads_env(monkeypatch):
    monkeypatch.setenv("TRA_INTRADAY_VENDOR", "polygon")
    monkeypatch.setenv("TRA_POLYGON_API_KEY", "envkey")
    src = build_intraday_source()
    assert isinstance(src, PolygonClient)
    assert src.enabled is True  # picked the key up from the env
