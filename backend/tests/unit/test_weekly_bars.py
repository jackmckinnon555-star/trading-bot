"""P.95 — pure ISO-week resampling helpers shared by research candidates
R-001 and R-003. Pins the grouping convention and the weekly ATR math
(the date arithmetic, not any return)."""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.modules.strategies.weekly_bars import (
    WeeklyBar,
    to_weekly,
    weekly_atr,
    weekly_closes,
)


def _bar(d: date, *, o: float, h: float, lo: float, c: float):
    return SimpleNamespace(
        ts=datetime(d.year, d.month, d.day, 20, 0, tzinfo=UTC),
        open=o, high=h, low=lo, close=c, volume=1.0,
    )


def _week(start_monday: date, closes: list[float]):
    """One bar per weekday, given closes (len <= 5)."""
    return [
        _bar(start_monday + timedelta(days=i), o=c, h=c + 1.0, lo=c - 1.0, c=c)
        for i, c in enumerate(closes)
    ]


MON = date(2024, 1, 1)  # a Monday


def test_to_weekly_groups_by_iso_week_and_takes_last_close():
    bars = _week(MON, [10.0, 11.0, 12.0]) + _week(MON + timedelta(days=7), [20.0, 21.0])
    w = to_weekly(bars)
    assert len(w) == 2
    assert w[0].close == 12.0          # LAST daily close of the week
    assert w[0].open == 10.0           # first open of the week
    assert w[0].high == 13.0           # max high
    assert w[0].low == 9.0             # min low
    assert w[0].end == MON + timedelta(days=2)
    assert w[1].close == 21.0
    assert (w[0].iso_year, w[0].iso_week) != (w[1].iso_year, w[1].iso_week)


def test_weekly_closes_is_chronological():
    bars = (
        _week(MON, [10.0])
        + _week(MON + timedelta(days=7), [20.0])
        + _week(MON + timedelta(days=14), [15.0])
    )
    assert weekly_closes(bars) == [10.0, 20.0, 15.0]


def test_sunday_belongs_to_the_preceding_iso_week():
    # ISO weeks run Mon-Sun: a Sunday bar joins the week that STARTED on
    # the preceding Monday, it does not open a new week.
    bars = _week(MON, [10.0, 11.0, 12.0, 13.0, 14.0]) + [
        _bar(MON + timedelta(days=6), o=15.0, h=16.0, lo=14.0, c=15.0)
    ]
    w = to_weekly(bars)
    assert len(w) == 1
    assert w[0].close == 15.0


def test_to_weekly_on_empty_input():
    assert to_weekly([]) == []
    assert weekly_closes([]) == []


def test_weekly_atr_needs_two_bars_and_averages_true_range():
    # Three weekly bars with an exactly-known true range.
    w = [
        WeeklyBar(2024, 1, 100.0, 110.0, 90.0, 100.0, MON),
        WeeklyBar(2024, 2, 100.0, 120.0, 100.0, 110.0, MON),
        WeeklyBar(2024, 3, 110.0, 130.0, 110.0, 120.0, MON),
    ]
    assert weekly_atr(w[:1]) is None
    # TR2 = max(120-100, |120-100|, |100-100|) = 20
    # TR3 = max(130-110, |130-110|, |110-110|) = 20
    assert weekly_atr(w, period=14) == pytest.approx(20.0)


def test_weekly_atr_window_is_the_last_period_ranges():
    w = [WeeklyBar(2024, i, 100.0, 101.0, 99.0, 100.0, MON) for i in range(1, 5)]
    # last bar gets a much wider range; period=1 must see only that one
    w[-1] = WeeklyBar(2024, 4, 100.0, 150.0, 50.0, 100.0, MON)
    assert weekly_atr(w, period=1) == pytest.approx(100.0)
    assert weekly_atr(w, period=3) == pytest.approx((2.0 + 2.0 + 100.0) / 3)
