"""P.88 — scripts/regenerate_report_files label→anchor mapping.

The script overwrites existing report files IN PLACE, so the anchor
date derived from a filename label MUST land inside the period the
bounds functions compute for that label — otherwise the wrong
period's file gets overwritten. These tests round-trip every cadence
through the real ``_BOUNDS_BY_KIND`` functions.
"""
from __future__ import annotations

from datetime import date

import pytest

from scripts.regenerate_report_files import (
    anchor_date_for,
    discover_files,
)


@pytest.mark.parametrize(
    ("cadence", "kind", "label"),
    [
        ("weekly", "WEEKLY", "2026-W32"),
        ("weekly", "WEEKLY", "2026-W01"),
        ("weekly", "WEEKLY", "2020-W53"),  # a real 53-week ISO year
        ("monthly", "MONTHLY", "2026-07"),
        ("monthly", "MONTHLY", "2026-12"),
        ("quarterly", "QUARTERLY", "2026-Q1"),
        ("quarterly", "QUARTERLY", "2026-Q2"),
        ("quarterly", "QUARTERLY", "2026-Q4"),
        ("seasonal", "SEASONAL", "2026-BEST6"),
        ("seasonal", "SEASONAL", "2026-SELLMAY"),
        ("annual", "ANNUAL", "2025"),
    ],
)
def test_anchor_round_trips_through_bounds(cadence, kind, label):
    from app.modules.baseline.weekly_report import _BOUNDS_BY_KIND

    anchor = anchor_date_for(cadence, label)
    # Tuple shape: (start, end, legacy_iso_week, PERIOD_LABEL).
    start, end, _, computed_label = _BOUNDS_BY_KIND[kind](anchor)
    assert computed_label == label
    assert start <= anchor <= end


def test_daily_anchor_is_the_date_itself():
    assert anchor_date_for("daily", "2026-08-10") == date(2026, 8, 10)


def test_unknown_cadence_raises():
    with pytest.raises(ValueError):
        anchor_date_for("hourly", "2026-01-01")


def test_discover_files_finds_only_matching_html(tmp_path):
    (tmp_path / "weekly").mkdir()
    (tmp_path / "weekly" / "weekly_2026-W32.html").write_text("x")
    (tmp_path / "weekly" / "notes.txt").write_text("x")
    (tmp_path / "daily").mkdir()
    (tmp_path / "daily" / "daily_2026-08-10.html").write_text("x")

    found = discover_files(tmp_path)
    assert ("weekly", "2026-W32") in [(c, lb) for c, lb, _ in found]
    assert ("daily", "2026-08-10") in [(c, lb) for c, lb, _ in found]
    assert len(found) == 2
