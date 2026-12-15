"""P.48 — quarterly + seasonal (market-season) period-bounds tests.

These pure functions key the whole report scheduler — a wrong label or
boundary means a missed or duplicate report. Cover Q1-Q4 incl. the
year-end edge, plus the best-six window that straddles the calendar
year and the sell-in-May summer window.
"""
from __future__ import annotations

from datetime import date

import pytest

from app.modules.baseline.weekly_report import (
    _iso_quarter_bounds,
    _market_season_bounds,
)


@pytest.mark.parametrize(
    "d, exp_start, exp_end, exp_label",
    [
        (date(2026, 1, 1), date(2026, 1, 1), date(2026, 3, 31), "2026-Q1"),
        (date(2026, 2, 14), date(2026, 1, 1), date(2026, 3, 31), "2026-Q1"),
        (date(2026, 4, 1), date(2026, 4, 1), date(2026, 6, 30), "2026-Q2"),
        (date(2026, 6, 30), date(2026, 4, 1), date(2026, 6, 30), "2026-Q2"),
        (date(2026, 7, 15), date(2026, 7, 1), date(2026, 9, 30), "2026-Q3"),
        (date(2026, 10, 1), date(2026, 10, 1), date(2026, 12, 31), "2026-Q4"),
        (date(2026, 12, 31), date(2026, 10, 1), date(2026, 12, 31), "2026-Q4"),
    ],
)
def test_quarter_bounds(d, exp_start, exp_end, exp_label):
    start, end, _iso, label = _iso_quarter_bounds(d)
    assert start == exp_start
    assert end == exp_end
    assert label == exp_label


def test_quarter_q4_does_not_overflow_year():
    # Q4 last day must be Dec 31 of the SAME year, not roll into Jan.
    start, end, _iso, label = _iso_quarter_bounds(date(2026, 11, 20))
    assert (start, end, label) == (date(2026, 10, 1), date(2026, 12, 31), "2026-Q4")


@pytest.mark.parametrize(
    "d, exp_start, exp_end, exp_label",
    [
        # Sell-in-May summer lull (May 1 → Oct 31).
        (date(2026, 5, 1), date(2026, 5, 1), date(2026, 10, 31), "2026-SELLMAY"),
        (date(2026, 7, 4), date(2026, 5, 1), date(2026, 10, 31), "2026-SELLMAY"),
        (date(2026, 10, 31), date(2026, 5, 1), date(2026, 10, 31), "2026-SELLMAY"),
        # Best-six, Nov-Dec side (window opens this year, closes next spring).
        (date(2026, 11, 1), date(2026, 11, 1), date(2027, 4, 30), "2027-BEST6"),
        (date(2026, 12, 15), date(2026, 11, 1), date(2027, 4, 30), "2027-BEST6"),
        # Best-six, Jan-Apr side (window opened LAST November).
        (date(2027, 1, 10), date(2026, 11, 1), date(2027, 4, 30), "2027-BEST6"),
        (date(2027, 4, 30), date(2026, 11, 1), date(2027, 4, 30), "2027-BEST6"),
    ],
)
def test_market_season_bounds(d, exp_start, exp_end, exp_label):
    start, end, _iso, label = _market_season_bounds(d)
    assert start == exp_start
    assert end == exp_end
    assert label == exp_label


def test_best6_label_keys_on_end_year():
    # Nov 2026 and Jan 2027 are the SAME window → identical label.
    _s1, _e1, _i1, l1 = _market_season_bounds(date(2026, 11, 5))
    _s2, _e2, _i2, l2 = _market_season_bounds(date(2027, 2, 3))
    assert l1 == l2 == "2027-BEST6"


def test_season_windows_are_contiguous_and_non_overlapping():
    # Apr 30 → BEST6; May 1 → SELLMAY; Oct 31 → SELLMAY; Nov 1 → BEST6.
    assert _market_season_bounds(date(2027, 4, 30))[3] == "2027-BEST6"
    assert _market_season_bounds(date(2027, 5, 1))[3] == "2027-SELLMAY"
    assert _market_season_bounds(date(2027, 10, 31))[3] == "2027-SELLMAY"
    assert _market_season_bounds(date(2027, 11, 1))[3] == "2028-BEST6"
