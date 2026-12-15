"""Trades API — read endpoints used by PaperTradingPage + AnalyticsPage.

Plan §6 endpoint group "Trades":
  GET /api/trades                 — paginated list with optional filters
  GET /api/trades/today           — convenience window
  GET /api/trades/window/{w}      — window in {today, week, month, all}
  GET /api/trades/{id}            — single trade detail
"""
from __future__ import annotations

import contextlib
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, field_serializer
from sqlalchemy import select

from app.db.models import TradeModel
from app.deps import get_db

log = structlog.get_logger("api.trades")

router = APIRouter(prefix="/api/trades", tags=["trades"])


class TradeOut(BaseModel):
    id: int
    symbol: str
    side: str
    entry_time: datetime
    entry_price: float
    exit_time: datetime | None
    exit_price: float | None
    qty: int
    pnl: float | None
    pnl_pct: float | None
    reason: str | None
    signal_score: float | None = None
    signal_tags: list[str] | None = None
    regime: str | None = None
    price_tier: str | None = None
    atr_stop_mult: float | None = None
    atr_target_mult: float | None = None
    max_hold_seconds: int | None = None
    stop_price: float | None = None
    target_price: float | None = None
    slippage_bps: float | None = None
    status: str
    note: str | None = None
    # P.41.J — source label so frontend can render a BASELINE pill.
    # Primary rows: keep their original `source` column (LIVE/PAPER/RECONCILED).
    # Baseline rows (merged via `?include_baseline=1`): "BASELINE".
    source: str | None = None
    # Baseline-only field; null for primary rows.
    strategy_id: str | None = None
    # P.98 C — hold observability (ADDITIVE; every existing field unchanged).
    #   hold_deadline   entry_time + max_hold_seconds, ISO-UTC. Null whenever
    #                   either input is missing (baseline rows carry no
    #                   max_hold_seconds column, so they are always null).
    #   hold_truncated  True when a PLATFORM hold ceiling cut this row's
    #                   applied hold below the owning strategy's REGISTERED
    #                   design. A hold the strategy itself chose shorter
    #                   (PAIRS sizes its hold to the pair's half-life) is
    #                   False (P.98 review2 C14; one rule with the max-hold
    #                   exit audit: `risk.config.hold_truncation`). Null —
    #                   not False — when the design can't be resolved (no
    #                   `strat:<id>` tag, strategy not registered, or the
    #                   strategy declares no horizon).
    hold_deadline: datetime | None = None
    hold_truncated: bool | None = None

    model_config = {"from_attributes": True}

    # P.86 — the DB stores NAIVE UTC datetimes; a suffix-less ISO string
    # is parsed as LOCAL time by JS `new Date()`, which made every trade
    # look 4-6 hours late on the dashboard ("trades outside market
    # hours"). Stamp the true offset on the wire.
    @field_serializer("entry_time", "exit_time", "hold_deadline")
    def _utc_iso(self, v: datetime | None) -> str | None:
        if v is None:
            return None
        if v.tzinfo is None:
            v = v.replace(tzinfo=UTC)
        return v.isoformat()


# ─────────────────── P.98 C — hold observability helpers ────────────────────


def _strategy_id_of(
    signal_tags: list[str] | None, strategy_id: str | None = None
) -> str | None:
    """The owning strategy of a trade row.

    Primary rows are attributed by the orchestrator's `strat:<id>` signal
    tag (same convention as analytics/attribution). Baseline rows carry an
    explicit `strategy_id` instead. None when neither is present — the row
    is unattributable and every derived hold field stays null.
    """
    for tag in signal_tags or []:
        if isinstance(tag, str) and tag.startswith("strat:"):
            sid = tag[len("strat:"):].strip()
            if sid:
                return sid
    sid = (strategy_id or "").strip()
    return sid or None


