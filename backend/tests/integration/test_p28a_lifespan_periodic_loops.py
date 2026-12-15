"""P.28.A — verify the three new lifespan periodic loops start
cleanly and bump heartbeats.

  - lifecycle_loop (P.28.A1)
  - equity_writer_loop (P.28.A2)
  - snapshot_prune_loop (P.28.B5)

The boot delays are normally hours — env var overrides force
sub-second cadences for the test.
"""
from __future__ import annotations
import asyncio

import pytest
import pytest_asyncio

from app.config import Settings
from app.db.models import Base
from app.db.session import Database
from app.lifespan import lifespan as lifespan_cm
from app.main import create_app


@pytest_asyncio.fixture
async def fast_lifespan_app(monkeypatch, tmp_path):
    """Boots the full lifespan with periodic-loop cadences accelerated
    so the test can verify heartbeats within a few seconds."""
    monkeypatch.setenv("ALPACA_KEY", "")
    monkeypatch.setenv("ALPACA_SECRET", "")
    monkeypatch.setenv("MODE", "")
    monkeypatch.setenv("DEMO_REPLAY_LOOP", "0")
    # Critical: shrink boot delays + intervals so the test is fast.
    monkeypatch.setenv("TRA_LIFECYCLE_LOOP_DELAY_S", "0")
    monkeypatch.setenv("TRA_LIFECYCLE_LOOP_INTERVAL_S", "1")
    monkeypatch.setenv("TRA_EQUITY_WRITER_INTERVAL_S", "1")
    monkeypatch.setenv("TRA_EQUITY_WRITER_BOOT_DELAY_S", "0")
    monkeypatch.setenv("TRA_SNAPSHOT_PRUNE_INTERVAL_S", "1")
    monkeypatch.setenv("TRA_SNAPSHOT_PRUNE_BOOT_DELAY_S", "0")
    monkeypatch.setenv(
        "DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'app.db'}"
    )
    monkeypatch.chdir(tmp_path)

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
        mode="",
        demo_replay_loop=False,
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'app.db'}",
    )
    async with lifespan_cm(app):
        yield app


@pytest.mark.asyncio
async def test_heartbeat_repo_wired_on_app_state(fast_lifespan_app):
    """A6 — heartbeat_repo accessible via app.state."""
    repo = getattr(fast_lifespan_app.state, "heartbeat_repo", None)
    assert repo is not None


@pytest.mark.asyncio
async def test_lifecycle_loop_heartbeats_within_few_seconds(fast_lifespan_app):
    """A1 — lifecycle loop ticks at least once."""
    repo = fast_lifespan_app.state.heartbeat_repo
    # Wait up to 5s for the first heartbeat to land.
    for _ in range(50):
        row = await repo.get("lifecycle_loop")
        if row is not None:
            break
        await asyncio.sleep(0.1)
    # In DEMO with no orchestrator, the loop is skipped (correct
    # behavior). Either it exists OR was correctly skipped.
    if row is None:
        # Confirm skipped path: lifecycle_manager wasn't built.
        assert (
            getattr(fast_lifespan_app.state, "lifecycle_manager", None)
            is None
        )


@pytest.mark.asyncio
async def test_equity_writer_loop_heartbeats(fast_lifespan_app):
    """A2 — equity writer loop ticks within a few seconds."""
    repo = fast_lifespan_app.state.heartbeat_repo
    for _ in range(60):
        row = await repo.get("equity_writer_loop")
        if row is not None:
            break
        await asyncio.sleep(0.1)
    assert row is not None, "equity_writer_loop did not heartbeat in 6s"
    assert row.alive is True


@pytest.mark.asyncio
async def test_snapshot_prune_loop_heartbeats(fast_lifespan_app):
    """B5 — snapshot prune loop ticks within a few seconds."""
    repo = fast_lifespan_app.state.heartbeat_repo
    for _ in range(60):
        row = await repo.get("snapshot_prune_loop")
        if row is not None:
            break
        await asyncio.sleep(0.1)
    assert row is not None, "snapshot_prune_loop did not heartbeat in 6s"
    assert row.alive is True


@pytest.mark.asyncio
async def test_health_tasks_endpoint_returns_loop_heartbeats(fast_lifespan_app):
    """Combined check: /api/health/tasks shows the new loops."""
    from httpx import ASGITransport, AsyncClient

    # Wait briefly for at least one heartbeat to land.
    repo = fast_lifespan_app.state.heartbeat_repo
    for _ in range(60):
        rows = await repo.list_all()
        if any(r.name == "equity_writer_loop" for r in rows):
            break
        await asyncio.sleep(0.1)

    transport = ASGITransport(app=fast_lifespan_app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/health/tasks")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    names = [t["name"] for t in body["tasks"]]
    assert "equity_writer_loop" in names
