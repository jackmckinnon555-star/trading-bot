"""P.83 — the unified report-scheduler tick, extracted from lifespan.

One pass of the report pipeline: compute due reports, generate each
(daily needs ONLY trades_repo; the five baseline cadences are skipped
INDIVIDUALLY — watermark untouched — when the baseline subsystem is
off), build the deep sections, render + write the HTML file, persist the
watermark, audit, and best-effort email.

Extraction rationale (the P.83 defects this structure fixes):
  * The old loop body lived inline in lifespan gated ENTIRELY on
    ``baseline_runner is not None`` — so with baseline off, even the
    daily digest silently never ran. The gate is now per-cadence.
  * Failures were logged but invisible: every cadence could raise and
    the ``report_scheduler`` heartbeat still read healthy. The tick now
    returns a ``TickResult`` whose errors the caller audits
    (``REPORT_GENERATION_FAILED``) and passes to the heartbeat's
    ``last_error``.
  * An inline closure is untestable; ``run_report_tick`` takes explicit
    deps + an injectable ``output_root`` / ``now_et``.
"""
from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from datetime import time as dtime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import structlog

from app import paths

log = structlog.get_logger("reports.scheduler")

_ET = ZoneInfo("America/New_York")


@dataclass(slots=True)
class ReportTickDeps:
    db: Any
    trades_repo: Any
    engine_state_repo: Any
    settings: Any
    audit_logger: Any | None = None
    anthropic: Any | None = None
    broadcaster: Any | None = None
    baseline_runner: Any | None = None   # None → baseline cadences skip
    heartbeat_repo: Any | None = None
    # Deep-section repos (each optional — None omits that section).
    equity_repo: Any | None = None
    strategy_repo: Any | None = None
    conviction_repo: Any | None = None
    # P.94 review fix - the "what broke this period" sections read these.
    # The dataclass is slots=True, so a field that is not declared here can
    # never be attached later: getattr(deps, "incident_repo", None) simply
    # returned None forever and both operational sections were dead code in
    # the shipped app while the regenerate script (which does not use this
    # dataclass) produced them correctly.
    incident_repo: Any | None = None
    risk_breaches_repo: Any | None = None


@dataclass(slots=True)
class TickResult:
    written: list[tuple[str, str, str]] = field(default_factory=list)
    skipped_baseline: bool = False
    errors: list[tuple[str, str, str]] = field(default_factory=list)

    def error_summary(self) -> str | None:
        if not self.errors:
            return None
        return "; ".join(f"{c} {l}: {e}" for c, l, e in self.errors)[:400]


def _honor_multi_day(deps: ReportTickDeps) -> bool:
    """P.98 review2 [C12] — the LIVE hold toggle for the report's hold
    columns. `deps.settings` is the app's own Settings object, which
    apply_risk_flags and the boot restore keep in sync with the operator's
    choice — never a fresh Settings() default."""
    settings = getattr(deps, "settings", None)
    try:
        from app.api.strategies import honor_multi_day_from

        return honor_multi_day_from(None, settings)
    except Exception:  # noqa: BLE001
        return bool(getattr(settings, "honor_registered_holds_multi_day", True))