def _hold_deadline(
    entry_time: datetime | None, max_hold_seconds: int | None
) -> datetime | None:
    """entry_time + max_hold_seconds, as an aware UTC instant. Null when
    either input is missing — never extrapolated from a default."""
    if entry_time is None or not max_hold_seconds:
        return None
    try:
        secs = int(max_hold_seconds)
    except (TypeError, ValueError):
        return None
    if secs <= 0:
        return None
    t = entry_time if entry_time.tzinfo is not None else entry_time.replace(tzinfo=UTC)
    return t + timedelta(seconds=secs)


class _HoldDesigns:
    """Per-request resolver for "was this row's hold truncated?".

    A strategy's REGISTERED design lives on the registered instance, so the
    orchestrator's slots are the only honest source. Built once per request
    and memoized per strategy id — `/api/trades` returns up to 1000 rows.
    When no orchestrator is wired (tests, cold boot) every answer is None:
    an unknown design is reported as unknown.
    """

    __slots__ = ("_cache", "_honor", "_slots")

    def __init__(self, request: Any = None) -> None:
        self._slots: dict[str, Any] = {}
        self._honor = True
        self._cache: dict[str, tuple[int | None, str | None]] = {}
        state = getattr(getattr(request, "app", None), "state", None)
        if state is None:
            return
        orch = getattr(state, "orchestrator", None)
        self._slots = getattr(orch, "slots", None) or {}
        flags = getattr(orch, "sizing_flags", None) or {}
        if "honor_registered_holds_multi_day" in flags:
            self._honor = bool(flags["honor_registered_holds_multi_day"])
        else:
            self._honor = bool(
                getattr(
                    getattr(state, "settings", None),
                    "honor_registered_holds_multi_day",
                    True,
                )
            )

    def _design(self, strategy_id: str) -> tuple[int | None, str | None]:
        """(registered hold seconds, timeframe) of a registered strategy,
        memoized per request; (None, None) when it cannot be resolved."""
        if strategy_id in self._cache:
            return self._cache[strategy_id]
        out: tuple[int | None, str | None] = (None, None)
        slot = self._slots.get(strategy_id)
        strategy = getattr(slot, "strategy", None)
        if strategy is not None:
            try:
                from app.modules.risk.config import registered_hold_seconds

                reg = registered_hold_seconds(strategy)
                out = (
                    reg if reg and reg > 0 else None,
                    getattr(strategy, "timeframe", None),
                )
            except Exception:  # never break the trade log over a design read
                log.warning("trades.hold_design_err", strategy=strategy_id)
                out = (None, None)
        self._cache[strategy_id] = out
        return out

    def truncated(
        self,
        *,
        max_hold_seconds: int | None,
        signal_tags: list[str] | None,
        strategy_id: str | None = None,
    ) -> bool | None:
        """True when a PLATFORM ceiling cut the applied hold below the
        registered design.

        P.98 review2 [C14] — `applied < design` alone blamed the platform for
        a hold the strategy chose itself (PAIRS: 4 d below its 10-day config
        ceiling). Truncation now requires the applied hold to equal a
        platform ceiling shorter than the design — the live one, or the one
        the other toggle state applies (rows opened under the pre-P.98 flat
        7-day cap, or before the operator flipped the toggle). See
        `risk.config.hold_truncation`, shared with the max-hold exit audit.

        Null (not False) whenever either side is unknown: no applied hold on
        the row, no attributable strategy, or the strategy declares no
        horizon.
        """
        if not max_hold_seconds:
            return None
        sid = _strategy_id_of(signal_tags, strategy_id)
        if sid is None:
            return None
        registered, timeframe = self._design(sid)
        if registered is None:
            return None
        try:
            from app.modules.risk.config import hold_truncation

            _source, truncated = hold_truncation(
                max_hold_seconds, registered, timeframe, honor_multi_day=self._honor
            )
            return truncated
        except Exception:  # noqa: BLE001
            return None


def _window_start(window: str) -> datetime:
    now = datetime.now(UTC)
    if window == "today":
        return now - timedelta(hours=24)
    if window == "week":
        return now - timedelta(days=7)
    if window == "month":
        return now - timedelta(days=30)
    return datetime(2000, 1, 1, tzinfo=UTC)


