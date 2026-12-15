"""P.45.AA — /api/live-trading/clear-kill-flag + kill_flag meta block.

Validates the new operator-facing endpoint that lets the dashboard
clear the persistent live-trading kill flag, plus the parsed
``kill_flag`` block now returned by ``GET /api/live-trading/lock-status``.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient


@pytest_asyncio.fixture
async def app(monkeypatch, tmp_path):
    """Boot a real lifespan in DEMO mode (no creds)."""
    monkeypatch.setenv("ALPACA_KEY", "")
    monkeypatch.setenv("ALPACA_SECRET", "")
    monkeypatch.setenv("MODE", "")
    monkeypatch.setenv("DEMO_REPLAY_LOOP", "0")
    monkeypatch.setenv(
        "DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'app.db'}"
    )
    monkeypatch.chdir(tmp_path)

    # Point the kill flag at tmp_path so each test starts clean.
    import app.modules.executor.live_trading_lock as ltl
    monkeypatch.setattr(ltl, "DATA_DIR", tmp_path)
    monkeypatch.setattr(ltl, "KILL_FLAG", tmp_path / "live_trading_kill.flag")

    from app.config import Settings
    from app.db.models import Base
    from app.db.session import Database
    from app.lifespan import lifespan as lifespan_cm
    from app.main import create_app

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
        yield app, tmp_path


# ─────────────────────────── lock-status meta block ───────────────────────────


@pytest.mark.asyncio
async def test_lock_status_includes_kill_flag_block_when_present(
    app, monkeypatch
):
    inst, tmp_path = app
    from app.modules.executor.live_trading_lock import LiveTradingLock

    # Pre-write a kill flag with an `until` 3 days out.
    until = datetime.now(UTC) + timedelta(days=3)
    LiveTradingLock.write_kill_flag(
        until=until,
        tier="KILL_7D",
        reason="DAILY_LOSS_10PCT_7D",
        loss_pct=-0.103,
    )

    transport = ASGITransport(app=inst)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/live-trading/lock-status")
    body = r.json()
    assert r.status_code == 200
    assert body["status"] == "ok"
    kf = body.get("kill_flag")
    assert kf is not None, "kill_flag block missing from lock-status"
    assert kf["until"].startswith(until.isoformat()[:19])
    assert kf["expired"] is False
    assert kf["tier"] == "KILL_7D"
    assert kf["reason"] == "DAILY_LOSS_10PCT_7D"
    assert abs(kf["loss_pct"] - (-0.103)) < 1e-6
    # The corresponding gate must FAIL.
    kill_gate = next(g for g in body["gates"] if g["key"] == "kill_flag")
    assert kill_gate["passing"] is False


@pytest.mark.asyncio
async def test_lock_status_kill_flag_block_none_when_no_flag(app):
    inst, _tmp_path = app
    transport = ASGITransport(app=inst)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/live-trading/lock-status")
    body = r.json()
    assert r.status_code == 200
    assert body.get("kill_flag") is None


# ─────────────────────────── clear-kill-flag endpoint ───────────────────────────


@pytest.mark.asyncio
async def test_clear_kill_flag_requires_confirm(app):
    inst, tmp_path = app
    from app.modules.executor.live_trading_lock import LiveTradingLock

    LiveTradingLock.write_kill_flag(
        until=datetime.now(UTC) + timedelta(days=7),
        tier="KILL_7D",
        reason="DAILY_LOSS_10PCT_7D",
        loss_pct=-0.10,
    )

    transport = ASGITransport(app=inst)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.post("/api/live-trading/clear-kill-flag", json={"confirm": False})
    assert r.status_code == 400
    # Flag still present — endpoint refused.
    assert (tmp_path / "live_trading_kill.flag").exists()


@pytest.mark.asyncio
async def test_clear_kill_flag_removes_file_and_audits(app):
    inst, tmp_path = app
    from app.modules.executor.live_trading_lock import LiveTradingLock

    LiveTradingLock.write_kill_flag(
        until=datetime.now(UTC) + timedelta(days=7),
        tier="KILL_7D",
        reason="DAILY_LOSS_10PCT_7D",
        loss_pct=-0.10,
    )
    flag_path = tmp_path / "live_trading_kill.flag"
    assert flag_path.exists()

    transport = ASGITransport(app=inst)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.post(
            "/api/live-trading/clear-kill-flag", json={"confirm": True}
        )
    assert r.status_code == 200, r.text
    body = r.json()
    # Response is the refreshed lock-status — kill_flag now None.
    assert body.get("kill_flag") is None
    # Flag actually gone from disk.
    assert not flag_path.exists()

    # And the audit row was emitted.
    audit_repo = inst.state.audit_repo
    rows = await audit_repo.recent(limit=50)
    actions = [r.action for r in rows]
    assert "LIVE_TRADING_KILL_FLAG_CLEARED" in actions


@pytest.mark.asyncio
async def test_clear_kill_flag_when_no_flag_returns_ok(app):
    """Idempotent: clearing when no flag exists still succeeds."""
    inst, _tmp_path = app
    transport = ASGITransport(app=inst)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.post(
            "/api/live-trading/clear-kill-flag", json={"confirm": True}
        )
    assert r.status_code == 200
    body = r.json()
    assert body.get("kill_flag") is None
