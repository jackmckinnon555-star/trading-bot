"""P.48 — unified report scheduler with catch-up-on-boot.

The old design used three separate in-memory asyncio polling loops
(weekly/monthly/annual) whose `last_fired_label` reset to None on every
boot and had NO catch-up — so on a desktop app closed nightly the
17:00-ET fire windows were missed permanently, and quarterly/seasonal/
daily didn't exist at all.

This module replaces that with ONE deterministic rule, used both on
boot (catch-up) and every 60s (live rollover):

  For each of the 6 cadences, compute the MOST-RECENTLY-COMPLETED
  period as of now. If that period's label is not already recorded in
  the persisted `report_last_sent` map, it is DUE — generate it, write
  the HTML file, and record the label.

"Completed period" = the period that has fully ended:
  * daily     — today after the 16:05-ET close (weekday); else the
                previous weekday. (Same-day after close; catch-up for
                missed days.)
  * weekly    — the ISO week BEFORE the current one.
  * monthly   — the calendar month before the current one.
  * quarterly — the calendar quarter before the current one.
  * seasonal  — the market-season window before the current one
                (best-six Nov-Apr / sell-in-May May-Oct).
  * annual    — the calendar year before the current one.

Because we always target the PREVIOUS (completed) period, a fresh boot
generates exactly ONE report per cadence (no flood), and a clock that
crosses a period boundary while the app runs produces the new
completed period's report on the next tick.

Pure functions here (no I/O); the lifespan loop performs generation +
file writes + persistence.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from datetime import time as dtime
from typing import Callable

from app.modules.baseline.weekly_report import _BOUNDS_BY_KIND

# cadence → baseline PeriodKind (daily is handled separately).
CADENCE_TO_PERIOD_KIND: dict[str, str] = {
    "weekly": "WEEKLY",
    "monthly": "MONTHLY",
    "quarterly": "QUARTERLY",
    "seasonal": "SEASONAL",
    "annual": "ANNUAL",
}

ALL_CADENCES: tuple[str, ...] = (
    "daily",
    "weekly",
    "monthly",
    "quarterly",
    "seasonal",
    "annual",
)


@dataclass(slots=True, frozen=True)
class DueReport:
    cadence: str            # daily / weekly / ... / annual
    period_label: str       # e.g. 2026-06, 2026-Q2, 2026-BEST6, 2026-06-03
    ref_date: date          # a date INSIDE the completed period
    period_kind: str | None  # baseline PeriodKind, or None for daily


def _prev_weekday(d: date) -> date:
    """Most recent weekday strictly before `d` (skips Sat/Sun)."""
    x = d - timedelta(days=1)
    while x.weekday() >= 5:  # 5=Sat, 6=Sun
        x -= timedelta(days=1)
    return x


def completed_daily_ref(
    now_et: datetime, *, cutoff: dtime = dtime(16, 5)
) -> date:
    """The trading day whose daily report is 'due' as of now.

    After the 16:05-ET close on a weekday → today. Otherwise the most
    recent prior weekday.
    """
    today = now_et.date()
    is_weekday = today.weekday() < 5
    if is_weekday and now_et.timetz().replace(tzinfo=None) >= cutoff:
        return today
    return _prev_weekday(today)


def completed_period(cadence: str, today: date) -> tuple[str, date]:
    """Return (period_label, ref_date) for the most-recently-COMPLETED
    period of a baseline cadence (weekly/monthly/quarterly/seasonal/
    annual). `ref_date` lies inside that completed period so callers can
    feed it to `generate_baseline_report(now=...)`.
    """
    kind = CADENCE_TO_PERIOD_KIND[cadence]
    bounds_fn: Callable = _BOUNDS_BY_KIND[kind]
    cur_start, _cur_end, _iso, _label = bounds_fn(today)
    # Step one day before the current period's start → lands in the
    # previous (completed) period. Re-run bounds to get its label.
    ref = cur_start - timedelta(days=1)
    _start, _end, _iso2, label = bounds_fn(ref)
    return label, ref


def _weekdays_in_range(after: date, end: date) -> list[date]:
    """Weekday dates in (after, end] — oldest first."""
    out: list[date] = []
    cur = after + timedelta(days=1)
    while cur <= end:
        if cur.weekday() < 5:
            out.append(cur)
        cur += timedelta(days=1)
    return out


def due_reports(
    now_et: datetime,
    last_sent: dict[str, str] | None,
    *,
    daily_cutoff: dtime = dtime(16, 5),
    max_catchup_days: int = 10,
    truncation: dict[str, int] | None = None,
) -> list[DueReport]:
    """Return the reports DUE as of `now_et` given the persisted
    `last_sent` map {cadence: last_label}.

    Daily is BACKFILLED: every completed weekday missed since
    `last_sent["daily"]` regenerates (the trade data is in the DB regardless
    of when the app ran), capped at the most-recent `max_catchup_days` so a
    long downtime can't flood. The 5 baseline cadences stay one-per-cadence
    (their per-period aggregates are expensive + rarely worth a backfill).

    P.90.C11 — the cap used to truncate SILENTLY. Pass an empty dict as
    `truncation` and it comes back with ``{"daily_dropped_days": N}`` — the
    count of missed weekdays the cap dropped (0 when nothing was dropped).
    Out-param rather than a return-shape change so every existing caller
    (and the pinned tests) keeps the plain ``list[DueReport]``.
    """
    last_sent = last_sent or {}
    out: list[DueReport] = []
    dropped_days = 0

    # Daily — capped multi-day catch-up (P.62).
    d_ref = completed_daily_ref(now_et, cutoff=daily_cutoff)
    d_label = d_ref.isoformat()
    last_daily = last_sent.get("daily")
    if last_daily == d_label:
        daily_refs: list[date] = []  # already current
    else:
        last_daily_date: date | None = None
        if last_daily:
            try:
                last_daily_date = date.fromisoformat(last_daily)
            except ValueError:
                last_daily_date = None
        if last_daily_date is not None and last_daily_date < d_ref:
            # Backfill every completed weekday in (last_sent, d_ref], capped.
            refs = _weekdays_in_range(last_daily_date, d_ref)
            daily_refs = refs[-max_catchup_days:] if refs else [d_ref]
            dropped_days = max(0, len(refs) - max_catchup_days)
        else:
            # First run (no prior daily) or unparsable → just the latest one.
            daily_refs = [d_ref]
    if truncation is not None:
        truncation["daily_dropped_days"] = dropped_days
    for ref in daily_refs:
        out.append(DueReport("daily", ref.isoformat(), ref, period_kind=None))

    # Baseline cadences.
    today = now_et.date()
    for cadence in ("weekly", "monthly", "quarterly", "seasonal", "annual"):
        label, ref = completed_period(cadence, today)
        if last_sent.get(cadence) != label:
            out.append(
                DueReport(
                    cadence,
                    label,
                    ref,
                    period_kind=CADENCE_TO_PERIOD_KIND[cadence],
                )
            )
    return out


__all__ = [
    "ALL_CADENCES",
    "CADENCE_TO_PERIOD_KIND",
    "DueReport",
    "completed_daily_ref",
    "completed_period",
    "due_reports",
]
