"""DailyReportRepo — CRUD for the daily desk-note digest (P.48).

The `DailyReportBuilder` (notifier/daily_report.py) was written to
call `reports_repo.upsert(date=..., trades=..., ...)` but no such repo
existed (the daily report was never wired into a scheduler). P.48
wires the daily cron + needs this repo so the digest persists to
`daily_reports` and `GET /api/reports/daily` returns it.

Idempotent on `date` (the table has a UNIQUE constraint on date).
"""
from __future__ import annotations

from datetime import date

from sqlalchemy import select

from app.db.models import DailyReportModel


class DailyReportRepo:
    def __init__(self, db) -> None:
        self.db = db

    async def get_for_date(self, day: date) -> DailyReportModel | None:
        async with self.db.session() as s:
            r = await s.execute(
                select(DailyReportModel).where(DailyReportModel.date == day)
            )
            return r.scalar_one_or_none()

    async def upsert(
        self,
        *,
        date: date,
        trades: int | None = None,
        wins: int | None = None,
        losses: int | None = None,
        win_rate: float | None = None,
        total_pnl: float | None = None,
        avg_win: float | None = None,
        avg_loss: float | None = None,
        profit_factor: float | None = None,
        avg_slippage: float | None = None,
        narrative_md: str | None = None,
    ) -> int:
        """Insert-or-replace the digest row for `date`. Idempotent."""
        existing = await self.get_for_date(date)
        async with self.db.session() as s:
            if existing is not None:
                obj = await s.get(DailyReportModel, int(existing.id))
                if obj is not None:
                    obj.trades = trades
                    obj.wins = wins
                    obj.losses = losses
                    obj.win_rate = win_rate
                    obj.total_pnl = total_pnl
                    obj.avg_win = avg_win
                    obj.avg_loss = avg_loss
                    obj.profit_factor = profit_factor
                    obj.avg_slippage = avg_slippage
                    obj.narrative_md = narrative_md
                    await s.commit()
                    return int(obj.id)
            row = DailyReportModel(
                date=date,
                trades=trades,
                wins=wins,
                losses=losses,
                win_rate=win_rate,
                total_pnl=total_pnl,
                avg_win=avg_win,
                avg_loss=avg_loss,
                profit_factor=profit_factor,
                avg_slippage=avg_slippage,
                narrative_md=narrative_md,
            )
            s.add(row)
            await s.commit()
            await s.refresh(row)
            return int(row.id)
