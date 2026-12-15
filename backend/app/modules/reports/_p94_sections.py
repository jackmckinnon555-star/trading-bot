"""P.94 — the report sections built from data the pipeline already had.

Everything in here reads something that was ALREADY being computed or
stored and simply never reached the page:

  * ``daily_series`` — ``build_attribution`` produces a gap-filled
    per-day realized / expected-edge / cost-drag series on every single
    report, and nothing has ever drawn it.
  * the cost waterfall — ``gross_pnl``, ``total_costs`` and
    ``expected_edge_total`` all sit in ``attribution["summary"]``; only
    ``total_costs`` ever appeared, buried in a narrative sentence.
  * the incident ledger and risk-breach table — live repos with zero
    report readers. ``risk_breaches_repo``'s own module docstring claims
    "The daily report queries this table to populate the Alerts section".
    It did not. Now it does.
  * the full statistical battery — ``build_report`` returns wilcoxon,
    ljung_box, jarque_bera, regime p-values and the CAPM alpha p-value,
    and the flattening step dropped every one of them.

Each builder is defensive and returns ``None``/``{}`` rather than raising:
a report that loses one section must still ship.
"""
from __future__ import annotations

import statistics
from datetime import UTC, date, datetime
from typing import Any

import structlog

from app.modules.reports.report_charts import (
    bar_series_svg,
    dated_line_svg,
    histogram_svg,
    matrix_svg,
    underwater_svg,
    waterfall_svg,
)

log = structlog.get_logger(__name__)

# Minimum genuinely-overlapping trading days before a pairwise
# correlation is reported at all.
_MIN_CORR_DAYS = 5

def build_activity_charts(attribution: dict[str, Any] | None) -> dict[str, Any]:
    """Charts derived purely from the attribution payload."""
    out: dict[str, Any] = {}
    if not attribution:
        return out

    # ── daily P&L bars + the in-period cumulative curve ──
    series = attribution.get("daily_series") or []
    pts: list[tuple[str, float]] = []
    cum_pts: list[tuple[str, float]] = []
    running = 0.0
    for row in series:
        if not isinstance(row, dict):
            continue
        lbl = str(row.get("date") or row.get("day") or "")
        try:
            v = float(row.get("realized") or 0.0)
        except (TypeError, ValueError):
            continue
        pts.append((lbl, v))
        running += v
        cum_pts.append((lbl, running))

    if pts:
        svg = bar_series_svg(pts, label="Realized P&L by day")
        if svg:
            out["daily_pnl_svg"] = svg
        # The cumulative line is what the operator actually reads as
        # "how did the period go", and it is free from the same series.
        cum = dated_line_svg(
            cum_pts, label="Cumulative realized P&L", zero_line=True
        )
        if cum:
            out["cumulative_svg"] = cum
        out["daily_series_n"] = len(pts)

    # ── cost & edge waterfall ──
    summary = attribution.get("summary") or {}
    try:
        gross = float(summary.get("gross_pnl") or 0.0)
        costs = float(summary.get("total_costs") or 0.0)
    except (TypeError, ValueError):
        gross, costs = 0.0, 0.0
    if gross or costs:
        # `total_costs` is stored positive; it is a subtraction here.
        wf = waterfall_svg(
            [("Gross", gross), ("Costs", -abs(costs))],
            label="Gross to net after friction",
        )
        if wf:
            out["cost_waterfall_svg"] = wf
        out["cost_summary"] = {
            "gross_pnl": gross,
            "total_costs": abs(costs),
            "net_pnl": gross - abs(costs),
            "expected_edge_total": summary.get("expected_edge_total"),
            "cost_drag_bps_avg": summary.get("cost_drag_bps_avg"),
            "cost_share_pct": (
                round(abs(costs) / abs(gross) * 100.0, 1) if gross else None
            ),
            "avg_win": summary.get("avg_win"),
            "avg_loss": summary.get("avg_loss"),
            "unrealized_pnl": summary.get("unrealized_pnl"),
            "n_open": summary.get("n_open"),
        }

    # ── hold-time histogram (the buckets were already computed) ──
    hold = attribution.get("hold_time") or {}
    buckets = hold.get("buckets") or []
    hb: list[tuple[str, float]] = []
    for b in buckets:
        if isinstance(b, dict):
            lbl = str(b.get("bucket") or b.get("label") or "")
            try:
                hb.append((lbl, float(b.get("n") or 0)))
            except (TypeError, ValueError):
                continue
    if hb:
        h = histogram_svg(hb, label="Trades by hold time")
        if h:
            out["hold_time_svg"] = h

    # NOTE: an hour x weekday heatmap was built here and removed. Only
    # the two marginals are attributed, not the cross product, so the grid
    # collapsed to a single row - a coloured copy of the "P&L by entry
    # hour" table the report already renders. A duplicate section is not
    # more information. If per-weekday-per-hour attribution ever lands,
    # this is the place for it.

    return out


