"""BaselineBookRepo — CRUD for the parallel virtual-book subsystem.

Each row represents one open virtual book per (tenant, strategy).
The BaselineRunner opens a book on first tick when none exists for a
strategy, and updates `current_equity` after each closed trade.
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update

from app.db.models import BaselineBookModel


class BaselineBookRepo:
    def __init__(self, db) -> None:
        self.db = db

    # ── Reads ──

    async def get_open(
        self, *, strategy_id: str, tenant_id: str = "default",
    ) -> BaselineBookModel | None:
        """Return the open book for (tenant, strategy_id) or None."""
        async with self.db.session() as s:
            r = await s.execute(
                select(BaselineBookModel)
                .where(
                    BaselineBookModel.tenant_id == tenant_id,
                    BaselineBookModel.strategy_id == strategy_id,
                    BaselineBookModel.closed_at.is_(None),
                )
                .order_by(BaselineBookModel.opened_at.desc())
            )
            return r.scalar_one_or_none()

    async def list_open(
        self, *, tenant_id: str = "default",
    ) -> list[BaselineBookModel]:
        async with self.db.session() as s:
            r = await s.execute(
                select(BaselineBookModel)
                .where(
                    BaselineBookModel.tenant_id == tenant_id,
                    BaselineBookModel.closed_at.is_(None),
                )
                .order_by(BaselineBookModel.strategy_id)
            )
            return list(r.scalars().all())

    async def get(self, book_id: int) -> BaselineBookModel | None:
        async with self.db.session() as s:
            return await s.get(BaselineBookModel, book_id)

    # ── Writes ──

    async def open_book(
        self,
        *,
        strategy_id: str,
        starting_equity: float,
        tenant_id: str = "default",
    ) -> int:
        """Open a new book. Idempotent — returns existing open book id."""
        existing = await self.get_open(
            strategy_id=strategy_id, tenant_id=tenant_id,
        )
        if existing is not None:
            return int(existing.id)
        async with self.db.session() as s:
            row = BaselineBookModel(
                tenant_id=tenant_id,
                strategy_id=strategy_id,
                starting_equity=float(starting_equity),
                current_equity=float(starting_equity),
                opened_at=datetime.now(UTC).replace(tzinfo=None),
            )
            s.add(row)
            await s.commit()
            await s.refresh(row)
            return int(row.id)

    async def update_equity(self, book_id: int, current_equity: float) -> None:
        async with self.db.session() as s:
            await s.execute(
                update(BaselineBookModel)
                .where(BaselineBookModel.id == book_id)
                .values(current_equity=float(current_equity))
            )
            await s.commit()

    async def close_book(self, book_id: int) -> None:
        async with self.db.session() as s:
            await s.execute(
                update(BaselineBookModel)
                .where(BaselineBookModel.id == book_id)
                .values(closed_at=datetime.now(UTC).replace(tzinfo=None))
            )
            await s.commit()

    async def close_all_open(self, *, tenant_id: str = "default") -> int:
        """Close every open book for the tenant. Returns the count
        closed. Used by `POST /api/baseline/reset`."""
        async with self.db.session() as s:
            r = await s.execute(
                update(BaselineBookModel)
                .where(
                    BaselineBookModel.tenant_id == tenant_id,
                    BaselineBookModel.closed_at.is_(None),
                )
                .values(closed_at=datetime.now(UTC).replace(tzinfo=None))
            )
            await s.commit()
            return int(r.rowcount or 0)

    # ── Convenience for the dashboard summary ──

    async def state(
        self, *, tenant_id: str = "default",
    ) -> list[dict[str, Any]]:
        books = await self.list_open(tenant_id=tenant_id)
        return [
            {
                "book_id": int(b.id),
                "strategy_id": b.strategy_id,
                "starting_equity": float(b.starting_equity),
                "current_equity": float(b.current_equity),
                "pnl": float(b.current_equity - b.starting_equity),
                "pnl_pct": (
                    (b.current_equity - b.starting_equity)
                    / b.starting_equity
                    if b.starting_equity > 0
                    else 0.0
                ),
                "opened_at": b.opened_at.isoformat() if b.opened_at else None,
            }
            for b in books
        ]
