"""P.41.A.3 — AgentInboxRepo tests."""
from __future__ import annotations


import pytest
import pytest_asyncio

from app.db.models import Base
from app.db.repos.agent_inbox_repo import AgentInboxRepo
from app.db.session import Database


@pytest_asyncio.fixture
async def repo(tmp_path):
    db = await Database.connect(
        f"sqlite+aiosqlite:///{tmp_path / 'inbox.db'}"
    )
    await db.run_pragmas()
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield AgentInboxRepo(db)
    await db.close()


@pytest.mark.asyncio
async def test_create_and_get(repo):
    inbox_id = await repo.create(
        source="5xx",
        path="/api/foo",
        status_code=500,
        payload={"reason": "kaboom"},
    )
    assert inbox_id > 0
    row = await repo.get(inbox_id)
    assert row is not None
    assert row["source"] == "5xx"
    assert row["status_code"] == 500
    assert row["payload"]["reason"] == "kaboom"
    assert row["consumed_at"] is None


@pytest.mark.asyncio
async def test_create_invalid_source_raises(repo):
    with pytest.raises(ValueError):
        await repo.create(source="garbage", path="/api/x", status_code=500)


@pytest.mark.asyncio
async def test_list_unconsumed_filters(repo):
    a = await repo.create(source="5xx", path="/api/a", status_code=500)
    b = await repo.create(source="4xx", path="/api/b", status_code=404)
    await repo.mark_consumed(a, by_session_id=99, outcome="fixed")

    items = await repo.list_unconsumed()
    ids = {r["id"] for r in items}
    assert b in ids
    assert a not in ids


@pytest.mark.asyncio
async def test_list_recent_includes_consumed(repo):
    a = await repo.create(source="5xx", path="/api/a", status_code=500)
    await repo.mark_consumed(a, by_session_id=1, outcome="dismissed")
    items = await repo.list_recent()
    assert any(r["id"] == a for r in items)


@pytest.mark.asyncio
async def test_count_recent_for_path_throttle(repo):
    for _ in range(3):
        await repo.create(source="5xx", path="/api/throttle-me", status_code=500)
    assert await repo.count_recent_for_path("/api/throttle-me", hours=1) == 3
    assert await repo.count_recent_for_path("/api/never-failed", hours=1) == 0


@pytest.mark.asyncio
async def test_mark_consumed_invalid_outcome_raises(repo):
    inbox_id = await repo.create(source="5xx", path="/api/x", status_code=500)
    with pytest.raises(ValueError):
        await repo.mark_consumed(inbox_id, by_session_id=1, outcome="bogus")