def build_underwater(points: list[tuple[str, float]]) -> str | None:
    """Drawdown curve from the same points the equity chart uses."""
    try:
        return underwater_svg(points, label="Drawdown from peak")
    except Exception as e:  # pragma: no cover - defensive
        log.warning("reports.deep_section_err", section="underwater", err=str(e))
        return None


async def build_operational(
    *,
    period_start: date,
    period_end: date,
    tenant_id: str = "default",
    incident_repo: Any | None = None,
    risk_breaches_repo: Any | None = None,
) -> dict[str, Any]:
    """What broke during the period.

    This answers a question no report has ever answered: the trading
    numbers say what happened to the money, and nothing said what
    happened to the machine.
    """
    out: dict[str, Any] = {}

    if incident_repo is not None:
        try:
            rows = await incident_repo.list_recent(limit=50)
            items = []
            for r in rows or []:
                last = getattr(r, "last_seen", None)
                if not _touches(last, period_start, period_end):
                    continue
                items.append(
                    {
                        "action": getattr(r, "action", ""),
                        "severity": getattr(r, "severity", ""),
                        "count": getattr(r, "count", 0),
                        "status": getattr(r, "status", ""),
                        "first_seen": _iso(getattr(r, "first_seen", None)),
                        "last_seen": _iso(last),
                        "resolution_note": getattr(r, "resolution_note", None),
                    }
                )
            if items:
                items.sort(key=lambda d: (-int(d.get("count") or 0)))
                out["incidents"] = items[:15]
        except Exception as e:
            log.warning("reports.deep_section_err", section="incidents", err=str(e))

    if risk_breaches_repo is not None:
        try:
            start_dt = datetime.combine(period_start, datetime.min.time())
            end_dt = datetime.combine(period_end, datetime.max.time())
            rows = await risk_breaches_repo.range(
                tenant_id=tenant_id, window_start=start_dt, window_end=end_dt
            )
            items = []
            for r in rows or []:
                items.append(
                    {
                        "breach_type": getattr(r, "breach_type", ""),
                        "tier": getattr(r, "tier", None),
                        "limit_value": getattr(r, "limit_value", None),
                        "current_value": getattr(r, "current_value", None),
                        "action_taken": getattr(r, "action_taken", None),
                        "strategy_id": getattr(r, "strategy_id", None),
                        # The model column is `breach_ts`; `ts` never existed, so the
                        # "When" column rendered blank on every row.
                        "ts": _iso(
                            getattr(r, "breach_ts", None)
                            or getattr(r, "ts", None)
                        ),
                    }
                )
            if items:
                out["risk_breaches"] = items[:20]
        except Exception as e:
            log.warning(
                "reports.deep_section_err", section="risk_breaches", err=str(e)
            )

    return out


