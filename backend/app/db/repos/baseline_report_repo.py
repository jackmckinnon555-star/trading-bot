"""BaselineReportRepo — CRUD for baseline reports across three period kinds.

P.41.I extended the schema to (tenant, period_kind, period_label) uniqueness.
The original `get_by_week(iso_week)` and weekly-default `upsert(iso_week=...)`
remain as thin wrappers for back-compat.
"""
from __future__ import annotations

import json
from datetime import date
from typing import Any

from sqlalchemy import select

from app.db.models import BaselineReportModel


PERIOD_WEEKLY = "WEEKLY"
PERIOD_MONTHLY = "MONTHLY"
PERIOD_ANNUAL = "ANNUAL"


class BaselineReportRepo:
    def __init__(self, db) -> None:
        self.db = db

    # ── Reads ──

    async def list_recent(
        self,
        *,
        tenant_id: str = "default",
        period_kind: str | None = None,
        limit: int = 26,
    ) -> list[BaselineReportModel]:
        async with self.db.session() as s:
            q = select(BaselineReportModel).where(
                BaselineReportModel.tenant_id == tenant_id,
            )
            if period_kind:
                q = q.where(BaselineReportModel.period_kind == period_kind)
            q = q.order_by(BaselineReportModel.generated_at.desc()).limit(limit)
            r = await s.execute(q)
            return list(r.scalars().all())

    async def get_by_period(
        self,
        period_kind: str,
        period_label: str,
        *,
        tenant_id: str = "default",
    ) -> BaselineReportModel | None:
        async with self.db.session() as s:
            r = await s.execute(
                select(BaselineReportModel).where(
                    BaselineReportModel.tenant_id == tenant_id,
                    BaselineReportModel.period_kind == period_kind,
                    BaselineReportModel.period_label == period_label,
                )
            )
            return r.scalar_one_or_none()

    async def get_by_week(
        self, iso_week: str, *, tenant_id: str = "default",
    ) -> BaselineReportModel | None:
        """Back-compat. Returns the WEEKLY-period row keyed by iso_week."""
        return await self.get_by_period(
            PERIOD_WEEKLY, iso_week, tenant_id=tenant_id,
        )

    # ── Writes ──

    async def upsert(
        self,
        *,
        iso_week: str,
        week_start: date,
        week_end: date,
        payload: dict[str, Any],
        narrative_md: str | None = None,
        tenant_id: str = "default",
        period_kind: str = PERIOD_WEEKLY,
        period_label: str | None = None,
    ) -> int:
        """Insert or replace a report row. Idempotent on
        (tenant_id, period_kind, period_label).

        For WEEKLY rows, period_label defaults to iso_week so existing
        callers don't have to pass it.
        """
        if period_label is None:
            period_label = iso_week
        existing = await self.get_by_period(
            period_kind, period_label, tenant_id=tenant_id,
        )
        payload_json = json.dumps(payload)
        async with self.db.session() as s:
            if existing is not None:
                obj = await s.get(BaselineReportModel, int(existing.id))
                if obj is not None:
                    obj.payload_json = payload_json
                    obj.narrative_md = narrative_md
                    obj.iso_week = iso_week
                    obj.week_start = week_start
                    obj.week_end = week_end
                    obj.period_kind = period_kind
                    obj.period_label = period_label
                    await s.commit()
                    return int(obj.id)
            row = BaselineReportModel(
                tenant_id=tenant_id,
                iso_week=iso_week,
                week_start=week_start,
                week_end=week_end,
                period_kind=period_kind,
                period_label=period_label,
                payload_json=payload_json,
                narrative_md=narrative_md,
            )
            s.add(row)
            await s.commit()
            await s.refresh(row)
            return int(row.id)
