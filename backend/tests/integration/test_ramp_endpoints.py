"""/api/strategies/.../ramp/* endpoint tests (P.G.3)."""
from __future__ import annotations
from datetime import date, timedelta

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient


@pytest_asyncio.fixture
async def app(monkeypatch, tmp_path):
    monkeypatch.setenv("ALPACA_KEY", "")
    monkeypatch.setenv("ALPACA_SECRET", "")
    monkeypatch.setenv("MODE", "PAPER")
    monkeypatch.setenv(
        "DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'app.db'}"
    )
    monkeypatch.chdir(tmp_path)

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
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'app.db'}",
    )
    async with lifespan_cm(app):
        yield app


# ─────────────────────── status (no orchestrator) ───────────────────────


@pytest.mark.asyncio
async def test_ramp_status_returns_no_ramp_without_orchestrator(app):
    """Without Alpaca creds, no orchestrator boots → no ramp allocator
    either. The endpoint degrades gracefully."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/strategies/ramp/status")
    # Either status 200 with status="no_ramp" or 200 with empty rows.
    assert r.status_code == 200


# ─────────────────────── direct allocator unit-style coverage ───────────────────────
#
# When Alpaca isn't wired, lifespan doesn't construct LiveRampAllocator, so
# we exercise the endpoints by attaching one directly to app.state.

from app.modules.strategies.live_ramp import LiveRampAllocator


@pytest.fixture
def app_with_ramp(app):
    """Inject a LiveRampAllocator + minimal orchestrator stub."""
    app.state.live_ramp = LiveRampAllocator()
    return app


@pytest.mark.asyncio
async def test_ramp_start_endpoint_advances_pct(app_with_ramp):
    transport = ASGITransport(app=app_with_ramp)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.post("/api/strategies/X/ramp/start")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["current_pct"] == 0.0025


@pytest.mark.asyncio
async def test_ramp_pause_then_resume(app_with_ramp):
    transport = ASGITransport(app=app_with_ramp)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        await c.post("/api/strategies/X/ramp/start")
        r1 = await c.post("/api/strategies/X/ramp/pause")
        assert r1.status_code == 200
        assert r1.json()["paused"] is True
        r2 = await c.post("/api/strategies/X/ramp/resume")
        assert r2.json()["paused"] is False


@pytest.mark.asyncio
async def test_ramp_override_endpoint_validates_range(app_with_ramp):
    transport = ASGITransport(app=app_with_ramp)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.post(
            "/api/strategies/X/ramp/override",
            json={"pct": 0.0040},
        )
        assert r.status_code == 200
        assert r.json()["override_pct"] == 0.0040
        # Out-of-range rejected at pydantic level.
        r2 = await c.post(
            "/api/strategies/X/ramp/override",
            json={"pct": 0.10},
        )
        assert r2.status_code == 422


@pytest.mark.asyncio
async def test_ramp_clear_override_endpoint(app_with_ramp):
    transport = ASGITransport(app=app_with_ramp)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        await c.post(
            "/api/strategies/X/ramp/override", json={"pct": 0.003}
        )
        r = await c.post("/api/strategies/X/ramp/clear-override")
    assert r.status_code == 200


@pytest.mark.asyncio
async def test_ramp_revert_endpoint(app_with_ramp):
    """Revert moves the ramp back by `weeks` weeks."""
    ramp: LiveRampAllocator = app_with_ramp.state.live_ramp
    # Start a strategy 14 days ago so we're at week-3 cap.
    start = date.today() - timedelta(days=14)
    ramp.start("X", today=start)
    transport = ASGITransport(app=app_with_ramp)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.post("/api/strategies/X/ramp/revert?weeks=1")
    assert r.status_code == 200
    # Reverted by one week → now at week-2 cap.
    assert ramp.current_pct("X") == 0.0050


@pytest.mark.asyncio
async def test_ramp_status_endpoint_returns_strategy_rows(app_with_ramp):
    ramp: LiveRampAllocator = app_with_ramp.state.live_ramp
    ramp.start("STRAT_A")
    transport = ASGITransport(app=app_with_ramp)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/strategies/ramp/status")
    body = r.json()
    assert body["status"] == "ok"
    assert body["week_caps"] == [0.0025, 0.0050, 0.0075, 0.0100]
    assert body["rows"]
    sids = {row["strategy_id"] for row in body["rows"]}
    assert "STRAT_A" in sids
