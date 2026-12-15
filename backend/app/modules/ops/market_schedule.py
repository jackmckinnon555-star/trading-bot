"""P.101 D3 — the trading day's schedule, read-only.

Three pieces the session brief (and anyone else) can show without touching
the broker:

  * `market_clock_view` — open/closed and the next open/close, from the
    orchestrator's cached broker clock when it is fresh (< 300 s, the same
    freshness the engine itself trusts), else a weekday 09:30–16:00 ET wall
    clock that is explicitly labelled as not knowing holidays or early closes.
  * `strategy_windows` — when each registered strategy may ENTER, read from
    its own config. A strategy whose window is hardcoded in code rather than
    declared in config is reported as "undeclared", not guessed.
  * `fixed_events` — the platform's own daily events relative to the close:
    unfilled-entry cancel (close − 10 min), intraday flatten (close − 5 min)
    and the daily report (16:05 ET).
"""
from __future__ import annotations

import time
from datetime import date, datetime, timedelta
from datetime import time as dtime
from typing import Any
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
_UTC = ZoneInfo("UTC")

CLOCK_FRESH_S = 300.0
RTH_OPEN = dtime(9, 30)
RTH_CLOSE = dtime(16, 0)
EOD_CANCEL_BEFORE_CLOSE_S = 600
EOD_FLATTEN_BEFORE_CLOSE_S = 300
DAILY_REPORT_ET = dtime(16, 5)

WALL_CLOCK_CAVEAT = (
    "Broker clock unavailable — using a weekday 9:30–4:00 ET clock that does "
    "not know market holidays or early closes."
)


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_UTC)
    return dt.isoformat()


def _next_weekday(d: date) -> date:
    d = d + timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


def _wall_clock(now: datetime) -> dict[str, Any]:
    now_et = now.astimezone(ET)
    today = now_et.date()
    is_weekday = now_et.weekday() < 5
    open_dt = datetime.combine(today, RTH_OPEN, tzinfo=ET)
    close_dt = datetime.combine(today, RTH_CLOSE, tzinfo=ET)
    is_open = is_weekday and open_dt <= now_et < close_dt
    if is_weekday and now_et < open_dt:
        next_open = open_dt
    else:
        next_open = datetime.combine(_next_weekday(today), RTH_OPEN, tzinfo=ET)
    if is_weekday and now_et < close_dt:
        next_close = close_dt
    else:
        next_close = datetime.combine(_next_weekday(today), RTH_CLOSE, tzinfo=ET)
    return {
        "is_open": is_open,
        "next_open": _iso(next_open),
        "next_close": _iso(next_close),
        "source": "wall_clock",
        "caveat": WALL_CLOCK_CAVEAT,
    }


def market_clock_view(orchestrator: Any, *, now: datetime) -> dict[str, Any]:
    """Never raises; never calls the broker."""
    clk = getattr(orchestrator, "_market_clock", None)
    ts = float(getattr(orchestrator, "_market_clock_ts", 0.0) or 0.0)
    if clk is not None and ts > 0 and (time.monotonic() - ts) < CLOCK_FRESH_S:
        try:
            return {
                "is_open": bool(clk.is_open),
                "next_open": _iso(clk.next_open),
                "next_close": _iso(clk.next_close),
                "source": "broker",
                "caveat": None,
            }
        except Exception:  # noqa: BLE001
            pass
    return _wall_clock(now)


def _fmt(t: dtime | None) -> str | None:
    return t.strftime("%H:%M") if isinstance(t, dtime) else None


def strategy_window(strategy: Any) -> dict[str, Any]:
    """The entry window a strategy DECLARES in its config (ET, HH:MM)."""
    sid = str(getattr(strategy, "id", type(strategy).__name__))
    cfg = getattr(strategy, "config", None)
    base = {"strategy_id": sid, "start_et": None, "end_et": None, "kind": "undeclared", "note": None}
    if cfg is None:
        base["note"] = "No entry window declared in config."
        return base
    after = getattr(cfg, "emit_after_et", None)
    until = getattr(cfg, "emit_until_et", None)
    if hasattr(cfg, "range_minutes") and isinstance(until, dtime):
        start = (datetime.combine(date(2000, 1, 3), RTH_OPEN) + timedelta(minutes=int(cfg.range_minutes))).time()
        return {**base, "start_et": _fmt(start), "end_et": _fmt(until), "kind": "declared",
                "note": f"Builds its opening range 9:30–{_fmt(start)} first."}
    if isinstance(after, dtime) or isinstance(until, dtime):
        note = None if isinstance(after, dtime) else "Start not declared; market open assumed."
        tom_days = getattr(cfg, "entry_window_weekdays", None)
        if isinstance(tom_days, int):
            note = f"Only on the last {tom_days} weekdays of the month."
        return {**base, "start_et": _fmt(after) or "09:30", "end_et": _fmt(until) or "16:00", "kind": "declared",
                "note": note}
    first = getattr(cfg, "skip_first_minutes", None)
    last = getattr(cfg, "skip_last_minutes", None)
    if isinstance(first, int) and isinstance(last, int):
        d0 = date(2000, 1, 3)
        start = (datetime.combine(d0, RTH_OPEN) + timedelta(minutes=first)).time()
        end = (datetime.combine(d0, RTH_CLOSE) - timedelta(minutes=last)).time()
        return {**base, "start_et": _fmt(start), "end_et": _fmt(end), "kind": "declared"}
    if type(strategy).__name__ == "CalendarSeasonalityStrategy":
        return {**base, "kind": "event_driven", "note": "Enters only around scheduled calendar events."}
    flat_by = getattr(cfg, "flat_by_et", None)
    if isinstance(flat_by, dtime):
        return {**base, "end_et": _fmt(flat_by), "kind": "declared",
                "note": "Event-driven entries; flat by this time."}
    base["note"] = "Entry timing is set in code, not declared in config."
    return base


def strategy_windows(orchestrator: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for sid, slot in sorted((getattr(orchestrator, "slots", None) or {}).items()):
        try:
            w = strategy_window(slot.strategy)
        except Exception:  # noqa: BLE001
            w = {"strategy_id": sid, "start_et": None, "end_et": None, "kind": "undeclared",
                 "note": "Could not read the strategy's config."}
        w["enabled"] = bool(getattr(slot, "enabled", False))
        out.append(w)
    return out


def fixed_events(clock: dict[str, Any], *, now: datetime) -> list[dict[str, Any]]:
    """Today's platform events, when the market is (or will be) open today."""
    close_iso = clock.get("next_close")
    if not close_iso:
        return []
    try:
        close = datetime.fromisoformat(close_iso)
    except ValueError:
        return []
    now_et = now.astimezone(ET)
    if close.astimezone(ET).date() != now_et.date():
        return []
    report = datetime.combine(now_et.date(), DAILY_REPORT_ET, tzinfo=ET)
    return [
        {"at": _iso(close - timedelta(seconds=EOD_CANCEL_BEFORE_CLOSE_S)), "event": "unfilled_entry_cancel",
         "label": "Unfilled entry orders cancelled"},
        {"at": _iso(close - timedelta(seconds=EOD_FLATTEN_BEFORE_CLOSE_S)), "event": "intraday_flatten",
         "label": "Intraday positions closed"},
        {"at": _iso(close), "event": "market_close", "label": "Market close"},
        {"at": _iso(max(report, close)), "event": "daily_report", "label": "Daily report written"},
    ]
