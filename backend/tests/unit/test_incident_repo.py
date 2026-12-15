"""P.92 Part B — the incident ledger: the app's memory of its own failures."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.db.models import Base
from app.db.repos.incident_repo import IncidentRepo, fingerprint_for
from app.db.session import Database


@pytest.fixture
async def repo(tmp_path):
    db = await Database.connect(f"sqlite+aiosqlite:///{tmp_path}/inc.db")
    await db.run_pragmas()
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield IncidentRepo(db)
    await db.close()


def test_fingerprint_uses_stable_keys_only():
    fp = fingerprint_for(
        "TRADE_CLOSE_FAILED",
        {"symbol": "AAPL", "strategy_id": "ORB", "pnl": -42.0, "ts": "x"},
    )
    assert fp == "TRADE_CLOSE_FAILED:strategy_id=ORB:symbol=AAPL"
    # values/timestamps never participate — recurrence must collapse.
    fp2 = fingerprint_for(
        "TRADE_CLOSE_FAILED",
        {"symbol": "AAPL", "strategy_id": "ORB", "pnl": -999.0, "ts": "y"},
    )
    assert fp == fp2


@pytest.mark.asyncio
async def test_first_occurrence_opens_an_incident(repo):
    fp = await repo.upsert_occurrence(
        action="TRADE_CLOSE_FAILED", payload={"symbol": "AAPL"}
    )
    rows = await repo.list_recent()
    assert len(rows) == 1
    r = rows[0]
    assert r.fingerprint == fp
    assert r.count == 1
    assert r.status == "OPEN"
    assert await repo.open_count() == 1


@pytest.mark.asyncio
async def test_recurrence_increments_not_duplicates(repo):
    for _ in range(3):
        await repo.upsert_occurrence(
            action="TRADE_CLOSE_FAILED", payload={"symbol": "AAPL"}
        )
    rows = await repo.list_recent()
    assert len(rows) == 1
    assert rows[0].count == 3


@pytest.mark.asyncio
async def test_distinct_symbols_are_distinct_incidents(repo):
    await repo.upsert_occurrence(
        action="TRADE_CLOSE_FAILED", payload={"symbol": "AAPL"}
    )
    await repo.upsert_occurrence(
        action="TRADE_CLOSE_FAILED", payload={"symbol": "TSLA"}
    )
    assert len(await repo.list_recent()) == 2


@pytest.mark.asyncio
async def test_resolve_and_reopen_on_recurrence(repo):
    await repo.upsert_occurrence(action="RECONCILER_DEGRADED", payload={})
    row = (await repo.list_recent())[0]
    assert await repo.resolve(row.id, note="restarted the box") is True
    assert await repo.open_count() == 0

    # it happened again — the resolution did not hold: REOPEN, count keeps.
    await repo.upsert_occurrence(action="RECONCILER_DEGRADED", payload={})
    row = (await repo.list_recent())[0]
    assert row.status == "OPEN"
    assert row.count == 2
    assert "REOPENED" in (row.resolution_note or "")


@pytest.mark.asyncio
async def test_auto_resolve_pairs(repo):
    await repo.upsert_occurrence(
        action="LIVE_BROKER_READ_STALLED", payload={}
    )
    assert await repo.open_count() == 1
    handled = await repo.auto_resolve(
        recovery_action="LIVE_BROKER_READ_RECOVERED"
    )
    assert handled is True
    assert await repo.open_count() == 0
    row = (await repo.list_recent())[0]
    assert row.resolved_by == "auto"
    # a non-paired action is a no-op
    assert await repo.auto_resolve(recovery_action="SOMETHING_ELSE") is False


@pytest.mark.asyncio
async def test_open_recurring_rule(repo):
    for _ in range(3):
        await repo.upsert_occurrence(
            action="TRADE_CLOSE_FAILED", payload={"symbol": "AAPL"}
        )
    await repo.upsert_occurrence(
        action="RECONCILER_DEGRADED", payload={}
    )  # count 1 — below the rule
    hits = await repo.open_recurring(min_count=3, window_days=14)
    assert [h.action for h in hits] == ["TRADE_CLOSE_FAILED"]


@pytest.mark.asyncio
async def test_prune_keeps_open_incidents(repo):
    await repo.upsert_occurrence(action="TRADE_CLOSE_FAILED", payload={})
    await repo.upsert_occurrence(action="RECONCILER_DEGRADED", payload={})
    row = (await repo.list_recent())[1]
    await repo.resolve(row.id, note="done")
    # age both far past the cutoff
    from sqlalchemy import update

    from app.db.models import IncidentModel

    old = (datetime.now(UTC) - timedelta(days=400)).replace(tzinfo=None)
    async with repo.db.session() as s:
        await s.execute(update(IncidentModel).values(last_seen=old))
        await s.commit()
    dropped = await repo.prune(older_than_days=365, keep_open=True)
    assert dropped == 1  # only the RESOLVED one
    remaining = await repo.list_recent()
    assert len(remaining) == 1
    assert remaining[0].status == "OPEN"
