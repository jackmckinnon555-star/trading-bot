"""P.83 — the deep-report payload builder (FULL-DEPTH report rework).

Builds the ``deep`` dict merged into every report payload (daily AND the
five baseline cadences) from data the app ALREADY records but the old
reports never touched: P&L attribution, the real equity curve,
winners/losers with plain-English per-trade explanations, the
realized-vs-backtest track record, the conviction (graduation) trail,
per-symbol slippage, and — on long cadences — the statistical battery.

Design rules:
  * Every repo argument is optional — ``None`` simply omits that section.
  * Every section builds inside its own try/except and is OMITTED on
    error (logged ``reports.deep_section_err``) — a deep-section bug can
    never take down report generation itself.
  * ``build_deterministic_narrative`` produces the report's narrative
    from the NUMBERS ALONE (keyless, instant); an Anthropic narrative,
    when available, is appended by the renderer as an "Analyst note".
"""
from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from datetime import UTC, date, datetime
from typing import Any

import structlog

from app.modules.analytics.attribution import build_attribution
from app.modules.analytics.pnl_explainer import explain_trade_pnl
from app.modules.reports._p94_sections import (
    build_activity_charts,
    build_correlation,
    build_operational,
    build_underwater,
    expand_stats,
)
from app.modules.reports.report_charts import (
    equity_curve_svg,
    hbar_svg,
)

log = structlog.get_logger("reports.deep_sections")

LONG_CADENCES = frozenset({"monthly", "quarterly", "seasonal", "annual"})

_EQUITY_LIMIT_BY_CADENCE = {
    "daily": 200,
    "weekly": 500,
    # P.96 review — the long cadences used to fall through to the 2000
    # default, but `list_recent` returns the NEWEST N rows and the writer
    # appends one row per 30 minutes of runtime (48/day worst case), so a
    # quarter/season/year can exceed 2000 rows and the period filter would
    # then see only the TAIL of the period — "Account change over the
    # period" silently measuring part of it while realized_by_bot spans
    # all of it. Limits are sized for 24/7 runtime with headroom.
    "monthly": 5_000,
    "quarterly": 15_000,
    "seasonal": 30_000,
    "annual": 30_000,
}
_DEFAULT_EQUITY_LIMIT = 2000


def _in_period(ts: datetime | None, start: date, end: date) -> bool:
    if ts is None:
        return False
    d = ts.date() if isinstance(ts, datetime) else ts
    return start <= d <= end


# A benchmark close matched from a snapshot more than ~3 days away from
# the trade timestamp would fabricate the "SPY over the hold" number —
# better to omit the market-context line than to invent it.
_NEAREST_CLOSE_MAX_S = 3 * 86_400.0


def _nearest_close(
    snaps: Sequence[Any], ts: datetime | None, attr: str
) -> float | None:
    """Value of `attr` on the snapshot nearest in time to `ts`, or None
    when no snapshot lies within _NEAREST_CLOSE_MAX_S of it."""
    if ts is None or not snaps:
        return None
    best, best_dt = None, None
    for s in snaps:
        sts = getattr(s, "ts", None)
        v = getattr(s, attr, None)
        if sts is None or v is None:
            continue
        delta = abs((sts - ts).total_seconds())
        if best_dt is None or delta < best_dt:
            best, best_dt = float(v), delta
    if best_dt is None or best_dt > _NEAREST_CLOSE_MAX_S:
        return None
    return best


def _benchmark_move(
    snaps: Sequence[Any], entry: datetime | None, exit_: datetime | None,
    attr: str,
) -> float | None:
    a = _nearest_close(snaps, entry, attr)
    b = _nearest_close(snaps, exit_, attr)
    if a and b and a > 0:
        return (b - a) / a
    return None


# How many completed periods (including the current one) the trend
# strip covers, per cadence. Seasonal/annual kept short — 4 seasons is
# already 2 years of book history.
TREND_K_BY_CADENCE = {
    "daily": 10, "weekly": 8, "monthly": 6,
    "quarterly": 4, "seasonal": 4, "annual": 3,
}


def build_trend_row(
    label: str, trades: Sequence[Any], *, current: bool = False
) -> dict[str, Any]:
    """One trend-strip row from a period's closed trades (pure)."""
    pnls = [
        float(getattr(t, "pnl", 0) or 0) for t in trades
        if getattr(t, "status", None) == "CLOSED"
        and getattr(t, "pnl", None) is not None
    ]
    wins = sum(1 for p in pnls if p > 0)
    return {
        "label": label,
        "n": len(pnls),
        "realized": sum(pnls),
        "win_rate": (wins / len(pnls)) if pnls else 0.0,
        "current": current,
    }


