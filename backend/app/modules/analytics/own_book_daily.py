"""P.98 H — THIS system's own P&L, bucketed by US trading day.

Pure helpers behind the header's daily bars and its this-system total.

  * The own book is the rows whose `source` is the mode this install trades
    in (DEMO / PAPER / LIVE). RECONCILED rows are other installs' fills on a
    shared account, and other modes' rows belong to another book, so neither
    is this system's (the P.96 D rule).
  * A trade belongs to the US trading day its EXIT falls on, in
    America/New_York — the market's day. Storage stays naive UTC; the
    frontend renders each day in the operator's local time zone (P.87).
  * Nothing is guessed. A closed row with no P&L is counted as unpriced and
    left out of every sum. A close booked from an estimated mark (an `_EST`
    reason) is summed, because the position did close, but it is also
    reported separately so it never reads as a broker fill.
  * The daily payload deliberately carries no total. The header's total is a
    different figure (it includes open positions), and a sum of the bars
    would invite reading the two as the same number.
"""
from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
SESSION_OPEN_ET = time(9, 30)
MIN_SESSIONS = 5
MAX_SESSIONS = 60
DEFAULT_SESSIONS = 20


def _naive_utc(dt: datetime) -> datetime:
    """The column convention: aware → UTC with tzinfo dropped; naive is
    already UTC."""
    if dt.tzinfo is None:
        return dt
    return dt.astimezone(UTC).replace(tzinfo=None)


def et_session_date(ts: datetime) -> date:
    """The America/New_York date a naive-UTC (or aware) timestamp falls on."""
    aware = ts.replace(tzinfo=UTC) if ts.tzinfo is None else ts.astimezone(UTC)
    return aware.astimezone(ET).date()


def et_midnight_utc_naive(d: date) -> datetime:
    """Midnight America/New_York on `d` as naive UTC — 04:00 in daylight time,
    05:00 in standard time."""
    return (
        datetime(d.year, d.month, d.day, tzinfo=ET)
        .astimezone(UTC)
        .replace(tzinfo=None)
    )


def session_open_utc(d: date) -> datetime:
    """09:30 America/New_York on `d`, as an aware UTC datetime. The UI renders
    a session's date from this instant in the operator's local zone."""
    return datetime.combine(d, SESSION_OPEN_ET, tzinfo=ET).astimezone(UTC)


def recent_weekdays(today: date, n: int) -> list[date]:
    """The last `n` weekdays ending at `today` (included when it is a
    weekday), oldest first. Market holidays are weekdays here on purpose: a
    holiday shows as a day with nothing closed, rather than being skipped."""
    out: list[date] = []
    d = today
    while len(out) < max(0, int(n)):
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    out.reverse()
    return out


def is_estimated_exit(reason: str | None) -> bool:
    """True when the close was booked from an estimated mark rather than a
    broker fill: `CLOSE_EST`, `STOP_EST_REPAIRED`, `MAX_HOLD_BACKFILL_EST`."""
    if not reason:
        return False
    return "EST" in str(reason).upper().split("_")


def clamp_sessions(n: Any) -> int:
    try:
        v = int(n)
    except (TypeError, ValueError):
        return DEFAULT_SESSIONS
    return max(MIN_SESSIONS, min(MAX_SESSIONS, v))


