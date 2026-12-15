"""P.92 — /api/incidents handlers, called directly with a SimpleNamespace
app.state (the test_thoughts_endpoint harness shape) over a REAL
IncidentRepo on a tmp DB, so the router contract and the repo are
exercised together without a full lifespan boot.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.api import incidents as api
from app.db.models import Base
from app.db.repos.incident_repo import IncidentRepo
from app.db.session import Database


class _Audit:
    def __init__(self):
        self.rows = []

    async def record(self, *, action, user, payload):
        self.rows.append(action)


class _KV:
    def __init__(self):
        self.data = {}

    async def get(self, key):
        return self.data.get(key)

    async def set(self, key, value):
        self.data[key] = value


@pytest.fixture
async def ctx(tmp_path):
    db = await Database.connect(f"sqlite+aiosqlite:///{tmp_path}/api.db")
    await db.run_pragmas()
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    state = SimpleNamespace(
        incident_repo=IncidentRepo(db),
        engine_state_repo=_KV(),
        audit_logger=_Audit(),
        anthropic=None,
    )
    req = SimpleNamespace(app=SimpleNamespace(state=state))
    yield req, state
    await db.close()


@pytest.mark.asyncio
async def test_list_empty_then_populated(ctx):
    req, state = ctx
    out = await api.list_incidents(req)
    assert out["incidents"] == []
    assert out["open_count"] == 0

    await state.incident_repo.upsert_occurrence(
        action="TRADE_CLOSE_FAILED", payload={"symbol": "AAPL"}
    )
    out = await api.list_incidents(req)
    assert out["open_count"] == 1
    row = out["incidents"][0]
    assert row["action"] == "TRADE_CLOSE_FAILED"
    assert row["status"] == "OPEN"
    assert row["count"] == 1


@pytest.mark.asyncio
async def test_bad_status_filter_is_a_400(ctx):
    req, _ = ctx
    with pytest.raises(HTTPException) as e:
        await api.list_incidents(req, status="WEIRD")
    assert e.value.status_code == 400


@pytest.mark.asyncio
async def test_resolve_round_trip_and_audit(ctx):
    req, state = ctx
    await state.incident_repo.upsert_occurrence(
        action="RECONCILER_DEGRADED", payload={}
    )
    row = (await api.list_incidents(req))["incidents"][0]
    out = await api.resolve_incident(
        row["id"], api.ResolveIn(note="restarted the box"), req
    )
    assert out["ok"] is True
    assert "INCIDENT_RESOLVED" in state.audit_logger.rows
    listed = await api.list_incidents(req, status="RESOLVED")
    assert listed["incidents"][0]["resolution_note"] == "restarted the box"
    # unknown id → honest 404
    with pytest.raises(HTTPException) as e:
        await api.resolve_incident(
            999, api.ResolveIn(note="x"), req
        )
    assert e.value.status_code == 404


@pytest.mark.asyncio
async def test_unwired_ledger_is_a_503_not_a_fake_empty_list(ctx):
    req, state = ctx
    state.incident_repo = None
    with pytest.raises(HTTPException) as e:
        await api.list_incidents(req)
    assert e.value.status_code == 503


@pytest.mark.asyncio
async def test_tickets_endpoints(ctx):
    req, state = ctx
    out = await api.list_repair_tickets(req)
    assert out["tickets"] == []
    assert out["rule"]["min_count"] >= 2

    # seed a ticket via the real generator path
    from app.modules.ops import repair_tickets as rt

    for _ in range(3):
        await state.incident_repo.upsert_occurrence(
            action="TRADE_CLOSE_FAILED", payload={"symbol": "AAPL"}
        )
    assert await rt.generate_repair_tickets(state) == 1
    out = await api.list_repair_tickets(req)
    assert out["open_count"] == 1
    fp = out["tickets"][0]["fingerprint"]

    ok = await api.dismiss_repair_ticket(fp, api.DismissIn(note="known"), req)
    assert ok["ok"] is True
    assert "REPAIR_TICKET_DISMISSED" in state.audit_logger.rows
    with pytest.raises(HTTPException) as e:
        await api.dismiss_repair_ticket("nope", api.DismissIn(), req)
    assert e.value.status_code == 404


@pytest.mark.asyncio
async def test_llm_draft_is_honest_when_keyless(ctx):
    req, _ = ctx
    with pytest.raises(HTTPException) as e:
        await api.draft_llm_patch("fp", req)
    assert e.value.status_code == 503
    assert "Anthropic key" in str(e.value.detail)