@router.get("", response_model=list[TradeOut])
async def list_trades(
    request: Request = None,  # type: ignore[assignment]
    db=Depends(get_db),
    from_: datetime | None = Query(default=None, alias="from"),
    to: datetime | None = Query(default=None),
    status: Literal["OPEN", "CLOSED", "CANCELED", "RECONCILED"] | None = None,
    symbol: str | None = None,
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    include_baseline: bool = Query(default=True),
    strategy: str | None = Query(default=None, max_length=64, pattern=r"^[A-Za-z0-9_]+$"),
    source: str | None = Query(default=None, max_length=16, pattern=r"^[A-Za-z]+$"),
) -> list[TradeOut]:
    """List trades.

    P.41.J — `include_baseline=true` (default) merges `baseline_trades`
    into the response so the dashboard surfaces baseline activity. Each
    baseline row is tagged `source="BASELINE"`. Set `include_baseline=0`
    to get the legacy primary-only view (LIVE / PAPER / RECONCILED).

    `strategy` keeps rows tagged `strat:<id>` (baseline rows by strategy_id)
    and `source` keeps one source (e.g. PAPER); both apply in SQL before
    `limit`, so the newest N rows are the newest N that match.
    """
    strategy = strategy.upper() if isinstance(strategy, str) and strategy else None
    source = source.upper() if isinstance(source, str) and source else None
    if include_baseline:
        from app.db.repos.trades_repo import TradesRepo
        repo = TradesRepo(db)
        # P.64.C — the from/to time range is now bounded in SQL (was filtered
        # in Python after a count-limited fetch, which over-fetched + could
        # under-return when a range was set).
        rows = await repo.list_recent_unified(
            include_baseline=True,
            status=status,
            symbol=symbol,
            limit=limit + offset,  # offset applied below
            since=from_.replace(tzinfo=None) if from_ is not None else None,
            until=to.replace(tzinfo=None) if to is not None else None,
            strategy=strategy,
            source=source,
        )
        rows = rows[offset : offset + limit]
        # P.98 C — `UnifiedTradeRow` carries no `max_hold_seconds` column, so
        # the applied horizon is read back for the PRIMARY rows in one extra
        # query (baseline rows have no such column at all — they stay null).
        primary_ids = [
            int(r.id)
            for r in rows
            if r.id is not None and (r.source or "") != "BASELINE"
        ]
        holds_by_id: dict[int, int | None] = {}
        if primary_ids:
            async with db.session() as s:
                res = await s.execute(
                    select(TradeModel.id, TradeModel.max_hold_seconds).where(
                        TradeModel.id.in_(primary_ids)
                    )
                )
                holds_by_id = {int(i): mh for i, mh in res.all()}
        designs = _HoldDesigns(request)

        def _applied_hold(r: Any) -> int | None:
            # Baseline ids live in their OWN table and can collide with a
            # primary trade id — never read a primary row's hold for one.
            if r.id is None or (r.source or "") == "BASELINE":
                return None
            return holds_by_id.get(int(r.id))

        return [
            TradeOut(
                id=r.id,
                symbol=r.symbol or "",
                side=r.side or "",
                entry_time=r.entry_time or datetime.now(UTC).replace(tzinfo=None),
                entry_price=r.entry_price or 0.0,
                exit_time=r.exit_time,
                exit_price=r.exit_price,
                qty=r.qty or 0,
                pnl=r.pnl,
                pnl_pct=r.pnl_pct,
                reason=r.reason,
                status=r.status,
                source=r.source,
                strategy_id=r.strategy_id,
                # P.79 F12 — carry the primary trade's signal/regime/bracket
                # metadata through the default (include_baseline) path so the
                # Analytics SIGNAL PERFORMANCE + REGIME panels + open-position
                # stop/target aren't null (they were stripped here before).
                signal_tags=r.signal_tags,
                regime=r.regime,
                signal_score=r.signal_score,
                stop_price=r.stop_price,
                target_price=r.target_price,
                note=r.note,
                # P.98 C — the applied hold, its wall-clock deadline, and
                # whether the platform cap shortened the strategy's design.
                max_hold_seconds=_applied_hold(r),
                hold_deadline=_hold_deadline(r.entry_time, _applied_hold(r)),
                hold_truncated=designs.truncated(
                    max_hold_seconds=_applied_hold(r),
                    signal_tags=r.signal_tags,
                    strategy_id=r.strategy_id,
                ),
            )
            for r in rows
        ]
    # Legacy primary-only path
    async with db.session() as s:
        stmt = select(TradeModel).order_by(TradeModel.entry_time.desc())
        if from_ is not None:
            stmt = stmt.where(TradeModel.entry_time >= from_)
        if to is not None:
            stmt = stmt.where(TradeModel.entry_time <= to)
        if status is not None:
            stmt = stmt.where(TradeModel.status == status)
        if symbol is not None:
            stmt = stmt.where(TradeModel.symbol == symbol)
        if strategy is not None:
            from sqlalchemy import String, cast

            from app.db.repos.trades_repo import strategy_tag_pattern

            stmt = stmt.where(
                cast(TradeModel.signal_tags, String).like(strategy_tag_pattern(strategy), escape="\\")
            )
        if source is not None:
            stmt = stmt.where(TradeModel.source == source)
        stmt = stmt.limit(limit).offset(offset)
        r = await s.execute(stmt)
        rows = r.scalars().all()
        designs = _HoldDesigns(request)
        return [_with_hold_fields(TradeOut.model_validate(row), designs) for row in rows]


