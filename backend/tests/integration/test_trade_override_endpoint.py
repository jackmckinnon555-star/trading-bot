"""P.68.B — POST /api/trades/{id}/override actually executes (or honestly
records-pending) instead of silently returning ok:true while doing nothing.

Before P.68 the endpoint wrote an OverrideModel row and returned ok:true even
though the fully-built OverrideService was never called, so an operator clicking
HUMAN_SELL believed a position closed when it hadn't. These tests pin:
  * an invalid trade_id → 404 (was: accepted any id);
  * no executor wired → ok:false / status="recorded_pending" (honest);
  * executor wired → OverrideService runs + status="executed";
  * every attempt audits TRADE_OVERRIDE.
"""
from __future__ import annotations

from datetime import datetime

import pytest
from httpx import ASGITransport, AsyncClient

from app.db.models import TradeModel


async def _seed_open_trade(app, *, symbol: str = "AAPL") -> int:
    db = app.state.db
    async with db.session() as s:
        row = TradeModel(
            symbol=symbol,
            side="BUY",
            entry_time=datetime.utcnow(),
            entry_price=195.0,
            qty=10,
            status="OPEN",
        )
        s.add(row)
        await s.commit()
        await s.refresh(row)
        return row.id


async def _audit_actions(app) -> list[str]:
    repo = getattr(app.state, "audit_repo", None)
    if repo is None:
        return []
    rows = await repo.recent(limit=50)
    return [r.action for r in rows]


@pytest.mark.asyncio
async def test_override_404_on_missing_trade(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.post(
            "/api/trades/999999/override",
            json={"kind": "HUMAN_SELL", "payload": {}},
        )
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_override_recorded_pending_when_no_executor(app):
    trade_id = await _seed_open_trade(app)
    app.state.executor = None  # engine not wired

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.post(
            f"/api/trades/{trade_id}/override",
            json={"kind": "HUMAN_SELL", "payload": {}},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is False
    assert body["status"] == "recorded_pending"
    assert body["override_id"] is not None
    # Intent is still durably recorded + audited.
    assert "TRADE_OVERRIDE" in await _audit_actions(app)


@pytest.mark.asyncio
async def test_override_executes_via_service(app):
    trade_id = await _seed_open_trade(app, symbol="MSFT")

    class _FakeExec:
        def __init__(self):
            self.closed: list[tuple[int, str]] = []

        async def close(self, tid: int, *, reason: str) -> bool:
            self.closed.append((tid, reason))
            return True

    fake = _FakeExec()
    app.state.executor = fake

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.post(
            f"/api/trades/{trade_id}/override",
            json={"kind": "HUMAN_SELL", "payload": {}, "user_label": "op"},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["status"] == "executed"
    assert fake.closed == [(trade_id, "HUMAN_SELL")]
    assert "TRADE_OVERRIDE" in await _audit_actions(app)
