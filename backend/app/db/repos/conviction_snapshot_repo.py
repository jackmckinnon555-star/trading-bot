"""ConvictionSnapshotRepo — P.63.A.

Persists the conviction evaluator's per-strategy snapshot as a time
series so the operator can chart how a strategy's realized stats
trended and see WHEN it graduated/demoted. Written once per scored
strategy per ~6h eval cycle (≤13 rows/cycle); read by the
/api/strategies/{id}/conviction-history endpoint.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select

from app.db.models import ConvictionSnapshotModel


class ConvictionSnapshotRepo:
    def __init__(self, db) -> None:
        self.db = db

    async def insert_batch(
        self, rows: list[dict[str, Any]], *, tenant_id: str = "default"
    ) -> int:
        """Insert one snapshot row per (strategy). Best-effort; returns count."""
        if not rows:
            return 0
        async with self.db.session() as s:
            for r in rows:
                s.add(
                    ConvictionSnapshotModel(
                        tenant_id=tenant_id,
                        strategy_id=str(r["strategy_id"]),
                        n=int(r.get("n") or 0),
                        expectancy=(
                            float(r["expectancy"]) if r.get("expectancy") is not None else None
                        ),
                        sharpe=float(r["sharpe"]) if r.get("sharpe") is not None else None,
                        source=r.get("source"),
                        status=str(r.get("status") or "OBSERVING"),
                        proven=bool(r.get("proven")),
                    )
                )
            await s.commit()
        return len(rows)

    async def history_for_strategy(
        self,
        strategy_id: str,
        *,
        tenant_id: str = "default",
        limit: int = 200,
    ) -> list[ConvictionSnapshotModel]:
        """Most-recent-first conviction snapshots for one strategy."""
        async with self.db.session() as s:
            r = await s.execute(
                select(ConvictionSnapshotModel)
                .where(
                    ConvictionSnapshotModel.tenant_id == tenant_id,
                    ConvictionSnapshotModel.strategy_id == strategy_id,
                )
                .order_by(ConvictionSnapshotModel.ts.desc())
                .limit(max(1, min(int(limit), 1000)))
            )
            return list(r.scalars().all())
