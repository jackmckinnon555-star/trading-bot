"""P.98 H — this system's own P&L bucketed by US trading day.

Pins the pure rules behind the header's daily bars: America/New_York trading
days across both DST changes, a close near UTC midnight landing on the right
day, weekends and holidays shown rather than dropped, exactly one today, and
nothing guessed (a close with no P&L is counted, never summed; an estimated
mark is summed but disclosed). The payload carries no total.
"""
from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest

from app.modules.analytics.own_book_daily import (
    DEFAULT_SESSIONS,
    MAX_SESSIONS,
    MIN_SESSIONS,
    bucket_own_closes,
    build_own_daily_payload,
    clamp_sessions,
    et_midnight_utc_naive,
    et_session_date,
    is_estimated_exit,
    recent_weekdays,
    session_open_utc,
    summarize_own_closes,
)

FRI = date(2026, 9, 11)   # Friday; Mon Sep 7 2026 is Labor Day


def _row(exit_time, pnl, reason="TARGET", entry_time=None):
    return SimpleNamespace(
        exit_time=exit_time, pnl=pnl, reason=reason, entry_time=entry_time
    )


# ─────────────────────────── trading-day math ───────────────────────────
# 2026 daylight time begins Sun Mar 8 and ends Sun Nov 1.


@pytest.mark.parametrize(
    ("d", "expected"),
    [
        (date(2026, 3, 6), datetime(2026, 3, 6, 5, 0)),     # Fri, standard time
        (date(2026, 3, 9), datetime(2026, 3, 9, 4, 0)),     # Mon, daylight time
        (date(2026, 10, 30), datetime(2026, 10, 30, 4, 0)),  # Fri, daylight time
        (date(2026, 11, 2), datetime(2026, 11, 2, 5, 0)),   # Mon, standard time
    ],
)
def test_et_midnight_follows_daylight_time(d, expected):
    assert et_midnight_utc_naive(d) == expected


def test_session_open_is_0930_new_york_under_either_offset():
    assert session_open_utc(date(2026, 3, 6)) == datetime(2026, 3, 6, 14, 30, tzinfo=UTC)
    assert session_open_utc(date(2026, 3, 9)) == datetime(2026, 3, 9, 13, 30, tzinfo=UTC)


def test_a_close_near_utc_midnight_lands_on_the_new_york_day():
    # 03:30Z Mon Mar 9 is 23:30 EDT on Sunday Mar 8.
    assert et_session_date(datetime(2026, 3, 9, 3, 30)) == date(2026, 3, 8)
    # 04:30Z Mon Nov 2 is 23:30 EST on Sunday Nov 1.
    assert et_session_date(datetime(2026, 11, 2, 4, 30)) == date(2026, 11, 1)
    # 20:05Z on a July afternoon is 16:05 EDT, the same trading day.
    assert et_session_date(datetime(2026, 7, 15, 20, 5)) == date(2026, 7, 15)
    # An aware timestamp is converted, not re-labelled.
    assert et_session_date(datetime(2026, 7, 15, 20, 5, tzinfo=UTC)) == date(2026, 7, 15)


def test_recent_weekdays_end_at_today_and_skip_weekends():
    assert recent_weekdays(FRI, 5) == [
        date(2026, 9, 7), date(2026, 9, 8), date(2026, 9, 9),
        date(2026, 9, 10), FRI,
    ]
    # A weekend "today" is not a session.
    assert recent_weekdays(date(2026, 9, 13), 3) == [
        date(2026, 9, 9), date(2026, 9, 10), FRI,
    ]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(None, DEFAULT_SESSIONS), ("x", DEFAULT_SESSIONS), (1, MIN_SESSIONS),
     (500, MAX_SESSIONS), (20, 20), ("30", 30)],
)
def test_sessions_are_clamped(raw, expected):
    assert clamp_sessions(raw) == expected


@pytest.mark.parametrize(
    ("reason", "estimated"),
    [
        ("CLOSE_EST", True),
        ("STOP_EST_REPAIRED", True),
        ("MAX_HOLD_BACKFILL_EST", True),
        ("close_est", True),
        ("TARGET", False),
        ("TARGET_REPAIRED", False),
        ("ESTIMATE", False),
        ("", False),
        (None, False),
    ],
)
def test_estimated_exit_detection(reason, estimated):
    assert is_estimated_exit(reason) is estimated


