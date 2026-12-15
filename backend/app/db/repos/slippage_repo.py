"""Slippage log repository."""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: F401

from app.db.models import SlippageModel


class SlippageRepo:
    def __init__(self, db) -> None:
        self.db = db

    async def insert(
        self,
        *,
        symbol: str,
        signal_price: float,
        fill_price: float,
        slippage_bps: float,
        trade_id: int | None,
        ts: datetime | None = None,
    ) -> int:
        async with self.db.session() as s:
            row = SlippageModel(
                ts=ts or datetime.now(UTC).replace(tzinfo=None),
                symbol=symbol,
                signal_price=signal_price,
                fill_price=fill_price,
                slippage_bps=slippage_bps,
                trade_id=trade_id,
            )
            s.add(row)
            await s.commit()
            await s.refresh(row)
            return int(row.id)

    async def recent_for_symbol(
        self, symbol: str, *, limit: int = 100
    ) -> list[SlippageModel]:
        async with self.db.session() as s:
            r = await s.execute(
                select(SlippageModel)
                .where(SlippageModel.symbol == symbol)
                .order_by(SlippageModel.ts.desc())
                .limit(limit)
            )
            return list(r.scalars().all())

    async def avg_bps_for_symbol(self, symbol: str, *, lookback: int = 50) -> float | None:
        recent = await self.recent_for_symbol(symbol, limit=lookback)
        if not recent:
            return None
        return sum((r.slippage_bps or 0.0) for r in recent) / len(recent)
