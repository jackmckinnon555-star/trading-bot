"""P.41.A.3 — AgentInbox repo.

Per-path throttle: 5 rows per (path, hour). The middleware checks
the count before insert; if exceeded, the failure is dropped silently
(otherwise an error storm would fill the inbox in seconds).

Methods:
  create(...)                     — insert one row
  list_unconsumed(limit)          — most-recent-first; consumed_at IS NULL
  list_recent(limit)              — most-recent-first; all rows
  count_recent_for_path(path, hours)
                                  — for the throttle pre-check
  mark_consumed(id, by_session_id, outcome)
                                  — flip consumed_at
"""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import desc, func, select

from app.db.models import AgentInboxModel

_VALID_SOURCES = {
    "5xx", "4xx", "frontend_error",
    "dead_loop", "audit_corruption", "operator_explicit",
}
_VALID_OUTCOMES = {"fixed", "could_not_fix", "ignored", "dismissed"}


class AgentInboxRepo:
    def __init__(self, db) -> None:
        self.db = db

    # ─────────────────────── writes ───────────────────────

    async def create(
        self,
        *,
        source: str,
        path: str | None = None,
        status_code: int | None = None,
        payload: dict[str, Any] | None = None,
    ) -> int:
        if source not in _VALID_SOURCES:
            raise ValueError(f"invalid source: {source!r}")
        async with self.db.session() as s:
            row = AgentInboxModel(
                ts=datetime.now(UTC),
                source=source,
                path=path,
                status_code=status_code,
                payload_json=(
                    json.dumps(payload, default=str)[:32_000] if payload else None
                ),
            )
            s.add(row)
            await s.commit()
            await s.refresh(row)
            return int(row.id)

    async def mark_consumed(
        self,
        inbox_id: int,
        *,
        by_session_id: int | None,
        outcome: str = "fixed",
    ) -> None:
        if outcome not in _VALID_OUTCOMES:
            raise ValueError(f"invalid outcome: {outcome!r}")
        async with self.db.session() as s:
            res = await s.execute(
                select(AgentInboxModel).where(AgentInboxModel.id == inbox_id)
            )
            row = res.scalar_one_or_none()
            if row is None:
                return
            row.consumed_at = datetime.now(UTC)
            row.consumed_by_session_id = by_session_id
            row.consumed_outcome = outcome
            await s.commit()

    # ─────────────────────── reads ───────────────────────

    async def get(self, inbox_id: int) -> dict[str, Any] | None:
        async with self.db.session() as s:
            res = await s.execute(
                select(AgentInboxModel).where(AgentInboxModel.id == inbox_id)
            )
            row = res.scalar_one_or_none()
            if row is None:
                return None
            return _to_dict(row)

    async def list_unconsumed(self, limit: int = 50) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit or 50), 200))
        async with self.db.session() as s:
            res = await s.execute(
                select(AgentInboxModel)
                .where(AgentInboxModel.consumed_at.is_(None))
                .order_by(desc(AgentInboxModel.ts))
                .limit(limit)
            )
            return [_to_dict(r) for r in res.scalars().all()]

    async def list_recent(self, limit: int = 50) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit or 50), 200))
        async with self.db.session() as s:
            res = await s.execute(
                select(AgentInboxModel)
                .order_by(desc(AgentInboxModel.ts))
                .limit(limit)
            )
            return [_to_dict(r) for r in res.scalars().all()]

    async def count_recent_for_path(self, path: str, hours: int = 1) -> int:
        """Count rows for `path` written in the last `hours` hour(s).
        Used by the middleware throttle (default 5/hr per path)."""
        if not path:
            return 0
        cutoff = datetime.now(UTC) - timedelta(hours=hours)
        async with self.db.session() as s:
            res = await s.execute(
                select(func.count(AgentInboxModel.id))
                .where(AgentInboxModel.path == path)
                .where(AgentInboxModel.ts >= cutoff)
            )
            return int(res.scalar_one() or 0)


def _to_dict(row: AgentInboxModel) -> dict[str, Any]:
    return {
        "id": row.id,
        "ts": row.ts.isoformat() if row.ts else None,
        "source": row.source,
        "path": row.path,
        "status_code": row.status_code,
        "payload": json.loads(row.payload_json) if row.payload_json else None,
        "consumed_at": row.consumed_at.isoformat() if row.consumed_at else None,
        "consumed_by_session_id": row.consumed_by_session_id,
        "consumed_outcome": row.consumed_outcome,
    }