async def run_report_tick(
    deps: ReportTickDeps,
    *,
    now_et: datetime | None = None,
    output_root: Path | None = None,
) -> TickResult:
    """One scheduler pass. Never raises — every failure lands in
    ``TickResult.errors`` (and is audited as REPORT_GENERATION_FAILED)."""
    from app.db.repos.baseline_report_repo import BaselineReportRepo
    from app.db.repos.daily_report_repo import DailyReportRepo
    from app.modules.baseline.weekly_report import generate_baseline_report
    from app.modules.notifier.daily_report import (
        DailyReportBuilder,
        compute_digest,
    )
    from app.modules.reports import report_file_writer as _rfw
    from app.modules.reports.deep_sections import (
        build_deep_sections,
        build_deterministic_narrative,
        build_trend_row,
        collect_baseline_trend,
    )
    from app.modules.reports.output_dir import resolve_reports_root
    from app.modules.reports.report_scheduler import due_reports

    settings = deps.settings
    result = TickResult()
    daily_cutoff = dtime(
        int(getattr(settings, "daily_report_cron_hour", 16)),
        int(getattr(settings, "daily_report_cron_minute", 5)),
    )
    now_et = now_et or datetime.now(_ET)

    try:
        last_sent = await deps.engine_state_repo.get("report_last_sent")
    except Exception:
        last_sent = None
    last_sent = dict(last_sent) if isinstance(last_sent, dict) else {}

    # P.90 C11 — the capped daily catch-up used to truncate SILENTLY: a
    # long-downtime gap looked fully backfilled when it wasn't.
    trunc: dict[str, int] = {}
    due = due_reports(
        now_et, last_sent, daily_cutoff=daily_cutoff, truncation=trunc
    )
    dropped = int(trunc.get("daily_dropped_days", 0) or 0)
    if dropped > 0:
        log.warning("reports.catchup_truncated", dropped_days=dropped)
        if deps.audit_logger is not None:
            with suppress(Exception):
                await deps.audit_logger.record(
                    action="REPORT_CATCHUP_TRUNCATED",
                    user="system",
                    payload={"dropped_days": dropped},
                )
    if not due:
        return result

    if output_root is None:
        output_root = await resolve_reports_root(
            deps.engine_state_repo,
            settings_override=(
                getattr(settings, "reports_output_dir", "") or None
            ),
            audit_logger=deps.audit_logger,
        )

    # P.62.E3 — daily DueReports are oldest-first; once one day fails,
    # stop advancing the daily watermark so the gap retries next boot.
    daily_failed = False
    baseline_skip_logged = False

    for d in due:
        try:
            if d.cadence == "daily":
                # P.90 review — once an older daily day fails, SKIP the
                # newer daily days this tick. The held watermark makes
                # due_reports return them again next tick (every 60s), so
                # generating+emailing them here duplicated every newer
                # day's report + email per tick (~2 emails/minute with a
                # deterministic failure) until the gap was fixed. They
                # generate exactly once, on the tick the failed day
                # finally succeeds.
                if daily_failed:
                    continue
                day_trades = await deps.trades_repo.list_closed_on(d.ref_date)
                async def _daily_report_budget_ok() -> bool:
                    # P.101 — the daily report's AI narrative spends under
                    # the `daily_report` cap; a spent cap uses the numeric
                    # fallback instead.
                    from app.modules.strategies.llm_cost_governor import (
                        LlmCostGovernor,
                    )

                    spend = await deps.engine_state_repo.get("llm_spend_daily")
                    return LlmCostGovernor().decide(
                        daily_spend=spend if isinstance(spend, dict) else {},
                        feature="daily_report",
                    ).action != "DISABLE"

                builder = DailyReportBuilder(
                    anthropic=deps.anthropic,
                    reports_repo=DailyReportRepo(deps.db),
                    broadcaster=deps.broadcaster,
                    budget_check=_daily_report_budget_ok,
                )
                res = await builder.build(trades=day_trades, day=d.ref_date)
                digest = compute_digest(day_trades, day=d.ref_date)
                # P.83 — pass the FULL digest through; the old inline
                # payload discarded best/worst, avg win/loss, tags and
                # exit reasons the digest had already computed.
                payload: dict[str, Any] = {
                    "period_label": d.period_label,
                    "period_start": d.ref_date.isoformat(),
                    "period_end": d.ref_date.isoformat(),
                    "trades": digest.trades,
                    "wins": digest.wins,
                    "losses": digest.losses,
                    "win_rate": digest.win_rate,
                    "total_pnl": digest.total_pnl,
                    "profit_factor": digest.profit_factor,
                    "avg_slippage": digest.avg_slippage,
                    "avg_win": digest.avg_win,
                    "avg_loss": digest.avg_loss,
                    "best_win": digest.best_win,
                    "worst_loss": digest.worst_loss,
                    "top_tags": digest.top_tags,
                    "reason_breakdown": digest.reason_breakdown,
                }
                narrative = res.get("narrative_md")
                deep_trades = day_trades
                period_start = period_end = d.ref_date
                # P.85 — the last-10-weekday trend strip (each day one
                # indexed list_closed_on query; best-effort).
                trend_rows = None
                with suppress(Exception):
                    from datetime import timedelta

                    days: list[Any] = []
                    cursor = d.ref_date
                    while len(days) < 10:
                        if cursor.weekday() < 5:
                            days.append(cursor)
                        cursor = cursor - timedelta(days=1)
                    days.reverse()
                    trend_rows = [
                        build_trend_row(
                            day.isoformat(),
                            day_trades if day == d.ref_date
                            else await deps.trades_repo.list_closed_on(day),
                            current=(day == d.ref_date),
                        )
                        for day in days
                    ]
            else:
                if deps.baseline_runner is None:
                    # P.83 — skip THIS cadence only (watermark untouched
                    # so it generates once baseline returns); the daily
                    # digest above no longer dies with baseline.
                    result.skipped_baseline = True
                    if not baseline_skip_logged:
                        log.info(
                            "reports.baseline_cadences_skipped",
                            reason="baseline_runner_none",
                        )
                        baseline_skip_logged = True
                    continue
                ref_dt = datetime(
                    d.ref_date.year, d.ref_date.month, d.ref_date.day,
                    12, 0, tzinfo=UTC,
                )
                envelope = await generate_baseline_report(
                    period_kind=d.period_kind,
                    book_repo=deps.baseline_runner.book_repo,
                    trade_repo=deps.baseline_runner.trade_repo,
                    report_repo=BaselineReportRepo(deps.db),
                    anthropic=deps.anthropic,
                    capital_tiers=list(settings.baseline_capital_tiers),
                    sleeve_equity=float(
                        settings.baseline_starting_equity_per_strategy
                    ),
                    artifacts_root=paths.user_data_dir() / "baseline_reports",
                    audit_logger=deps.audit_logger,
                    now=ref_dt,
                    budget_check=__import__(
                        "app.modules.strategies.llm_cost_governor",
                        fromlist=["budget_check_for"],
                    ).budget_check_for(deps.engine_state_repo, feature="baseline_report"),
                )
                payload = envelope.payload
                narrative = envelope.narrative_md
                period_start = _parse_date(
                    payload.get("period_start"), d.ref_date
                )
                period_end = _parse_date(payload.get("period_end"), d.ref_date)

                # P.96 C1 — periodic reports lead with the REAL account.
                # Until now every non-daily cadence rendered ONLY the
                # baseline validation book (virtual money) under a title
                # that read like the account: the operator's own week
                # showed 3 real trades at -$1,139.99 while the weekly
                # report said 2 virtual trades at -$4.10. The real trades
                # come from the same source the daily report already uses;
                # the deep sections + trend strip below now describe the
                # ACCOUNT, and the baseline envelope renders as an
                # explicitly-labelled validation section.
                try:
                    real_trades = await deps.trades_repo.list_closed_between(
                        start=period_start, end=period_end
                    )
                    payload["account"] = _account_section(
                        compute_digest(real_trades, day=period_end)
                    )
                except Exception as e:  # noqa: BLE001 — ship, but loudly
                    real_trades = []
                    log.exception(
                        "reports.account_section_failed",
                        cadence=d.cadence,
                        label=d.period_label,
                    )
                    result.errors.append(
                        (d.cadence, d.period_label, f"account_section: {e}")
                    )
                    await _audit_section_failed(
                        deps, d, "account_section", e
                    )
                    # P.96 review — a failed account section used to ship a
                    # file that LOOKED like the old baseline-headline shape
                    # but with deep sections built from ZERO trades and no
                    # in-file hint that anything was wrong. Stamp the error
                    # so the renderer shows an honest notice, and fall back
                    # to the pre-P.96 baseline trades for the deep sections
                    # (parity with the manual-generate path) so the file's
                    # depth still describes SOMETHING real.
                    payload["account_error"] = type(e).__name__
                deep_trades = real_trades
                if not deep_trades and "account" not in payload:
                    deep_trades = await _baseline_trades_between(
                        deps.baseline_runner.trade_repo, period_start, period_end
                    )
                # P.96 — the trend strip walks the REAL account (same
                # shared helper; `TradesRepo.list_closed_between` duck-
                # types the baseline repo's signature). Bucketed by
                # exit_time so the rows reconcile with the headline.
                trend_rows = None
                with suppress(Exception):
                    trend_rows = await collect_baseline_trend(
                        deps.trades_repo,
                        cadence=d.cadence,
                        period_start=period_start,
                        period_end=period_end,
                        bucket_attr="exit_time",
                    )

            # P.83 — the FULL-DEPTH sections + the deterministic
            # narrative (works keyless; an Anthropic narrative appends
            # as an analyst note in the renderer).
            # P.94 review fix - this used a bare `suppress(Exception)`, so a
            # single bad argument silently discarded the ENTIRE deep payload
            # (no equity curve, no attribution, no risk section, no
            # narrative) while the tick still reported success. It stays
            # non-fatal - a report that loses one section must still ship -
            # but the failure is now LOUD in the log and on the heartbeat.
            try:
                deep = await build_deep_sections(
                    cadence=d.cadence,
                    period_start=period_start,
                    period_end=period_end,
                    trades=deep_trades,
                    equity_repo=deps.equity_repo,
                    strategy_repo=deps.strategy_repo,
                    conviction_repo=deps.conviction_repo,
                    trend_rows=trend_rows,
                    # P.94 — scope equity by mode (reports were the last
                    # unscoped caller), count what is still open at the
                    # period end (plumbed since P.85, never passed), and
                    # read the operational ledgers no report has read.
                    mode=getattr(deps.settings, "mode", None),
                    open_positions=await _open_position_count(deps),
                    incident_repo=deps.incident_repo,
                    risk_breaches_repo=deps.risk_breaches_repo,
                    honor_multi_day=_honor_multi_day(deps),
                )
                deep["narrative_auto"] = build_deterministic_narrative(
                    cadence=d.cadence,
                    period_label=d.period_label,
                    payload=payload,
                    deep=deep,
                )
                payload["deep"] = deep
            except Exception as e:  # noqa: BLE001 - report still ships
                log.exception(
                    "reports.deep_sections_failed",
                    cadence=d.cadence,
                    label=d.period_label,
                )
                result.errors.append(
                    (d.cadence, d.period_label, f"deep_sections: {e}")
                )
                await _audit_section_failed(deps, d, "deep_sections", e)

            out_path = _rfw.render_and_write(
                cadence=d.cadence,
                period_label=d.period_label,
                payload=payload,
                narrative_md=narrative,
                output_root=output_root,
            )
            if not (d.cadence == "daily" and daily_failed):
                last_sent[d.cadence] = d.period_label
                # P.83 review fix — re-read the stored watermark and merge
                # ONLY this cadence's key. Writing the tick-start snapshot
                # wholesale could resurrect a key the regenerate endpoint
                # cleared while this tick was mid-generation.
                with suppress(Exception):
                    stored = await deps.engine_state_repo.get(
                        "report_last_sent"
                    )
                    merged = dict(stored) if isinstance(stored, dict) else {}
                    merged[d.cadence] = d.period_label
                    await deps.engine_state_repo.set(
                        "report_last_sent", merged
                    )
            if deps.audit_logger is not None:
                with suppress(Exception):
                    await deps.audit_logger.record(
                        action="REPORT_FILE_WRITTEN",
                        user="system",
                        payload={
                            "cadence": d.cadence,
                            "period_label": d.period_label,
                            "path": str(out_path),
                        },
                    )
            await _maybe_email(deps, d, out_path)
            result.written.append((d.cadence, d.period_label, str(out_path)))
            log.info(
                "reports.scheduler_wrote",
                cadence=d.cadence,
                period_label=d.period_label,
                path=str(out_path),
            )
        except Exception as e:
            if d.cadence == "daily":
                daily_failed = True
            result.errors.append((d.cadence, d.period_label, str(e)[:300]))
            log.exception(
                "reports.scheduler_cadence_err", cadence=d.cadence
            )
            # P.83 — failures are now AUDITED, not just logged: a
            # fully-failing scheduler used to read healthy forever.
            if deps.audit_logger is not None:
                with suppress(Exception):
                    await deps.audit_logger.record(
                        action="REPORT_GENERATION_FAILED",
                        user="system",
                        payload={
                            "cadence": d.cadence,
                            "period_label": d.period_label,
                            "error": str(e)[:300],
                        },
                    )
    return result