# ─────────────────────────── buckets and payload ───────────────────────────


def test_unpriced_closes_are_counted_never_summed_and_estimates_are_disclosed():
    rows = [
        _row(datetime(2026, 9, 9, 18, 0), 30.0),
        _row(datetime(2026, 9, 9, 18, 5), None),
        _row(datetime(2026, 9, 9, 18, 10), float("nan")),
        _row(datetime(2026, 9, 9, 18, 15), -12.0, reason="CLOSE_EST"),
        _row(None, 99.0),  # no exit stamp: cannot be placed on a day
    ]
    buckets = bucket_own_closes(rows)
    assert list(buckets) == [date(2026, 9, 9)]
    b = buckets[date(2026, 9, 9)]
    assert (b.n_priced, b.n_unpriced, b.n_estimated) == (2, 2, 1)
    assert b.realized == pytest.approx(18.0)
    assert b.estimated == pytest.approx(-12.0)


def test_a_holiday_is_a_day_with_nothing_closed_not_a_skipped_day():
    payload = build_own_daily_payload(
        [_row(datetime(2026, 9, 8, 19, 0), 25.0)],
        today=FRI, sessions=5, mode="PAPER",
    )
    days = {d["date"]: d for d in payload["days"]}
    assert list(days) == [
        "2026-09-07", "2026-09-08", "2026-09-09", "2026-09-10", "2026-09-11",
    ]
    assert days["2026-09-07"]["realized"] is None
    assert days["2026-09-07"]["n_priced"] == 0
    assert days["2026-09-08"]["realized"] == 25.0


def test_a_weekend_close_inside_the_window_is_kept_and_marked():
    rows = [_row(datetime(2026, 9, 12, 15, 0), -4.0, reason="MAX_HOLD")]
    payload = build_own_daily_payload(
        rows, today=date(2026, 9, 13), sessions=5, mode="PAPER"
    )
    dates = [d["date"] for d in payload["days"]]
    assert dates == sorted(dates)
    assert "2026-09-12" in dates and len(dates) == 6
    sat = next(d for d in payload["days"] if d["date"] == "2026-09-12")
    assert sat["is_weekday"] is False
    assert sat["realized"] == -4.0
    assert not any(d["is_today"] for d in payload["days"])  # Sunday had nothing


def test_today_is_flagged_once_and_uses_the_new_york_date():
    rows = [
        _row(datetime(2026, 9, 11, 14, 0), 10.0),  # Fri 10:00 EDT
        _row(datetime(2026, 9, 11, 3, 0), 7.0),    # 23:00 EDT Thursday
    ]
    payload = build_own_daily_payload(rows, today=FRI, sessions=5, mode="PAPER")
    days = {d["date"]: d for d in payload["days"]}
    assert days["2026-09-11"]["is_today"] is True
    assert days["2026-09-11"]["realized"] == 10.0
    assert days["2026-09-10"]["realized"] == 7.0
    assert sum(1 for d in payload["days"] if d["is_today"]) == 1


def test_a_day_with_only_unpriced_closes_has_no_realized_figure():
    payload = build_own_daily_payload(
        [_row(datetime(2026, 9, 9, 18, 5), None)],
        today=FRI, sessions=5, mode="PAPER",
    )
    wed = next(d for d in payload["days"] if d["date"] == "2026-09-09")
    assert wed["realized"] is None
    assert wed["n_unpriced"] == 1


def test_payload_shape_carries_no_total():
    payload = build_own_daily_payload(
        [_row(datetime(2026, 9, 9, 18, 0), 30.0)],
        today=FRI, sessions=5, mode="PAPER",
    )
    assert payload["available"] is True
    assert payload["mode"] == "PAPER"
    assert payload["session_date_et"] == "2026-09-11"
    assert payload["sessions"] == 5
    assert payload["window_start_utc"] == "2026-09-07T04:00:00+00:00"
    assert not any("total" in k for k in payload)
    for d in payload["days"]:
        assert not any("total" in k for k in d)
        assert d["session_open_utc"].endswith("+00:00")


