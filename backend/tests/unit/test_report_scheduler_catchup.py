"""P.48 — unified report scheduler catch-up logic.

`due_reports(now_et, last_sent)` is the single rule used both on boot
(catch-up) and every 60s (live rollover). It must:
  * return the MOST-RECENTLY-COMPLETED period per cadence,
  * return nothing when `last_sent` already records that period,
  * after long downtime, return exactly ONE report per cadence (no
    flood / backfill).
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from app.modules.reports.report_scheduler import (
    ALL_CADENCES,
    completed_daily_ref,
    completed_period,
    due_reports,
)

ET = ZoneInfo("America/New_York")


def _et(y, m, d, hh=18, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=ET)


def test_completed_daily_after_close_is_today():
    # Wednesday 2026-06-10 at 18:00 ET — after the 16:05 cutoff.
    assert completed_daily_ref(_et(2026, 6, 10, 18, 0)) == __import__(
        "datetime"
    ).date(2026, 6, 10)


def test_completed_daily_before_close_is_prev_weekday():
    # Wednesday 09:00 ET (before close) → previous weekday (Tuesday).
    from datetime import date

    assert completed_daily_ref(_et(2026, 6, 10, 9, 0)) == date(2026, 6, 9)


def test_completed_daily_weekend_rolls_back_to_friday():
    from datetime import date

    # Sunday → Friday.
    assert completed_daily_ref(_et(2026, 6, 14, 18, 0)) == date(2026, 6, 12)
    # Monday before close → Friday.
    assert completed_daily_ref(_et(2026, 6, 15, 9, 0)) == date(2026, 6, 12)


def test_completed_period_targets_previous_period():
    # Mid-June 2026.
    today = __import__("datetime").date(2026, 6, 10)
    # Monthly → previous month MAY.
    label, _ref = completed_period("monthly", today)
    assert label == "2026-05"
    # Quarterly → previous quarter Q1.
    label_q, _r = completed_period("quarterly", today)
    assert label_q == "2026-Q1"
    # Annual → previous year.
    label_y, _r2 = completed_period("annual", today)
    assert label_y == "2025"


def test_seasonal_completed_period_previous_window():
    # In June (SELLMAY window) the most-recently-completed season is the
    # best-six that ended Apr 30 → 2026-BEST6.
    today = __import__("datetime").date(2026, 6, 10)
    label, _ref = completed_period("seasonal", today)
    assert label == "2026-BEST6"


def test_all_six_due_on_empty_last_sent():
    due = due_reports(_et(2026, 6, 10, 18, 0), {})
    cadences = {d.cadence for d in due}
    assert cadences == set(ALL_CADENCES)
    # Exactly one per cadence — no flood.
    assert len(due) == len(ALL_CADENCES)


def test_none_due_when_last_sent_current():
    now = _et(2026, 6, 10, 18, 0)
    # Build a last_sent map already recording each cadence's current
    # completed period.
    last_sent = {}
    last_sent["daily"] = completed_daily_ref(now).isoformat()
    for cadence in ("weekly", "monthly", "quarterly", "seasonal", "annual"):
        last_sent[cadence], _ = completed_period(cadence, now.date())
    due = due_reports(now, last_sent)
    assert due == []


def test_long_downtime_caps_daily_backfill_baseline_stays_single():
    # P.62 — after a year of downtime DAILY backfills (capped at
    # max_catchup_days, default 10), but the 5 baseline cadences still return
    # exactly one each (the latest completed period — NOT a month-by-month
    # backfill).
    now = _et(2026, 6, 10, 18, 0)
    last_sent = {
        "daily": "2025-01-01",
        "weekly": "2025-W01",
        "monthly": "2025-01",
        "quarterly": "2025-Q1",
        "seasonal": "2025-SELLMAY",
        "annual": "2024",
    }
    due = due_reports(now, last_sent)
    dailies = [d for d in due if d.cadence == "daily"]
    baseline = [d for d in due if d.cadence != "daily"]
    assert len(dailies) == 10  # capped, most-recent weekdays
    assert len(baseline) == len(ALL_CADENCES) - 1  # one per baseline cadence
    by = {d.cadence: d.period_label for d in baseline}
    assert by["monthly"] == "2026-05"
    assert by["quarterly"] == "2026-Q1"
    assert by["annual"] == "2025"
    # The newest daily is the most-recently-completed weekday (2026-06-10).
    assert dailies[-1].period_label == "2026-06-10"


def test_short_daily_gap_backfills_each_missed_weekday():
    # Wed 2026-06-10 18:00; last daily was Fri 2026-06-05 → Mon/Tue/Wed missed
    # (Sat/Sun skipped), plus the gap day itself is closed → 3 weekdays.
    now = _et(2026, 6, 10, 18, 0)
    due = due_reports(now, {"daily": "2026-06-05"})
    dailies = [d.period_label for d in due if d.cadence == "daily"]
    assert dailies == ["2026-06-08", "2026-06-09", "2026-06-10"]  # Mon, Tue, Wed


def test_daily_current_returns_no_daily():
    now = _et(2026, 6, 10, 18, 0)
    due = due_reports(now, {"daily": "2026-06-10"})
    assert [d for d in due if d.cadence == "daily"] == []


def test_first_run_emits_single_daily_not_backfill():
    # No prior daily label → just the latest completed day, never a flood.
    now = _et(2026, 6, 10, 18, 0)
    due = due_reports(now, {})
    dailies = [d for d in due if d.cadence == "daily"]
    assert len(dailies) == 1
    assert dailies[0].period_label == "2026-06-10"


def test_daily_has_no_period_kind_baseline_cadences_do():
    due = due_reports(_et(2026, 6, 10, 18, 0), {})
    for d in due:
        if d.cadence == "daily":
            assert d.period_kind is None
        else:
            assert d.period_kind is not None
