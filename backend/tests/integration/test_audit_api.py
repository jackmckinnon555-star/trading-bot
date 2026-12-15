"""/api/audit/* endpoint tests (P.17.4)."""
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
        mode="PAPER",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'app.db'}",
    )
    async with lifespan_cm(app):
        yield app


# ─────────────────────── /recent ───────────────────────


@pytest.mark.asyncio
async def test_recent_returns_seeded_engine_start_only(app):
    """Lifespan emits an ENGINE_START audit row. /recent on a fresh DB
    returns just that one row."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/audit/recent")
    body = r.json()
    assert r.status_code == 200
    assert body["status"] == "ok"
    actions = [i["action"] for i in body["items"]]
    assert "ENGINE_START" in actions


@pytest.mark.asyncio
async def test_recent_returns_seeded_rows(app):
    audit = app.state.audit_logger
    await audit.record(action="LLM_THESIS_PASS", user="system",
                        payload={"strategy_id": "LLM_EVENT", "symbol": "AAPL"})
    await audit.record(action="HITL_REVIEW_REQUESTED", user="system",
                        payload={"strategy_id": "LLM_EVENT"})
    await audit.record(action="STRATEGY_TRADE_SUBMITTED", user="system",
                        payload={"strategy_id": "MOMENTUM_V2"})

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/audit/recent?limit=10")
    body = r.json()
    actions = [i["action"] for i in body["items"]]
    assert "LLM_THESIS_PASS" in actions
    assert "HITL_REVIEW_REQUESTED" in actions
    assert "STRATEGY_TRADE_SUBMITTED" in actions


@pytest.mark.asyncio
async def test_recent_unwraps_hash_chain_envelope(app):
    """P.45 — audit rows persist the hash-chain envelope
    ({payload, prev_hash, entry_hash}) in `payload_json`. /recent must
    return the INNER event payload so consumers (DecisionFeed,
    AuditDrawer) read `payload.symbol` / `payload.strategy_id`
    directly — not one level too shallow."""
    audit = app.state.audit_logger
    await audit.record(
        action="STRATEGY_TRADE_SUBMITTED",
        user="system",
        payload={"strategy_id": "MOMENTUM_V2", "symbol": "NVDA", "side": "BUY"},
    )
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/audit/recent?action=STRATEGY_TRADE_SUBMITTED")
    body = r.json()
    row = next(
        i for i in body["items"] if i["action"] == "STRATEGY_TRADE_SUBMITTED"
    )
    p = row["payload"]
    # Inner event fields sit at the top level of `payload`.
    assert p.get("symbol") == "NVDA"
    assert p.get("strategy_id") == "MOMENTUM_V2"
    assert p.get("side") == "BUY"
    # The hash-chain envelope keys must not leak into the display payload.
    assert "entry_hash" not in p
    assert "prev_hash" not in p
    assert "payload" not in p


@pytest.mark.asyncio
async def test_action_prefix_filter_narrows(app):
    audit = app.state.audit_logger
    await audit.record(action="LLM_THESIS_PASS", user="system", payload={})
    await audit.record(action="LLM_THESIS_REJECTED", user="system", payload={})
    await audit.record(action="HITL_REVIEW_REQUESTED", user="system", payload={})

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/audit/recent?action_prefix=LLM_&limit=10")
    body = r.json()
    actions = [i["action"] for i in body["items"]]
    assert all(a.startswith("LLM_") for a in actions)
    assert "HITL_REVIEW_REQUESTED" not in actions


@pytest.mark.asyncio
async def test_action_exact_filter_list(app):
    audit = app.state.audit_logger
    await audit.record(action="LLM_THESIS_PASS", user="system", payload={})
    await audit.record(action="LLM_THESIS_REJECTED", user="system", payload={})
    await audit.record(action="STRATEGY_AUTO_DISABLED", user="system", payload={})

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get(
            "/api/audit/recent?action=LLM_THESIS_REJECTED,STRATEGY_AUTO_DISABLED"
        )
    body = r.json()
    actions = {i["action"] for i in body["items"]}
    assert actions == {"LLM_THESIS_REJECTED", "STRATEGY_AUTO_DISABLED"}


@pytest.mark.asyncio
async def test_recent_clamps_limit(app):
    """Limit is clamped to [1, 500]."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/audit/recent?limit=999999")
    assert r.status_code == 200


# ─────────────────────── /llm-cost ───────────────────────


@pytest.mark.asyncio
async def test_llm_cost_returns_ok_action_when_no_spend(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/audit/llm-cost")
    body = r.json()
    assert body["status"] == "ok"
    assert body["cumulative_usd"] == 0.0
    assert body["action"] == "OK"


@pytest.mark.asyncio
async def test_llm_cost_reflects_persisted_spend(app):
    """Seed the engine_state with spend rows; endpoint computes the
    decision using the live governor."""
    today = date.today()
    spend = {(today - timedelta(days=i)).isoformat(): 8.0 for i in range(30)}
    await app.state.engine_state_repo.set("llm_spend_daily", spend)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/audit/llm-cost")
    body = r.json()
    assert body["status"] == "ok"
    # 30 * $8 = $240 → 96% of $250 budget → WARN (>= 80%, < 100%)
    assert body["action"] == "WARN"
    assert body["cumulative_usd"] == pytest.approx(240.0)