def test_summary_counts_closes_opened_before_the_anchor():
    anchor = datetime(2026, 9, 8, 12, 0, tzinfo=UTC)
    rows = [
        _row(datetime(2026, 9, 9, 18, 0), 30.0, entry_time=datetime(2026, 9, 7, 14, 0)),
        _row(datetime(2026, 9, 9, 18, 5), None, entry_time=datetime(2026, 9, 9, 14, 0)),
        _row(
            datetime(2026, 9, 10, 18, 0), -5.0, reason="STOP_EST",
            entry_time=datetime(2026, 9, 10, 14, 0),
        ),
    ]
    assert summarize_own_closes(rows, since=anchor) == {
        "realized": 25.0,
        "estimated": -5.0,
        "n_closed": 3,
        "n_priced": 2,
        "n_unpriced": 1,
        "n_estimated": 1,
        "n_entered_before": 1,
    }
    # Without an anchor nothing is "before" it.
    assert summarize_own_closes(rows)["n_entered_before"] == 0


# ─────────────────────── P.99 UPG-2 — the P/L anchor ───────────────────────


def test_days_before_the_anchor_are_marked_and_the_anchor_day_is_split():
    anchor = datetime(2026, 9, 9, 15, 0, tzinfo=UTC)  # Wed 11:00 EDT
    rows = [
        _row(datetime(2026, 9, 8, 19, 0), 25.0),    # Tue, before the anchor
        _row(datetime(2026, 9, 9, 14, 0), -40.0),   # Wed 10:00 EDT, before it
        _row(datetime(2026, 9, 9, 18, 0), 30.0),    # Wed 14:00 EDT, after it
        _row(datetime(2026, 9, 10, 18, 0), 5.0),    # Thu
    ]
    payload = build_own_daily_payload(
        rows, today=FRI, sessions=5, mode="PAPER",
        anchor=anchor, anchor_source="operator_reset",
    )
    days = {d["date"]: d for d in payload["days"]}
    assert [days[k]["before_anchor"] for k in sorted(days)] == [
        True, True, False, False, False,
    ]
    assert [k for k in sorted(days) if days[k]["contains_anchor"]] == ["2026-09-09"]
    wed = days["2026-09-09"]
    assert wed["realized"] == -10.0            # the whole day, as before
    assert wed["realized_since_anchor"] == 30.0  # the part the total includes
    assert days["2026-09-10"]["realized_since_anchor"] is None
    assert payload["anchor_utc"] == "2026-09-09T15:00:00+00:00"
    assert payload["anchor_source"] == "operator_reset"


def test_the_anchor_day_follows_new_york_midnight_when_daylight_time_ends():
    # 04:30Z Mon Nov 2 is 23:30 EST on Sunday Nov 1 — the anchor's NY day.
    anchor = datetime(2026, 11, 2, 4, 30)
    rows = [
        _row(datetime(2026, 11, 2, 4, 45), 3.0),   # Sun 23:45 EST, after it
        _row(datetime(2026, 11, 2, 15, 0), 12.0),  # Mon 10:00 EST
    ]
    payload = build_own_daily_payload(
        rows, today=date(2026, 11, 2), sessions=5, mode="DEMO", anchor=anchor,
    )
    days = {d["date"]: d for d in payload["days"]}
    assert days["2026-10-30"]["before_anchor"] is True    # Fri ended 04:00Z Oct 31
    sun = days["2026-11-01"]
    assert (sun["contains_anchor"], sun["before_anchor"]) == (True, False)
    assert sun["realized_since_anchor"] == 3.0
    mon = days["2026-11-02"]
    assert (mon["contains_anchor"], mon["before_anchor"]) == (False, False)
    assert payload["anchor_utc"] == "2026-11-02T04:30:00+00:00"


def test_without_an_anchor_no_day_is_muted():
    payload = build_own_daily_payload(
        [_row(datetime(2026, 9, 9, 18, 0), 30.0)],
        today=FRI, sessions=5, mode="PAPER",
    )
    assert payload["anchor_utc"] is None
    assert payload["anchor_source"] is None
    for d in payload["days"]:
        assert d["before_anchor"] is False
        assert d["contains_anchor"] is False
        assert d["realized_since_anchor"] is None
