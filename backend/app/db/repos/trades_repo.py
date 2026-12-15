"""Trades repository — typed CRUD for the `trades` table.

All writes go through the WriteQueue; reads pull a fresh session.

P.41.J: `list_recent_unified()` merges primary + baseline trade rows
into a single sorted list so the dashboard's OpenPositions /
TodayTrades panels surface baseline activity (otherwise the operator
sees empty primary tables while baseline IS running into a separate
`baseline_trades` table).
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import String, cast, func, select, update

from app.db.models import BaselineTradeModel, TradeModel


def strategy_tag_pattern(strategy: str) -> str:
    """LIKE pattern for the `"strat:<ID>"` element of a JSON `signal_tags`
    list, with LIKE wildcards escaped (strategy ids contain `_`)."""
    tag = "strat:" + str(strategy)
    escaped = tag.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f'%"{escaped}"%'


@dataclass(slots=True, frozen=True)
class UnifiedTradeRow:
    """Row-shaped view over either a TradeModel or a BaselineTradeModel.

    Used by `list_recent_unified` so the API can return both kinds in
    one list without leaking ORM internals. The `source` field is
    populated literal — primary rows fall back to the model's own
    source column (which may be LIVE / PAPER / RECONCILED / etc.);
    baseline rows are always tagged "BASELINE".
    """

    id: int
    tenant_id: str
    symbol: str | None
    side: str | None
    entry_time: datetime | None
    entry_price: float | None
    exit_time: datetime | None
    exit_price: float | None
    qty: int | None
    pnl: float | None
    pnl_pct: float | None
    reason: str | None
    status: str
    source: str  # "BASELINE" for baseline rows; primary rows preserve their source col
    strategy_id: str | None = None  # baseline-only; primary rows leave None
    # P.79 F12 — carry the primary trade's signal/regime/bracket fields through
    # the unified path so the default (include_baseline) response the Analytics
    # SIGNAL PERFORMANCE + REGIME panels + OpenPositions read isn't stripped to
    # null. Baseline rows leave these None (they carry no signal metadata).
    signal_tags: list[str] | None = None
    regime: str | None = None
    signal_score: float | None = None
    stop_price: float | None = None
    target_price: float | None = None
    note: str | None = None


@dataclass(slots=True, frozen=True)
class OwnClosedRow:
    """P.98 H — the four columns the own-book P&L views read."""

    entry_time: datetime | None
    exit_time: datetime | None
    pnl: float | None
    reason: str | None


# P.91 Batch 7 review — extra weekdays added to the PDT lookback so a
# market holiday inside the window cannot shorten it below 5 real
# trading days. Over-counting refuses an entry; under-counting flags the
# account PDT for 90 days.
_HOLIDAY_CUSHION_WEEKDAYS = 2

class TradesRepo:
    def __init__(self, db) -> None:
        self.db = db

    # ── Reads ──

    async def get(self, trade_id: int) -> TradeModel | None:
        async with self.db.session() as s:
            return await s.get(TradeModel, trade_id)

    async def get_by_alpaca_order_id(self, oid: str) -> TradeModel | None:
        async with self.db.session() as s:
            r = await s.execute(
                select(TradeModel).where(TradeModel.alpaca_order_id == oid)
            )
            return r.scalar_one_or_none()

    async def mark_orphaned_demo_open_as_canceled(
        self, *, older_than_seconds: int = 3600
    ) -> int:
        """P.46.D — sweep stuck OPEN virtual DEMO trades on boot.

        Mirrors the BASELINE cleanup (P.45.Z) for the primary `trades`
        table. Targets ONLY virtual trades (alpaca_order_id starts with
        'demo-') that have been OPEN for more than `older_than_seconds`
        (default 1 hour). Real-broker trades (PAPER/LIVE) are NEVER
        touched here — those are owned by the Reconciler which compares
        against the actual broker positions.

        Idempotent. Returns count of rows updated.
        """
        from datetime import UTC, datetime, timedelta
        from app.db.models import TradeModel

        cutoff = datetime.now(UTC) - timedelta(seconds=older_than_seconds)
        # SQLite stores naive datetimes; strip tz for the comparison.
        cutoff_naive = cutoff.replace(tzinfo=None)

        async with self.db.session() as s:
            r = await s.execute(
                update(TradeModel)
                .where(
                    TradeModel.status == "OPEN",
                    TradeModel.alpaca_order_id.like("demo-%"),
                    TradeModel.entry_time < cutoff_naive,
                )
                .values(
                    status="CANCELED",
                    reason="ORPHANED_AT_RESTART_DEMO",
                )
            )
            await s.commit()
            return int(r.rowcount or 0)

    async def list_open(
        self, *, symbol: str | None = None, source: str | None = None
    ) -> list[TradeModel]:
        """OPEN rows, newest first. `source` (P.91 review C9) scopes to one
        mode's rows — the DB is ONE file across DEMO/PAPER/LIVE, so a PAPER
        row left OPEN across a mode switch must not occupy a LIVE
        concurrent-cap slot (nor vice versa)."""
        async with self.db.session() as s:
            stmt = select(TradeModel).where(TradeModel.status == "OPEN")
            if symbol is not None:
                stmt = stmt.where(TradeModel.symbol == symbol)
            if source is not None:
                stmt = stmt.where(TradeModel.source == source)
            stmt = stmt.order_by(TradeModel.entry_time.desc())
            r = await s.execute(stmt)
            return list(r.scalars().all())

    async def list_recent(self, *, limit: int = 50) -> list[TradeModel]:
        async with self.db.session() as s:
            stmt = select(TradeModel).order_by(TradeModel.entry_time.desc()).limit(limit)
            r = await s.execute(stmt)
            return list(r.scalars().all())

    async def realized_pnl_today(
        self, *, source: str | Iterable[str] | None = None
    ) -> float:
        """P.50.B1 — sum of realized `pnl` over trades CLOSED during the
        current ET trading day.

        This method was CALLED by the equity-writer and breaker loops in
        lifespan.py since their birth but never existed — the
        AttributeError was silently swallowed, so realized P&L fed into
        the equity curve and the DailyLossBreaker was always 0.0 (the
        breaker was blind to realized stop-out losses). This is the real
        implementation.

        P.75 — `source` scopes the sum to specific `trades.source` values
        (DEMO / PAPER / LIVE). The DailyLossBreaker + equity-writer + the
        header pass the CURRENT mode so a same-day DEMO→PAPER switch can't
        bleed the morning's virtual DEMO P&L into the real-money loss ratio
        (fail-dangerous both ways — a DEMO gain could mask a real loss, a
        DEMO loss could spuriously trip a kill on real positions). Omitted →
        every source counted (back-compat).

        "Today" = since midnight America/New_York, converted to the naive
        UTC convention the SQLite columns use (see
        mark_orphaned_demo_open_as_canceled).
        """
        from zoneinfo import ZoneInfo

        et = ZoneInfo("America/New_York")
        day_start_et = datetime.now(et).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        day_start = day_start_et.astimezone(UTC).replace(tzinfo=None)

        conds = [
            TradeModel.status == "CLOSED",
            TradeModel.exit_time >= day_start,
        ]
        if source is not None:
            sources = [source] if isinstance(source, str) else list(source)
            if sources:
                conds.append(TradeModel.source.in_(sources))

        async with self.db.session() as s:
            r = await s.execute(
                select(func.coalesce(func.sum(TradeModel.pnl), 0.0)).where(*conds)
            )
            return float(r.scalar_one() or 0.0)

    async def count_same_day_round_trips(
        self, *, days: int = 5, source: str | Iterable[str] | None = "LIVE"
    ) -> int:
        """P.91 — own-book PDT fallback: how many of THIS install's trades
        opened AND closed on the same ET calendar day within the trailing
        ``days`` business days (the FINRA pattern-day-trade window is 5
        rolling business days). Used ONLY when the broker's own
        ``daytrade_count`` is unavailable — the broker's counter is the
        authority (it sees the operator's manual day trades too; this
        count cannot, so it is a floor, never a ceiling).

        Counting rule: one round trip per CLOSED row whose entry and exit
        fall on the same America/New_York date. Rows closed by the
        reconciler with an estimated mark still count (they closed).
        """
        from datetime import timedelta as _td
        from zoneinfo import ZoneInfo

        et = ZoneInfo("America/New_York")
        # Trailing window: walk back `days` BUSINESS days from today (ET),
        # PLUS a holiday cushion.
        #
        # P.91 Batch 7 review — walking exactly `days` weekdays counts a
        # market HOLIDAY as a business day, so in a week containing one
        # (Jul 4, Thanksgiving, Christmas…) the window covered only 4 real
        # trading days. FINRA's window is 5 days the market was OPEN, so the
        # short window DROPPED a day trade that is still inside the
        # regulatory window → more headroom than the account really has →
        # a 4th day trade → a 90-day PDT flag on a real account.
        #
        # Widening is the fail-safe direction: an extra day can only make
        # the count LARGER, i.e. refuse an entry the account might have been
        # allowed. Two weekdays of cushion covers the worst real case (the
        # Thanksgiving / Christmas-New-Year stretches).
        today_et = datetime.now(et).date()
        d = today_et
        remaining = max(1, int(days)) + _HOLIDAY_CUSHION_WEEKDAYS
        while remaining > 1:
            d = d - _td(days=1)
            if d.weekday() < 5:
                remaining -= 1
        # Include the whole first business day of the window.
        window_start_et = datetime(d.year, d.month, d.day, tzinfo=et)
        window_start = window_start_et.astimezone(UTC).replace(tzinfo=None)

        conds = [
            TradeModel.status == "CLOSED",
            TradeModel.exit_time.is_not(None),
            TradeModel.entry_time.is_not(None),
            TradeModel.entry_time >= window_start,
        ]
        if source is not None:
            sources = [source] if isinstance(source, str) else list(source)
            if sources:
                conds.append(TradeModel.source.in_(sources))

        async with self.db.session() as s:
            r = await s.execute(
                select(TradeModel.entry_time, TradeModel.exit_time).where(*conds)
            )
            rows = r.all()
        n = 0
        for entry_time, exit_time in rows:
            if entry_time is None or exit_time is None:
                continue
            e_et = entry_time.replace(tzinfo=UTC).astimezone(et).date()
            x_et = exit_time.replace(tzinfo=UTC).astimezone(et).date()
            if e_et == x_et:
                n += 1
        return n

    async def slippage_p50_by_symbol(
        self, *, since: datetime | None = None, limit: int = 5000
    ) -> dict[str, float]:
        """P.63.D — median |slippage_bps| per symbol over recent CLOSED trades.

        Cost context for the orchestrator's same-symbol conflict resolution.
        SQLite has no percentile_cont, so the p50 is computed in Python over a
        bounded window of the most-recent closed trades.
        """
        from statistics import median

        async with self.db.session() as s:
            stmt = select(TradeModel.symbol, TradeModel.slippage_bps).where(
                TradeModel.status == "CLOSED",
                TradeModel.slippage_bps.is_not(None),
            )
            if since is not None:
                stmt = stmt.where(TradeModel.exit_time >= since)
            stmt = stmt.order_by(TradeModel.exit_time.desc()).limit(limit)
            r = await s.execute(stmt)
            buckets: dict[str, list[float]] = {}
            for sym, slip in r.all():
                if slip is None:
                    continue
                buckets.setdefault(sym, []).append(abs(float(slip)))
        return {sym: float(median(vals)) for sym, vals in buckets.items() if vals}

    async def list_closed_on(self, day) -> list[TradeModel]:
        """P.50.B3 — trades CLOSED with `exit_time` on calendar day `day`
        (a `datetime.date`). Replaces the report scheduler's
        list_recent(5000)-then-filter-in-Python pattern with a SQL WHERE.
        Same semantics as `t.exit_time.date() == day` on the naive column.
        """
        from datetime import timedelta as _td

        start = datetime(day.year, day.month, day.day)
        end = start + _td(days=1)
        async with self.db.session() as s:
            r = await s.execute(
                select(TradeModel).where(
                    TradeModel.status == "CLOSED",
                    TradeModel.exit_time >= start,
                    TradeModel.exit_time < end,
                )
            )
            return list(r.scalars().all())

    async def list_closed_between(
        self, *, start, end, sources: Iterable[str] = ("PAPER", "LIVE")
    ) -> list[TradeModel]:
        """P.96 C1 — REAL-account trades CLOSED with `exit_time` inside
        [start, end] (both `datetime.date`, END-INCLUSIVE — mirroring
        `BaselineTradeRepo.list_closed_between` so the shared
        `collect_baseline_trend` helper buckets both books identically).

        Scoped to real fills (`PAPER`/`LIVE`) by default: DEMO rows are
        virtual and `RECONCILED` rows are other installs' fills carrying
        `pnl=0.0` — including either in a report's "your account" section
        is exactly the mislabelling P.96 exists to remove.
        """
        from datetime import timedelta as _td

        s_dt = datetime(start.year, start.month, start.day)
        e_dt = datetime(end.year, end.month, end.day) + _td(days=1)
        async with self.db.session() as s:
            r = await s.execute(
                select(TradeModel).where(
                    TradeModel.status == "CLOSED",
                    TradeModel.source.in_(list(sources)),
                    TradeModel.exit_time >= s_dt,
                    TradeModel.exit_time < e_dt,
                )
            )
            return list(r.scalars().all())

    @staticmethod
    def _own_closed_conds(source: str, since: datetime | None) -> list[Any]:
        """P.98 H — WHERE for THIS system's own CLOSED book.

        Own book = rows whose `source` is the mode this install trades in.
        `RECONCILED` rows (other installs' fills on a shared paper account)
        and other modes' rows never match. An empty source is refused rather
        than read as "every source", which would silently widen the book.
        `since` is compared against the naive-UTC `exit_time` column.
        """
        src = str(source or "").strip().upper()
        if not src:
            raise ValueError("own-book queries need the current mode as source")
        conds: list[Any] = [
            TradeModel.status == "CLOSED",
            TradeModel.source == src,
            TradeModel.exit_time.is_not(None),
        ]
        if since is not None:
            if since.tzinfo is not None:
                since = since.astimezone(UTC).replace(tzinfo=None)
            conds.append(TradeModel.exit_time >= since)
        return conds

    async def own_closed_rows_since(
        self, *, source: str, since: datetime | None = None
    ) -> list[OwnClosedRow]:
        """P.98 H — this system's CLOSED rows exiting at or after `since`
        (all time when None), oldest exit first."""
        conds = self._own_closed_conds(source, since)
        async with self.db.session() as s:
            r = await s.execute(
                select(
                    TradeModel.entry_time,
                    TradeModel.exit_time,
                    TradeModel.pnl,
                    TradeModel.reason,
                )
                .where(*conds)
                .order_by(TradeModel.exit_time.asc())
            )
            return [
                OwnClosedRow(entry_time=e, exit_time=x, pnl=p, reason=rs)
                for e, x, p, rs in r.all()
            ]

    async def own_closed_summary_since(
        self, *, source: str, since: datetime | None = None
    ) -> dict[str, Any]:
        """P.98 H — totals over `own_closed_rows_since`: realized (NULL pnl is
        never summed), the part booked from estimated marks, and the priced /
        unpriced / estimated / opened-before-`since` counts."""
        from app.modules.analytics.own_book_daily import summarize_own_closes

        rows = await self.own_closed_rows_since(source=source, since=since)
        return summarize_own_closes(rows, since=since)

    async def own_closed_trades_since(
        self, *, source: str, since: datetime | None = None
    ) -> list[TradeModel]:
        """P.99 — full rows of this system's own CLOSED book exiting at or
        after `since`, oldest exit first. The daily summary card needs the
        symbols and tags as well as the P&L."""
        conds = self._own_closed_conds(source, since)
        async with self.db.session() as s:
            r = await s.execute(
                select(TradeModel)
                .where(*conds)
                .order_by(TradeModel.exit_time.asc())
            )
            return list(r.scalars().all())

    async def list_by_ids(self, ids: Iterable[int]) -> list[TradeModel]:
        """P.50.B4 — batch fetch by primary key. Empty input → []."""
        id_list = list(ids)
        if not id_list:
            return []
        async with self.db.session() as s:
            r = await s.execute(
                select(TradeModel).where(TradeModel.id.in_(id_list))
            )
            return list(r.scalars().all())

    async def list_recent_unified(
        self,
        *,
        include_baseline: bool = True,
        status: str | None = None,
        symbol: str | None = None,
        tenant_id: str = "default",
        limit: int = 200,
        since: datetime | None = None,
        until: datetime | None = None,
        strategy: str | None = None,
        source: str | None = None,
    ) -> list[UnifiedTradeRow]:
        """Merge `trades` + `baseline_trades` into a single sorted list.

        P.41.J — surfaces baseline trades in the primary dashboard log.
        Baseline rows are tagged source="BASELINE". Primary rows keep
        their own `source` column (LIVE / PAPER / RECONCILED / etc.),
        falling back to "PRIMARY" when null.
        """
        out: list[UnifiedTradeRow] = []
        async with self.db.session() as s:
            # Primary trades
            pstmt = select(TradeModel)
            if status is not None:
                pstmt = pstmt.where(TradeModel.status == status)
            if symbol is not None:
                pstmt = pstmt.where(TradeModel.symbol == symbol)
            # P.64.C — bound the time range in SQL (was filtered in Python by
            # the API handler AFTER a count-limited fetch, which over-fetched
            # and could under-return when a range was set).
            if since is not None:
                pstmt = pstmt.where(TradeModel.entry_time >= since)
            if until is not None:
                pstmt = pstmt.where(TradeModel.entry_time <= until)
            # Strategy + mode filters in SQL, so `limit` counts only matching
            # rows (the strategy page used to filter the whole book's newest
            # rows in the browser).
            if strategy is not None:
                pstmt = pstmt.where(
                    cast(TradeModel.signal_tags, String).like(strategy_tag_pattern(strategy), escape="\\")
                )
            if source is not None:
                pstmt = pstmt.where(TradeModel.source == source)
            pstmt = pstmt.order_by(TradeModel.entry_time.desc()).limit(limit)
            pr = await s.execute(pstmt)
            for t in pr.scalars().all():
                out.append(
                    UnifiedTradeRow(
                        id=int(t.id),
                        tenant_id=getattr(t, "tenant_id", "default") or "default",
                        symbol=t.symbol,
                        side=t.side,
                        entry_time=t.entry_time,
                        entry_price=t.entry_price,
                        exit_time=t.exit_time,
                        exit_price=t.exit_price,
                        qty=t.qty,
                        pnl=t.pnl,
                        pnl_pct=t.pnl_pct,
                        reason=t.reason,
                        status=t.status,
                        source=(t.source or "PRIMARY"),
                        strategy_id=None,
                        # P.79 F12 — primary rows carry their signal/regime/
                        # bracket metadata (baseline rows leave these None).
                        signal_tags=getattr(t, "signal_tags", None),
                        regime=getattr(t, "regime", None),
                        signal_score=getattr(t, "signal_score", None),
                        stop_price=getattr(t, "stop_price", None),
                        target_price=getattr(t, "target_price", None),
                        note=getattr(t, "note", None),
                    )
                )

            if include_baseline and source in (None, "BASELINE"):
                bstmt = select(BaselineTradeModel).where(
                    BaselineTradeModel.tenant_id == tenant_id,
                )
                if strategy is not None:
                    bstmt = bstmt.where(BaselineTradeModel.strategy_id == strategy)
                if status is not None:
                    bstmt = bstmt.where(BaselineTradeModel.status == status)
                if symbol is not None:
                    bstmt = bstmt.where(BaselineTradeModel.symbol == symbol)
                if since is not None:
                    bstmt = bstmt.where(BaselineTradeModel.entry_time >= since)
                if until is not None:
                    bstmt = bstmt.where(BaselineTradeModel.entry_time <= until)
                bstmt = (
                    bstmt.order_by(BaselineTradeModel.entry_time.desc())
                    .limit(limit)
                )
                br = await s.execute(bstmt)
                for b in br.scalars().all():
                    out.append(
                        UnifiedTradeRow(
                            id=int(b.id),
                            tenant_id=b.tenant_id,
                            symbol=b.symbol,
                            side=b.side,
                            entry_time=b.entry_time,
                            entry_price=b.entry_price,
                            exit_time=b.exit_time,
                            exit_price=b.exit_price,
                            qty=b.qty,
                            pnl=b.pnl,
                            pnl_pct=b.pnl_pct,
                            reason=b.reason,
                            status=b.status,
                            source="BASELINE",
                            strategy_id=b.strategy_id,
                        )
                    )

        # Sort by entry_time DESC (None last)
        def _key(r: UnifiedTradeRow):
            return r.entry_time or datetime.min

        out.sort(key=_key, reverse=True)
        return out[:limit]

    # ── Writes (called from inside WriteQueue) ──

    async def insert(self, payload: dict[str, Any]) -> int:
        async with self.db.session() as s:
            row = TradeModel(**payload)
            s.add(row)
            await s.commit()
            await s.refresh(row)
            return int(row.id)

    async def update_fields(self, trade_id: int, **fields: Any) -> None:
        if not fields:
            return
        fields["updated_at"] = datetime.now(UTC).replace(tzinfo=None)
        async with self.db.session() as s:
            await s.execute(
                update(TradeModel)
                .where(TradeModel.id == trade_id)
                .values(**fields)
            )
            await s.commit()

    async def close_if_open(self, trade_id: int, **fields: Any) -> bool:
        """P.102 — write a close ONLY while the row is still OPEN.

        With the trade-updates stream live, `PaperExecutor.handle_fill`, the
        Reconciler and `PaperExecutor.close()` can each observe the same exit.
        Each used to read the row, check `status == "OPEN"`, await, then write
        unconditionally — so two of them could both pass the check and both
        book the close (duplicate audit rows, broadcasts, and a second
        `_notify_close` into the adaptive learner). The status test now sits
        in the UPDATE itself; exactly one caller gets True.
        """
        fields["updated_at"] = datetime.now(UTC).replace(tzinfo=None)
        async with self.db.session() as s:
            r = await s.execute(
                update(TradeModel)
                .where(TradeModel.id == trade_id, TradeModel.status == "OPEN")
                .values(**fields)
            )
            await s.commit()
            return (r.rowcount or 0) > 0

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
        await self.update_fields(
            trade_id,
            exit_time=exit_time,
            exit_price=exit_price,
            pnl=pnl,
            pnl_pct=pnl_pct,
            reason=reason,
            status="CLOSED",
        )

    async def bulk_insert_reconciled(self, payloads: Iterable[dict[str, Any]]) -> int:
        count = 0
        async with self.db.session() as s:
            for p in payloads:
                s.add(TradeModel(**p))
                count += 1
            await s.commit()
        return count


async def close_trade_if_open(trades: Any, trade_id: int, **fields: Any) -> bool:
    """P.102 — `TradesRepo.close_if_open` when the repo has it. Test doubles
    that predate it fall back to the unconditional `update_fields` (True)."""
    close_if_open = getattr(trades, "close_if_open", None)
    if close_if_open is None:
        await trades.update_fields(trade_id, **fields)
        return True
    return bool(await close_if_open(trade_id, **fields))