async def _audit_section_failed(deps: Any, d: Any, section: str, e: BaseException) -> None:
    """P.101 review 19 — a report that SHIPPED without a section is audited
    (the file carries an in-file notice; the audit trail had nothing)."""
    if getattr(deps, "audit_logger", None) is None:
        return
    with suppress(Exception):
        await deps.audit_logger.record(
            action="REPORT_SECTION_FAILED",
            user="system",
            payload={
                "cadence": d.cadence,
                "period_label": d.period_label,
                "section": section,
                "error": (str(e) or type(e).__name__)[:300],
            },
        )


def _parse_date(v: Any, fallback):
    from datetime import date as _date

    if isinstance(v, str):
        with suppress(ValueError):
            return _date.fromisoformat(v[:10])
    return fallback


async def _open_position_count(deps: ReportTickDeps) -> int | None:
    """Best-effort count of trades still OPEN for this mode.

    Returns ``None`` (the section is simply omitted) rather than raising:
    this is an ARGUMENT to a call wrapped in ``suppress(Exception)``, so a
    raise here does not fail one figure - it silently discards the entire
    deep payload for that report. That is exactly what happened while this
    helper was referenced but never defined: every scheduled report shipped
    with no equity curve, no attribution, no risk section and no narrative,
    while the heartbeat and the REPORT_FILE_WRITTEN audit still reported
    success.
    """
    repo = getattr(deps, "trades_repo", None)
    if repo is None:
        return None
    fn = getattr(repo, "list_open", None)
    if fn is None:
        return None
    try:
        mode = getattr(deps.settings, "mode", None)
        try:
            rows = await fn(source=str(mode) if mode else None)
        except TypeError:
            # Older/duck-typed repos may not accept the `source` kwarg.
            rows = await fn()
        return len(rows or [])
    except Exception as e:  # noqa: BLE001 - never break a report
        log.warning("reports.open_position_count_failed", err=str(e))
        return None


