"""Counterfactual fork repository (P.28.B2).

Each operator-pending Tier-4 proposal can spawn a parallel "if approved"
timeline. The fork is recorded here; after a TTL the runner collapses
it with a verdict comparing canonical vs counterfactual P&L.

Schema in `0013_counterfactual_forks.py`. Operations:
  - open(...)            insert a new fork with ts_started=now
  - list_active()        ts_collapsed IS NULL
  - collapse(id, ...)    set verdict + ts_collapsed
  - get(id)
  - list_by_review(rid)
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update

from app.db.models import CounterfactualForkModel


@dataclass(slots=True, frozen=True)
class ForkRow:
    id: int
    parent_review_id: int | None
    strategy_id: str
    proposal_kind: str
    proposed_change: dict[str, Any]
    ts_started: datetime
    ts_collapsed: datetime | None
    operator_decision: str | None
    canonical_pnl: float | None
    counterfactual_pnl: float | None
    delta: float | None
    n_canonical_trades: int | None
    n_counterfactual_trades: int | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "parent_review_id": self.parent_review_id,
            "strategy_id": self.strategy_id,
            "proposal_kind": self.proposal_kind,
            "proposed_change": self.proposed_change,
            "ts_started": (
                self.ts_started.isoformat() if self.ts_started else None
            ),
            "ts_collapsed": (
                self.ts_collapsed.isoformat() if self.ts_collapsed else None
            ),
            "operator_decision": self.operator_decision,
            "canonical_pnl": self.canonical_pnl,
            "counterfactual_pnl": self.counterfactual_pnl,
            "delta": self.delta,
            "n_canonical_trades": self.n_canonical_trades,
            "n_counterfactual_trades": self.n_counterfactual_trades,
        }


def _to_row(m: CounterfactualForkModel) -> ForkRow:
    return ForkRow(
        id=int(m.id),
        parent_review_id=m.parent_review_id,
        strategy_id=m.strategy_id,
        proposal_kind=m.proposal_kind,
        proposed_change=m.proposed_change_json or {},
        ts_started=m.ts_started,
        ts_collapsed=m.ts_collapsed,
        operator_decision=m.operator_decision,
        canonical_pnl=m.canonical_pnl,
        counterfactual_pnl=m.counterfactual_pnl,
        delta=m.delta,
        n_canonical_trades=m.n_canonical_trades,
        n_counterfactual_trades=m.n_counterfactual_trades,
    )


class CounterfactualForkRepo:
    def __init__(self, db) -> None:
        self.db = db

    async def open(
        self,
        *,
        parent_review_id: int | None,
        strategy_id: str,
        proposal_kind: str,
        proposed_change: dict[str, Any],
        ts_started: datetime | None = None,
    ) -> int:
        if ts_started is None:
            ts_started = datetime.now(UTC)
        ts_naive = (
            ts_started.astimezone(UTC).replace(tzinfo=None)
            if ts_started.tzinfo is not None
            else ts_started
        )
        async with self.db.session() as s:
            row = CounterfactualForkModel(
                parent_review_id=parent_review_id,
                strategy_id=strategy_id,
                proposal_kind=proposal_kind,
                proposed_change_json=dict(proposed_change),
                ts_started=ts_naive,
            )
            s.add(row)
            await s.commit()
            await s.refresh(row)
            return int(row.id)

    async def list_active(self) -> list[ForkRow]:
        async with self.db.session() as s:
            r = await s.execute(
                select(CounterfactualForkModel)
                .where(CounterfactualForkModel.ts_collapsed.is_(None))
                .order_by(CounterfactualForkModel.id.desc())
            )
            return [_to_row(m) for m in r.scalars().all()]

    async def list_recent(self, *, limit: int = 50) -> list[ForkRow]:
        async with self.db.session() as s:
            r = await s.execute(
                select(CounterfactualForkModel)
                .order_by(CounterfactualForkModel.id.desc())
                .limit(limit)
            )
            return [_to_row(m) for m in r.scalars().all()]

    async def get(self, fork_id: int) -> ForkRow | None:
        async with self.db.session() as s:
            r = await s.execute(
                select(CounterfactualForkModel).where(
                    CounterfactualForkModel.id == fork_id
                )
            )
            m = r.scalar_one_or_none()
            return _to_row(m) if m is not None else None

    async def list_by_review(self, review_id: int) -> list[ForkRow]:
        async with self.db.session() as s:
            r = await s.execute(
                select(CounterfactualForkModel).where(
                    CounterfactualForkModel.parent_review_id == review_id
                )
            )
            return [_to_row(m) for m in r.scalars().all()]

    async def collapse(
        self,
        fork_id: int,
        *,
        operator_decision: str,
        canonical_pnl: float,
        counterfactual_pnl: float,
        n_canonical_trades: int = 0,
        n_counterfactual_trades: int = 0,
        ts_collapsed: datetime | None = None,
    ) -> bool:
        if ts_collapsed is None:
            ts_collapsed = datetime.now(UTC)
        ts_naive = (
            ts_collapsed.astimezone(UTC).replace(tzinfo=None)
            if ts_collapsed.tzinfo is not None
            else ts_collapsed
        )
        delta = float(counterfactual_pnl) - float(canonical_pnl)
        async with self.db.session() as s:
            r = await s.execute(
                update(CounterfactualForkModel)
                .where(CounterfactualForkModel.id == fork_id)
                .values(
                    operator_decision=operator_decision,
                    canonical_pnl=float(canonical_pnl),
                    counterfactual_pnl=float(counterfactual_pnl),
                    delta=delta,
                    n_canonical_trades=int(n_canonical_trades),
                    n_counterfactual_trades=int(n_counterfactual_trades),
                    ts_collapsed=ts_naive,
                )
            )
            await s.commit()
            return (r.rowcount or 0) > 0
