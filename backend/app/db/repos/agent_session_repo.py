"""P.41.A.2 — AgentSession repo.

Persists each tool-use loop run. Methods:

  create(...)              — start row, status='active'; returns id
  finalize(id, ...)        — write outcome + counters when loop exits
  append_event(id, evt)    — push one event to events_json (in-memory cache + DB on finalize)
  get(id)                  — fetch a single session
  list_recent(limit)       — most-recent-first
  list_active()            — status='active' (resume candidates)

Events are stored as a JSON list on the row. We don't write per-event
to DB during the loop (chatty); instead the API endpoint snapshots
the in-memory event buffer to DB at finalize() time. WS clients see
events via the broadcaster live; reading the column gives the
post-hoc replay.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import desc, select

from app.db.models import AgentSessionModel


class AgentSessionRepo:
    def __init__(self, db) -> None:
        self.db = db

    # ─────────────────────── writes ───────────────────────

    async def create(
        self,
        *,
        request_text: str,
        mode_at_start: str = "DEMO",
        trigger_source: str = "operator_drawer",
        trigger_payload: dict[str, Any] | None = None,
    ) -> int:
        async with self.db.session() as s:
            row = AgentSessionModel(
                started_at=datetime.now(UTC),
                status="active",
                trigger_source=trigger_source,
                trigger_payload_json=(
                    json.dumps(trigger_payload, default=str)
                    if trigger_payload else None
                ),
                request_text=request_text[:8000],
                mode_at_start=mode_at_start,
            )
            s.add(row)
            await s.commit()
            await s.refresh(row)
            return int(row.id)

    async def finalize(
        self,
        session_id: int,
        *,
        status: str,
        summary: str,
        tokens_in: int,
        tokens_out: int,
        cost_usd: float,
        tool_calls_made: int,
        elapsed_s: float,
        files_modified: list[str] | None = None,
        events: list[dict] | None = None,
    ) -> None:
        async with self.db.session() as s:
            res = await s.execute(
                select(AgentSessionModel).where(AgentSessionModel.id == session_id)
            )
            row = res.scalar_one_or_none()
            if row is None:
                return
            row.status = status
            row.summary = summary[:8000]
            row.tokens_in = int(tokens_in)
            row.tokens_out = int(tokens_out)
            row.cost_usd = float(cost_usd)
            row.tool_calls_made = int(tool_calls_made)
            row.elapsed_s = float(elapsed_s)
            row.finished_at = datetime.now(UTC)
            if files_modified is not None:
                row.files_modified_json = json.dumps(files_modified)
            if events is not None:
                row.events_json = json.dumps(events, default=str)[:1_000_000]
            await s.commit()

    # ─────────────────────── reads ───────────────────────

    async def get(self, session_id: int) -> dict[str, Any] | None:
        async with self.db.session() as session:
            res = await session.execute(
                select(AgentSessionModel).where(AgentSessionModel.id == session_id)
            )
            row = res.scalar_one_or_none()
            if row is None:
                return None
            return _to_dict(row)

    async def list_recent(self, limit: int = 50) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit or 50), 200))
        async with self.db.session() as session:
            res = await session.execute(
                select(AgentSessionModel)
                .order_by(desc(AgentSessionModel.started_at))
                .limit(limit)
            )
            return [_to_dict(r) for r in res.scalars().all()]

    async def list_active(self) -> list[dict[str, Any]]:
        async with self.db.session() as session:
            res = await session.execute(
                select(AgentSessionModel).where(AgentSessionModel.status == "active")
                .order_by(desc(AgentSessionModel.started_at))
            )
            return [_to_dict(r) for r in res.scalars().all()]


def _to_dict(row: AgentSessionModel) -> dict[str, Any]:
    return {
        "id": row.id,
        "started_at": row.started_at.isoformat() if row.started_at else None,
        "finished_at": row.finished_at.isoformat() if row.finished_at else None,
        "status": row.status,
        "trigger_source": row.trigger_source,
        "trigger_payload": (
            json.loads(row.trigger_payload_json) if row.trigger_payload_json else None
        ),
        "request_text": row.request_text,
        "mode_at_start": row.mode_at_start,
        "summary": row.summary,
        "tokens_in": row.tokens_in,
        "tokens_out": row.tokens_out,
        "cost_usd": row.cost_usd,
        "tool_calls_made": row.tool_calls_made,
        "elapsed_s": row.elapsed_s,
        "files_modified": (
            json.loads(row.files_modified_json) if row.files_modified_json else []
        ),
        "events": (
            json.loads(row.events_json) if row.events_json else []
        ),
    }