def _account_section(digest: Any) -> dict[str, Any]:
    """P.96 C1 — the real-account block a periodic report LEADS with.

    A plain dict of the digest fields the renderer's daily branch already
    knows how to format, so the periodic account KPIs and the daily report
    can never drift apart in shape.
    """
    return {
        "trades": int(getattr(digest, "trades", 0) or 0),
        "wins": int(getattr(digest, "wins", 0) or 0),
        "losses": int(getattr(digest, "losses", 0) or 0),
        "win_rate": float(getattr(digest, "win_rate", 0.0) or 0.0),
        "total_pnl": float(getattr(digest, "total_pnl", 0.0) or 0.0),
        "profit_factor": float(getattr(digest, "profit_factor", 0.0) or 0.0),
        "best_win": float(getattr(digest, "best_win", 0.0) or 0.0),
        "worst_loss": float(getattr(digest, "worst_loss", 0.0) or 0.0),
        "avg_win": float(getattr(digest, "avg_win", 0.0) or 0.0),
        "avg_loss": float(getattr(digest, "avg_loss", 0.0) or 0.0),
        "avg_slippage": float(getattr(digest, "avg_slippage", 0.0) or 0.0),
        "reason_breakdown": dict(getattr(digest, "reason_breakdown", {}) or {}),
        "top_tags": list(getattr(digest, "top_tags", []) or []),
    }


