"""P.41.J — /api/trades?include_baseline merges baseline trades into the
primary trade-log response.

Operator-facing fix: dashboard's OpenPositions + TodayTrades read
this endpoint. Without the merge, the operator sees an empty trade
log even when baseline IS actively trading.
"""
from __future__ import annotations

from datetime import datetime

import pytest
from httpx import ASGITransport, AsyncClient

from app.db.models import BaselineBookModel, BaselineTradeModel


async def _seed_baseline_open_trade(app):
    db = app.state.db
    now = datetime.utcnow()
    async with db.session() as s:
        book = BaselineBookModel(
            tenant_id="default",
            strategy_id="MOMENTUM_V2",
            starting_equity=10_000.0,
            current_equity=10_000.0,
        )
        s.add(book)
        await s.commit()
        await s.refresh(book)
        s.add(
            BaselineTradeModel(
                tenant_id="default",
                book_id=book.id,
                strategy_id="MOMENTUM_V2",
                symbol="AAPL",
                side="BUY",
                entry_time=now,
                entry_price=195.0,
                qty=10,
                status="OPEN",
            )
        )
        await s.commit()


@pytest.mark.asyncio
async def test_default_includes_baseline(app):
    """`GET /api/trades` (no params) returns baseline rows with
    source="BASELINE"."""
    await _seed_baseline_open_trade(app)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/trades")
    assert r.status_code == 200
    rows = r.json()
    baseline_rows = [row for row in rows if row.get("source") == "BASELINE"]
    assert len(baseline_rows) >= 1
    assert baseline_rows[0]["symbol"] == "AAPL"
    assert baseline_rows[0]["strategy_id"] == "MOMENTUM_V2"


@pytest.mark.asyncio
async def test_explicit_include_baseline_true(app):
    """`?include_baseline=true` is the same as default."""
    await _seed_baseline_open_trade(app)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/trades?include_baseline=true")
    assert r.status_code == 200
    rows = r.json()
    assert any(row.get("source") == "BASELINE" for row in rows)


@pytest.mark.asyncio
async def test_include_baseline_false_excludes_baseline(app):
    """`?include_baseline=false` returns the legacy primary-only view."""
    await _seed_baseline_open_trade(app)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/trades?include_baseline=false")
    assert r.status_code == 200
    rows = r.json()
    assert not any(row.get("source") == "BASELINE" for row in rows)
