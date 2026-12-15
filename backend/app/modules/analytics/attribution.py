"""Portfolio P&L attribution (P.25).

Pure-functional aggregators that take a list of trade-row-like objects
and return six "what & why" cuts:

  * summary(trades)        — top-line numbers + cost-honest decomposition
  * by_strategy(trades)    — per-strategy realized vs expected_edge vs cost
  * by_regime(trades)      — realized P&L grouped by `regime_at_entry`
  * by_reason(trades)      — realized P&L grouped by exit `reason`
  * by_hour(trades)        — realized P&L grouped by entry hour-of-day (ET)
  * daily_series(trades)   — per-day realized + expected_edge + cost_drag

The aggregators are **pure** — they accept any iterable of objects with
the relevant attributes (TradeModel, MagicMock, dataclass), so unit tests
can drive them without spinning up a DB. The HTTP wrapper in
`app/api/analytics_stats.py` is the only place that actually queries
the trades table.

Why a separate module:
  * Keeps `analytics_stats.py` focused on the per-strategy statistical
    battery (PSR / Wilcoxon / etc.) shipped in P.22.
  * Keeps the SQL scan in the API layer and group-by math in pure code,
    so tests don't need a DB.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

_ET = ZoneInfo("America/New_York")


# ─────────────────────────── helpers ───────────────────────────


def _strategy_id_of(t: Any) -> str | None:
    """Extract `strat:<id>` from `signal_tags`. Mirrors the helper in
    `analytics_stats.py` so this module is self-contained.

    P.83 — fall back to a literal ``strategy_id`` attribute: baseline
    trade rows carry a real column instead of tags, and without this the
    report attribution lumped every baseline trade under UNKNOWN."""
    tags = getattr(t, "signal_tags", None) or []
    for tag in tags:
        if isinstance(tag, str) and tag.startswith("strat:"):
            return tag.split(":", 1)[1]
    sid = getattr(t, "strategy_id", None)
    return str(sid) if sid else None


def _is_closed(t: Any) -> bool:
    pnl = getattr(t, "pnl", None)
    return (
        getattr(t, "status", None) == "CLOSED"
        and pnl is not None
        and isinstance(pnl, (int, float))
    )


def _f(v: Any) -> float:
    """Coerce numeric or None to float (None → 0.0)."""
    if v is None:
        return 0.0
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


# ─────────────────────────── summary ───────────────────────────


def summary(trades: Sequence[Any]) -> dict[str, Any]:
    """Top-line numbers across the closed-trade list.

    Returns:
        n_trades, realized_pnl, unrealized_pnl, gross_pnl, total_costs,
        net_pnl, cost_drag_bps_avg, expected_edge_total,
        edge_capture_pct, win_rate, avg_win, avg_loss, profit_factor.
    """
    closed = [t for t in trades if _is_closed(t)]
    open_trades = [
        t for t in trades
        if getattr(t, "status", None) == "OPEN"
        and isinstance(getattr(t, "pnl", None), (int, float))
    ]

    realized = sum(_f(t.pnl) for t in closed)
    unrealized = sum(_f(t.pnl) for t in open_trades)

    total_costs = sum(_f(getattr(t, "expected_costs_dollars", 0)) for t in closed)
    expected_edge_total = sum(
        _f(getattr(t, "expected_edge_dollars", 0))
        for t in closed
        if getattr(t, "expected_edge_dollars", None) is not None
    )

    # Mean cost_drag_bps across rows where the field is populated.
    drags = [
        _f(getattr(t, "cost_drag_bps", 0))
        for t in closed
        if getattr(t, "cost_drag_bps", None) is not None
    ]
    cost_drag_bps_avg = (sum(drags) / len(drags)) if drags else 0.0

    wins = [_f(t.pnl) for t in closed if _f(t.pnl) > 0]
    losses = [_f(t.pnl) for t in closed if _f(t.pnl) < 0]
    win_rate = (len(wins) / len(closed)) if closed else 0.0
    avg_win = (sum(wins) / len(wins)) if wins else 0.0
    avg_loss = (sum(losses) / len(losses)) if losses else 0.0
    gross_wins = sum(wins)
    gross_losses_abs = abs(sum(losses))
    profit_factor = (gross_wins / gross_losses_abs) if gross_losses_abs > 0 else (
        float("inf") if gross_wins > 0 else 0.0
    )

    edge_capture_pct: float | None
    edge_capture_pct = realized / expected_edge_total if expected_edge_total > 0 else None

    return {
        "n_trades": len(closed),
        "n_open": len(open_trades),
        "realized_pnl": realized,
        "unrealized_pnl": unrealized,
        "gross_pnl": realized + unrealized,
        "total_costs": total_costs,
        # Net = realized − costs. (Costs already include the slippage
        # that lowered fill prices, so realized is gross-of-spread but
        # net-of-slippage. Subtracting `total_costs` here gives the
        # operator a single "after all friction" number.)
        "net_pnl": realized - total_costs,
        "cost_drag_bps_avg": cost_drag_bps_avg,
        "expected_edge_total": expected_edge_total,
        "edge_capture_pct": edge_capture_pct,
        "win_rate": win_rate,
        "avg_win": avg_win,
        "avg_loss": avg_loss,
        "profit_factor": (
            None if profit_factor == float("inf") else profit_factor
        ),
    }


# ─────────────────────────── by_strategy ───────────────────────────


def by_strategy(trades: Sequence[Any]) -> list[dict[str, Any]]:
    """Group closed trades by extracted strategy id (from signal_tags)."""
    closed = [t for t in trades if _is_closed(t)]
    groups: dict[str, list[Any]] = defaultdict(list)
    for t in closed:
        sid = _strategy_id_of(t) or "UNKNOWN"
        groups[sid].append(t)

    rows: list[dict[str, Any]] = []
    for sid, items in groups.items():
        pnls = [_f(t.pnl) for t in items]
        wins = [p for p in pnls if p > 0]
        losses = [p for p in pnls if p < 0]
        edge = sum(
            _f(getattr(t, "expected_edge_dollars", 0))
            for t in items
            if getattr(t, "expected_edge_dollars", None) is not None
        )
        cost = sum(_f(getattr(t, "expected_costs_dollars", 0)) for t in items)
        rows.append({
            "strategy_id": sid,
            "n": len(items),
            "realized": sum(pnls),
            "expected_edge": edge,
            "cost_drag_dollars": cost,
            "win_rate": (len(wins) / len(items)) if items else 0.0,
            "avg_win": (sum(wins) / len(wins)) if wins else 0.0,
            "avg_loss": (sum(losses) / len(losses)) if losses else 0.0,
        })
    rows.sort(key=lambda r: r["realized"], reverse=True)
    return rows


# ─────────────────────────── by_regime ───────────────────────────


def by_regime(trades: Sequence[Any]) -> list[dict[str, Any]]:
    """Group by `regime_at_entry` (falls back to `regime`).

    The entry regime is what the bot saw when it decided to fire — it's
    the right field for "in which conditions did this strategy work?".
    """
    closed = [t for t in trades if _is_closed(t)]
    groups: dict[str, list[Any]] = defaultdict(list)
    for t in closed:
        r = getattr(t, "regime_at_entry", None) or getattr(t, "regime", None) or "UNKNOWN"
        groups[r].append(t)

    rows: list[dict[str, Any]] = []
    for regime, items in groups.items():
        pnls = [_f(t.pnl) for t in items]
        wins = [p for p in pnls if p > 0]
        rows.append({
            "regime": regime,
            "n": len(items),
            "realized": sum(pnls),
            "win_rate": (len(wins) / len(items)) if items else 0.0,
        })
    rows.sort(key=lambda r: r["realized"], reverse=True)
    return rows


# ─────────────────────────── by_reason ───────────────────────────


# Reasons that fire on rare housekeeping events. They get bucketed under
# OTHER when their share of total closed trades is < 3%, so the operator
# isn't distracted by 1-row "MANUAL_RECONCILED" entries in the table.
_RARE_REASON_BUCKET = "OTHER"
_RARE_REASON_THRESHOLD = 0.03


def by_reason(trades: Sequence[Any]) -> list[dict[str, Any]]:
    """Group closed trades by their exit `reason`.

    Output is sorted by absolute |realized| descending so the largest
    contributor (positive or negative) is first.
    """
    closed = [t for t in trades if _is_closed(t)]
    n_total = len(closed)
    if n_total == 0:
        return []

    raw: dict[str, list[Any]] = defaultdict(list)
    for t in closed:
        raw[getattr(t, "reason", None) or "UNKNOWN"].append(t)

    grouped: dict[str, list[Any]] = defaultdict(list)
    for reason, items in raw.items():
        share = len(items) / n_total
        bucket = (
            _RARE_REASON_BUCKET if share < _RARE_REASON_THRESHOLD and len(items) <= 3
            else reason
        )
        grouped[bucket].extend(items)

    rows: list[dict[str, Any]] = []
    for reason, items in grouped.items():
        pnls = [_f(t.pnl) for t in items]
        rows.append({
            "reason": reason,
            "n": len(items),
            "realized": sum(pnls),
            "share_pct": len(items) / n_total,
        })
    rows.sort(key=lambda r: abs(r["realized"]), reverse=True)
    return rows


# ─────────────────────────── by_hour ───────────────────────────


def by_hour(trades: Sequence[Any]) -> list[dict[str, Any]]:
    """Group closed trades by entry hour-of-day in US Eastern.

    Uses ET so the buckets line up with RTH (09:30–16:00). UTC entries
    are converted; tz-naive entries are assumed UTC.
    """
    closed = [t for t in trades if _is_closed(t) and getattr(t, "entry_time", None)]
    groups: dict[int, list[Any]] = defaultdict(list)
    for t in closed:
        et = t.entry_time
        if et.tzinfo is None:
            et = et.replace(tzinfo=UTC)
        et_local = et.astimezone(_ET)
        groups[et_local.hour].append(t)

    rows: list[dict[str, Any]] = []
    for hour in sorted(groups.keys()):
        items = groups[hour]
        pnls = [_f(t.pnl) for t in items]
        rows.append({
            "hour_et": hour,
            "n": len(items),
            "realized": sum(pnls),
        })
    return rows


# ─────────────────────────── daily_series ───────────────────────────


def daily_series(trades: Sequence[Any]) -> list[dict[str, Any]]:
    """Per-day realized P&L + expected_edge + cost_drag.

    Continuous gap-filled across the [first_day, last_day] range so the
    chart axis doesn't lie about empty days.
    """
    closed = [t for t in trades if _is_closed(t) and getattr(t, "entry_time", None)]
    if not closed:
        return []

    by_day: dict[str, dict[str, float]] = defaultdict(
        lambda: {"realized": 0.0, "expected_edge": 0.0, "cost_drag_dollars": 0.0}
    )
    dates: set[str] = set()
    for t in closed:
        et = t.entry_time
        if et.tzinfo is None:
            et = et.replace(tzinfo=UTC)
        d = et.astimezone(_ET).date().isoformat()
        dates.add(d)
        by_day[d]["realized"] += _f(t.pnl)
        if getattr(t, "expected_edge_dollars", None) is not None:
            by_day[d]["expected_edge"] += _f(t.expected_edge_dollars)
        by_day[d]["cost_drag_dollars"] += _f(getattr(t, "expected_costs_dollars", 0))

    sorted_days = sorted(dates)
    # Gap-fill: walk from first to last day, inserting zero rows for any
    # missing day. Cheap because retail backtests are O(weeks-to-months).
    if len(sorted_days) >= 2:
        first = datetime.fromisoformat(sorted_days[0]).date()
        last = datetime.fromisoformat(sorted_days[-1]).date()
        from datetime import timedelta
        d = first
        while d <= last:
            iso = d.isoformat()
            if iso not in by_day:
                by_day[iso] = {
                    "realized": 0.0,
                    "expected_edge": 0.0,
                    "cost_drag_dollars": 0.0,
                }
            d += timedelta(days=1)

    rows: list[dict[str, Any]] = []
    for d in sorted(by_day.keys()):
        row = by_day[d]
        rows.append({
            "date": d,
            "realized": row["realized"],
            "expected_edge": row["expected_edge"],
            "cost_drag_dollars": row["cost_drag_dollars"],
        })
    return rows


# ─────────────────────────── by_symbol ───────────────────────────


def by_symbol(trades: Sequence[Any], *, top: int = 8) -> list[dict[str, Any]]:
    """Realized P&L grouped by symbol, top-N by absolute contribution."""
    closed = [t for t in trades if _is_closed(t)]
    groups: dict[str, list[float]] = defaultdict(list)
    for t in closed:
        sym = getattr(t, "symbol", None)
        if sym:
            groups[str(sym)].append(_f(t.pnl))
    rows = [
        {
            "symbol": sym,
            "n": len(pnls),
            "realized": sum(pnls),
            "wins": sum(1 for p in pnls if p > 0),
        }
        for sym, pnls in groups.items()
    ]
    rows.sort(key=lambda r: abs(r["realized"]), reverse=True)
    return rows[:top]


# ─────────────────────────── by_weekday ───────────────────────────

_WEEKDAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def by_weekday(trades: Sequence[Any]) -> list[dict[str, Any]]:
    """Realized P&L grouped by ENTRY weekday (ET). Ordered Mon→Sun."""
    closed = [t for t in trades if _is_closed(t) and getattr(t, "entry_time", None)]
    groups: dict[int, list[float]] = defaultdict(list)
    for t in closed:
        et = t.entry_time
        if et.tzinfo is None:
            et = et.replace(tzinfo=UTC)
        groups[et.astimezone(_ET).weekday()].append(_f(t.pnl))
    rows: list[dict[str, Any]] = []
    for wd in sorted(groups.keys()):
        pnls = groups[wd]
        rows.append({
            "weekday": _WEEKDAY_NAMES[wd],
            "n": len(pnls),
            "realized": sum(pnls),
            "wins": sum(1 for p in pnls if p > 0),
        })
    return rows


# ─────────────────────────── hold-time buckets ───────────────────────────

_HOLD_BUCKETS = (
    ("< 1h", 3600.0),
    ("1–4h", 4 * 3600.0),
    ("4–24h", 24 * 3600.0),
    ("1–3d", 3 * 86400.0),
    ("> 3d", float("inf")),
)


def hold_time_stats(trades: Sequence[Any]) -> dict[str, Any]:
    """Hold-duration analytics over closed trades with both timestamps:
    avg/median hold (seconds) + realized P&L bucketed by hold duration."""
    holds: list[tuple[float, float]] = []  # (hold_seconds, pnl)
    for t in trades:
        if not _is_closed(t):
            continue
        et, xt = getattr(t, "entry_time", None), getattr(t, "exit_time", None)
        if et is None or xt is None:
            continue
        try:
            secs = (xt - et).total_seconds()
        except TypeError:  # mixed aware/naive — skip rather than guess
            continue
        if secs >= 0:
            holds.append((secs, _f(t.pnl)))
    if not holds:
        return {"n": 0, "avg_hold_s": None, "median_hold_s": None, "buckets": []}
    secs_sorted = sorted(h[0] for h in holds)
    mid = len(secs_sorted) // 2
    median = (
        secs_sorted[mid] if len(secs_sorted) % 2
        else (secs_sorted[mid - 1] + secs_sorted[mid]) / 2
    )
    buckets: list[dict[str, Any]] = []
    lo = 0.0
    for label, hi in _HOLD_BUCKETS:
        in_bucket = [(s, p) for s, p in holds if lo <= s < hi]
        lo = hi
        if in_bucket:
            buckets.append({
                "bucket": label,
                "n": len(in_bucket),
                "realized": sum(p for _, p in in_bucket),
                "wins": sum(1 for _, p in in_bucket if p > 0),
            })
    return {
        "n": len(holds),
        "avg_hold_s": sum(h[0] for h in holds) / len(holds),
        "median_hold_s": median,
        "buckets": buckets,
    }


# ─────────────────────────── top contributors ───────────────────────────


def top_contributors(
    trades: Sequence[Any], *, n: int = 3
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Top-N winners and losers among closed trades.

    Returned shape per row matches what the frontend "narrative" footer
    needs: id, symbol, side, pnl, regime_at_entry, reason, strategy_id.
    """
    closed = [t for t in trades if _is_closed(t)]
    # Winners must have pnl > 0; losers pnl < 0. That filter alone
    # guarantees the two lists are disjoint without an id-set check.
    winners_pool = sorted(
        (t for t in closed if _f(t.pnl) > 0),
        key=lambda t: _f(t.pnl),
        reverse=True,
    )
    losers_pool = sorted(
        (t for t in closed if _f(t.pnl) < 0),
        key=lambda t: _f(t.pnl),
    )
    winners = winners_pool[:n]
    losers = losers_pool[:n]

    def _row(t: Any) -> dict[str, Any]:
        return {
            "id": getattr(t, "id", None),
            "symbol": getattr(t, "symbol", None),
            "side": getattr(t, "side", None),
            "pnl": _f(t.pnl),
            "regime_at_entry": (
                getattr(t, "regime_at_entry", None)
                or getattr(t, "regime", None)
            ),
            "reason": getattr(t, "reason", None),
            "strategy_id": _strategy_id_of(t),
        }

    return [_row(t) for t in winners], [_row(t) for t in losers]


