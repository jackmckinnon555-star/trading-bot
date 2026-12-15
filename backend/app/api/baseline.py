"""Baseline subsystem API (P.41.H Phase B).

Surfaces the BASELINE parallel runner's state + lets the operator reset
all books from the UI.

Endpoints:
  GET  /api/baseline/state                    — runner state + per-book equity
  POST /api/baseline/reset                    — close all books + reopen fresh
  GET  /api/baseline/recent-trades?strategy=X&limit=N
                                              — recent baseline trades, optionally
                                                filtered by strategy_id

The endpoints fail gracefully with `enabled=False` payloads when the
operator hasn't turned the subsystem on. None raise 500 in that case.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

router = APIRouter(prefix="/api/baseline", tags=["baseline"])


def _runner(request: Request):
    return getattr(request.app.state, "baseline_runner", None)


def _book_manager(request: Request):
    return getattr(request.app.state, "baseline_book_manager", None)


def _trade_repo(request: Request):
    runner = _runner(request)
    return runner.trade_repo if runner is not None else None


def _book_repo(request: Request):
    runner = _runner(request)
    return runner.book_repo if runner is not None else None


@router.get("/state")
async def get_state(request: Request) -> dict[str, Any]:
    """Return per-book equity + tick count. Cheap (one SQL select)."""
    runner = _runner(request)
    if runner is None:
        return {
            "enabled": False,
            "reason": "baseline subsystem not running — set baseline_enabled=true",
            "books": [],
            "tick_count": 0,
        }
    book_state = await runner.book_repo.state()
    runner_state = runner.state()
    return {
        "enabled": True,
        "tick_count": runner_state["tick_count"],
        "paused_books": runner_state["paused_books"],
        "tracked_orders": runner_state["tracked_orders"],
        "books": book_state,
    }


@router.post("/reset")
async def reset(request: Request) -> dict[str, Any]:
    """Close every open book + orphan its open trades, then reopen
    fresh books at the configured starting equity."""
    runner = _runner(request)
    book_manager = _book_manager(request)
    if runner is None or book_manager is None:
        raise HTTPException(
            status_code=409,
            detail="baseline subsystem not running",
        )
    # P.97 review [22] + post-ship audit — tear down the broker's live
    # virtual orders + the runner's order maps + the persisted A5 snapshot
    # FIRST (so no exit fill lands mid-reset and a restart can't restore an
    # operator-CANCELED row), then close/reopen the books. Emits are
    # suspended for the whole reset so a tick between the new book's
    # registration and the teardown can't open a zombie row on it.
    setattr(runner, "_resetting", True)
    try:
        if hasattr(runner, "on_books_reset"):
            await runner.on_books_reset()
        result = await book_manager.reset(
            strategy_ids=[s.id for s in runner.strategies],
        )
    finally:
        setattr(runner, "_resetting", False)
    # Clear runner's per-book pause set so the fresh books emit again.
    runner.clear_pauses()
    # Audit the reset for compliance — operator-initiated action.
    if runner.audit_logger is not None:
        try:
            await runner.audit_logger.record(
                action="BASELINE_BOOKS_RESET",
                user="operator",
                payload={
                    "source": "BASELINE",
                    "closed": result["closed"],
                    "orphaned_open_trades": result["orphaned_open_trades"],
                    "reopened": result["reopened"],
                },
            )
        except Exception:
            pass
    return {"status": "ok", **result}


_VALID_PERIOD_KINDS = {"WEEKLY", "MONTHLY", "ANNUAL"}


def _normalize_period_kind(period_kind: str | None) -> str | None:
    """Validate + uppercase a `period_kind` query param. Returns None
    when the caller passed None (= no filter). Raises 400 on bad input."""
    if period_kind is None:
        return None
    upper = period_kind.upper()
    if upper not in _VALID_PERIOD_KINDS:
        raise HTTPException(
            status_code=400,
            detail=(
                f"invalid period_kind {period_kind!r}; expected one of "
                f"{sorted(_VALID_PERIOD_KINDS)}"
            ),
        )
    return upper


def _serialize_report_row(row, *, full: bool = False) -> dict[str, Any]:
    """Compact (list) or full (detail) serialization of a baseline_report row."""
    base = {
        "id": row.id,
        "tenant_id": row.tenant_id,
        "period_kind": getattr(row, "period_kind", "WEEKLY"),
        "period_label": getattr(row, "period_label", row.iso_week),
        "iso_week": row.iso_week,
        "week_start": row.week_start.isoformat() if row.week_start else None,
        "week_end": row.week_end.isoformat() if row.week_end else None,
        "generated_at": (
            row.generated_at.isoformat() if row.generated_at else None
        ),
    }
    if not full:
        base["narrative_present"] = bool(row.narrative_md)
        return base
    import json as _json

    try:
        payload = _json.loads(row.payload_json) if row.payload_json else {}
    except Exception:
        payload = {}
    base["payload"] = payload
    base["narrative_md"] = row.narrative_md
    return base


@router.get("/reports")
async def list_reports(
    request: Request,
    limit: int = Query(default=20, ge=1, le=100),
    period_kind: str | None = Query(default=None),
) -> dict[str, Any]:
    """List recent reports (most-recent-first).

    P.41.I — optional `?period_kind=WEEKLY|MONTHLY|ANNUAL` filter. When
    omitted, returns all kinds interleaved by generated_at.
    """
    from app.db.repos.baseline_report_repo import BaselineReportRepo

    db = getattr(request.app.state, "db", None)
    if db is None:
        return {"enabled": False, "reports": []}
    kind = _normalize_period_kind(period_kind)
    repo = BaselineReportRepo(db)
    rows = await repo.list_recent(period_kind=kind, limit=limit)
    return {
        "enabled": True,
        "period_kind": kind,
        "reports": [_serialize_report_row(r) for r in rows],
    }


@router.get("/reports/{period_kind}/{period_label:path}")
async def get_report_by_period(
    request: Request,
    period_kind: str,
    period_label: str,
) -> dict[str, Any]:
    """Return a single report by `(period_kind, period_label)`.

    Examples:
      GET /api/baseline/reports/WEEKLY/2026-W19
      GET /api/baseline/reports/MONTHLY/2026-05
      GET /api/baseline/reports/ANNUAL/2026
    """
    from app.db.repos.baseline_report_repo import BaselineReportRepo

    db = getattr(request.app.state, "db", None)
    if db is None:
        raise HTTPException(status_code=404, detail="db not available")
    kind = _normalize_period_kind(period_kind)
    assert kind is not None  # _normalize never returns None when arg provided
    repo = BaselineReportRepo(db)
    row = await repo.get_by_period(kind, period_label)
    if row is None:
        raise HTTPException(
            status_code=404,
            detail=f"no {kind} report for {period_label}",
        )
    return {"enabled": True, **_serialize_report_row(row, full=True)}


@router.get("/reports/{iso_week}")
async def get_report(request: Request, iso_week: str) -> dict[str, Any]:
    """Back-compat: return a WEEKLY report by ISO week string.

    Preserved so existing frontend calls keep working. New callers
    should prefer `/reports/{period_kind}/{period_label}`.
    """
    from app.db.repos.baseline_report_repo import BaselineReportRepo

    db = getattr(request.app.state, "db", None)
    if db is None:
        raise HTTPException(status_code=404, detail="db not available")
    repo = BaselineReportRepo(db)
    row = await repo.get_by_week(iso_week)
    if row is None:
        raise HTTPException(status_code=404, detail=f"no report for {iso_week}")
    return {"enabled": True, **_serialize_report_row(row, full=True)}


@router.post("/reports/generate")
async def generate_report(
    request: Request,
    period_kind: str = Query(default="WEEKLY"),
) -> dict[str, Any]:
    """Operator-triggered one-shot report.

    P.41.I — accepts `?period_kind=WEEKLY|MONTHLY|ANNUAL` (default WEEKLY).
    Idempotent on `(tenant, period_kind, period_label)` via
    BaselineReportRepo.upsert. Returns the same envelope shape as the
    weekly/monthly/annual crons.
    """
    runner = _runner(request)
    if runner is None:
        raise HTTPException(
            status_code=409,
            detail="baseline subsystem not running",
        )
    kind = _normalize_period_kind(period_kind)
    assert kind is not None

    from app.db.repos.baseline_report_repo import BaselineReportRepo
    from app.modules.baseline.weekly_report import generate_baseline_report
    from app.modules.strategies.llm_cost_governor import budget_check_for
    from app.paths import user_data_dir

    settings = request.app.state.settings
    anthropic = getattr(request.app.state, "anthropic", None)
    audit_logger = getattr(request.app.state, "audit_logger", None)
    db = request.app.state.db

    envelope = await generate_baseline_report(
        period_kind=kind,
        book_repo=runner.book_repo,
        trade_repo=runner.trade_repo,
        report_repo=BaselineReportRepo(db),
        anthropic=anthropic,
        capital_tiers=list(settings.baseline_capital_tiers),
        sleeve_equity=float(settings.baseline_starting_equity_per_strategy),
        artifacts_root=user_data_dir() / "baseline_reports",
        audit_logger=audit_logger,
        budget_check=budget_check_for(
            getattr(request.app.state, "engine_state_repo", None), feature="baseline_report"
        ),
    )

    # P.83 — manual generation now ALSO writes the operator-facing HTML
    # file (with deep sections), exactly like the scheduler — previously
    # a manual generate produced only the DB row + JSON artifact, so the
    # Desktop file silently stayed stale. Best-effort: a render failure
    # doesn't fail the generate itself.
    file_path: str | None = None
    try:
        from datetime import date as _date

        from app.modules.reports import report_file_writer as _rfw
        from app.modules.reports.deep_sections import (
            build_deep_sections,
            build_deterministic_narrative,
            collect_baseline_trend,
        )
        from app.modules.reports.output_dir import resolve_reports_root
        from app.modules.reports.scheduler_runner import (
            _baseline_trades_between,
        )

        cadence = kind.lower()
        payload = envelope.payload
        try:
            p_start = _date.fromisoformat(str(payload.get("period_start"))[:10])
            p_end = _date.fromisoformat(str(payload.get("period_end"))[:10])
        except (TypeError, ValueError):
            p_start = p_end = _date.today()
        # P.96 C1 — scheduler parity: the report LEADS with the REAL
        # account. Deep sections + trend describe the account; the
        # baseline envelope renders as the labelled validation section.
        deep_trades: list = []
        _trades_repo = getattr(request.app.state, "trades_repo", None)
        if _trades_repo is not None:
            try:
                deep_trades = await _trades_repo.list_closed_between(
                    start=p_start, end=p_end
                )
                from app.modules.notifier.daily_report import compute_digest
                from app.modules.reports.scheduler_runner import (
                    _account_section,
                )

                payload["account"] = _account_section(
                    compute_digest(deep_trades, day=p_end)
                )
            except Exception:
                import structlog

                structlog.get_logger("api.baseline").exception(
                    "baseline.generate_account_section_failed"
                )
        if not deep_trades and "account" not in payload:
            # No real-trades repo wired (older doubles): keep the pre-P.96
            # baseline-only rendering rather than an empty report.
            deep_trades = await _baseline_trades_between(
                runner.trade_repo, p_start, p_end
            )
        # P.83 review fix — parity with the scheduler tick: construct the
        # strategy + conviction repos from the app DB (app.state never
        # carries either, so the old getattr fallbacks silently dropped
        # the realized-vs-backtest AND conviction sections from every
        # manually generated report).
        _db = getattr(request.app.state, "db", None)
        _strategy_repo = None
        _conviction_repo = None
        if _db is not None:
            try:
                from app.db.repos.conviction_snapshot_repo import (
                    ConvictionSnapshotRepo,
                )
                from app.db.repos.strategy_repo import StrategyRepo

                _strategy_repo = StrategyRepo(_db)
                _conviction_repo = ConvictionSnapshotRepo(_db)
            except Exception:
                pass
        # P.85 — scheduler parity: the trend strip on manual generates too.
        # P.96 — the trend walks the REAL account when its repo is wired
        # (exit_time bucketing so rows reconcile with the headline).
        _trend_rows = None
        try:
            if _trades_repo is not None and "account" in payload:
                _trend_rows = await collect_baseline_trend(
                    _trades_repo, cadence=cadence,
                    period_start=p_start, period_end=p_end,
                    bucket_attr="exit_time",
                )
            else:
                _trend_rows = await collect_baseline_trend(
                    runner.trade_repo, cadence=cadence,
                    period_start=p_start, period_end=p_end,
                )
        except Exception:
            pass
        # P.96 review (HIGH) — full scheduler parity. This was the last
        # build_deep_sections caller without `mode=`: the unscoped equity
        # read is the documented P.94 bug class (DEMO ~$100k and PAPER
        # ~$10k rows spliced into one series), and with P.96 it would have
        # fed the NEW reconciliation a fabricated drift + residual on every
        # manually generated report. Also passes the incident/risk-breach
        # repos + open-position count the scheduler tick already passes,
        # so a manual generate no longer silently omits those sections.
        _open_n = None
        try:
            if _trades_repo is not None:
                _mode_now = getattr(settings, "mode", None)
                try:
                    _open_rows = await _trades_repo.list_open(
                        source=str(_mode_now) if _mode_now else None
                    )
                except TypeError:
                    _open_rows = await _trades_repo.list_open()
                _open_n = len(_open_rows or [])
        except Exception:
            _open_n = None
        # P.98 review2 [C12] — the hold columns use the LIVE toggle.
        try:
            from app.api.strategies import honor_multi_day_holds

            _honor_holds = honor_multi_day_holds(request)
        except Exception:  # noqa: BLE001
            _honor_holds = None
        deep = await build_deep_sections(
            cadence=cadence,
            period_start=p_start,
            period_end=p_end,
            trades=deep_trades,
            equity_repo=getattr(request.app.state, "equity_curve_repo", None),
            strategy_repo=_strategy_repo,
            conviction_repo=_conviction_repo,
            trend_rows=_trend_rows,
            mode=getattr(settings, "mode", None),
            open_positions=_open_n,
            incident_repo=getattr(request.app.state, "incident_repo", None),
            risk_breaches_repo=getattr(
                request.app.state, "risk_breaches_repo", None
            ),
            honor_multi_day=_honor_holds,
        )
        deep["narrative_auto"] = build_deterministic_narrative(
            cadence=cadence,
            period_label=envelope.period_label,
            payload=payload,
            deep=deep,
        )
        payload["deep"] = deep
        root = await resolve_reports_root(
            getattr(request.app.state, "engine_state_repo", None),
            settings_override=(
                getattr(settings, "reports_output_dir", "") or None
            ),
            audit_logger=audit_logger,
        )
        out_path = _rfw.render_and_write(
            cadence=cadence,
            period_label=envelope.period_label,
            payload=payload,
            narrative_md=envelope.narrative_md,
            output_root=root,
        )
        file_path = str(out_path)
        if audit_logger is not None:
            try:
                await audit_logger.record(
                    action="REPORT_FILE_WRITTEN",
                    user="operator",
                    payload={
                        "cadence": cadence,
                        "period_label": envelope.period_label,
                        "path": file_path,
                    },
                )
            except Exception:
                pass
    except Exception as e:
        import structlog

        structlog.get_logger("api.baseline").warning(
            "baseline.manual_report_html_err", err=str(e)
        )
        # P.83 review fix — scheduler parity: a failed HTML render is a
        # failed report; surface it in LIVE DECISIONS, not just the log.
        if audit_logger is not None:
            try:
                await audit_logger.record(
                    action="REPORT_GENERATION_FAILED",
                    user="operator",
                    payload={
                        "cadence": cadence,
                        "label": envelope.period_label,
                        "error": str(e)[:300],
                        "source": "manual_generate",
                    },
                )
            except Exception:
                pass

    return {
        "status": "ok",
        "period_kind": envelope.period_kind,
        "period_label": envelope.period_label,
        "iso_week": envelope.iso_week,
        "report_id": envelope.report_id,
        "artifact_path": envelope.artifact_path,
        "file_path": file_path,
        "n_strategies": len(envelope.payload.get("strategies", [])),
        "narrative_present": envelope.narrative_md is not None,
    }


@router.post("/enable")
async def enable(request: Request) -> dict[str, Any]:
    """Persist baseline_enabled=True to engine_state. Takes effect after
    next app restart (BaselineRunner is constructed in lifespan)."""
    state_repo = getattr(request.app.state, "engine_state_repo", None)
    if state_repo is None:
        raise HTTPException(status_code=503, detail="engine_state unavailable")
    cfg = await state_repo.get("baseline_config") or {}
    cfg["enabled"] = True
    await state_repo.set("baseline_config", cfg)
    audit_logger = getattr(request.app.state, "audit_logger", None)
    if audit_logger is not None:
        try:
            await audit_logger.record(
                action="BASELINE_ENABLED",
                user="operator",
                payload={"source": "BASELINE", "enabled": True},
            )
        except Exception:
            pass
    return {"status": "ok", "enabled": True, "restart_required": True}


@router.post("/disable")
async def disable(request: Request) -> dict[str, Any]:
    """Persist baseline_enabled=False to engine_state. Takes effect after
    next app restart."""
    state_repo = getattr(request.app.state, "engine_state_repo", None)
    if state_repo is None:
        raise HTTPException(status_code=503, detail="engine_state unavailable")
    cfg = await state_repo.get("baseline_config") or {}
    cfg["enabled"] = False
    await state_repo.set("baseline_config", cfg)
    audit_logger = getattr(request.app.state, "audit_logger", None)
    if audit_logger is not None:
        try:
            await audit_logger.record(
                action="BASELINE_DISABLED",
                user="operator",
                payload={"source": "BASELINE", "enabled": False},
            )
        except Exception:
            pass
    return {"status": "ok", "enabled": False, "restart_required": True}


@router.get("/recent-trades")
async def recent_trades(
    request: Request,
    strategy: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
) -> dict[str, Any]:
    trade_repo = _trade_repo(request)
    if trade_repo is None:
        return {"enabled": False, "trades": []}
    if strategy:
        rows = await trade_repo.list_for_strategy(strategy, limit=limit)
    else:
        rows = await trade_repo.list_recent(limit=limit)
    return {
        "enabled": True,
        "trades": [
            {
                "id": r.id,
                "tenant_id": r.tenant_id,
                "book_id": r.book_id,
                "strategy_id": r.strategy_id,
                "symbol": r.symbol,
                "side": r.side,
                "entry_time": r.entry_time.isoformat() if r.entry_time else None,
                "entry_price": r.entry_price,
                "exit_time": r.exit_time.isoformat() if r.exit_time else None,
                "exit_price": r.exit_price,
                "qty": r.qty,
                "pnl": r.pnl,
                "pnl_pct": r.pnl_pct,
                "reason": r.reason,
                "status": r.status,
            }
            for r in rows
        ],
    }
