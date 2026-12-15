"""Equity curve repo (P.27.C — read; P.28.A2 — write).

Reads the last N snapshots in chronological order. Writes go through
the lifespan `_equity_writer_loop` (P.28.A2) every 30 minutes. Without
the writer, DrawdownThrottle reads an empty table and silently no-ops.
"""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import desc, select

from app.db.models import EquitySnapshotModel


class EquityCurveRepo:
    def __init__(self, db) -> None:
        self.db = db

    async def latest_account_equity(
        self, *, mode: str | None = None
    ) -> tuple[float, datetime] | None:
        """P.74 — the most recent snapshot that carries a non-null
        `account_equity`, as `(equity, ts)`. Used as the P/L header's
        last-known fallback when a live `get_account()` fails (a transient
        broker/DNS outage) so the headline never blanks to $0. Returns None
        when no account-equity snapshot has ever been written."""
        async with self.db.session() as s:
            r = await s.execute(
                select(
                    EquitySnapshotModel.account_equity, EquitySnapshotModel.ts
                )
                .where(EquitySnapshotModel.account_equity.isnot(None))
                # P.91 Batch 5 review — when the caller names a mode, only
                # rows from THAT mode's account may answer. A PAPER row is
                # not a stand-in for LIVE equity: pairing it with the LIVE
                # baseline fabricates a profit that never happened. Rows
                # written before 0023 carry mode=NULL and are excluded from
                # a scoped read rather than guessed at.
                .where(
                    True if mode is None
                    else EquitySnapshotModel.mode == mode.upper()
                )
                .order_by(desc(EquitySnapshotModel.ts))
                .limit(1)
            )
            row = r.first()
        if row is None or row[0] is None:
            return None
        ts = row[1]
        if ts is not None and ts.tzinfo is None:
            ts = ts.replace(tzinfo=UTC)
        return float(row[0]), ts

    async def _other_modes_exist(self, s, mode: str) -> bool:
        """True when this database holds an account-equity snapshot stamped
        with a DIFFERENT mode. That is the moment `mode IS NULL` rows stop
        being unambiguous."""
        r = await s.execute(
            select(EquitySnapshotModel.id)
            .where(EquitySnapshotModel.mode.isnot(None))
            .where(EquitySnapshotModel.mode != mode.upper())
            .limit(1)
        )
        return r.first() is not None

    async def list_recent(
        self, *, limit: int = 100, mode: str | None = None
    ) -> list[EquitySnapshotModel]:
        """Most recent N snapshots ordered ASC (oldest → newest), so
        consumers that want a peak-to-trough running calculation can
        iterate naturally.

        P.91 release review — `mode` scopes the series to ONE account.
        Batch 5 scoped `latest_account_equity` but left this read (the one
        the DrawdownThrottle and the account equity CURVE use) open, so a
        PAPER→LIVE switch put a ~$100k paper history and a ~$10k real
        account in the same series: the throttle computed a ~90% drawdown
        that never happened and could engage the real kill switch, and the
        curve subtracted the LIVE baseline from PAPER rows and drew a
        ~$90k profit that never happened.

        Rows written before migration 0023 carry `mode = NULL`. They are
        included ONLY while this install has never stamped a different
        mode — at that point they are unambiguous history for the mode
        being asked about. The instant a second account's equity is
        recorded they are dropped rather than guessed at, which is the
        stance 0023 took in the first place.
        """
        async with self.db.session() as s:
            stmt = select(EquitySnapshotModel)
            if mode is not None:
                m = mode.upper()
                if await self._other_modes_exist(s, m):
                    stmt = stmt.where(EquitySnapshotModel.mode == m)
                else:
                    stmt = stmt.where(
                        (EquitySnapshotModel.mode == m)
                        | (EquitySnapshotModel.mode.is_(None))
                    )
            r = await s.execute(
                stmt.order_by(desc(EquitySnapshotModel.ts)).limit(limit)
            )
            rows = list(r.scalars().all())
            rows.reverse()
            return rows

    async def write(
        self,
        *,
        ts: datetime | None = None,
        realized_pnl: float,
        unrealized_pnl: float,
        combined_pnl: float | None = None,
        open_positions: int = 0,
        spy_close: float | None = None,
        qqq_close: float | None = None,
        account_equity: float | None = None,
        mode: str | None = None,
    ) -> int:
        """Append one equity-curve snapshot row. Returns the new id.

        Called by the P.28.A2 `_equity_writer_loop` every 30 minutes.
        Combined PnL defaults to realized + unrealized when not
        explicitly provided. `account_equity` (P.56) is the absolute
        broker account value (`alpaca.get_account().equity`) — the
        source of truth for the dashboard's account-total P&L + curve.
        """
        if ts is None:
            ts = datetime.now(UTC)
        if ts.tzinfo is not None:
            ts = ts.astimezone(UTC).replace(tzinfo=None)
        if combined_pnl is None:
            combined_pnl = float(realized_pnl) + float(unrealized_pnl)
        row = EquitySnapshotModel(
            ts=ts,
            realized_pnl=float(realized_pnl),
            unrealized_pnl=float(unrealized_pnl),
            combined_pnl=float(combined_pnl),
            open_positions=int(open_positions),
            spy_close=float(spy_close) if spy_close is not None else None,
            qqq_close=float(qqq_close) if qqq_close is not None else None,
            account_equity=(
                float(account_equity) if account_equity is not None else None
            ),
            mode=(str(mode).upper() if mode else None),
        )
        async with self.db.session() as s:
            s.add(row)
            await s.commit()
            await s.refresh(row)
            return int(row.id)
