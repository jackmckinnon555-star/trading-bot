"""PendingReview repo — HITL queue persistence (T1.D / pivot plan §P.13.3).

Operations:
  - `create(...)`            park a TradeProposal awaiting operator decision
  - `list_pending(...)`      fetch all PENDING rows for a tenant + strategy
  - `get(id)`                fetch a single row
  - `decide(id, decision)`   APPROVE / REJECT a parked proposal
  - `expire_stale()`         flip rows past `decision_window_until` to EXPIRED

`expire_stale` is idempotent and intended to be called periodically by
the orchestrator (e.g. once per tick) so the queue doesn't grow unbounded
when the operator is asleep.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import desc, select, update

from app.db.models import PendingReviewModel

PENDING = "PENDING"
APPROVED = "APPROVED"
REJECTED = "REJECTED"
EXPIRED = "EXPIRED"


class PendingReviewRepo:
    def __init__(self, db) -> None:
        self.db = db

    # ─────────────────────── create / read ───────────────────────

    async def create(
        self,
        *,
        tenant_id: str,
        strategy_id: str,
        symbol: str,
        side: str,
        proposal_json: dict[str, Any],
        rationale: str | None = None,
        confidence: float | None = None,
        extra_json: dict[str, Any] | None = None,
        window_seconds: int = 900,
        proposed_at: datetime | None = None,
    ) -> int:
        now = proposed_at or datetime.now(UTC)
        row = PendingReviewModel(
            tenant_id=tenant_id,
            strategy_id=strategy_id,
            symbol=symbol,
            side=side,
            proposed_at=_strip_tz(now),
            decision_window_until=_strip_tz(now + timedelta(seconds=window_seconds)),
            decision=PENDING,
            proposal_json=proposal_json,
            rationale=rationale,
            confidence=confidence,
            extra_json=extra_json or {},
        )
        async with self.db.session() as s:
            s.add(row)
            await s.commit()
            await s.refresh(row)
            return int(row.id)

    async def get(self, review_id: int) -> PendingReviewModel | None:
        async with self.db.session() as s:
            r = await s.execute(
                select(PendingReviewModel).where(
                    PendingReviewModel.id == review_id
                )
            )
            return r.scalar_one_or_none()

    async def list_pending(
        self,
        *,
        tenant_id: str,
        strategy_id: str | None = None,
        limit: int = 100,
    ) -> list[PendingReviewModel]:
        async with self.db.session() as s:
            stmt = (
                select(PendingReviewModel)
                .where(
                    PendingReviewModel.tenant_id == tenant_id,
                    PendingReviewModel.decision == PENDING,
                )
                .order_by(desc(PendingReviewModel.proposed_at))
                .limit(limit)
            )
            if strategy_id is not None:
                stmt = stmt.where(PendingReviewModel.strategy_id == strategy_id)
            r = await s.execute(stmt)
            return list(r.scalars().all())

    async def list_recent(
        self,
        *,
        tenant_id: str,
        limit: int = 50,
    ) -> list[PendingReviewModel]:
        """All recent rows regardless of decision — for an audit pane."""
        async with self.db.session() as s:
            r = await s.execute(
                select(PendingReviewModel)
                .where(PendingReviewModel.tenant_id == tenant_id)
                .order_by(desc(PendingReviewModel.proposed_at))
                .limit(limit)
            )
            return list(r.scalars().all())

    # ─────────────────────── decide / expire ───────────────────────

    async def decide(
        self,
        review_id: int,
        *,
        decision: str,
        by: str = "operator",
        reason: str | None = None,
    ) -> PendingReviewModel | None:
        if decision not in {APPROVED, REJECTED}:
            raise ValueError(f"decision must be APPROVED or REJECTED, got {decision!r}")
        async with self.db.session() as s:
            row = await s.get(PendingReviewModel, review_id)
            if row is None:
                return None
            # Idempotent — already-decided rows return their existing state.
            if row.decision != PENDING:
                return row
            row.decision = decision
            row.decided_at = datetime.now(UTC).replace(tzinfo=None)
            row.decided_by = by
            row.decided_reason = reason
            await s.commit()
            await s.refresh(row)
            return row

    async def expire_stale(self, *, now: datetime | None = None) -> int:
        """Flip PENDING rows past `decision_window_until` to EXPIRED.

        Returns the number of rows affected. Safe to call frequently —
        no-op when nothing is stale.
        """
        cutoff = _strip_tz(now or datetime.now(UTC))
        async with self.db.session() as s:
            stmt = (
                update(PendingReviewModel)
                .where(
                    PendingReviewModel.decision == PENDING,
                    PendingReviewModel.decision_window_until <= cutoff,
                )
                .values(
                    decision=EXPIRED,
                    decided_at=cutoff,
                    decided_by="system",
                    decided_reason="window_expired",
                )
            )
            r = await s.execute(stmt)
            await s.commit()
            return r.rowcount or 0


def _strip_tz(dt: datetime) -> datetime:
    """SQLite stores naive UTC; we accept aware datetimes and store as
    naive consistently to avoid 'can't compare naive and aware' bugs."""
    if dt.tzinfo is not None:
        dt = dt.astimezone(UTC).replace(tzinfo=None)
    return dt
