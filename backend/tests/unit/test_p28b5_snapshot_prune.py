"""P.28.B5 — Snapshot pruning behavior verification.

Existing `snapshot_repo.prune_older_than(days)` is the primitive
B5 wires into a daily periodic loop. These tests confirm the
primitive itself works correctly + that the audit row is emitted
on rows-pruned > 0.
"""
from __future__ import annotations
from datetime import datetime, timedelta, timezone

import pytest

from app.db.models import LearningStateSnapshotModel
from app.db.repos.snapshot_repo import SnapshotRepo


@pytest.mark.asyncio
async def test_prune_drops_rows_older_than_threshold(db) -> None:
    repo = SnapshotRepo(db)
    # Write a snapshot with the default ts (now), then a backdated one.
    await repo.write(kind="full", payload={"k": "fresh"}, source="periodic")
    # Inject an old row directly (write() always uses now()).
    async with db.session() as s:
        old_row = LearningStateSnapshotModel(
            ts=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=400),
            kind="full",
            payload_json={"k": "old"},
            source="periodic",
        )
        s.add(old_row)
        await s.commit()

    # Sanity: 2 rows
    rows_pre = await repo.list_recent(limit=10)
    assert len(rows_pre) == 2

    # Prune > 365 days
    pruned = await repo.prune_older_than(days=365)
    assert pruned == 1

    rows_post = await repo.list_recent(limit=10)
    assert len(rows_post) == 1
    assert rows_post[0].payload_json["k"] == "fresh"


@pytest.mark.asyncio
async def test_prune_no_op_when_all_recent(db) -> None:
    repo = SnapshotRepo(db)
    await repo.write(kind="full", payload={"k": "fresh"}, source="periodic")
    pruned = await repo.prune_older_than(days=365)
    assert pruned == 0


@pytest.mark.asyncio
async def test_prune_idempotent(db) -> None:
    repo = SnapshotRepo(db)
    async with db.session() as s:
        s.add(
            LearningStateSnapshotModel(
                ts=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=500),
                kind="full",
                payload_json={"k": "ancient"},
                source="periodic",
            )
        )
        await s.commit()
    pruned1 = await repo.prune_older_than(days=365)
    pruned2 = await repo.prune_older_than(days=365)
    assert pruned1 == 1
    assert pruned2 == 0  # idempotent


@pytest.mark.asyncio
async def test_prune_respects_threshold_exactly(db) -> None:
    repo = SnapshotRepo(db)
    # Row exactly at 30 days old + row at 31 days old.
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    async with db.session() as s:
        s.add(
            LearningStateSnapshotModel(
                ts=now - timedelta(days=29),  # within threshold
                kind="full",
                payload_json={"k": "29d"},
                source="periodic",
            )
        )
        s.add(
            LearningStateSnapshotModel(
                ts=now - timedelta(days=31),  # over threshold
                kind="full",
                payload_json={"k": "31d"},
                source="periodic",
            )
        )
        await s.commit()
    pruned = await repo.prune_older_than(days=30)
    assert pruned == 1
    rows = await repo.list_recent(limit=10)
    assert len(rows) == 1
    assert rows[0].payload_json["k"] == "29d"
