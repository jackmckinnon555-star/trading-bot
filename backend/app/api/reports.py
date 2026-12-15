"""Reports + export endpoints (plan §6 "Reports / Export").

This step lands:
  GET /api/reports/daily?date_str=YYYY-MM-DD
  GET /api/export/csv?table=&from=&to=
  GET /api/export/xlsx?window=
  GET /api/export/png?chart=

The XLSX endpoint uses openpyxl write-only mode (memory efficient). PNG
export is a server-side render of the chart's underlying data — the client
does its own SVG-to-canvas-to-PNG fallback for the live charts.
"""
from __future__ import annotations

import csv
import io
from collections.abc import Iterable
from datetime import UTC, date, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import select

from app.db.models import (
    DailyReportModel,
    EquitySnapshotModel,
    OptimizerRunModel,
    SignalModel,
    TradeModel,
)
from app.deps import get_db

router = APIRouter(prefix="/api", tags=["reports"])


@router.get("/reports/daily")
async def daily_report(
    date_str: str | None = None,
    db=Depends(get_db),
) -> dict[str, Any]:
    # AUDIT FIX — a malformed date_str raised an unhandled ValueError → 500.
    try:
        target = date.fromisoformat(date_str) if date_str else date.today()
    except ValueError:
        raise HTTPException(
            status_code=400, detail=f"invalid date_str: {date_str!r} (use YYYY-MM-DD)"
        )
    async with db.session() as s:
        r = await s.execute(
            select(DailyReportModel).where(DailyReportModel.date == target)
        )
        row = r.scalar_one_or_none()
        if row is None:
            raise HTTPException(status_code=404, detail=f"no report for {target}")
        return {
            "date": row.date.isoformat(),
            "trades": row.trades,
            "wins": row.wins,
            "losses": row.losses,
            "win_rate": row.win_rate,
            "total_pnl": row.total_pnl,
            "avg_win": row.avg_win,
            "avg_loss": row.avg_loss,
            "profit_factor": row.profit_factor,
            "avg_slippage": row.avg_slippage,
            "narrative_md": row.narrative_md,
        }


@router.get("/summary/today")
async def summary_today(request: Request, db=Depends(get_db)) -> dict[str, Any]:
    """P.63.B — a compact, live, plain-English "what did the bot do today?"
    summary built on demand from today's CLOSED trades.

    The persisted daily report (``/api/reports/daily``) only exists after the
    16:05-ET cron fires; this computes the same digest mid-session so the
    dashboard's DailySummaryCard is never blank during the trading day.

    P.99 — scoped to THIS system's own book (rows whose `source` is the
    current mode) on the America/New_York trading day, the same book and day
    as the header's bars. It used the PC's local calendar day and read every
    closed row, so another mode's trades and other installs' fills on a
    shared account (RECONCILED) were counted as this system's day.
    """
    from app.db.repos.trades_repo import TradesRepo
    from app.modules.analytics.own_book_daily import et_midnight_utc_naive
    from app.modules.executor.live_trading_lock import et_today
    from app.modules.notifier.daily_report import compute_digest

    today = et_today()
    mode = (
        getattr(getattr(request.app.state, "settings", None), "mode", "") or ""
    ).upper()
    trades = (
        await TradesRepo(db).own_closed_trades_since(
            source=mode, since=et_midnight_utc_naive(today)
        )
        if mode
        else []
    )
    digest = compute_digest(trades, day=today)

    closed = [t for t in trades if t.status == "CLOSED" and t.pnl is not None]
    best = max(closed, key=lambda t: t.pnl, default=None)
    worst = min(closed, key=lambda t: t.pnl, default=None)
    n_symbols = len({t.symbol for t in closed})

    def _money(v: float) -> str:
        return f"{'+' if v >= 0 else '−'}${abs(v):,.2f}"

    if digest.trades == 0:
        narrative = "No closed trades yet today."
    else:
        parts = [
            f"Today: {digest.trades} closed trade(s) across {n_symbols} "
            f"symbol(s), {digest.win_rate:.0%} win rate, "
            f"net {_money(digest.total_pnl)}."
        ]
        if best is not None and best.pnl is not None and best.pnl > 0:
            parts.append(f"Best {best.symbol} {_money(best.pnl)}.")
        if worst is not None and worst.pnl is not None and worst.pnl < 0:
            parts.append(f"Worst {worst.symbol} {_money(worst.pnl)}.")
        narrative = " ".join(parts)

    return {
        "date": today.isoformat(),
        "mode": mode or None,
        "scope": "own_book",
        "trades": digest.trades,
        "wins": digest.wins,
        "losses": digest.losses,
        "win_rate": digest.win_rate,
        "total_pnl": digest.total_pnl,
        "profit_factor": digest.profit_factor,
        "symbols": n_symbols,
        "best": (
            {"symbol": best.symbol, "pnl": best.pnl}
            if best is not None and best.pnl is not None
            else None
        ),
        "worst": (
            {"symbol": worst.symbol, "pnl": worst.pnl}
            if worst is not None and worst.pnl is not None
            else None
        ),
        "narrative": narrative,
    }


