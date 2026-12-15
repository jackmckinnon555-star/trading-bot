"""BaselineTradeRepo — CRUD for the baseline_trades table.

Mirror of TradesRepo shape, scoped per virtual book. The
BaselineRunner inserts an OPEN row on entry submit and updates to
CLOSED on exit fill; the weekly_report aggregator reads via
list_recent / list_for_book / list_for_strategy.
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, update

from app.db.models import BaselineTradeModel


class BaselineTradeRepo:
    def __init__(self, db) -> None:
        self.db = db

    # ── Reads ──

    async def get(self, trade_id: int) -> BaselineTradeModel | None:
        async with self.db.session() as s:
            return await s.get(BaselineTradeModel, trade_id)

    async def list_for_book(
        self, book_id: int, *, limit: int = 500,
    ) -> list[BaselineTradeModel]:
        async with self.db.session() as s:
            r = await s.execute(
                select(BaselineTradeModel)
                .where(BaselineTradeModel.book_id == book_id)
                .order_by(BaselineTradeModel.entry_time.desc())
                .limit(limit)
            )
            return list(r.scalars().all())

    async def list_for_strategy(
        self,
        strategy_id: str,
        *,
        tenant_id: str = "default",
        since: datetime | None = None,
        until: datetime | None = None,
        limit: int = 1000,
    ) -> list[BaselineTradeModel]:
        async with self.db.session() as s:
            stmt = (
                select(BaselineTradeModel)
                .where(
                    BaselineTradeModel.tenant_id == tenant_id,
                    BaselineTradeModel.strategy_id == strategy_id,
                )
                .order_by(BaselineTradeModel.entry_time.desc())
            )
            if since is not None:
                stmt = stmt.where(BaselineTradeModel.entry_time >= since)
            if until is not None:
                stmt = stmt.where(BaselineTradeModel.entry_time <= until)
            stmt = stmt.limit(limit)
            r = await s.execute(stmt)
            return list(r.scalars().all())

    async def list_closed_between(
        self,
        *,
        start,
        end,
        tenant_id: str = "default",
        limit: int = 50000,
    ) -> list[BaselineTradeModel]:
        """P.83 — all CLOSED baseline trades with entry_time inside
        [start, end] (dates, inclusive) in ONE query. Replaces the report
        generator's 2 × N_strategies × 5000-row per-strategy fetches
        (the caller groups by strategy_id in Python). Logs a WARNING when
        the cap is hit (ASC ordering means the NEWEST trades would be the
        ones silently dropped)."""
        start_dt = datetime(start.year, start.month, start.day)
        end_dt = datetime(end.year, end.month, end.day, 23, 59, 59, 999999)
        async with self.db.session() as s:
            r = await s.execute(
                select(BaselineTradeModel)
                .where(
                    BaselineTradeModel.tenant_id == tenant_id,
                    BaselineTradeModel.status == "CLOSED",
                    BaselineTradeModel.entry_time >= start_dt,
                    BaselineTradeModel.entry_time <= end_dt,
                )
                .order_by(BaselineTradeModel.entry_time.asc())
                .limit(limit)
            )
            rows = list(r.scalars().all())
            if len(rows) >= limit:
                import structlog

                structlog.get_logger("baseline_trade_repo").warning(
                    "baseline.list_closed_between_truncated",
                    limit=limit, start=str(start), end=str(end),
                )
            return rows

    async def closed_pnls_by_strategy(
        self,
        *,
        tenant_id: str = "default",
        since: datetime | None = None,
        limit: int = 20000,
        collect_spans: dict | None = None,
    ) -> dict[str, list[float]]:
        """P.62 — ONE grouped query returning {strategy_id: [pnl, …]} for all
        CLOSED, pnl-bearing baseline trades (most-recent-first), replacing the
        conviction evaluator's per-strategy fan-out (~11 queries → 1). Bounded
        by `since` + `limit` so the scan doesn't grow with the table.

        P.77.B1 — pass a dict as `collect_spans` to ALSO receive
        {strategy_id: (min_exit_time, max_exit_time)} from the same pass (the
        record-span input to the low-cadence graduation bar). The return
        shape is unchanged so existing callers + test doubles keep working."""
        stmt = (
            select(
                BaselineTradeModel.strategy_id,
                BaselineTradeModel.pnl,
                BaselineTradeModel.exit_time,
            )
            .where(
                BaselineTradeModel.tenant_id == tenant_id,
                BaselineTradeModel.status == "CLOSED",
                BaselineTradeModel.pnl.isnot(None),
            )
            .order_by(BaselineTradeModel.entry_time.desc())
        )
        if since is not None:
            stmt = stmt.where(BaselineTradeModel.entry_time >= since)
        stmt = stmt.limit(limit)
        groups: dict[str, list[float]] = {}
        async with self.db.session() as s:
            r = await s.execute(stmt)
            for sid, pnl, exit_time in r.all():
                if sid is None or pnl is None:
                    continue
                key = str(sid)
                groups.setdefault(key, []).append(float(pnl))
                if collect_spans is not None and exit_time is not None:
                    lo, hi = collect_spans.get(key, (exit_time, exit_time))
                    collect_spans[key] = (
                        min(lo, exit_time),
                        max(hi, exit_time),
                    )
        return groups

    async def realized_pnl_today(self, *, tenant_id: str = "default") -> float:
        """P.71 — sum of realized `pnl` over BASELINE trades CLOSED during the
        current ET trading day. Mirrors `TradesRepo.realized_pnl_today()`'s
        boundary EXACTLY (baseline `exit_time` is stored naive-UTC by
        `mark_closed`). This is the VALIDATION-BOOK realized P&L the dashboard
        header surfaces so the operator's visible baseline trades aren't
        invisible to the P/L (kept SEPARATE from the real account — virtual)."""
        from zoneinfo import ZoneInfo

        et = ZoneInfo("America/New_York")
        day_start_et = datetime.now(et).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        day_start = day_start_et.astimezone(UTC).replace(tzinfo=None)
        async with self.db.session() as s:
            r = await s.execute(
                select(func.coalesce(func.sum(BaselineTradeModel.pnl), 0.0)).where(
                    BaselineTradeModel.tenant_id == tenant_id,
                    BaselineTradeModel.status == "CLOSED",
                    BaselineTradeModel.pnl.isnot(None),
                    BaselineTradeModel.exit_time >= day_start,
                )
            )
            return float(r.scalar_one() or 0.0)

    async def realized_pnl_total(self, *, tenant_id: str = "default") -> float:
        """P.71 — all-time sum of realized `pnl` over CLOSED baseline trades
        (the validation book's lifetime result)."""
        async with self.db.session() as s:
            r = await s.execute(
                select(func.coalesce(func.sum(BaselineTradeModel.pnl), 0.0)).where(
                    BaselineTradeModel.tenant_id == tenant_id,
                    BaselineTradeModel.status == "CLOSED",
                    BaselineTradeModel.pnl.isnot(None),
                )
            )
            return float(r.scalar_one() or 0.0)

    async def list_recent(
        self,
        *,
        tenant_id: str = "default",
        limit: int = 100,
        strategy_id: str | None = None,
    ) -> list[BaselineTradeModel]:
        async with self.db.session() as s:
            stmt = (
                select(BaselineTradeModel)
                .where(BaselineTradeModel.tenant_id == tenant_id)
            )
            if strategy_id is not None:
                stmt = stmt.where(BaselineTradeModel.strategy_id == strategy_id)
            stmt = stmt.order_by(BaselineTradeModel.entry_time.desc()).limit(limit)
            r = await s.execute(stmt)
            return list(r.scalars().all())

    async def count_open_for_book(self, book_id: int) -> int:
        async with self.db.session() as s:
            r = await s.execute(
                select(BaselineTradeModel.id).where(
                    BaselineTradeModel.book_id == book_id,
                    BaselineTradeModel.status == "OPEN",
                )
            )
            return len(r.scalars().all())

    # ── Writes ──

    async def insert(self, payload: dict[str, Any]) -> int:
        async with self.db.session() as s:
            row = BaselineTradeModel(**payload)
            s.add(row)
            await s.commit()
            await s.refresh(row)
            return int(row.id)

    async def mark_closed(
        self,
        trade_id: int,
        *,
        exit_time: datetime,
        exit_price: float,
        pnl: float,
        pnl_pct: float,
        reason: str,
    ) -> None:
        async with self.db.session() as s:
            await s.execute(
                update(BaselineTradeModel)
                .where(BaselineTradeModel.id == trade_id)
                .values(
                    exit_time=exit_time.replace(tzinfo=None)
                    if exit_time.tzinfo
                    else exit_time,
                    exit_price=float(exit_price),
                    pnl=float(pnl),
                    pnl_pct=float(pnl_pct),
                    reason=reason,
                    status="CLOSED",
                )
            )
            await s.commit()

    async def mark_canceled(self, trade_id: int, *, reason: str = "CANCELED") -> None:
        async with self.db.session() as s:
            await s.execute(
                update(BaselineTradeModel)
                .where(BaselineTradeModel.id == trade_id)
                .values(status="CANCELED", reason=reason)
            )
            await s.commit()

    async def update_fields(self, trade_id: int, **fields: Any) -> None:
        if not fields:
            return
        async with self.db.session() as s:
            await s.execute(
                update(BaselineTradeModel)
                .where(BaselineTradeModel.id == trade_id)
                .values(**fields)
            )
            await s.commit()

    # Used by lifespan boot to forget any orphaned OPEN rows when
    # baseline restarts and the matching virtual book was never closed
    # via the broker. Idempotent.
    async def open_trade_ids(
        self, *, tenant_id: str = "default",
    ) -> set[int]:
        """P.97 A5 — ids of every OPEN row (the restore-vs-orphan split)."""
        async with self.db.session() as s:
            r = await s.execute(
                select(BaselineTradeModel.id).where(
                    BaselineTradeModel.tenant_id == tenant_id,
                    BaselineTradeModel.status == "OPEN",
                )
            )
            return {int(v) for v in r.scalars().all()}

    async def mark_orphaned_open_as_canceled(
        self, *, tenant_id: str = "default", exclude_ids=(),
    ) -> int:
        """P.97 A5 — `exclude_ids` are OPEN rows whose virtual orders were
        RESTORED from the persisted broker export; only genuinely
        unreconstructable rows are orphan-cancelled now (the blanket
        cancel destroyed every multi-day shadow position on restart, so
        TURN_OF_MONTH could never accumulate a record)."""
        excl = [int(i) for i in exclude_ids]
        cond = [
            BaselineTradeModel.tenant_id == tenant_id,
            BaselineTradeModel.status == "OPEN",
        ]
        if excl:
            cond.append(BaselineTradeModel.id.not_in(excl))
        async with self.db.session() as s:
            r = await s.execute(
                update(BaselineTradeModel)
                .where(*cond)
                .values(status="CANCELED", reason="ORPHANED_AT_RESTART")
            )
            await s.commit()
            return int(r.rowcount or 0)
