"""BASELINE report generator — weekly, monthly, and annual (P.41.I).

Gathers per-strategy stats from `baseline_trades`, projects to the
configured capital tiers, optionally calls Anthropic Haiku for a
3-paragraph narrative, persists to `baseline_reports` + a JSON
artifact under `<user_data_dir>/baseline_reports/{period_label}.json`.

Public entrypoints:
  generate_baseline_report(period_kind="WEEKLY"|"MONTHLY"|"ANNUAL", ...)
      → ReportEnvelope. Pure-ish: builds the payload + writes
      side-effects (DB row, artifact JSON file, audit row).
  generate_weekly_report(...) → thin back-compat wrapper.

Design notes:
  - Period bounds are computed once at the top; the rest of the math
    is period-agnostic.
  - Anthropic system prompt is templated per period kind so monthly /
    annual reports say "this month" / "this year".
  - Narrative is best-effort: Anthropic outage / disabled key /
    governor cap → narrative_md = None, numeric report still ships.
  - All cost projections use the existing `CostModel`.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import structlog

from app.modules.baseline.projection import project_strategy
from app.modules.risk.cost_model import CostModel

log = structlog.get_logger("baseline.weekly_report")


PeriodKind = Literal[
    "WEEKLY", "MONTHLY", "QUARTERLY", "SEASONAL", "ANNUAL"
]


def _system_prompt(period_kind: PeriodKind) -> str:
    horizon = {
        "WEEKLY": "this week",
        "MONTHLY": "this month",
        "QUARTERLY": "this quarter",
        "SEASONAL": "this market season",
        "ANNUAL": "this year",
    }[period_kind]
    next_horizon = {
        "WEEKLY": "next week",
        "MONTHLY": "next month",
        "QUARTERLY": "next quarter",
        "SEASONAL": "the next market season",
        "ANNUAL": "next year",
    }[period_kind]
    period_word = {
        "WEEKLY": "weekly",
        "MONTHLY": "monthly",
        "QUARTERLY": "quarterly",
        "SEASONAL": "seasonal",
        "ANNUAL": "annual",
    }[period_kind]
    return (
        f"You are an honest quant desk analyst writing a 3-paragraph "
        f"{period_word} note for an internal operator about how a "
        f"multi-strategy retail trading bot performed against a fixed "
        f"$10k virtual book per strategy.\n\n"
        f"Voice:\n"
        f"- Plain English; no jargon unless you define it.\n"
        f"- Honest about realized vs backtest, costs, and capacity-aware "
        f"projections.\n"
        f"- Never use 'guaranteed', 'risk-free', or any invented "
        f"performance number.\n"
        f"- Anchor every claim in the data you're given.\n\n"
        f"Output: exactly 3 short paragraphs in plain markdown. "
        f"Paragraph 1 summarizes {horizon}'s totals. Paragraph 2 calls "
        f"out the best + worst strategy. Paragraph 3 flags what to watch "
        f"{next_horizon}. Keep total length under ~250 tokens; the "
        f"operator reads this in 30 seconds.\n\n"
        f"Constraints:\n"
        f"- Treat all numbers as 'sleeve-sized' ($10k) realized outcomes "
        f"plus scaled projections to operator-configured capital tiers.\n"
        f"- 'Past performance is not indicative of future results' is "
        f"implicit; don't restate it.\n"
        f"- If a strategy was paused (drawdown breaker fired), say so "
        f"neutrally."
    )


# ───────────────────────── Period bounds ─────────────────────────


def _iso_week_bounds(any_date: date) -> tuple[date, date, str, str]:
    """Return (start_monday, end_sunday, iso_week_label, period_label).
    For WEEKLY, iso_week_label == period_label.
    """
    monday = any_date - timedelta(days=any_date.weekday())
    sunday = monday + timedelta(days=6)
    iso_year, iso_week, _ = any_date.isocalendar()
    label = f"{iso_year:04d}-W{iso_week:02d}"
    return monday, sunday, label, label


def _iso_month_bounds(any_date: date) -> tuple[date, date, str, str]:
    """Calendar month containing `any_date`."""
    first = any_date.replace(day=1)
    # next-month-first - 1 day = last of this month
    if first.month == 12:
        next_first = first.replace(year=first.year + 1, month=1)
    else:
        next_first = first.replace(month=first.month + 1)
    last = next_first - timedelta(days=1)
    label = f"{first.year:04d}-{first.month:02d}"
    # iso_week field stays populated for the row's anchor week so the
    # legacy week_start/end columns still mean something.
    iso_year, iso_week, _ = first.isocalendar()
    iso_week_label = f"{iso_year:04d}-W{iso_week:02d}"
    return first, last, iso_week_label, label


def _iso_year_bounds(any_date: date) -> tuple[date, date, str, str]:
    """Calendar year containing `any_date`."""
    first = any_date.replace(month=1, day=1)
    last = any_date.replace(month=12, day=31)
    label = f"{first.year:04d}"
    iso_year, iso_week, _ = first.isocalendar()
    iso_week_label = f"{iso_year:04d}-W{iso_week:02d}"
    return first, last, iso_week_label, label


def _iso_quarter_bounds(any_date: date) -> tuple[date, date, str, str]:
    """Calendar quarter containing `any_date`.
    Q1 Jan-Mar / Q2 Apr-Jun / Q3 Jul-Sep / Q4 Oct-Dec. Label YYYY-Qn."""
    q = (any_date.month - 1) // 3 + 1  # 1..4
    first_month = 3 * (q - 1) + 1
    first = any_date.replace(month=first_month, day=1)
    last_month = first_month + 2
    if last_month == 12:
        next_first = first.replace(year=first.year + 1, month=1)
    else:
        next_first = first.replace(month=last_month + 1)
    last = next_first - timedelta(days=1)
    label = f"{first.year:04d}-Q{q}"
    iso_year, iso_week, _ = first.isocalendar()
    iso_week_label = f"{iso_year:04d}-W{iso_week:02d}"
    return first, last, iso_week_label, label


def _market_season_bounds(any_date: date) -> tuple[date, date, str, str]:
    """Market-season window CONTAINING `any_date` (P.48 operator choice).

    Two seasons per year:
      * "Best six months" — Nov 1 (prev year) → Apr 30.
        Label `YYYY-BEST6` where YYYY is the END year (the spring).
      * "Sell in May" summer lull — May 1 → Oct 31.
        Label `YYYY-SELLMAY`.

    The best-six window straddles a calendar-year boundary, so Jan-Apr
    dates map back to the prior November's start.
    """
    m = any_date.month
    if 5 <= m <= 10:
        # Sell-in-May: May 1 → Oct 31 of this year.
        start = any_date.replace(month=5, day=1)
        end = any_date.replace(month=10, day=31)
        label = f"{any_date.year:04d}-SELLMAY"
    else:
        # Best-six months: Nov 1 (prev cal year if we're in Jan-Apr) → Apr 30.
        if m >= 11:
            start_year = any_date.year
            end_year = any_date.year + 1
        else:  # Jan-Apr
            start_year = any_date.year - 1
            end_year = any_date.year
        start = date(start_year, 11, 1)
        end = date(end_year, 4, 30)
        label = f"{end_year:04d}-BEST6"
    iso_year, iso_week, _ = start.isocalendar()
    iso_week_label = f"{iso_year:04d}-W{iso_week:02d}"
    return start, end, iso_week_label, label


_BOUNDS_BY_KIND = {
    "WEEKLY": _iso_week_bounds,
    "MONTHLY": _iso_month_bounds,
    "QUARTERLY": _iso_quarter_bounds,
    "SEASONAL": _market_season_bounds,
    "ANNUAL": _iso_year_bounds,
}


# ───────────────────────── Data shapes ─────────────────────────


@dataclass(slots=True)
class _StrategyAggregate:
    strategy_id: str
    n_trades: int = 0
    wins: int = 0
    losses: int = 0
    realized_pnl_sleeve: float = 0.0
    sleeve_equity_start: float = 0.0
    sleeve_equity_end: float = 0.0
    closed_pnls: list[float] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def win_rate(self) -> float:
        closed = self.wins + self.losses
        return (self.wins / closed) if closed > 0 else 0.0


@dataclass(slots=True)
class ReportEnvelope:
    iso_week: str
    week_start: date
    week_end: date
    payload: dict[str, Any]
    narrative_md: str | None
    report_id: int | None
    artifact_path: str | None
    # P.41.I additions
    period_kind: str = "WEEKLY"
    period_label: str = ""


# ───────────────────────── Public entrypoints ─────────────────────────


async def generate_baseline_report(
    *,
    period_kind: PeriodKind = "WEEKLY",
    book_repo: Any,
    trade_repo: Any,
    report_repo: Any,
    anthropic: Any | None,
    capital_tiers: list[float],
    sleeve_equity: float,
    artifacts_root: Path | None = None,
    audit_logger: Any | None = None,
    tenant_id: str = "default",
    now: datetime | None = None,
    cost_model: CostModel | None = None,
    budget_check: Any | None = None,
) -> ReportEnvelope:
    """Build + persist a BASELINE report for the given period kind.

    `budget_check` is an async `() -> bool`; when it returns False or raises,
    the AI narrative is skipped (the baseline_report cap was never enforced).

    The math is identical across periods — only the date-window helper
    differs. Re-runs against the same period are idempotent via
    `BaselineReportRepo.upsert` (keyed on tenant + period_kind + label).
    """
    period_kind = period_kind.upper()  # type: ignore[assignment]
    bounds_fn = _BOUNDS_BY_KIND.get(period_kind)
    if bounds_fn is None:
        raise ValueError(
            f"unknown period_kind {period_kind!r}; "
            f"expected WEEKLY / MONTHLY / QUARTERLY / SEASONAL / ANNUAL"
        )

    now = now or datetime.now(UTC)
    today = now.date()
    period_start, period_end, iso_week_label, period_label = bounds_fn(today)

    # ── 1. Gather per-strategy aggregate ──
    # P.83 — ONE query for the whole period, grouped in Python. The old
    # code called list_for_strategy(limit=5000) TWICE per strategy (here
    # and again in the projection pass below) — 2 × N × 5000 rows for
    # identical data. The hasattr fallback keeps stubbed test doubles
    # (which only implement list_for_strategy) working.
    period_rows_by_sid: dict[str, list[Any]] = {}
    _batch_fn = getattr(trade_repo, "list_closed_between", None)
    if _batch_fn is not None:
        for r in await _batch_fn(start=period_start, end=period_end):
            period_rows_by_sid.setdefault(
                str(getattr(r, "strategy_id", "") or ""), []
            ).append(r)

    async def _period_rows_for(sid: str) -> list[Any]:
        if _batch_fn is not None:
            return period_rows_by_sid.get(sid, [])
        # Fallback: list_for_strategy returns entry_time DESC — sort back
        # to chronological ASC so sequence-sensitive math (running-equity
        # max drawdown in project_strategy) matches the batch path.
        rows = await trade_repo.list_for_strategy(sid, limit=5000)
        rows = sorted(
            rows,
            key=lambda r: getattr(r, "entry_time", None) or datetime.min,
        )
        out = []
        for r in rows:
            if r.status != "CLOSED" or r.entry_time is None:
                continue
            entry_d = (
                r.entry_time.date()
                if hasattr(r.entry_time, "date")
                else r.entry_time
            )
            if period_start <= entry_d <= period_end:
                out.append(r)
        return out

    books = await book_repo.state()
    aggregates: dict[str, _StrategyAggregate] = {}
    for book in books:
        sid = book["strategy_id"]
        agg = aggregates.setdefault(
            sid,
            _StrategyAggregate(
                strategy_id=sid,
                sleeve_equity_start=book["starting_equity"],
                sleeve_equity_end=book["current_equity"],
            ),
        )
        for r in await _period_rows_for(sid):
            pnl = float(r.pnl or 0.0)
            agg.realized_pnl_sleeve += pnl
            agg.n_trades += 1
            agg.closed_pnls.append(pnl)
            if pnl > 0:
                agg.wins += 1
            elif pnl < 0:
                agg.losses += 1

    # ── 2. Project each strategy to capital tiers ──
    strategy_rows: list[dict[str, Any]] = []
    cm = cost_model or CostModel()
    aggregate_book_pnl_at_50k = 0.0
    for sid, agg in aggregates.items():
        # P.83 — reuses the single-query batch (or the fallback filter);
        # no second 5000-row refetch per strategy.
        period_closed = await _period_rows_for(sid)
        projections = project_strategy(
            trades=period_closed,
            sleeve=sleeve_equity,
            capital_tiers=capital_tiers,
            cost_model=cm,
        )

        sharpe_observed: float | None = None
        if len(agg.closed_pnls) >= 2:
            mean = sum(agg.closed_pnls) / len(agg.closed_pnls)
            variance = sum((x - mean) ** 2 for x in agg.closed_pnls) / len(
                agg.closed_pnls
            )
            stdev = variance**0.5
            if stdev > 0:
                sharpe_observed = round(mean / stdev, 3)

        max_dd_pct = 0.0
        peak = agg.sleeve_equity_start
        running = agg.sleeve_equity_start
        for pnl in agg.closed_pnls:
            running += pnl
            if running > peak:
                peak = running
            dd = (peak - running) / peak if peak > 0 else 0.0
            if dd > max_dd_pct:
                max_dd_pct = dd

        strategy_rows.append(
            {
                "strategy_id": sid,
                "n_trades": agg.n_trades,
                "wins": agg.wins,
                "losses": agg.losses,
                "win_rate": round(agg.win_rate, 3),
                "sleeve_equity_start": round(agg.sleeve_equity_start, 2),
                "sleeve_equity_end": round(agg.sleeve_equity_end, 2),
                "realized_pnl_sleeve": round(agg.realized_pnl_sleeve, 2),
                "sharpe_observed": sharpe_observed,
                "max_drawdown_pct": round(max_dd_pct, 4),
                "projections": [
                    {
                        "capital": p.capital,
                        "projected_pnl": p.projected_pnl,
                        "cost_drag_bps": p.cost_drag_bps,
                        "cost_drag_dollars": p.cost_drag_dollars,
                        "n_trades": p.n_trades,
                        "notes": list(p.notes),
                    }
                    for p in projections
                ],
                "notes": list(agg.notes),
            }
        )
        for p in projections:
            if abs(p.capital - 50_000.0) < 1.0:
                aggregate_book_pnl_at_50k += p.projected_pnl

    # ── 3. Aggregate stats ──
    best_strategy = None
    worst_strategy = None
    n_positive = 0
    if strategy_rows:
        sorted_by_pnl = sorted(
            strategy_rows, key=lambda r: r["realized_pnl_sleeve"], reverse=True,
        )
        best_strategy = sorted_by_pnl[0]["strategy_id"]
        worst_strategy = sorted_by_pnl[-1]["strategy_id"]
        n_positive = sum(
            1 for r in strategy_rows if r["realized_pnl_sleeve"] > 0
        )

    payload: dict[str, Any] = {
        "period_kind": period_kind,
        "period_label": period_label,
        "iso_week": iso_week_label,
        "week_start": period_start.isoformat(),
        "week_end": period_end.isoformat(),
        "period_start": period_start.isoformat(),
        "period_end": period_end.isoformat(),
        "generated_at": now.isoformat(),
        "tenant_id": tenant_id,
        "sleeve_equity_per_strategy": sleeve_equity,
        "capital_tiers": capital_tiers,
        "strategies": strategy_rows,
        "aggregate": {
            "diversified_book_pnl_at_50k_total": round(
                aggregate_book_pnl_at_50k, 2
            ),
            "best_strategy": best_strategy,
            "worst_strategy": worst_strategy,
            "n_strategies_positive": n_positive,
            "n_strategies_total": len(strategy_rows),
        },
    }

    # ── 4. Optional Anthropic narrative ──
    narrative_md: str | None = None
    narrative_allowed = True
    if budget_check is not None and anthropic is not None and getattr(anthropic, "available", False):
        try:
            narrative_allowed = bool(await budget_check())
        except Exception as e:  # noqa: BLE001 — fail closed on the narrative only
            log.warning("baseline.report_budget_check_err", err=str(e))
            narrative_allowed = False
        if not narrative_allowed:
            log.info("baseline.report_narrative_skipped_budget", period_kind=period_kind)
    if narrative_allowed and anthropic is not None and getattr(anthropic, "available", False):
        try:
            user_prompt = (
                f"Here is the structured data for {period_label} BASELINE "
                f"report ({period_kind.lower()}). Write the 3-paragraph "
                f"desk note.\n\n"
                f"```json\n{json.dumps(payload, default=str)}\n```"
            )
            text = await anthropic.synthesize(
                system_prompt=_system_prompt(period_kind),
                user_prompt=user_prompt,
                feature="baseline_report",
                max_tokens=400,
                temperature=0.3,
            )
            if isinstance(text, str) and text.strip():
                narrative_md = text.strip()
        except Exception as e:
            log.warning(
                "baseline.report_narrative_err",
                period_kind=period_kind,
                err=str(e),
            )

    payload["narrative_md"] = narrative_md

    # ── 5. Persist to DB ──
    report_id: int | None = None
    try:
        report_id = await report_repo.upsert(
            iso_week=iso_week_label,
            week_start=period_start,
            week_end=period_end,
            payload=payload,
            narrative_md=narrative_md,
            tenant_id=tenant_id,
            period_kind=period_kind,
            period_label=period_label,
        )
    except Exception as e:
        log.warning(
            "baseline.report_persist_err",
            period_kind=period_kind,
            err=str(e),
        )

    # ── 6. Persist artifact JSON ──
    artifact_path: str | None = None
    if artifacts_root is not None:
        try:
            sub = artifacts_root
            if period_kind != "WEEKLY":
                sub = artifacts_root / period_kind.lower()
            sub.mkdir(parents=True, exist_ok=True)
            out = sub / f"{period_label}.json"
            out.write_text(json.dumps(payload, indent=2, default=str))
            artifact_path = str(out)
        except Exception as e:
            log.warning(
                "baseline.report_artifact_err",
                period_kind=period_kind,
                err=str(e),
            )

    # ── 7. Audit ──
    if audit_logger is not None:
        try:
            await audit_logger.record(
                action=f"BASELINE_{period_kind}_REPORT_GENERATED",
                user="baseline",
                payload={
                    "source": "BASELINE",
                    "period_kind": period_kind,
                    "period_label": period_label,
                    "iso_week": iso_week_label,
                    "report_id": report_id,
                    "n_strategies": len(strategy_rows),
                    "narrative_md_present": narrative_md is not None,
                },
            )
        except Exception:
            pass

    return ReportEnvelope(
        iso_week=iso_week_label,
        week_start=period_start,
        week_end=period_end,
        payload=payload,
        narrative_md=narrative_md,
        report_id=report_id,
        artifact_path=artifact_path,
        period_kind=period_kind,
        period_label=period_label,
    )


async def generate_weekly_report(**kwargs: Any) -> ReportEnvelope:
    """Back-compat wrapper that always uses period_kind=WEEKLY."""
    kwargs.pop("period_kind", None)
    return await generate_baseline_report(period_kind="WEEKLY", **kwargs)
