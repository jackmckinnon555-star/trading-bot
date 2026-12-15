"""P.A acceptance — `/api/health`, `/api/quotas`, `/api/cache` return 200
even when the broker isn't wired (dashboard-only mode).

Audit found these endpoints 500'd on first hit because they read
`market_data.finnhub._call_window` etc. from unwired components. The new
lifespan instantiates those clients regardless of broker keys, so the
endpoints should now degrade gracefully.
"""
from __future__ import annotations
import pytest


@pytest.mark.asyncio
async def test_health_returns_200_without_broker(client):
    r = await client.get("/api/health")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "OK"
    assert "providers" in body
    assert "engine" in body


@pytest.mark.asyncio
async def test_quotas_returns_200_without_broker(client):
    r = await client.get("/api/quotas")
    assert r.status_code == 200, r.text
    body = r.json()
    assert "finnhub" in body


@pytest.mark.asyncio
async def test_cache_returns_200_without_broker(client):
    r = await client.get("/api/cache")
    assert r.status_code == 200, r.text
    body = r.json()
    assert "active" in body
    assert "expired" in body


@pytest.mark.asyncio
async def test_optimizer_state_returns_200_without_broker(client):
    r = await client.get("/api/optimizer/state")
    assert r.status_code == 200, r.text
    body = r.json()
    assert "current_combo" in body
    assert body["current_combo"]["atr_stop_mult"] > 0


@pytest.mark.asyncio
async def test_training_state_returns_200_without_broker(client):
    r = await client.get("/api/training/state")
    assert r.status_code == 200, r.text
    body = r.json()
    assert "tier" in body
