"""Risk breaches repo — queryable record of every risk-tier change.

Persistence seam for the DailyLossBreaker + DrawdownThrottle. The daily
report queries this table to populate the Alerts section without scraping
audit-log JSON payloads.
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import desc, select

from app.db.models import RiskBreachModel


class RiskBreachesRepo:
    def __init__(self, db) -> None:
        self.db = db

    async def insert(
        self,
        *,
        breach_type: str,
        tier: str,
        tenant_id: str = "default",
        limit_value: float | None = None,
        current_value: float | None = None,
        action_taken: str | None = None,
        strategy_id: str | None = None,
        payload_json: dict[str, Any] | None = None,
        breach_ts: datetime | None = None,
    ) -> int:
        row = RiskBreachModel(
            tenant_id=tenant_id,
            breach_ts=_strip_tz(breach_ts or datetime.now(UTC)),
            breach_type=breach_type,
            tier=tier,
            limit_value=limit_value,
            current_value=current_value,
            action_taken=action_taken,
            strategy_id=strategy_id,
            payload_json=payload_json or {},
        )
        async with self.db.session() as s:
            s.add(row)
            await s.commit()
            await s.refresh(row)
            return int(row.id)

    async def range(
        self,
        *,
        tenant_id: str,
        window_start: datetime,
        window_end: datetime,
        breach_type: str | None = None,
        limit: int = 500,
    ) -> list[RiskBreachModel]:
        async with self.db.session() as s:
            stmt = (
                select(RiskBreachModel)
                .where(
                    RiskBreachModel.tenant_id == tenant_id,
                    RiskBreachModel.breach_ts >= _strip_tz(window_start),
                    RiskBreachModel.breach_ts <= _strip_tz(window_end),
                )
                .order_by(desc(RiskBreachModel.breach_ts))
                .limit(limit)
            )
            if breach_type is not None:
                stmt = stmt.where(RiskBreachModel.breach_type == breach_type)
            r = await s.execute(stmt)
            return list(r.scalars().all())


def _strip_tz(dt: datetime) -> datetime:
    if dt.tzinfo is not None:
        dt = dt.astimezone(UTC).replace(tzinfo=None)
    return dt