async def _baseline_trades_between(trade_repo: Any, start, end) -> list[Any]:
    """Closed baseline trades for the deep sections — prefers the P.83
    single-query method; falls back to nothing (deep sections tolerate an
    empty list) rather than N per-strategy queries."""
    try:
        fn = getattr(trade_repo, "list_closed_between", None)
        if fn is not None:
            return list(await fn(start=start, end=end))
    except Exception as e:
        log.warning("reports.baseline_trades_fetch_err", err=str(e))
    return []


async def _maybe_email(deps: ReportTickDeps, d: Any, out_path: Path) -> None:
    """P.58.C — best-effort email delivery when SMTP is configured.

    P.90 C11 — a FAILED send is no longer silent: it's audited
    (REPORT_EMAIL_FAILED, coarse category only — never SMTP detail) and the
    last error is persisted to engine_state so /api/reports/output-status
    + the ReportsCard can surface it. A later success clears it."""
    with suppress(Exception):
        from app.modules.notifier.email_sender import (
            load_email_config,
            send_report_email,
        )

        ecfg = load_email_config(deps.settings)
        if not ecfg.enabled:
            return
        html_body = out_path.read_text(encoding="utf-8", errors="replace")
        ok, err = await send_report_email(
            ecfg,
            subject=f"TRA Trading — {d.cadence} report {d.period_label}",
            html_body=html_body,
            attachment_path=str(out_path),
        )
        if ok:
            if deps.audit_logger is not None:
                with suppress(Exception):
                    await deps.audit_logger.record(
                        action="REPORT_EMAILED",
                        user="system",
                        payload={
                            "cadence": d.cadence,
                            "period_label": d.period_label,
                            "recipients": len(ecfg.recipients),
                        },
                    )
            with suppress(Exception):
                await deps.engine_state_repo.set(
                    "report_email_last_error", None
                )
        else:
            category = str(err or "email_delivery_failed")[:80]
            log.warning(
                "reports.email_failed",
                cadence=d.cadence,
                category=category,
            )
            if deps.audit_logger is not None:
                with suppress(Exception):
                    await deps.audit_logger.record(
                        action="REPORT_EMAIL_FAILED",
                        user="system",
                        payload={
                            "cadence": d.cadence,
                            "period_label": d.period_label,
                            "error_category": category,
                        },
                    )
            with suppress(Exception):
                await deps.engine_state_repo.set(
                    "report_email_last_error",
                    {
                        "category": category,
                        "cadence": d.cadence,
                        "at": datetime.now(UTC).isoformat(),
                    },
                )