async def collect_baseline_trend(
    trade_repo: Any,
    *,
    cadence: str,
    period_start: date,
    period_end: date,
    k: int | None = None,
    bucket_attr: str = "entry_time",
) -> list[dict[str, Any]]:
    """The last-k-periods trend strip (oldest→newest, current last).

    Walks period bounds backward via the SAME bounds functions the
    report generator uses (so labels/edges can never drift), then makes
    ONE list_closed_between fetch spanning the whole window and buckets
    in Python. Returns [] when the cadence/repo can't support it.

    `bucket_attr` — which timestamp attributes a trade to a period.
    The baseline book buckets by `entry_time` (self-consistent with its
    generator since P.85). The REAL account (P.96) buckets by
    `exit_time`: P&L realizes at exit, which is how the daily report and
    `TradesRepo.list_closed_between` already attribute, so the trend
    rows reconcile with the headline for the same period.
    """
    from datetime import timedelta

    from app.modules.baseline.weekly_report import _BOUNDS_BY_KIND

    bounds_fn = _BOUNDS_BY_KIND.get(cadence.upper())
    fetch = getattr(trade_repo, "list_closed_between", None)
    if bounds_fn is None or fetch is None:
        return []
    k = k or TREND_K_BY_CADENCE.get(cadence, 8)

    # Current period first, then walk backward day-by-period.
    _, _, _, cur_label = bounds_fn(period_start)
    periods: list[tuple[date, date, str]] = [
        (period_start, period_end, cur_label)
    ]
    cursor = period_start - timedelta(days=1)
    while len(periods) < k:
        s, e, _, label = bounds_fn(cursor)
        periods.append((s, e, label))
        cursor = s - timedelta(days=1)
    periods.reverse()  # oldest → newest

    rows_all = await fetch(start=periods[0][0], end=period_end)
    by_period: dict[str, list[Any]] = {label: [] for _, _, label in periods}
    for t in rows_all:
        et = getattr(t, bucket_attr, None)
        if et is None:
            continue
        d = et.date() if hasattr(et, "date") else et
        for s, e, label in periods:
            if s <= d <= e:
                by_period[label].append(t)
                break
    return [
        build_trend_row(label, by_period[label], current=(label == cur_label))
        for _, _, label in periods
    ]


def build_turnover_cost_rows(
    latest_snaps: dict[str, Any] | None,
    *,
    period_sids: Sequence[str] = (),
    honor_multi_day: bool | None = None,
) -> list[dict[str, Any]]:
    """P.98 B3 — one row per strategy whose latest track-record snapshot
    carries the writer's turnover / realized_cost payload in
    `metadata_json`. Pure + tolerant: a None column, a non-dict payload
    or a snapshot double without the attribute contributes no row."""
    rows: list[dict[str, Any]] = []
    for sid, snap in sorted((latest_snaps or {}).items()):
        meta = getattr(snap, "metadata_json", None)
        if not isinstance(meta, dict):
            continue
        turnover = meta.get("turnover")
        cost = meta.get("realized_cost")
        if not isinstance(turnover, dict) and not isinstance(cost, dict):
            continue
        turnover = turnover if isinstance(turnover, dict) else {}
        cost = cost if isinstance(cost, dict) else {}
        rows.append({
            "strategy_id": sid,
            "n_closed": turnover.get("n_closed"),
            "window_days": turnover.get("window_days"),
            "round_trips_per_month": turnover.get("round_trips_per_month"),
            "avg_hold_days": turnover.get("avg_hold_days"),
            "one_sided_monthly_turnover_pct": turnover.get(
                "one_sided_monthly_turnover_pct"
            ),
            "realized_slippage_bps_round_trip_p50": cost.get(
                "realized_slippage_bps_round_trip_p50"
            ),
            "slippage_source": cost.get("slippage_source"),
            "realized_cost_pct_of_gross": cost.get("realized_cost_pct_of_gross"),
            "cost_source": cost.get("cost_source"),
            "note": turnover.get("note"),
            "traded_this_period": sid in set(period_sids),
            # P.98 C — the DESIGNED holding period next to what the platform
            # actually applies, so a turnover number can be read against the
            # horizon that produced it. The flat 7-day cap used to force the
            # multi-day strategies into a weekly round-trip (~4x their
            # designed turnover); these two columns make that visible instead
            # of leaving it to be inferred from the turnover figure.
            **_hold_design_columns(sid, honor_multi_day=honor_multi_day),
        })
    return rows


# P.98 review2 [C12] — the registered suite (designs do not depend on the
# hold toggle) and the Settings default, built once per process. The TOGGLE is
# applied per call: freezing the resolved rows here meant a report generated
# after the operator flipped the toggle still showed the old ceiling.
_HOLD_SUITE: dict[str, Any] | None = None
_HOLD_DEFAULT_HONOR: bool = True


def _hold_design_columns(
    strategy_id: str, *, honor_multi_day: bool | None = None
) -> dict[str, Any]:
    """P.98 C — {registered_hold_days, applied_hold_cap_days, hold_truncated}
    for `strategy_id`, or all-None when the design cannot be resolved.

    Uses the same `hold_horizon_row` the strategies API uses. The report and
    the dashboard agree when the caller passes the LIVE toggle
    (`honor_multi_day`, as the scheduler and the manual generate do); None
    falls back to a fresh Settings() default (out-of-app callers only).
    Designs come from `_build_suite(Settings())`, so a design that itself
    depends on settings could still differ from the live suite. Never raises
    and never guesses: an unknown design is None, not a number."""
    global _HOLD_SUITE, _HOLD_DEFAULT_HONOR
    none_row: dict[str, Any] = {
        "registered_hold_days": None,
        "applied_hold_cap_days": None,
        "hold_truncated": None,
    }
    if _HOLD_SUITE is None:
        _HOLD_SUITE = {}
        try:
            from app.config import Settings
            from app.modules.strategies.registry import _build_suite

            settings = Settings()
            _HOLD_DEFAULT_HONOR = bool(
                getattr(settings, "honor_registered_holds_multi_day", True)
            )
            for strategy in _build_suite(settings):
                sid = getattr(strategy, "id", None)
                if sid:
                    _HOLD_SUITE[str(sid)] = strategy
        except Exception:  # noqa: BLE001 — a report must never fail on a nicety
            _HOLD_SUITE = {}
    strategy = _HOLD_SUITE.get(strategy_id)
    if strategy is None:
        return dict(none_row)
    honor = _HOLD_DEFAULT_HONOR if honor_multi_day is None else bool(honor_multi_day)
    try:
        from app.api.strategies import hold_horizon_row

        return dict(hold_horizon_row(strategy, honor_multi_day=honor))
    except Exception:  # noqa: BLE001
        return dict(none_row)