def build_correlation(
    per_strategy_days: dict[str, dict[str, float]],
) -> dict[str, Any]:
    """Pairwise correlation of daily strategy P&L.

    The diversification question - do these sleeves actually move
    independently - has been answerable from stored data all along;
    `pair_correlation_matrix` exists in analytics/stats.py and no report
    has ever called it.

    Input is a per-strategy ``{day: realized}`` map of days the strategy
    ACTUALLY closed a trade on. It deliberately is NOT a zero-filled
    aligned matrix: zero-filling every non-trading day would let two
    strategies that never traded on the same day show a strong
    correlation built almost entirely out of (0, 0) pairs, and would let
    a strategy with a single trading day clear a "5 observations" gate.
    Each pair is correlated over the INTERSECTION of its two members'
    real trading days, and a pair with too little genuine overlap
    reports no value rather than a manufactured one.
    """
    out: dict[str, Any] = {}
    names = [k for k, v in per_strategy_days.items() if len(v) >= _MIN_CORR_DAYS]
    if len(names) < 2:
        return out
    names = sorted(names)[:8]
    n = len(names)
    grid: list[list[float | None]] = []
    overlaps: dict[tuple[str, str], int] = {}
    for a in names:
        row: list[float | None] = []
        for b in names:
            if a == b:
                row.append(1.0)
                continue
            xs, ys, k = _overlap(per_strategy_days[a], per_strategy_days[b])
            overlaps[(a, b)] = k
            row.append(_pearson(xs, ys) if k >= _MIN_CORR_DAYS else None)
        grid.append(row)
    svg = matrix_svg(names, grid, label="Strategy correlation (daily P&L)")
    if svg:
        out["correlation_svg"] = svg
        out["correlation_labels"] = names
        out["correlation_values"] = grid
        out["correlation_min_days"] = _MIN_CORR_DAYS
        # Surface the worst pair in words so the chart is not the only
        # place the finding exists.
        worst: tuple[str, str, float, int] | None = None
        for i in range(n):
            for j in range(i + 1, n):
                v = grid[i][j]
                if v is None:
                    continue
                k = overlaps.get((names[i], names[j]), 0)
                if worst is None or v > worst[2]:
                    worst = (names[i], names[j], v, k)
        if worst:
            out["correlation_worst"] = {
                "a": worst[0],
                "b": worst[1],
                "rho": round(worst[2], 3),
                "n_days": worst[3],
            }
    return out


def expand_stats(report: Any) -> dict[str, Any]:
    """Pull the significance tests the flattening step used to discard."""
    out: dict[str, Any] = {}

    def res(name: str) -> dict[str, Any] | None:
        r = getattr(report, name, None)
        if r is None:
            return None
        return {
            "value": getattr(r, "value", None),
            "p_value": getattr(r, "p_value", None),
            "verdict": getattr(r, "verdict", None),
            "detail": getattr(r, "detail", None),
        }

    for name in ("wilcoxon", "ljung_box", "jarque_bera"):
        v = res(name)
        if v is not None:
            out[name] = v

    for name in ("sharpe_observed", "capm_alpha", "capm_beta", "capm_alpha_p", "window"):
        v = getattr(report, name, None)
        if v is not None:
            out[name] = v

    rp = getattr(report, "regime_pvalues", None)
    if rp:
        try:
            out["regime_pvalues"] = {str(k): float(v) for k, v in dict(rp).items()}
        except Exception:
            pass

    # The rolling-Sharpe series finally gets its real x-axis.
    vals = getattr(report, "rolling_sharpe", None) or []
    dates = getattr(report, "rolling_sharpe_dates", None) or []
    if vals and dates and len(vals) == len(dates):
        pts = [(str(d), float(v)) for d, v in zip(dates, vals)]
        svg = dated_line_svg(pts, label="Rolling Sharpe")
        if svg:
            out["rolling_sharpe_svg"] = svg
    return out


# ── helpers ─────────────────────────────────────────────────────────────


def _iso(v: Any) -> str | None:
    if v is None:
        return None
    try:
        if isinstance(v, datetime):
            if v.tzinfo is None:
                v = v.replace(tzinfo=UTC)
            return v.astimezone().strftime("%Y-%m-%d %H:%M")
        return str(v)
    except Exception:
        return None


def _touches(ts: Any, start: date, end: date) -> bool:
    if ts is None:
        return False
    try:
        d = ts.date() if isinstance(ts, datetime) else ts
        return start <= d <= end
    except Exception:
        return False


def _overlap(
    a: dict[str, float], b: dict[str, float]
) -> tuple[list[float], list[float], int]:
    """Two same-length vectors over the days BOTH strategies traded."""
    days = sorted(set(a) & set(b))
    return [a[d] for d in days], [b[d] for d in days], len(days)


def _pearson(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 3 or len(xs) != len(ys):
        return None
    try:
        mx, my = statistics.fmean(xs), statistics.fmean(ys)
        num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
        dx = sum((x - mx) ** 2 for x in xs) ** 0.5
        dy = sum((y - my) ** 2 for y in ys) ** 0.5
        if dx == 0 or dy == 0:
            return None
        return max(-1.0, min(1.0, num / (dx * dy)))
    except Exception:
        return None
