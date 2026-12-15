"""Audit log repo — hash-chained entries.

The AuditLogger module owns chain integrity; this repo is the
persistence seam.
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select

from app.db.models import AuditLogModel


class AuditLogRepo:
    def __init__(self, db) -> None:
        self.db = db

    async def insert(
        self,
        *,
        action: str,
        user: str = "system",
        payload_json: dict[str, Any] | None = None,
    ) -> int:
        async with self.db.session() as s:
            row = AuditLogModel(
                action=action,
                user=user,
                payload_json=payload_json or {},
            )
            s.add(row)
            await s.commit()
            await s.refresh(row)
            return int(row.id)

    async def last_entry(self) -> dict[str, Any] | None:
        async with self.db.session() as s:
            r = await s.execute(
                select(AuditLogModel)
                .order_by(AuditLogModel.id.desc())
                .limit(1)
            )
            row = r.scalar_one_or_none()
            if row is None:
                return None
            payload = row.payload_json or {}
            return {
                "id": row.id,
                "ts": row.ts,
                "action": row.action,
                "user": row.user,
                "payload": payload.get("payload", {}),
                "prev_hash": payload.get("prev_hash"),
                "entry_hash": payload.get("entry_hash"),
            }

    async def recent(self, *, limit: int = 100) -> list[AuditLogModel]:
        async with self.db.session() as s:
            r = await s.execute(
                select(AuditLogModel)
                .order_by(AuditLogModel.id.desc())
                .limit(limit)
            )
            return list(r.scalars().all())

    async def filter(
        self,
        *,
        actions: list[str] | None = None,
        action_prefix: str | None = None,
        limit: int = 100,
        since: datetime | None = None,
    ) -> list[AuditLogModel]:
        """Filtered fetch — `actions` is an exact-match list; `action_prefix`
        captures families (e.g. `LLM_` for everything LLM-related); `since`
        keeps rows stamped at or after that moment (naive UTC, like the
        column)."""
        async with self.db.session() as s:
            stmt = select(AuditLogModel)
            if since is not None:
                if since.tzinfo is not None:
                    since = since.astimezone(UTC).replace(tzinfo=None)
                stmt = stmt.where(AuditLogModel.ts >= since)
            if actions:
                stmt = stmt.where(AuditLogModel.action.in_(actions))
            if action_prefix:
                stmt = stmt.where(
                    AuditLogModel.action.like(f"{action_prefix}%")
                )
            stmt = stmt.order_by(AuditLogModel.id.desc()).limit(limit)
            r = await s.execute(stmt)
            return list(r.scalars().all())
