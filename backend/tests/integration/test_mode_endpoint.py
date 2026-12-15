"""/api/mode endpoint tests.

Covers:
  - GET  /api/mode                 → reports current mode + LIVE blockers
  - POST /api/mode/demo            → flips demo, persists to engine_state,
                                     soft-restarts broker stack
  - POST /api/mode/paper           → no-op when already PAPER
  - POST /api/mode/live            → refused with HTTP 409 when blockers
                                     exist (env not set / lock not unlocked)
  - mode persists across restart   → engine_state.mode survives lifespan
                                     teardown + boot
"""
from __future__ import annotations

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient


@pytest_asyncio.fixture
async def app_paper(monkeypatch, tmp_path):
    monkeypatch.setenv("ALPACA_KEY", "")
    monkeypatch.setenv("ALPACA_SECRET", "")
    monkeypatch.setenv("MODE", "PAPER")
    monkeypatch.setenv("DEMO_REPLAY_LOOP", "0")
    monkeypatch.setenv(
        "DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'app.db'}"
    )
    monkeypatch.chdir(tmp_path)

    from app.config import Settings
    from app.db.models import Base
    from app.db.session import Database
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
        mode="PAPER",
        demo_replay_loop=False,
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'app.db'}",
    )
    from app.lifespan import lifespan as lifespan_cm

    async with lifespan_cm(app):
        yield app


# ───────────────────────── GET /api/mode ─────────────────────────


@pytest.mark.asyncio
async def test_get_mode_reports_paper_baseline(app_paper):
    transport = ASGITransport(app=app_paper)
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        r = await client.get("/api/mode")
    assert r.status_code == 200
    body = r.json()
    assert body["current"] == "PAPER"
    assert body["can_demo"] is True
    assert body["can_paper"] is True
    # LIVE blocked because the in-app toggle has never been enabled in this
    # fixture. P.105 B deliberately dropped the env-var name from the gate
    # LABEL (which is what `blockers` carries verbatim): enabling LIVE is an
    # in-app, per-machine act, and naming an environment variable as the
    # headline told the operator to go do the wrong thing.
    assert body["can_live"] is False
    assert any(
        "LIVE trading enabled" in b for b in body["blockers"]["live"]
    )


# ───────────────────────── POST /api/mode/demo ─────────────────────────


@pytest.mark.asyncio
async def test_post_mode_demo_flips_and_persists(app_paper):
    transport = ASGITransport(app=app_paper)
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        r = await client.post("/api/mode/demo")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["new_mode"] == "DEMO"
    # In-memory settings reflect the switch.
    assert app_paper.state.settings.mode == "DEMO"
    # Persisted to engine_state for restart-safety.
    persisted = await app_paper.state.engine_state_repo.get("mode")
    assert persisted == "DEMO"


@pytest.mark.asyncio
async def test_demo_soft_restart_rebuilds_breaker_engine_no_reconciler(app_paper):
    """P.49.A — switching to DEMO routes through soft_restart's DEMO
    branch. It must mirror how lifespan boots DEMO:
      - `state.reconciler` is None (no real broker to reconcile against),
      - `state.engine` (the legacy alias) is set alongside orchestrator,
      - `state.daily_loss_breaker` is rebuilt (P.43 contract — the
        teardown loop nulls it; the DEMO branch must restore it).
    """
    transport = ASGITransport(app=app_paper)
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        r = await client.post("/api/mode/demo")
    assert r.status_code == 200, r.text
    assert app_paper.state.settings.mode == "DEMO"

    # 1) No reconciler in DEMO.
    assert app_paper.state.reconciler is None

    # 2) The legacy `engine` alias is set (engine-status readers depend on it).
    assert getattr(app_paper.state, "engine", None) is not None
    assert app_paper.state.engine is app_paper.state.orchestrator

    # 3) The daily-loss breaker is rebuilt (not left dead after the switch).
    breaker = getattr(app_paper.state, "daily_loss_breaker", None)
    assert breaker is not None, "DEMO soft_restart must rebuild daily_loss_breaker"
    # Mode-aware: rebuilt with mode=DEMO so the DEMO kill-flag bypass stays alive.
    assert (getattr(breaker, "mode", "") or "").upper() == "DEMO"


@pytest.mark.asyncio
async def test_post_mode_paper_when_already_paper_is_noop(app_paper):
    transport = ASGITransport(app=app_paper)
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        r = await client.post("/api/mode/paper")
    assert r.status_code == 200
    body = r.json()
    assert body["no_op"] is True


# ───────────────────────── POST /api/mode/live (gated) ─────────────────────────


@pytest.mark.asyncio
async def test_post_mode_live_refused_when_lock_blocks(app_paper):
    transport = ASGITransport(app=app_paper)
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        r = await client.post("/api/mode/live")
    assert r.status_code == 409
    body = r.json()
    assert body["detail"]["error"] == "live_unlocked_failed"
    # P.105 B — same label change as above; the 409 carries the gate labels.
    assert any(
        "LIVE trading enabled" in b for b in body["detail"]["blockers"]
    )


# ───────────────────────── persistence across restart ─────────────────────────


# P.91 Batch 6 — this one test boots the FULL lifespan twice and drives a
# real soft_restart in between; the DEMO rebuild backfills the daily cache
# over the whole 64-symbol universe, so it legitimately takes 30-60s on a
# loaded machine. The suite-wide 30s per-test timeout was clipping it and
# reporting a hang. Give it room rather than pretend the test is flaky.
@pytest.mark.timeout(180)
@pytest.mark.asyncio
async def test_mode_persists_across_lifespan_restart(monkeypatch, tmp_path):
    """Sequence:
       1. Boot app in PAPER mode
       2. Switch to DEMO via API → engine_state.mode='DEMO'
       3. Tear down lifespan
       4. Boot again, no env override → reads persisted DEMO from engine_state
    """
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

    # Phase 1 — boot, switch to DEMO.
    app1 = create_app()
    app1.state.settings = Settings(
        alpaca_key="",
        alpaca_secret="",
        mode="PAPER",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'app.db'}",
    )
    async with lifespan_cm(app1):
        async with AsyncClient(
            transport=ASGITransport(app=app1), base_url="http://t"
        ) as client:
            r = await client.post("/api/mode/demo")
            assert r.status_code == 200

    # Phase 2 — boot a fresh app instance with the same DB. The lifespan
    # should restore mode=DEMO from engine_state.
    app2 = create_app()
    app2.state.settings = Settings(
        alpaca_key="",
        alpaca_secret="",
        mode="PAPER",  # env says PAPER, but engine_state has DEMO
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'app.db'}",
    )
    async with lifespan_cm(app2):
        assert app2.state.settings.mode == "DEMO", (
            "lifespan must restore persisted mode across restart"
        )