# ────────────────────────── CSV export ──────────────────────────


def _csv_iter(headers: list[str], rows: Iterable[list[Any]]) -> Iterable[bytes]:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)
    yield buf.getvalue().encode("utf-8")
    buf.seek(0)
    buf.truncate(0)
    for row in rows:
        writer.writerow(row)
        yield buf.getvalue().encode("utf-8")
        buf.seek(0)
        buf.truncate(0)


#: P.64.C — hard cap on a single CSV export. Previously `trades`/`equity`/
#: `optimizer_runs` ran an unbounded `SELECT *` and materialized the whole
#: table into memory before streaming (only `signals` was capped) — an
#: OOM/latency risk on a large DB. All tables now bound to this default; the
#: operator can raise it via ?limit= up to MAX_EXPORT_LIMIT.
DEFAULT_EXPORT_LIMIT = 50_000
MAX_EXPORT_LIMIT = 500_000


@router.get("/export/csv")
async def export_csv(
    table: Literal["trades", "signals", "equity", "optimizer_runs"] = "trades",
    from_: datetime | None = None,
    to: datetime | None = None,
    limit: int = DEFAULT_EXPORT_LIMIT,
    db=Depends(get_db),
) -> StreamingResponse:
    row_limit = max(1, min(int(limit), MAX_EXPORT_LIMIT))
    async with db.session() as s:
        if table == "trades":
            stmt = select(TradeModel).order_by(TradeModel.entry_time.desc())
            if from_:
                stmt = stmt.where(TradeModel.entry_time >= from_)
            if to:
                stmt = stmt.where(TradeModel.entry_time <= to)
            r = await s.execute(stmt.limit(row_limit))
            rows = r.scalars().all()
            headers = [
                "id", "symbol", "side", "entry_time", "entry_price", "exit_time",
                "exit_price", "qty", "pnl", "pnl_pct", "reason", "signal_score",
                "regime", "price_tier", "slippage_bps", "status",
            ]
            data = (
                [
                    [
                        t.id, t.symbol, t.side,
                        t.entry_time.isoformat() if t.entry_time else "",
                        t.entry_price,
                        t.exit_time.isoformat() if t.exit_time else "",
                        t.exit_price, t.qty, t.pnl, t.pnl_pct, t.reason,
                        t.signal_score, t.regime, t.price_tier, t.slippage_bps,
                        t.status,
                    ]
                    for t in rows
                ]
            )
        elif table == "signals":
            stmt = select(SignalModel).order_by(SignalModel.ts.desc()).limit(row_limit)
            r = await s.execute(stmt)
            rows = r.scalars().all()
            headers = ["id", "ts", "symbol", "score", "would_trigger", "regime", "rank"]
            data = ([[r.id, r.ts.isoformat(), r.symbol, r.score, r.would_trigger, r.regime, r.rank] for r in rows])
        elif table == "equity":
            stmt = select(EquitySnapshotModel).order_by(
                EquitySnapshotModel.ts.desc()
            ).limit(row_limit)
            r = await s.execute(stmt)
            rows = r.scalars().all()
            headers = ["ts", "realized_pnl", "unrealized_pnl", "combined_pnl", "open_positions"]
            data = ([[r.ts.isoformat(), r.realized_pnl, r.unrealized_pnl, r.combined_pnl, r.open_positions] for r in rows])
        elif table == "optimizer_runs":
            stmt = select(OptimizerRunModel).order_by(
                OptimizerRunModel.started_at.desc()
            ).limit(row_limit)
            r = await s.execute(stmt)
            rows = r.scalars().all()
            headers = ["id", "started_at", "finished_at", "best_fitness", "current_fitness", "accepted", "rejection_index"]
            data = ([
                [
                    r.id,
                    r.started_at.isoformat() if r.started_at else "",
                    r.finished_at.isoformat() if r.finished_at else "",
                    r.best_fitness, r.current_fitness, r.accepted, r.rejection_index,
                ]
                for r in rows
            ])
        else:
            raise HTTPException(status_code=400, detail=f"unsupported table {table}")

    fname = (
        f"{table}-"
        f"{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}.csv"
    )
    return StreamingResponse(
        _csv_iter(headers, data),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


# ────────────────────────── XLSX export ──────────────────────────


@router.get("/export/xlsx")
async def export_xlsx(
    window: Literal["today", "week", "month", "all"] = "month",
    db=Depends(get_db),
) -> Response:
    try:
        from openpyxl import Workbook
    except ImportError:
        raise HTTPException(status_code=501, detail="openpyxl not installed")

    from datetime import timedelta

    now = datetime.now(UTC)
    cutoff = {
        "today": now - timedelta(hours=24),
        "week": now - timedelta(days=7),
        "month": now - timedelta(days=30),
        "all": datetime(2000, 1, 1, tzinfo=UTC),
    }[window]

    wb = Workbook(write_only=True)

    summary = wb.create_sheet("Summary")
    summary.append(["Generated", now.isoformat(), "Window", window])

    trades_ws = wb.create_sheet("Trades")
    trades_ws.append([
        "id", "symbol", "side", "entry_time", "entry_price", "exit_time",
        "exit_price", "qty", "pnl", "pnl_pct", "reason", "signal_score", "status",
    ])

    async with db.session() as s:
        r = await s.execute(
            select(TradeModel)
            .where(TradeModel.entry_time >= cutoff)
            .order_by(TradeModel.entry_time.desc())
        )
        for t in r.scalars().all():
            trades_ws.append([
                t.id, t.symbol, t.side,
                t.entry_time.isoformat() if t.entry_time else "",
                t.entry_price,
                t.exit_time.isoformat() if t.exit_time else "",
                t.exit_price, t.qty, t.pnl, t.pnl_pct, t.reason,
                t.signal_score, t.status,
            ])

    out = io.BytesIO()
    wb.save(out)
    out.seek(0)
    fname = f"trading-bot-{window}-{now.strftime('%Y%m%d')}.xlsx"
    return Response(
        content=out.read(),
        media_type=(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        ),
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


# ────────────────────────── PNG (placeholder) ──────────────────────────


# ──────────────── P.48 — auto-written report files ────────────────


_CADENCE_ORDER = (
    "daily", "weekly", "monthly", "quarterly", "seasonal", "annual",
)


@router.get("/reports/output-status")
async def reports_output_status(request: Request) -> dict[str, Any]:
    """P.48 — describe the auto-written report-file folder + the most
    recent file written per cadence. Drives the dashboard Reports card
    + the "Open folder" button.

    P.83 — uses the PERSISTED resolver so the card shows the exact
    folder the scheduler writes to (the raw resolver re-resolved the
    Desktop chain per call and could disagree under OneDrive flapping).
    """
    from app.modules.reports.output_dir import resolve_reports_root

    try:
        st = request.app.state
        root = await resolve_reports_root(
            getattr(st, "engine_state_repo", None),
            settings_override=(
                getattr(getattr(st, "settings", None), "reports_output_dir", "")
                or None
            ),
        )
    except Exception as e:  # pragma: no cover — resolver is defensive
        raise HTTPException(
            status_code=500, detail=f"could not resolve reports folder: {e}"
        )

    per_cadence: list[dict[str, Any]] = []
    total_files = 0
    for cadence in _CADENCE_ORDER:
        sub = root / cadence
        latest_path: str | None = None
        latest_label: str | None = None
        latest_mtime: float | None = None
        count = 0
        if sub.is_dir():
            for f in sub.glob(f"{cadence}_*.html"):
                count += 1
                m = f.stat().st_mtime
                if latest_mtime is None or m > latest_mtime:
                    latest_mtime = m
                    latest_path = str(f)
                    # filename is `<cadence>_<label>.html`
                    stem = f.stem
                    latest_label = stem[len(cadence) + 1:] if "_" in stem else stem
        total_files += count
        per_cadence.append({
            "cadence": cadence,
            "count": count,
            "last_label": latest_label,
            "last_path": latest_path,
            "last_written_at": (
                datetime.fromtimestamp(latest_mtime, tz=UTC).isoformat()
                if latest_mtime is not None
                else None
            ),
        })

    # P.58.C — email-delivery status for the Reports card (never the pw).
    email_block: dict[str, Any] = {
        "enabled": False,
        "recipients": [],
        "sender_set": False,
        "password_set": False,
    }
    try:
        from app.modules.notifier.email_sender import load_email_config

        # P.91 Batch 5 — pass the LIVE settings object. Calling with no
        # argument constructed a FRESH Settings(), so the status card showed
        # the config-default recipients and ignored both the operator's
        # persisted list and any env override — i.e. it could report a
        # different destination than the one reports actually go to.
        ecfg = load_email_config(getattr(request.app.state, "settings", None))
        email_block = {
            "enabled": ecfg.enabled,
            "recipients": ecfg.recipients,
            "sender_set": bool(ecfg.sender),
            "password_set": bool(ecfg.password),
        }
    except Exception:
        pass
    # P.90 C11 — surface the last FAILED report email (coarse category
    # only, persisted by the scheduler; cleared on the next success) so
    # the operator learns delivery broke without reading logs.
    email_block["last_error"] = None
    email_block["last_error_at"] = None
    try:
        repo = getattr(request.app.state, "engine_state_repo", None)
        if repo is not None:
            _err = await repo.get("report_email_last_error")
            if isinstance(_err, dict):
                email_block["last_error"] = _err.get("category")
                email_block["last_error_at"] = _err.get("at")
    except Exception:
        pass

    return {
        "folder": str(root),
        "total_files": total_files,
        "per_cadence": per_cadence,
        "email": email_block,
    }


@router.get("/reports/files")
async def reports_list_files(request: Request) -> dict[str, Any]:
    """P.88 — full listing of every generated report file, grouped by
    cadence, newest first. Drives the in-app report browser on the
    dashboard Reports card (the sidebar's Reports entry)."""
    from app.modules.reports.output_dir import resolve_reports_root

    try:
        st = request.app.state
        root = await resolve_reports_root(
            getattr(st, "engine_state_repo", None),
            settings_override=(
                getattr(getattr(st, "settings", None), "reports_output_dir", "")
                or None
            ),
        )
    except Exception as e:  # pragma: no cover — resolver is defensive
        raise HTTPException(
            status_code=500, detail=f"could not resolve reports folder: {e}"
        )

    files: list[dict[str, Any]] = []
    for cadence in _CADENCE_ORDER:
        sub = root / cadence
        if not sub.is_dir():
            continue
        rows: list[dict[str, Any]] = []
        for f in sub.glob(f"{cadence}_*.html"):
            try:
                st_ = f.stat()
            except OSError:
                continue
            stem = f.stem
            rows.append({
                "cadence": cadence,
                "filename": f.name,
                "label": stem[len(cadence) + 1:] if "_" in stem else stem,
                "written_at": datetime.fromtimestamp(
                    st_.st_mtime, tz=UTC
                ).isoformat(),
                "size_bytes": st_.st_size,
            })
        # Newest period first — labels sort chronologically within a
        # cadence (ISO dates / ISO weeks / YYYY-Qn / YYYY).
        rows.sort(key=lambda r: r["label"], reverse=True)
        files.extend(rows)

    return {"folder": str(root), "count": len(files), "files": files}


@router.get("/reports/files/{cadence}/{filename}")
async def reports_serve_file(
    cadence: str, filename: str, request: Request
) -> Response:
    """P.88 — serve one generated report file so it can be viewed
    in-app (each report is a self-contained HTML file). Path-safe:
    cadence must be one of the six, the filename must be a plain
    `<cadence>_<label>.html`, and the resolved path must stay inside
    the reports folder."""
    import re

    from app.modules.reports.output_dir import resolve_reports_root

    if cadence not in _CADENCE_ORDER:
        raise HTTPException(status_code=404, detail="unknown cadence")
    if not re.fullmatch(rf"{re.escape(cadence)}_[A-Za-z0-9.\-]+\.html", filename):
        raise HTTPException(status_code=404, detail="unknown report file")

    st = request.app.state
    root = await resolve_reports_root(
        getattr(st, "engine_state_repo", None),
        settings_override=(
            getattr(getattr(st, "settings", None), "reports_output_dir", "")
            or None
        ),
    )
    path = (root / cadence / filename).resolve()
    try:
        path.relative_to(root.resolve())
    except ValueError:
        raise HTTPException(status_code=404, detail="unknown report file")
    if not path.is_file():
        raise HTTPException(status_code=404, detail="report file not found")
    return Response(
        content=path.read_text(encoding="utf-8"),
        media_type="text/html",
    )


@router.post("/reports/send-test-email")
async def reports_send_test_email(request: Request) -> dict[str, Any]:
    """P.58.C — send a one-off test email so the operator can confirm the
    SMTP sender + App Password they entered actually work, before relying
    on the automatic end-of-day delivery.

    P.91 — a successful send also stamps `engine_state.alert_channel_verified
    = {channel:"email", at, recipients}` (the LIVE enable path requires a
    verified alert channel ≤7 days old, so a real-money order can never fire
    with nobody reachable).

    P.91 review B2-03 — the stamp certifies the ALERT channel, so the test
    mail MUST go to the recipients CRITICAL alerts actually use: the
    AlertSink's `email_alerts_to` (keychain, Settings → Alerts) when set,
    else the report recipients (which is exactly the sink's own fallback —
    see `lifespan._alert_email`). Sending to the report list while the sink
    would route to a different address would stamp "verified" for an
    address nobody ever exercised."""
    from app.modules.notifier.email_sender import (
        load_email_config,
        send_report_email,
    )

    settings = getattr(request.app.state, "settings", None)
    sink = getattr(request.app.state, "alert_sink", None)
    alert_override = (getattr(sink, "email_alerts_to", None) or "") if sink else ""
    alert_override = str(alert_override).strip()
    cfg = load_email_config(settings, recipients_override=alert_override or None)
    channel_role = "alerts" if alert_override else "reports"
    if not cfg.enabled:
        missing = []
        if not cfg.sender:
            missing.append("smtp_user")
        if not cfg.password:
            missing.append("smtp_password")
        if not cfg.recipients:
            missing.append("email_reports_to")
        return {
            "ok": False,
            "error": "email_not_configured",
            "missing": missing,
            "recipients": cfg.recipients,
            "channel_role": channel_role,
        }
    ok, err = await send_report_email(
        cfg,
        subject="TRA Trading — test email ✅",
        html_body=(
            "<html><body style='font-family:sans-serif'>"
            "<h2>TRA Trading — email delivery is working</h2>"
            "<p>If you're reading this, this address is reachable for "
            + (
                "CRITICAL alerts (kill switch, breaker tiers, feed outages) "
                "and, when it is also the report address, for the automatic "
                "end-of-day / weekly / monthly / quarterly / seasonal / annual "
                "reports."
                if channel_role == "alerts"
                else "CRITICAL alerts AND the automatic end-of-day, weekly, "
                "monthly, quarterly, seasonal, and annual reports."
            )
            + "</p></body></html>"
        ),
    )
    if ok:
        es = getattr(request.app.state, "engine_state_repo", None)
        if es is not None:
            import contextlib as _ctx
            from datetime import UTC as _UTC, datetime as _dt

            with _ctx.suppress(Exception):
                await es.set(
                    "alert_channel_verified",
                    {
                        "channel": "email",
                        "at": _dt.now(_UTC).isoformat(),
                        # Which addresses were actually exercised — the
                        # readiness surface compares this against the
                        # sink's CURRENT alert address.
                        "recipients": list(cfg.recipients),
                        "channel_role": channel_role,
                    },
                )
    return {
        "ok": ok,
        "error": err,
        "recipients": cfg.recipients,
        "channel_role": channel_role,
    }


@router.post("/reports/open-folder")
async def reports_open_folder(request: Request) -> dict[str, Any]:
    """P.48 — open the report-files folder in the OS file manager.
    Desktop-only convenience (the app runs locally on the operator's
    machine). Best-effort; returns the resolved path either way.
    """
    import os
    import platform
    import subprocess

    from app.modules.reports.output_dir import resolve_reports_root

    st = request.app.state
    root = await resolve_reports_root(
        getattr(st, "engine_state_repo", None),
        settings_override=(
            getattr(getattr(st, "settings", None), "reports_output_dir", "")
            or None
        ),
    )
    opened = False
    try:
        if platform.system() == "Windows":
            os.startfile(str(root))  # type: ignore[attr-defined]
            opened = True
        elif platform.system() == "Darwin":
            subprocess.run(["open", str(root)], check=False)
            opened = True
        else:
            subprocess.run(["xdg-open", str(root)], check=False)
            opened = True
    except Exception:
        opened = False
    return {"folder": str(root), "opened": opened}


class RegenerateIn(BaseModel):
    """P.83 — confirm-gated regenerate request. The JSON body forces a
    CORS preflight (control.py posture); a urlencoded drive-by POST 422s."""

    confirm: str = ""                    # must be the word "REGENERATE"
    cadences: list[str] | None = None    # None → all six


@router.post("/reports/regenerate")
async def reports_regenerate(
    request: Request, body: RegenerateIn
) -> dict[str, Any]:
    """P.83 — clear the `report_last_sent` watermark for the given
    cadences and wake the scheduler, which then regenerates each cleared
    cadence's most-recently-completed period from DB truth within
    seconds. One code path (the normal watermark loop) — no duplicated
    generation logic, and the due-report caps make a flood impossible.
    """
    if body.confirm != "REGENERATE":
        raise HTTPException(
            status_code=400,
            detail='confirm must be the word "REGENERATE"',
        )
    cadences = body.cadences or list(_CADENCE_ORDER)
    unknown = [c for c in cadences if c not in _CADENCE_ORDER]
    if unknown:
        raise HTTPException(
            status_code=422, detail=f"unknown cadences: {unknown}"
        )

    st = request.app.state
    repo = getattr(st, "engine_state_repo", None)
    if repo is None:
        raise HTTPException(status_code=503, detail="engine state unavailable")
    try:
        last_sent = await repo.get("report_last_sent")
    except Exception as e:
        # P.83 review fix — proceeding with {} here would WRITE an empty
        # watermark, silently clearing every cadence the operator did
        # NOT ask for. A transient read failure must abort instead.
        raise HTTPException(
            status_code=503, detail=f"could not read report watermark: {e}"
        )
    last_sent = dict(last_sent) if isinstance(last_sent, dict) else {}
    cleared = {c: last_sent.pop(c) for c in cadences if c in last_sent}
    await repo.set("report_last_sent", last_sent)

    audit = getattr(st, "audit_logger", None)
    if audit is not None:
        try:
            await audit.record(
                action="REPORT_REGENERATE_REQUESTED",
                user="operator",
                payload={"cadences": cadences, "cleared_labels": cleared},
            )
        except Exception:
            pass

    wake = getattr(st, "report_scheduler_wake", None)
    if wake is not None:
        wake.set()
    return {
        "status": "ok",
        "cleared": cleared,
        "note": "reports regenerate within ~60s",
    }


@router.get("/export/png")
async def export_png(chart: str = "equity") -> Response:
    # Frontend handles SVG-to-PNG via canvas; this endpoint returns a
    # 1×1 transparent placeholder so callers can at least probe availability.
    png_1x1 = bytes.fromhex(
        "89504E470D0A1A0A0000000D49484452000000010000000108060000001F15C4"
        "890000000A49444154789C6300010000000500010A0D0A2D0000000049454E44"
        "AE426082"
    )
    return Response(
        content=png_1x1,
        media_type="image/png",
        headers={
            "Content-Disposition": f'attachment; filename="{chart}.png"',
            "X-Note": "client-side PNG render preferred; this is a placeholder",
        },
    )
