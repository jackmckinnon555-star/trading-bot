"""/api/pending-review endpoint tests (T1.D.3)."""
from __future__ import annotations

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient


@pytest_asyncio.fixture
async def app_demo(monkeypatch, tmp_path):
    monkeypatch.setenv("ALPACA_KEY", "")
    monkeypatch.setenv("ALPACA_SECRET", "")
    monkeypatch.setenv("MODE", "DEMO")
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
        mode="DEMO",
        demo_replay_loop=False,
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'app.db'}",
    )
    from app.lifespan import lifespan as lifespan_cm

    async with lifespan_cm(app):
        yield app


async def _seed_pending(app, **overrides):
    from app.db.repos.pending_review_repo import PendingReviewRepo

    repo = PendingReviewRepo(app.state.db)
    base = dict(
        tenant_id="default",
        strategy_id="LLM_EVENT",
        symbol="AAPL",
        side="BUY",
        proposal_json={"symbol": "AAPL", "side": "BUY"},
        rationale="LLM thesis: 8-K beat",
        confidence=0.65,
        extra_json={"thesis_source": "EDGAR"},
        window_seconds=900,
    )
    base.update(overrides)
    return await repo.create(**base)


# ─────────────────────── GET ───────────────────────


@pytest.mark.asyncio
async def test_get_lists_pending(app_demo):
    rid = await _seed_pending(app_demo)
    transport = ASGITransport(app=app_demo)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/pending-review")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    items = body["items"]
    assert any(i["id"] == rid for i in items)


@pytest.mark.asyncio
async def test_items_expose_the_proposal_mode(app_demo):
    """P.101 B3 — each row says which mode the proposal was made in; a
    pre-p50.1 row with no stamp reports null."""
    stamped = await _seed_pending(
        app_demo, extra_json={"thesis_source": "EDGAR", "mode": "paper"}
    )
    legacy = await _seed_pending(app_demo, symbol="MSFT")
    transport = ASGITransport(app=app_demo)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/pending-review")
    modes = {i["id"]: i["mode"] for i in r.json()["items"]}
    assert modes[stamped] == "PAPER"
    assert modes[legacy] is None


@pytest.mark.asyncio
async def test_get_recent_includes_decided_rows(app_demo):
    """The /recent endpoint returns rows regardless of decision."""
    rid_a = await _seed_pending(app_demo, symbol="AAPL")
    rid_b = await _seed_pending(app_demo, symbol="MSFT")
    # Decide one via the API
    transport = ASGITransport(app=app_demo)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        await c.post(
            f"/api/pending-review/{rid_a}/decide",
            json={"decision": "APPROVE", "by": "alice"},
        )
        r = await c.get("/api/pending-review/recent")
    assert r.status_code == 200
    items = r.json()["items"]
    ids = {i["id"] for i in items}
    assert rid_a in ids and rid_b in ids
    statuses = {i["id"]: i["decision"] for i in items}
    assert statuses[rid_a] == "APPROVED"
    assert statuses[rid_b] == "PENDING"


# ─────────────────────── POST decide ───────────────────────


@pytest.mark.asyncio
async def test_post_decide_approve_writes_audit_row(app_demo):
    rid = await _seed_pending(app_demo)
    transport = ASGITransport(app=app_demo)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.post(
            f"/api/pending-review/{rid}/decide",
            json={"decision": "APPROVE", "by": "alice", "reason": "looks good"},
        )
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["decision"] == "APPROVED"

    # Audit row must exist with action HITL_DECISION.
    rows = await app_demo.state.audit_repo.recent(limit=20)
    actions = [r.action for r in rows]
    assert "HITL_DECISION" in actions


@pytest.mark.asyncio
async def test_post_decide_unknown_id_returns_404(app_demo):
    transport = ASGITransport(app=app_demo)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.post(
            "/api/pending-review/99999/decide",
            json={"decision": "APPROVE"},
        )
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_post_decide_already_decided_is_idempotent(app_demo):
    """Second decide call for the same row returns 200 with the existing
    decision (not 409). PendingReviewRepo.decide is idempotent — only the
    first decision sticks."""
    rid = await _seed_pending(app_demo)
    transport = ASGITransport(app=app_demo)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        await c.post(
            f"/api/pending-review/{rid}/decide",
            json={"decision": "APPROVE", "by": "alice"},
        )
        r2 = await c.post(
            f"/api/pending-review/{rid}/decide",
            json={"decision": "REJECT", "by": "bob"},
        )
    # Second call sees a non-PENDING row → repo returns existing state.
    # API surfaces the latest read; the row's decision is APPROVED still.
    assert r2.status_code == 200
    assert r2.json()["decision"] == "APPROVED"