def _with_hold_fields(out: TradeOut, designs: _HoldDesigns) -> TradeOut:
    """P.98 C — stamp `hold_deadline` / `hold_truncated` onto a row built
    from the ORM model (which already carries `max_hold_seconds`)."""
    out.hold_deadline = _hold_deadline(out.entry_time, out.max_hold_seconds)
    out.hold_truncated = designs.truncated(
        max_hold_seconds=out.max_hold_seconds,
        signal_tags=out.signal_tags,
        strategy_id=out.strategy_id,
    )
    return out


@router.get("/today", response_model=list[TradeOut])
async def trades_today(
    request: Request = None,  # type: ignore[assignment]
    db=Depends(get_db),
    limit: int = 200,
) -> list[TradeOut]:
    # Every parameter is passed EXPLICITLY: an omitted one arrives as the
    # FastAPI `Query(...)` sentinel object on this direct-call path, not as
    # its default (which made `to.replace(...)` raise AttributeError).
    return await list_trades(
        strategy=None,
        source=None,
        request=request,
        db=db,
        from_=_window_start("today"),
        to=None,
        status=None,
        symbol=None,
        limit=limit,
        offset=0,
        include_baseline=True,
    )


@router.get("/window/{window}", response_model=list[TradeOut])
async def trades_window(
    window: Literal["today", "week", "month", "all"],
    request: Request = None,  # type: ignore[assignment]
    db=Depends(get_db),
    limit: int = 500,
) -> list[TradeOut]:
    # See trades_today: pass every parameter explicitly.
    return await list_trades(
        strategy=None,
        source=None,
        request=request,
        db=db,
        from_=_window_start(window),
        to=None,
        status=None,
        symbol=None,
        limit=limit,
        offset=0,
        include_baseline=True,
    )


@router.get("/{trade_id}", response_model=TradeOut)
async def get_trade(
    trade_id: int,
    request: Request = None,  # type: ignore[assignment]
    db=Depends(get_db),
) -> TradeOut:
    async with db.session() as s:
        row = await s.get(TradeModel, trade_id)
        if row is None:
            raise HTTPException(status_code=404, detail="trade not found")
        return _with_hold_fields(TradeOut.model_validate(row), _HoldDesigns(request))


class NoteIn(BaseModel):
    """Body for POST /api/trades/{id}/note. Empty/whitespace clears the note."""

    note: str = ""


