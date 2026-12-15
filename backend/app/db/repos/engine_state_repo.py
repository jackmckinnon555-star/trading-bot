"""Engine state — key/JSON-value store for restart-durable state.

Used by:
  - AdaptiveLearner (`adaptive_weights`, `ic_tracker_state`)
  - KillSwitch (`kill_paused`)
  - OptimizerRunner (`consecutive_rejections`, `optimizer_state`)
  - ConfidenceTracker (`tier`, `progress_to_full`)
  - RegimeHistory (current regime)
  - Universe rotator (`last_universe_snapshot_id`)

Single-row-per-key. Upsert semantics (SQLite ON CONFLICT REPLACE).
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any


def _now_utc() -> datetime:
    """P.28.C1 — replaces _now_utc() (deprecated in Python 3.12+).
    Returns a naive datetime in UTC (matching the DB column type)."""
    return datetime.now(UTC).replace(tzinfo=None)

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.db.models import EngineStateModel


class EngineStateRepo:
    def __init__(self, db) -> None:
        self.db = db

    async def get(self, key: str) -> Any:
        async with self.db.session() as s:
            r = await s.execute(
                select(EngineStateModel).where(EngineStateModel.key == key)
            )
            row = r.scalar_one_or_none()
            return row.value_json if row else None

    async def set(self, key: str, value: Any) -> None:
        async with self.db.session() as s:
            stmt = sqlite_insert(EngineStateModel).values(
                key=key, value_json=value, updated_at=_now_utc()
            )
            stmt = stmt.on_conflict_do_update(
                index_elements=[EngineStateModel.key],
                set_={"value_json": value, "updated_at": _now_utc()},
            )
            await s.execute(stmt)
            await s.commit()

    async def delete(self, key: str) -> None:
        from sqlalchemy import delete
        async with self.db.session() as s:
            await s.execute(delete(EngineStateModel).where(EngineStateModel.key == key))
            await s.commit()

    async def all_keys(self) -> list[str]:
        async with self.db.session() as s:
            r = await s.execute(select(EngineStateModel.key))
            return [k for (k,) in r.all()]
