"""Factor IC snapshot repository.

Used by AdaptiveLearner.daily_snapshot() to persist per-factor rolling IC
values once per day. The pre_live_validation harness queries the most-recent
row per factor to verify all factors are positive-IC OR muted.
"""
from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime

from sqlalchemy import select

from app.db.models import FactorIcSnapshotModel


class FactorIcRepo:
    def __init__(self, db) -> None:
        self.db = db

    async def bulk_insert(self, rows: Iterable[dict]) -> int:
        """Each row: {factor_id, rolling_ic, n_trades, weight?, muted}."""
        count = 0
        async with self.db.session() as s:
            now = datetime.now(UTC).replace(tzinfo=None)
            for r in rows:
                m = FactorIcSnapshotModel(
                    ts=now,
                    factor_id=r["factor_id"],
                    rolling_ic=r.get("rolling_ic"),
                    n_trades=int(r.get("n_trades", 0)),
                    weight=r.get("weight"),
                    muted=int(r.get("muted", 0)),
                )
                s.add(m)
                count += 1
            await s.commit()
        return count

    async def latest_per_factor(self) -> dict[str, FactorIcSnapshotModel]:
        async with self.db.session() as s:
            r = await s.execute(
                select(FactorIcSnapshotModel).order_by(FactorIcSnapshotModel.ts.desc())
            )
            seen: dict[str, FactorIcSnapshotModel] = {}
            for row in r.scalars().all():
                seen.setdefault(row.factor_id, row)
            return seen