# ─────────────────────────── compose ───────────────────────────


def build_attribution(trades: Iterable[Any]) -> dict[str, Any]:
    """One-shot build of the full attribution payload.

    The HTTP layer calls this after pulling trades from the DB; tests
    pass a list directly.
    """
    trades_list = list(trades)
    s = summary(trades_list)
    if s["n_trades"] == 0:
        return {
            "status": "no_data",
            "summary": s,
            "by_strategy": [],
            "by_regime": [],
            "by_reason": [],
            "by_hour": [],
            "by_symbol": [],
            "by_weekday": [],
            "hold_time": {"n": 0, "avg_hold_s": None,
                          "median_hold_s": None, "buckets": []},
            "daily_series": [],
            "top_winners": [],
            "top_losers": [],
        }
    winners, losers = top_contributors(trades_list)
    return {
        "status": "ok",
        "summary": s,
        "by_strategy": by_strategy(trades_list),
        "by_regime": by_regime(trades_list),
        "by_reason": by_reason(trades_list),
        "by_hour": by_hour(trades_list),
        "by_symbol": by_symbol(trades_list),
        "by_weekday": by_weekday(trades_list),
        "hold_time": hold_time_stats(trades_list),
        "daily_series": daily_series(trades_list),
        "top_winners": winners,
        "top_losers": losers,
    }
