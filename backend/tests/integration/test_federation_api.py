"""P.43 Phase 0 — /api/federation endpoint tests.

GET /api/federation/status returns solo-mode identity; POST
/api/federation/user-id round-trips the operator's initials.
"""
from __future__ import annotations

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient


@pytest_asyncio.fixture
async def app_booted(monkeypatch, tmp_path):
    monkeypatch.setenv("ALPACA_KEY", "")
    monkeypatch.setenv("ALPACA_SECRET", "")
    monkeypatch.setenv("MODE", "PAPER")
    monkeypatch.setenv("DEMO_REPLAY_LOOP", "0")
    monkeypatch.setenv(
        "DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'app.db'}"
    )
    monkeypatch.chdir(tmp_path)

    # Keep instance_id writes inside tmp_path.
    from app import paths as _paths
    monkeypatch.setattr(_paths, "user_data_dir", lambda: tmp_path)

    from app.config import Settings
    from app.db.models import Base
    from app.db.session import Database
    from app.main import create_app
    from app.lifespan import lifespan as lifespan_cm

    pre_db = await Database.connect(
        f"sqlite+aiosqlite:///{tmp_path / 'app.db'}"
    )
    await pre_db.run_pragmas()
    async with pre_db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await pre_db.close()

    app = create_app()
    app.state.settings = Settings(
        alpaca_key="",
        alpaca_secret="",
        mode="PAPER",
        demo_replay_loop=False,
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'app.db'}",
    )
    async with lifespan_cm(app):
        yield app


@pytest.mark.asyncio
async def test_status_returns_solo_identity(app_booted):
    transport = ASGITransport(app=app_booted)
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        r = await client.get("/api/federation/status")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["mode"] == "solo"
    assert body["team_id"] is None
    assert body["instance_id"]            # non-empty
    assert body["user_id"] == "OP"        # default before any set


@pytest.mark.asyncio
async def test_instance_id_is_stable_across_requests(app_booted):
    transport = ASGITransport(app=app_booted)
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        a = (await client.get("/api/federation/status")).json()["instance_id"]
        b = (await client.get("/api/federation/status")).json()["instance_id"]
    assert a == b


@pytest.mark.asyncio
async def test_set_user_id_round_trips(app_booted):
    transport = ASGITransport(app=app_booted)
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        post = await client.post(
            "/api/federation/user-id", json={"user_id": "jm"}
        )
        assert post.status_code == 200, post.text
        assert post.json() == {"ok": True, "user_id": "JM"}
        # Reflected on the next status read.
        status = (await client.get("/api/federation/status")).json()
        assert status["user_id"] == "JM"