async def build_deep_sections(
    *,
    cadence: str,
    period_start: date,
    period_end: date,
    trades: Sequence[Any],
    equity_repo: Any | None = None,
    strategy_repo: Any | None = None,
    conviction_repo: Any | None = None,
    tenant_id: str = "default",
    include_stats: bool | None = None,
    max_explained: int = 3,
    stats_max_strategies: int = 8,
    trend_rows: list[dict[str, Any]] | None = None,
    open_positions: int | None = None,
    mode: str | None = None,
    incident_repo: Any | None = None,
    risk_breaches_repo: Any | None = None,
    honor_multi_day: bool | None = None,
) -> dict[str, Any]:
    """Build the ``deep`` payload. See module docstring for the rules.

    `honor_multi_day` — the operator's hold toggle IN FORCE (P.98 review2
    C12), so the designed-vs-applied hold columns match the dashboard. None
    falls back to the Settings default (out-of-app callers)."""
    deep: dict[str, Any] = {}
    trades = list(trades)

    # ── attribution (the backbone — most other sections lean on it) ──
    attribution: dict[str, Any] | None = None
    try:
        attribution = build_attribution(trades)
        deep["attribution"] = attribution
    except Exception as e:
        log.warning("reports.deep_section_err", section="attribution", err=str(e))

    # ── trend strip + vs-prior comparison (P.85) ──
    try:
        if trend_rows:
            deep["trend"] = trend_rows
            if len(trend_rows) >= 2 and trend_rows[-1].get("current"):
                cur, prior = trend_rows[-1], trend_rows[-2]
                deep["vs_prior"] = {
                    "prior_label": prior["label"],
                    "prior_realized": prior["realized"],
                    "prior_n": prior["n"],
                    "realized_delta": cur["realized"] - prior["realized"],
                    "n_delta": cur["n"] - prior["n"],
                    "win_rate_delta": cur["win_rate"] - prior["win_rate"],
                }
    except Exception as e:
        log.warning("reports.deep_section_err", section="trend", err=str(e))

    # ── equity curve (real snapshots inside the period) ──
    snaps: list[Any] = []
    equity_points: list[tuple[str, float]] = []
    if equity_repo is not None:
        try:
            limit = _EQUITY_LIMIT_BY_CADENCE.get(cadence, _DEFAULT_EQUITY_LIMIT)
            # P.94 - SCOPE BY MODE. EquityCurveRepo grew a `mode`
            # parameter precisely to stop PAPER and LIVE equity being
            # concatenated into one series (the documented fabricated-
            # profit failure); reports were the last caller still reading
            # unscoped, so a PAPER->LIVE switch could draw a profit that
            # never happened. Older repo doubles may not accept the kwarg.
            if mode:
                try:
                    all_snaps = await equity_repo.list_recent(limit=limit, mode=mode)
                except TypeError:
                    all_snaps = await equity_repo.list_recent(limit=limit)
            else:
                all_snaps = await equity_repo.list_recent(limit=limit)
            snaps = [
                s for s in all_snaps
                if _in_period(getattr(s, "ts", None), period_start, period_end)
            ]
            # P.94 review fix (the P.69 R3 bug class) - `account_equity`
            # is NULL on pre-P.56 rows while `combined_pnl` is a
            # ~$500-scale number, so falling back per-row could splice a
            # ~$92k equity series and a ~$500 P&L series into one list.
            # The equity chart merely looked odd; the new drawdown chart
            # turned it into a ~99% "drawdown from peak" that never
            # happened. If ANY row in the period carries a real account
            # equity, build the series from ONLY those rows.
            has_real = any(
                getattr(s, "account_equity", None) is not None for s in snaps
            )
            points: list[tuple[str, float]] = []
            for s in snaps:
                v = getattr(s, "account_equity", None)
                if v is None:
                    if has_real:
                        continue
                    v = getattr(s, "combined_pnl", None)
                if v is None:
                    continue
                ts = getattr(s, "ts", None)
                # P.86 — snapshot ts is naive UTC; label the axis in ET
                # P.87 — labels render in the PC's LOCAL timezone (the
                # operator asked for local-time listings everywhere); the
                # snapshot is stored naive-UTC, so stamp UTC then convert
                # via astimezone() with no argument (system-local).
                if ts is not None and ts.tzinfo is None:
                    ts = ts.replace(tzinfo=UTC)
                ts_local = ts.astimezone() if ts else None
                lbl = (
                    ts_local.strftime("%m-%d %H:%M")
                    if cadence in ("daily", "weekly")
                    else ts_local.strftime("%Y-%m-%d")
                ) if ts_local else ""
                points.append((lbl, float(v)))
            # Drawdown-from-peak is only meaningful on a real equity
            # series; a P&L series can exceed a 100% "drawdown".
            equity_points = list(points) if has_real else []
            svg = equity_curve_svg(points, label="Account equity (local time)")
            if svg:
                deep["equity_svg"] = svg
            # P.90 C11 — annotate DATA GAPS: snapshots land every ~30 min
            # while the app runs, so consecutive in-period snapshots more
            # than 4h apart mean the app was OFF — the flat-looking curve
            # segment is missing data, not a quiet market. The renderer
            # tolerates payloads without this field (old reports).
            gaps: list[dict[str, str]] = []
            prev_ts = None
            for s in snaps:
                ts = getattr(s, "ts", None)
                if ts is None:
                    continue
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=UTC)
                if (
                    prev_ts is not None
                    and (ts - prev_ts).total_seconds() > 4 * 3600
                    and len(gaps) < 10
                ):
                    gaps.append(
                        {"from": prev_ts.isoformat(), "to": ts.isoformat()}
                    )
                prev_ts = ts
            if gaps:
                deep["equity_data_gaps"] = gaps
                deep["equity_gap_note"] = (
                    f"Data gaps: the app was not running for part of this "
                    f"period ({len(gaps)} gap"
                    f"{'s' if len(gaps) != 1 else ''} over 4h) — flat "
                    f"stretches there are missing data, not a quiet market."
                )
        except Exception as e:
            log.warning("reports.deep_section_err", section="equity", err=str(e))

    # ── risk & drawdown (P.85) ──
    try:
        risk: dict[str, Any] = {}
        # Max equity drawdown within the period, from the real snapshots.
        equities = [
            float(getattr(s, "account_equity"))
            for s in snaps if getattr(s, "account_equity", None)
        ]
        if len(equities) >= 2:
            peak, max_dd = equities[0], 0.0
            for v in equities:
                peak = max(peak, v)
                if peak > 0:
                    max_dd = max(max_dd, (peak - v) / peak)
            risk["max_drawdown_pct"] = max_dd
        # Day-grouped realized P&L: best/worst day + daily volatility.
        day_pnl: dict[str, float] = {}
        seq: list[tuple[Any, float]] = []
        for t in trades:
            if getattr(t, "status", None) != "CLOSED":
                continue
            pnl = getattr(t, "pnl", None)
            ts = getattr(t, "exit_time", None) or getattr(t, "entry_time", None)
            if pnl is None or ts is None:
                continue
            key = ts.date().isoformat()
            day_pnl[key] = day_pnl.get(key, 0.0) + float(pnl)
            seq.append((ts, float(pnl)))
        if day_pnl:
            worst = min(day_pnl.items(), key=lambda kv: kv[1])
            best = max(day_pnl.items(), key=lambda kv: kv[1])
            risk["worst_day"] = {"date": worst[0], "realized": worst[1]}
            risk["best_day"] = {"date": best[0], "realized": best[1]}
            if len(day_pnl) >= 2:
                import statistics

                risk["daily_pnl_stdev"] = statistics.pstdev(day_pnl.values())
        # Longest losing streak over the chronological trade sequence.
        if seq:
            seq.sort(key=lambda p: p[0])
            worst_streak = streak = 0
            for _, pnl in seq:
                streak = streak + 1 if pnl < 0 else 0
                worst_streak = max(worst_streak, streak)
            risk["longest_losing_streak"] = worst_streak
        if open_positions is not None:
            risk["open_at_period_end"] = int(open_positions)
        if risk:
            deep["risk"] = risk
    except Exception as e:
        log.warning("reports.deep_section_err", section="risk", err=str(e))

    # ── account reconciliation (P.96 C3) ──
    # Decompose the period's ACCOUNT equity drift so the parts sum to it.
    # We can compute two lines honestly: the drift itself (real snapshots)
    # and what this bot realized (its own closed fills). Everything else —
    # marks on open positions plus activity this bot did not place (other
    # installs on a shared paper key) — is presented as a RESIDUAL, labelled
    # exactly that. The foreign fills are not ours and carry no P&L in our
    # book, so a "measured" number for them would be an invention; the
    # residual framing is the honest form.
    try:
        recon: dict[str, Any] = {}
        real_eq = [
            (getattr(s, "ts", None), float(getattr(s, "account_equity")))
            for s in snaps
            if getattr(s, "account_equity", None) is not None
        ]
        # P.96 review (HIGH) — the realized line must be scoped to the SAME
        # account whose drift it is subtracted from. The trades list can
        # carry DEMO rows (the daily path's `list_closed_on` has no source
        # filter), RECONCILED rows, or — on fallback paths — baseline rows
        # with no `source` at all; summing those against a mode-scoped
        # equity drift silently moved virtual/foreign P&L into (or out of)
        # the "unattributed" residual, which is exactly the mislabelling
        # this section exists to remove. DEMO drift reconciles against DEMO
        # fills; a real-account drift against real fills (PAPER∪LIVE — one
        # physical account in this app's history; pre-P.57 paper rows were
        # tagged "LIVE", so scoping to the single current mode would drop
        # genuine paper trades from historical periods).
        recon_sources = (
            ("DEMO",) if (str(mode or "").upper() == "DEMO") else ("PAPER", "LIVE")
        )
        realized_by_bot = sum(
            float(getattr(t, "pnl", 0) or 0)
            for t in trades
            if getattr(t, "status", None) == "CLOSED"
            and getattr(t, "pnl", None) is not None
            and str(getattr(t, "source", "") or "") in recon_sources
        )
        recon["realized_by_bot"] = round(realized_by_bot, 2)
        if len(real_eq) >= 2:
            start_eq, end_eq = real_eq[0][1], real_eq[-1][1]
            drift = end_eq - start_eq
            recon["start_equity"] = round(start_eq, 2)
            recon["end_equity"] = round(end_eq, 2)
            recon["account_drift"] = round(drift, 2)
            # P.96 review (LOW) — derive the residual from the ROUNDED
            # lines so the three figures the operator actually reads sum
            # exactly, never off by a rounding cent.
            recon["unattributed_residual"] = round(
                recon["account_drift"] - recon["realized_by_bot"], 2
            )
            recon["residual_note"] = (
                "unattributed — marks on open positions plus activity this "
                "bot did not place (e.g. other installs trading the shared "
                "paper key). Not a measured figure: the account moved by "
                "this much beyond the bot's own closed trades."
            )
        else:
            recon["note"] = (
                "account equity snapshots are too sparse in this period to "
                "compute the drift — only the bot's own realized P&L is "
                "attributable."
            )
        deep["account_reconciliation"] = recon
    except Exception as e:
        log.warning(
            "reports.deep_section_err", section="reconciliation", err=str(e)
        )

    # ── by-strategy P&L bar chart ──
    try:
        if attribution and attribution.get("by_strategy"):
            rows = [
                (r["strategy_id"], r["realized"])
                for r in attribution["by_strategy"]
            ]
            svg = hbar_svg(rows)
            if svg:
                deep["strategy_pnl_svg"] = svg
    except Exception as e:
        log.warning("reports.deep_section_err", section="strategy_pnl", err=str(e))

    # ── winners / losers with per-trade explanations ──
    try:
        if attribution:
            by_id = {getattr(t, "id", None): t for t in trades}

            def _augment(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
                out = []
                for r in rows[:max_explained]:
                    r = dict(r)
                    t = by_id.get(r.get("id"))
                    if t is not None:
                        spy = _benchmark_move(
                            snaps, getattr(t, "entry_time", None),
                            getattr(t, "exit_time", None), "spy_close",
                        )
                        qqq = _benchmark_move(
                            snaps, getattr(t, "entry_time", None),
                            getattr(t, "exit_time", None), "qqq_close",
                        )
                        r["explanation"] = explain_trade_pnl(
                            t, spy_move_pct=spy, qqq_move_pct=qqq
                        ).narrative
                    out.append(r)
                return out

            winners = _augment(attribution.get("top_winners") or [])
            losers = _augment(attribution.get("top_losers") or [])
            if winners:
                deep["winners"] = winners
            if losers:
                deep["losers"] = losers
    except Exception as e:
        log.warning("reports.deep_section_err", section="winners_losers", err=str(e))

    # ── realized vs backtest (the honesty table) ──
    period_sids = [
        r["strategy_id"]
        for r in (attribution or {}).get("by_strategy", [])
        if r.get("strategy_id") and r["strategy_id"] != "UNKNOWN"
    ]
    latest_snaps: dict[str, Any] = {}
    if strategy_repo is not None:
        try:
            latest = await strategy_repo.latest_per_strategy(tenant_id=tenant_id)
            latest_snaps = dict(latest or {})
            rows = []
            for sid, snap in sorted(latest.items()):
                bt = getattr(snap, "backtest_sharpe", None)
                realized = getattr(snap, "sharpe", None)
                ratio = getattr(snap, "expected_vs_realized_sharpe_ratio", None)
                if bt is None and realized is None:
                    continue
                if ratio is not None and ratio < 0.5:
                    verdict = (
                        "realizing under half of backtest — treat the "
                        "backtest as optimistic"
                    )
                elif ratio is not None and ratio >= 1.0:
                    verdict = "realized meets or beats backtest"
                elif ratio is not None:
                    verdict = "realized below backtest but within range"
                else:
                    verdict = "insufficient data to compare"
                rows.append({
                    "strategy_id": sid,
                    "backtest_sharpe": bt,
                    "realized_sharpe": realized,
                    "ratio": ratio,
                    "n_trades": getattr(snap, "n_trades", None),
                    "verdict": verdict,
                    "traded_this_period": sid in period_sids,
                })
            if rows:
                deep["realized_vs_backtest"] = rows
        except Exception as e:
            log.warning(
                "reports.deep_section_err", section="realized_vs_backtest",
                err=str(e),
            )

    # ── conviction trail (graduations / demotions) ──
    if conviction_repo is not None and period_sids:
        try:
            conv_rows = []
            for sid in period_sids:
                hist = await conviction_repo.history_for_strategy(
                    sid, tenant_id=tenant_id, limit=50
                )
                if not hist:
                    continue
                latest = hist[0]  # most-recent-first
                transitions = []
                ordered = list(reversed(hist))  # oldest → newest
                for prev, cur in zip(ordered, ordered[1:]):
                    if (
                        prev.status != cur.status
                        and _in_period(cur.ts, period_start, period_end)
                    ):
                        transitions.append({
                            "ts": cur.ts.isoformat() if cur.ts else None,
                            "from": prev.status,
                            "to": cur.status,
                        })
                conv_rows.append({
                    "strategy_id": sid,
                    "status": latest.status,
                    "proven": bool(latest.proven),
                    "n": latest.n,
                    "transitions": transitions,
                })
            if conv_rows:
                deep["conviction"] = conv_rows
        except Exception as e:
            log.warning("reports.deep_section_err", section="conviction", err=str(e))

    # ── slippage by symbol (from the trades' own recorded bps) ──
    try:
        by_sym: dict[str, list[float]] = {}
        for t in trades:
            bps = getattr(t, "slippage_bps", None)
            sym = getattr(t, "symbol", None)
            if bps is None or not sym:
                continue
            by_sym.setdefault(sym, []).append(abs(float(bps)))
        slip_rows = sorted(
            (
                {"symbol": s, "n": len(v), "avg_abs_bps": sum(v) / len(v)}
                for s, v in by_sym.items()
            ),
            key=lambda r: r["n"],
            reverse=True,
        )[:10]
        if slip_rows:
            deep["slippage"] = slip_rows
    except Exception as e:
        log.warning("reports.deep_section_err", section="slippage", err=str(e))

    # ── P.98 B3: designed turnover vs realized cost (per strategy) ──
    # Read from the latest track-record snapshot's `metadata_json` (the
    # TrackRecordWriter's turnover / realized_cost sub-dicts). Snapshots
    # that predate P.98 (or test doubles without the attribute) carry no
    # payload and are simply omitted — never a fabricated figure.
    try:
        tc_rows = build_turnover_cost_rows(
            latest_snaps, period_sids=period_sids, honor_multi_day=honor_multi_day
        )
        if tc_rows:
            deep["turnover_cost"] = tc_rows
    except Exception as e:
        log.warning(
            "reports.deep_section_err", section="turnover_cost", err=str(e)
        )

    # ── statistical battery (long cadences only — PSR needs sample size) ──
    if include_stats is None:
        include_stats = cadence in LONG_CADENCES
    if include_stats:
        try:
            deep_stats = _build_stats(
                trades=trades, snaps=snaps, cadence=cadence,
                stats_max_strategies=stats_max_strategies,
            )
            if deep_stats:
                deep["stats"] = deep_stats
        except Exception as e:
            log.warning("reports.deep_section_err", section="stats", err=str(e))

    # ── P.94: charts + sections built from data already on hand ─────
    try:
        deep.update(build_activity_charts(attribution))
    except Exception as e:
        log.warning("reports.deep_section_err", section="activity", err=str(e))

    # Drawdown curve, derived from the SAME points the equity chart drew
    # so the two can never disagree.
    try:
        if equity_points:
            uw = build_underwater(equity_points)
            if uw:
                deep["underwater_svg"] = uw
    except Exception as e:
        log.warning("reports.deep_section_err", section="underwater", err=str(e))

    # What broke this period — the incident ledger and the risk-breach
    # table, neither of which any report has ever read.
    try:
        deep.update(
            await build_operational(
                period_start=period_start,
                period_end=period_end,
                tenant_id=tenant_id,
                incident_repo=incident_repo,
                risk_breaches_repo=risk_breaches_repo,
            )
        )
    except Exception as e:
        log.warning("reports.deep_section_err", section="operational", err=str(e))

    # Do these sleeves actually diversify? Per-strategy daily realized P&L.
    try:
        from app.modules.analytics.attribution import _strategy_id_of

        per_day: dict[str, dict[str, float]] = {}
        for t in trades:
            sid = _strategy_id_of(t)
            pnl = getattr(t, "pnl", None)
            xt = getattr(t, "exit_time", None)
            if not sid or sid == "UNKNOWN" or pnl is None or xt is None:
                continue
            day = xt.date().isoformat() if hasattr(xt, "date") else str(xt)[:10]
            per_day.setdefault(sid, {})
            per_day[sid][day] = per_day[sid].get(day, 0.0) + float(pnl)
        # P.94 review fix - this used to zero-fill every strategy across
        # the union of all trading days before correlating. That defeated
        # the sample gate (a strategy with ONE trading day got a vector as
        # long as the period) and manufactured correlation out of (0, 0)
        # pairs for strategies that never traded on the same day.
        # build_correlation now intersects each pair's real trading days.
        deep.update(build_correlation(per_day))
    except Exception as e:
        log.warning("reports.deep_section_err", section="correlation", err=str(e))

    return deep


def _build_stats(
    *,
    trades: Sequence[Any],
    snaps: Sequence[Any],
    cadence: str,
    stats_max_strategies: int,
    min_trades: int = 8,
) -> list[dict[str, Any]]:
    """Per-strategy statistical battery via analytics.stats.build_report.
    Only strategies with >= min_trades closed trades; capped by absolute
    realized P&L."""
    from app.modules.analytics.attribution import _strategy_id_of
    from app.modules.analytics.stats import build_report
    from app.modules.strategies.base import is_scored_strategy

    groups: dict[str, list[Any]] = {}
    for t in trades:
        if getattr(t, "status", None) != "CLOSED":
            continue
        if getattr(t, "pnl", None) is None:
            continue
        sid = _strategy_id_of(t) or "UNKNOWN"
        groups.setdefault(sid, []).append(t)

    # Non-scored instruments (MOMENTUM_DEMO heartbeat, HELLO_WORLD smoke)
    # stay in the attribution tables — their P&L genuinely happened — but
    # they are NOT evaluated strategies, so they don't occupy slots in
    # the is-it-luck battery (P.60.A quarantine / P.79 R2 posture).
    eligible = [
        (sid, items) for sid, items in groups.items()
        if len(items) >= min_trades and sid != "UNKNOWN"
        and is_scored_strategy(sid)
    ]
    eligible.sort(
        key=lambda p: abs(sum(float(t.pnl) for t in p[1])), reverse=True
    )
    eligible = eligible[:stats_max_strategies]

    # HONESTY (P.83 review) — the daily/benchmark series must be built
    # PER STRATEGY from that strategy's OWN trades. Passing the shared
    # account-level equity series here would stamp the same CAPM alpha +
    # rolling Sharpe under every strategy's name — numbers that belong to
    # the whole account, not the strategy. Benchmark closes come from a
    # date → last-SPY-close map so each pair is date-aligned.
    spy_by_date: dict[str, float] = {}
    for s in snaps:
        spy = getattr(s, "spy_close", None)
        ts = getattr(s, "ts", None)
        if spy and ts is not None:
            spy_by_date[ts.date().isoformat()] = float(spy)

    out: list[dict[str, Any]] = []
    for sid, items in eligible:
        pnls = [float(t.pnl) for t in items]
        returns = []
        day_pnl: dict[str, float] = {}
        for t in items:
            notional = (
                float(getattr(t, "entry_price", 0) or 0)
                * float(getattr(t, "qty", 0) or 0)
            )
            base = notional if notional > 0 else 10_000.0
            returns.append(float(t.pnl) / base)
            ts = getattr(t, "exit_time", None) or getattr(t, "entry_time", None)
            if ts is not None:
                key = ts.date().isoformat()
                day_pnl[key] = day_pnl.get(key, 0.0) + float(t.pnl)
        # Per-strategy daily returns normalized to the $10k baseline
        # book; benchmark = SPY move between this strategy's consecutive
        # spy-covered trading days. Short series degrade honestly inside
        # build_report (CAPM → "Insufficient daily observations",
        # rolling Sharpe → empty).
        daily_returns: list[float] = []
        daily_dates: list[str] = []
        bench_returns: list[float] = []
        prev_spy: float | None = None
        for d in sorted(day_pnl):
            spy = spy_by_date.get(d)
            if spy is None or spy <= 0:
                continue
            if prev_spy:
                daily_returns.append(day_pnl[d] / 10_000.0)
                bench_returns.append((spy - prev_spy) / prev_spy)
                daily_dates.append(d)
            prev_spy = spy
        regimes = [
            getattr(t, "regime_at_entry", None) or getattr(t, "regime", None)
            for t in items
        ]
        report = build_report(
            strategy_id=sid,
            window=cadence,
            per_trade_pnls=pnls,
            per_trade_returns=returns,
            regimes=regimes,
            daily_returns=daily_returns,
            daily_dates=daily_dates,
            benchmark_daily_returns=bench_returns,
        )
        d = dataclasses.asdict(report)
        row = {
            "strategy_id": sid,
            "n_trades": d["n_trades"],
            "sharpe_observed": d["sharpe_observed"],
            "sharpe_ci_low": d["sharpe_ci_low"],
            "sharpe_ci_high": d["sharpe_ci_high"],
            "psr": d["psr"],
            "psr_verdict": d["psr_verdict"],
            "capm_alpha": d["capm_alpha"],
            "capm_beta": d["capm_beta"],
            "capm_verdict": d["capm_verdict"],
            "rolling_sharpe": d["rolling_sharpe"],
        }
        # P.94 — build_report also returns the Wilcoxon signed-rank test,
        # the Ljung-Box autocorrelation test, Jarque-Bera normality, the
        # per-regime Mann-Whitney p-values, the CAPM alpha p-value and the
        # dates behind the rolling-Sharpe series. Every one of those was
        # computed on each long-cadence report and then dropped right
        # here. They answer "is this luck?" far better than the Sharpe
        # point estimate that did survive.
        try:
            row.update(expand_stats(report))
        except Exception as e:  # pragma: no cover - defensive
            log.warning("reports.deep_section_err", section="stats_expand", err=str(e))
        out.append(row)
    return out


# ─────────────────── deterministic narrative ───────────────────


def _money(v: Any) -> str:
    try:
        v = float(v)
    except (TypeError, ValueError):
        return "$0.00"
    sign = "-" if v < 0 else ""
    return f"{sign}${abs(v):,.2f}"


def _ordinal(n: int) -> str:
    if 11 <= n % 100 <= 13:
        return "th"
    return {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")


def build_deterministic_narrative(
    *,
    cadence: str,
    period_label: str,
    payload: dict[str, Any],
    deep: dict[str, Any],
) -> str:
    """2-4 plain-English markdown paragraphs derived ONLY from the
    numbers. Works with no AI key, instantly, every time."""
    attribution = deep.get("attribution") or {}
    s = attribution.get("summary") or {}
    n = int(s.get("n_trades") or payload.get("trades") or 0)

    # P.96 — under the account-first shape the deep sections (and so this
    # narrative's numbers) describe the OPERATOR'S ACCOUNT; say so, and
    # name the validation book separately so the two can never blur.
    account = payload.get("account") or {}
    subject = "Your account" if account else f"This {cadence} period"
    vb_sentence = ""
    if account and "aggregate" in payload:
        agg = payload.get("aggregate") or {}
        vb_total = agg.get("diversified_book_pnl_at_50k_total")
        if vb_total is not None:
            vb_sentence = (
                f" The VALIDATION BOOK (virtual money, not your account) "
                f"{'made' if float(vb_total or 0) >= 0 else 'lost'} "
                f"{_money(abs(float(vb_total or 0)))} in the same period."
            )
    recon = deep.get("account_reconciliation") or {}
    residual = recon.get("unattributed_residual")
    residual_sentence = ""
    if residual is not None and abs(float(residual)) >= 1.0:
        residual_sentence = (
            f" The account additionally moved {_money(residual)} that this "
            "bot's own trades do not explain (open-position marks plus "
            "activity it did not place — see the reconciliation table)."
        )

    if n == 0:
        base = (
            f"No closed trades this {cadence} period ({period_label}). "
            "The strategies evaluated the market but nothing met their "
            "entry criteria, or positions remain open past the period end."
        )
        if account:
            base = (
                f"Your account closed no trades this {cadence} period "
                f"({period_label})."
            ) + vb_sentence + residual_sentence
        return base

    realized = s.get("realized_pnl", payload.get("total_pnl", 0.0))
    win_rate = float(s.get("win_rate") or payload.get("win_rate") or 0.0)
    pf = s.get("profit_factor", payload.get("profit_factor"))
    direction = "made" if float(realized or 0) >= 0 else "lost"
    p1 = (
        f"{subject} ({period_label}) closed {n} trade"
        f"{'s' if n != 1 else ''} and {direction} a net "
        f"**{_money(realized)}** at a {win_rate * 100:.0f}% win rate"
        + (
            f" (profit factor {float(pf):.2f})."
            if isinstance(pf, (int, float)) else "."
        )
        + vb_sentence
        + residual_sentence
    )
    # P.85 — trajectory context: vs-prior delta + profitable streak.
    vs_prior = deep.get("vs_prior") or {}
    if vs_prior:
        delta = float(vs_prior.get("realized_delta") or 0.0)
        word = "up" if delta >= 0 else "down"
        p1 += (
            f" That is {word} {_money(abs(delta))} versus the prior"
            f" {cadence} ({vs_prior.get('prior_label')}:"
            f" {_money(vs_prior.get('prior_realized'))})."
        )
    trend = deep.get("trend") or []
    streak = 0
    for row in reversed(trend):
        if float(row.get("realized") or 0) > 0:
            streak += 1
        else:
            break
    if streak >= 2 and trend and trend[-1].get("current"):
        p1 += (
            f" This is the {streak}{_ordinal(streak)} consecutive"
            f" profitable {cadence} period."
        )

    # Paragraph 2 — what drove it.
    parts2: list[str] = []
    by_strat = attribution.get("by_strategy") or []
    if by_strat:
        best = by_strat[0]
        worst = by_strat[-1]
        if best.get("strategy_id") != worst.get("strategy_id"):
            parts2.append(
                f"**{best['strategy_id']}** led with {_money(best['realized'])}"
                f" over {best['n']} trade{'s' if best['n'] != 1 else ''}, while"
                f" **{worst['strategy_id']}** trailed at"
                f" {_money(worst['realized'])}."
            )
        else:
            parts2.append(
                f"All activity came from **{best['strategy_id']}**"
                f" ({_money(best['realized'])} over {best['n']}"
                f" trade{'s' if best['n'] != 1 else ''})."
            )
    by_reason = attribution.get("by_reason") or []
    if by_reason:
        top_reason = max(by_reason, key=lambda r: r.get("n", 0))
        parts2.append(
            f"The most common exit was {top_reason.get('reason') or 'unknown'}"
            f" ({top_reason.get('n', 0)} of {n})."
        )
    by_regime = attribution.get("by_regime") or []
    if len(by_regime) > 1:
        best_reg = max(by_regime, key=lambda r: r.get("realized", 0.0))
        parts2.append(
            f"Results were strongest in the {best_reg.get('regime') or 'unknown'}"
            f" regime ({_money(best_reg.get('realized'))})."
        )
    p2 = " ".join(parts2)

    # Paragraph 3 — risk, friction + honesty.
    parts3: list[str] = []
    risk = deep.get("risk") or {}
    if risk.get("max_drawdown_pct") is not None:
        parts3.append(
            "Max account drawdown within the period was"
            f" {float(risk['max_drawdown_pct']) * 100:.1f}%."
        )
    if risk.get("worst_day"):
        wd = risk["worst_day"]
        parts3.append(
            f"The worst single day was {wd.get('date')}"
            f" at {_money(wd.get('realized'))}."
        )
    costs = s.get("total_costs")
    if isinstance(costs, (int, float)) and costs > 0:
        parts3.append(f"Estimated friction (costs) totaled {_money(costs)}.")
    rvb = deep.get("realized_vs_backtest") or []
    flagged = [r for r in rvb if r.get("ratio") is not None and r["ratio"] < 0.5]
    if flagged:
        names = ", ".join(r["strategy_id"] for r in flagged[:3])
        parts3.append(
            f"Honesty check: {names} "
            f"{'are' if len(flagged) > 1 else 'is'} realizing less than half "
            "of backtested performance — treat those backtests as optimistic."
        )
    p3 = " ".join(parts3)

    # Paragraph 4 — statistical verdict (long cadences).
    p4 = ""
    stats_rows = deep.get("stats") or []
    if stats_rows:
        lead = stats_rows[0]
        p4 = (
            f"Statistical read on {lead['strategy_id']}"
            f" ({lead['n_trades']} trades): {lead['psr_verdict']}"
            f" {lead['capm_verdict']}"
        )

    return "\n\n".join(p for p in (p1, p2, p3, p4) if p)
