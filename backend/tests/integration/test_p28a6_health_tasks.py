"""P.28.A6 — /api/health/tasks endpoint integration test.

Confirms that:
  - the endpoint exists and returns 200
  - returns `tasks` list with name/last_heartbeat_ts/alive shape
  - returns "unwired" status when heartbeat_repo absent
"""
from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.health import router as health_router
from app.db.repos.heartbeat_repo import HeartbeatRepo
from fastapi import FastAPI


@pytest.mark.asyncio
async def test_health_tasks_returns_unwired_when_no_heartbeat_repo() -> None:
    app = FastAPI()
    app.include_router(health_router)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/health/tasks")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "unwired"
    assert body["tasks"] == []


class _FakeEngineState:
    def __init__(self):
        self.store: dict = {}

    async def get(self, key: str):
        return self.store.get(key)

    async def set(self, key: str, value):
        self.store[key] = value


@pytest.mark.asyncio
async def test_health_tasks_returns_alive_loops() -> None:
    app = FastAPI()
    app.include_router(health_router)

    fake_es = _FakeEngineState()
    repo = HeartbeatRepo(engine_state_repo=fake_es)
    await repo.bump("test_loop_a", expected_interval_s=60)
    await repo.bump("test_loop_b", expected_interval_s=120)
    app.state.heartbeat_repo = repo

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/health/tasks")

    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert len(body["tasks"]) == 2
    names = sorted(t["name"] for t in body["tasks"])
    assert names == ["test_loop_a", "test_loop_b"]
    for t in body["tasks"]:
        assert "last_heartbeat_ts" in t
        assert "expected_interval_s" in t
        assert "alive" in t
        assert t["alive"] is True
