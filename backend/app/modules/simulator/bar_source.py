"""BarSource adapters for the simulator.

Two implementations:
  - `AlpacaBarSource` — wraps `BarFetcher`; pulls real Alpaca historical bars.
  - `DbHistoricalTrades` — produces `HistoricalTrade` objects from CLOSED
    rows in the `trades` table. Used to backtest a strategy against the
    operator's own paper trade history.

Per pivot plan §P.A.2.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Protocol

import structlog
from sqlalchemy import select

from app.db.models import TradeModel
from app.modules.optimizer.evaluator import IntradayBar
from app.modules.simulator.bar_fetcher import BarFetcher
from app.modules.simulator.replay import HistoricalTrade

log = structlog.get_logger("simulator.bar_source")


class BarSource(Protocol):
    """Returns intra-trade bar series for a single trade."""

    async def bars_for_trade(
        self,
        symbol: str,
        entry_ts: datetime,
        *,
        max_minutes: int = 6 * 60,
    ) -> list[IntradayBar]: ...


class AlpacaBarSource:
    """BarSource that pulls real 5-min bars from Alpaca with parquet cache."""

    def __init__(self, fetcher: BarFetcher) -> None:
        self.fetcher = fetcher

    async def bars_for_trade(
        self,
        symbol: str,
        entry_ts: datetime,
        *,
        max_minutes: int = 6 * 60,
    ) -> list[IntradayBar]:
        if entry_ts.tzinfo is None:
            entry_ts = entry_ts.replace(tzinfo=UTC)
        end_ts = entry_ts + timedelta(minutes=max_minutes)
        bars = await self.fetcher.fetch(symbol, start=entry_ts, end=end_ts)
        if not bars:
            return []

        out: list[IntradayBar] = []
        for b in bars:
            offset = int((b.ts - entry_ts).total_seconds())
            if offset < 0:
                continue
            out.append(
                IntradayBar(
                    ts_offset_seconds=offset,
                    open=b.open,
                    high=b.high,
                    low=b.low,
                    close=b.close,
                )
            )
        return out


async def historical_trades_from_db(
    db,
    *,
    start: datetime,
    end: datetime,
    symbols: list[str] | None = None,
    require_closed: bool = True,
) -> list[HistoricalTrade]:
    """Read CLOSED trades from DB and shape them as HistoricalTrade objects."""
    async with db.session() as s:
        stmt = select(TradeModel).where(
            TradeModel.entry_time >= start,
            TradeModel.entry_time <= end,
        )
        if require_closed:
            stmt = stmt.where(TradeModel.status == "CLOSED")
        if symbols:
            stmt = stmt.where(TradeModel.symbol.in_(symbols))
        stmt = stmt.order_by(TradeModel.entry_time.asc())
        r = await s.execute(stmt)
        rows = r.scalars().all()

    out: list[HistoricalTrade] = []
    for t in rows:
        # We don't have realized high/low/close in the trade table — defer
        # those to the bar source. Pass entry_price + zero placeholders.
        # The new bar-aware replay path uses bars from BarSource, so the
        # "realized_*" fields here are for back-compat with the old shape.
        out.append(
            HistoricalTrade(
                ts=t.entry_time.isoformat() if t.entry_time else "",
                symbol=t.symbol,
                side=t.side,
                entry_price=float(t.entry_price),
                realized_high=float(t.entry_price),
                realized_low=float(t.entry_price),
                realized_close=float(t.exit_price or t.entry_price),
                realized_pnl=float(t.pnl or 0.0),
                realized_minutes=0,
            )
        )
    return out