def _finite_pnl(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


@dataclass(slots=True)
class DayBucket:
    realized: float = 0.0
    estimated: float = 0.0
    n_priced: int = 0
    n_unpriced: int = 0
    n_estimated: int = 0
    realized_since: float = 0.0
    n_priced_since: int = 0


def bucket_own_closes(
    rows: Iterable[Any], *, since: datetime | None = None
) -> dict[date, DayBucket]:
    """Group own CLOSED rows by the ET date of their exit. A row without an
    exit stamp cannot be placed on a day and is left out. With `since`, each
    day also totals its priced closes at or after that instant, which is how
    the day the P/L anchor falls on is split."""
    since_naive = _naive_utc(since) if since is not None else None
    out: dict[date, DayBucket] = {}
    for r in rows:
        exit_time = getattr(r, "exit_time", None)
        if exit_time is None:
            continue
        b = out.setdefault(et_session_date(exit_time), DayBucket())
        v = _finite_pnl(getattr(r, "pnl", None))
        if v is None:
            b.n_unpriced += 1
            continue
        b.n_priced += 1
        b.realized += v
        if is_estimated_exit(getattr(r, "reason", None)):
            b.n_estimated += 1
            b.estimated += v
        if since_naive is not None and _naive_utc(exit_time) >= since_naive:
            b.n_priced_since += 1
            b.realized_since += v
    return out


def summarize_own_closes(
    rows: Iterable[Any], *, since: datetime | None = None
) -> dict[str, Any]:
    """Totals over own CLOSED rows the caller already scoped.

    `n_entered_before` counts rows opened before `since`: part of their P&L
    predates the anchor, which the header discloses rather than hides."""
    since_naive = _naive_utc(since) if since is not None else None
    realized = 0.0
    estimated = 0.0
    n_closed = n_priced = n_unpriced = n_estimated = n_before = 0
    for r in rows:
        n_closed += 1
        v = _finite_pnl(getattr(r, "pnl", None))
        if v is None:
            n_unpriced += 1
        else:
            n_priced += 1
            realized += v
            if is_estimated_exit(getattr(r, "reason", None)):
                n_estimated += 1
                estimated += v
        entry = getattr(r, "entry_time", None)
        if since_naive is not None and entry is not None and _naive_utc(entry) < since_naive:
            n_before += 1
    return {
        "realized": realized,
        "estimated": estimated,
        "n_closed": n_closed,
        "n_priced": n_priced,
        "n_unpriced": n_unpriced,
        "n_estimated": n_estimated,
        "n_entered_before": n_before,
    }


def build_own_daily_payload(
    rows: Iterable[Any],
    *,
    today: date,
    sessions: int,
    mode: str,
    anchor: datetime | None = None,
    anchor_source: str | None = None,
) -> dict[str, Any]:
    """The `/api/analytics/own-daily-pnl` body.

    One row per weekday in the window, plus any weekend day that has a close
    inside it (bookkeeping can stamp one) so nothing that closed is dropped.
    `realized` is None on a day with no priced close. No total field.

    `anchor` is the instant this system's P/L total counts from (the header's
    total reads the same one). A day that ended before it is `before_anchor`:
    its closes are history the total no longer includes, so the UI shows it
    muted and keeps it out of the bar scale. The day the anchor falls on is
    `contains_anchor` and also carries `realized_since_anchor`, the part of
    that day the total does include."""
    n = clamp_sessions(sessions)
    weekdays = recent_weekdays(today, n)
    start = weekdays[0]
    anchor_naive = _naive_utc(anchor) if anchor is not None else None
    buckets = bucket_own_closes(rows, since=anchor_naive)
    dates = set(weekdays) | {d for d in buckets if start <= d <= today}
    days: list[dict[str, Any]] = []
    for d in sorted(dates):
        b = buckets.get(d) or DayBucket()
        day_start = et_midnight_utc_naive(d)
        day_end = et_midnight_utc_naive(d + timedelta(days=1))
        before = anchor_naive is not None and day_end <= anchor_naive
        contains = anchor_naive is not None and day_start <= anchor_naive < day_end
        days.append({
            "date": d.isoformat(),
            "session_open_utc": session_open_utc(d).isoformat(),
            "is_weekday": d.weekday() < 5,
            "is_today": d == today,
            "realized": round(b.realized, 2) if b.n_priced else None,
            "estimated": round(b.estimated, 2),
            "n_priced": b.n_priced,
            "n_unpriced": b.n_unpriced,
            "n_estimated": b.n_estimated,
            "before_anchor": before,
            "contains_anchor": contains,
            "realized_since_anchor": (
                round(b.realized_since, 2) if contains and b.n_priced_since else None
            ),
        })
    return {
        "available": True,
        "mode": mode,
        "session_date_et": today.isoformat(),
        "sessions": n,
        "window_start_utc": et_midnight_utc_naive(start).replace(tzinfo=UTC).isoformat(),
        "anchor_utc": (
            anchor_naive.replace(tzinfo=UTC).isoformat()
            if anchor_naive is not None
            else None
        ),
        "anchor_source": anchor_source,
        "days": days,
    }
