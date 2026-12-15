"""Strategy repo — track record snapshots + lifecycle event log."""
from __future__ import annotations

from typing import Any

from sqlalchemy import desc, select

from app.db.models import StrategyRunModel, StrategyTrackRecordModel


class StrategyRepo:
    def __init__(self, db) -> None:
        self.db = db

    # ── Lifecycle event log ──

    async def log_event(
        self,
        *,
        tenant_id: str,
        strategy_id: str,
        event: str,
        payload: dict[str, Any] | None = None,
    ) -> int:
        async with self.db.session() as s:
            row = StrategyRunModel(
                tenant_id=tenant_id,
                strategy_id=strategy_id,
                event=event,
                payload_json=payload or {},
            )
            s.add(row)
            await s.commit()
            await s.refresh(row)
            return int(row.id)

    async def history(
        self, *, tenant_id: str, strategy_id: str, limit: int = 50
    ) -> list[StrategyRunModel]:
        async with self.db.session() as s:
            r = await s.execute(
                select(StrategyRunModel)
                .where(
                    StrategyRunModel.tenant_id == tenant_id,
                    StrategyRunModel.strategy_id == strategy_id,
                )
                .order_by(desc(StrategyRunModel.ts))
                .limit(limit)
            )
            return list(r.scalars().all())

    # ── Track record snapshots ──

    async def insert_snapshot(self, **fields: Any) -> int:
        async with self.db.session() as s:
            row = StrategyTrackRecordModel(**fields)
            s.add(row)
            await s.commit()
            await s.refresh(row)
            return int(row.id)

    async def latest_snapshot(
        self, *, tenant_id: str, strategy_id: str
    ) -> StrategyTrackRecordModel | None:
        async with self.db.session() as s:
            r = await s.execute(
                select(StrategyTrackRecordModel)
                .where(
                    StrategyTrackRecordModel.tenant_id == tenant_id,
                    StrategyTrackRecordModel.strategy_id == strategy_id,
                )
                .order_by(desc(StrategyTrackRecordModel.snapshot_at))
                .limit(1)
            )
            return r.scalar_one_or_none()

    async def latest_per_strategy(
        self, *, tenant_id: str
    ) -> dict[str, StrategyTrackRecordModel]:
        async with self.db.session() as s:
            r = await s.execute(
                select(StrategyTrackRecordModel)
                .where(StrategyTrackRecordModel.tenant_id == tenant_id)
                .order_by(desc(StrategyTrackRecordModel.snapshot_at))
            )
            seen: dict[str, StrategyTrackRecordModel] = {}
            for row in r.scalars().all():
                seen.setdefault(row.strategy_id, row)
            return seen

    async def history_for_strategy(
        self,
        *,
        tenant_id: str,
        strategy_id: str,
        limit: int = 90,
    ) -> list[StrategyTrackRecordModel]:
        async with self.db.session() as s:
            r = await s.execute(
                select(StrategyTrackRecordModel)
                .where(
                    StrategyTrackRecordModel.tenant_id == tenant_id,
                    StrategyTrackRecordModel.strategy_id == strategy_id,
                )
                .order_by(desc(StrategyTrackRecordModel.snapshot_at))
                .limit(limit)
            )
            return list(r.scalars().all())