@router.post("/{trade_id}/note")
async def set_trade_note(
    trade_id: int,
    body: NoteIn,
    db=Depends(get_db),
) -> dict[str, Any]:
    """Set or clear the operator's journal note on a trade (P.24).

    Empty / whitespace-only `note` clears the field. Note text is bounded
    to 4 KB so a typo'd paste can't blow up the row.
    """
    text = (body.note or "").strip()
    if len(text) > 4096:
        raise HTTPException(status_code=400, detail="note too long (max 4096 chars)")
    final = text if text else None
    async with db.session() as s:
        row = await s.get(TradeModel, trade_id)
        if row is None:
            raise HTTPException(status_code=404, detail="trade not found")
        row.note = final
        await s.commit()
        return {"ok": True, "trade_id": trade_id, "note": final}


@router.get("/{trade_id}/note")
async def get_trade_note(trade_id: int, db=Depends(get_db)) -> dict[str, Any]:
    async with db.session() as s:
        row = await s.get(TradeModel, trade_id)
        if row is None:
            raise HTTPException(status_code=404, detail="trade not found")
        return {"ok": True, "trade_id": trade_id, "note": row.note}


class OverrideIn(BaseModel):
    kind: Literal["HUMAN_SELL", "TARGET_ADJUST", "STOP_ADJUST", "MANUAL_ENTRY"]
    payload: dict[str, Any] = {}
    user_label: str | None = None


@router.post("/{trade_id}/override")
async def submit_override(
    trade_id: int,
    body: OverrideIn,
    request: Request,
    db=Depends(get_db),
) -> dict[str, Any]:
    """Apply a human override to a trade.

    P.68.B — the override is now actually EXECUTED when the engine is wired:
    `OverrideService` runs the real side-effect (HUMAN_SELL closes the position
    via the executor; TARGET/STOP_ADJUST update the bracket). Before P.68 the
    endpoint only recorded the intent and returned a misleading `ok:true` while
    the position stayed open. When the executor isn't wired yet (early
    bootstrap), the intent is RECORDED and the response says so explicitly
    (`status="recorded_pending"`, `ok:false`) rather than claiming success.
    The `trade_id` is validated (404 if missing) and every attempt is audited
    (`TRADE_OVERRIDE`).
    """
    from app.db.models import OverrideModel

    # Validate the trade exists before doing anything.
    async with db.session() as s:
        trade = await s.get(TradeModel, trade_id)
    if trade is None:
        raise HTTPException(status_code=404, detail="trade not found")

    state = request.app.state
    executor = getattr(state, "executor", None)
    audit_logger = getattr(state, "audit_logger", None)
    broadcaster = getattr(state, "broadcaster", None)

    executed = False
    error: str | None = None
    if executor is not None:
        try:
            from app.modules.training.overrides import OverrideService

            svc = OverrideService(executor=executor, broadcaster=broadcaster)
            result = await svc.apply(
                trade_id,
                kind=body.kind,
                payload=body.payload,
                user_label=body.user_label,
            )
            executed = bool(result.get("ok"))
            if not executed:
                error = result.get("error")
        except Exception as e:  # never 500 — record + report the failure
            log.exception("override.execute_err", trade_id=trade_id, kind=body.kind)
            error = str(e)[:120]

    # Always record the intent + outcome so there's a durable trail.
    async with db.session() as s:
        row = OverrideModel(
            ts=datetime.now(UTC),
            trade_id=trade_id,
            kind=body.kind,
            payload_json=body.payload,
            user_label=body.user_label,
        )
        s.add(row)
        await s.commit()
        await s.refresh(row)
        override_id = row.id

    status = (
        "executed"
        if executed
        else ("recorded_pending" if executor is None else "failed")
    )
    if audit_logger is not None:
        with contextlib.suppress(Exception):
            await audit_logger.record(
                action="TRADE_OVERRIDE",
                user=body.user_label or "operator",
                payload={
                    "trade_id": trade_id,
                    "kind": body.kind,
                    "status": status,
                    "override_id": override_id,
                    "error": error,
                },
            )

    return {
        "ok": executed,
        "status": status,
        "override_id": override_id,
        "trade_id": trade_id,
        "kind": body.kind,
        "error": error,
    }
