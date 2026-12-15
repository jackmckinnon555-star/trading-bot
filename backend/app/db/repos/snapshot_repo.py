"""Snapshot repository — time-machine support (P.27.A).

Persists periodic dumps of the bot's learning state so the operator
can replay any past moment. Schema in 0012_learning_snapshots.

Operations:
  - `write(kind, payload, source)` — append a snapshot row
  - `latest_before(ts, kind)`        — find the closest snapshot ≤ ts
  - `between(ts_from, ts_to, kind)`  — list snapshots in window
  - `prune_older_than(days)`         — periodic cleanup
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, desc, select

from app.db.models import LearningStateSnapshotModel


class SnapshotRepo:
    def __init__(self, db) -> None:
        self.db = db

    async def write(
        self,
        *,
        kind: str,
        payload: dict[str, Any] | None,
        source: str = "periodic",
    ) -> int:
        row = LearningStateSnapshotModel(
            kind=kind,
            payload_json=payload or {},
            source=source,
        )
        async with self.db.session() as s:
            s.add(row)
            await s.commit()
            await s.refresh(row)
            return int(row.id)

    async def latest_before(
        self,
        *,
        ts: datetime,
        kind: str = "engine_state",
    ) -> LearningStateSnapshotModel | None:
        if ts.tzinfo is not None:
            ts = ts.astimezone(UTC).replace(tzinfo=None)
        async with self.db.session() as s:
            r = await s.execute(
                select(LearningStateSnapshotModel)
                .where(LearningStateSnapshotModel.kind == kind)
                .where(LearningStateSnapshotModel.ts <= ts)
                .order_by(desc(LearningStateSnapshotModel.ts))
                .limit(1)
            )
            return r.scalar_one_or_none()

    async def between(
        self,
        *,
        ts_from: datetime,
        ts_to: datetime,
        kind: str | None = None,
        limit: int = 500,
    ) -> list[LearningStateSnapshotModel]:
        if ts_from.tzinfo is not None:
            ts_from = ts_from.astimezone(UTC).replace(tzinfo=None)
        if ts_to.tzinfo is not None:
            ts_to = ts_to.astimezone(UTC).replace(tzinfo=None)
        async with self.db.session() as s:
            stmt = (
                select(LearningStateSnapshotModel)
                .where(LearningStateSnapshotModel.ts >= ts_from)
                .where(LearningStateSnapshotModel.ts <= ts_to)
                .order_by(LearningStateSnapshotModel.ts.asc())
                .limit(limit)
            )
            if kind is not None:
                stmt = stmt.where(LearningStateSnapshotModel.kind == kind)
            r = await s.execute(stmt)
            return list(r.scalars().all())

    async def list_recent(
        self,
        *,
        kind: str | None = None,
        limit: int = 50,
    ) -> list[LearningStateSnapshotModel]:
        async with self.db.session() as s:
            stmt = (
                select(LearningStateSnapshotModel)
                .order_by(desc(LearningStateSnapshotModel.ts))
                .limit(limit)
            )
            if kind is not None:
                stmt = stmt.where(LearningStateSnapshotModel.kind == kind)
            r = await s.execute(stmt)
            return list(r.scalars().all())

    async def prune_older_than(self, *, days: int) -> int:
        """Drop snapshots older than `days`. Returns count removed.

        Lifecycle policy: 90 days at 30-min granularity. After that
        operator can re-run with `days=365` to drop the year-old.
        Tier-A doesn't ship the daily-thinning step; that's
        deliberately P.27.E lifecycle work.
        """
        cutoff = datetime.now(UTC).replace(tzinfo=None) - timedelta(
            days=days
        )
        async with self.db.session() as s:
            r = await s.execute(
                delete(LearningStateSnapshotModel).where(
                    LearningStateSnapshotModel.ts < cutoff
                )
            )
            await s.commit()
            return r.rowcount or 0
