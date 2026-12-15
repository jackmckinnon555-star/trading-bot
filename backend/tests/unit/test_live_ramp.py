"""LiveRampAllocator tests (P.G)."""
from __future__ import annotations
from datetime import date, timedelta

import pytest

from app.modules.strategies.live_ramp import (
    LiveRampAllocator,
)


# ─────────────────────────── default behavior ───────────────────────────


def test_unstarted_strategy_returns_zero_pct():
    r = LiveRampAllocator()
    assert r.current_pct("X") == 0.0


def test_just_started_returns_week_1_cap():
    r = LiveRampAllocator()
    today = date(2026, 5, 1)
    r.start("X", today=today)
    # Day 0 of week 1.
    assert r.current_pct("X", today=today) == 0.0025


# ─────────────────────────── 4-week ramp progression ───────────────────────────


def test_ramp_advances_each_week():
    r = LiveRampAllocator()
    start = date(2026, 5, 1)
    r.start("X", today=start)
    # Day 6 (still week 1)
    assert r.current_pct("X", today=start + timedelta(days=6)) == 0.0025
    # Day 7 (start of week 2)
    assert r.current_pct("X", today=start + timedelta(days=7)) == 0.0050
    # Day 14 (start of week 3)
    assert r.current_pct("X", today=start + timedelta(days=14)) == 0.0075
    # Day 21 (start of week 4 — full ongoing)
    assert r.current_pct("X", today=start + timedelta(days=21)) == 0.0100


def test_ramp_holds_at_week_4_cap_indefinitely():
    r = LiveRampAllocator()
    start = date(2026, 5, 1)
    r.start("X", today=start)
    far_future = start + timedelta(days=365)
    assert r.current_pct("X", today=far_future) == 0.0100


# ─────────────────────────── pause / resume ───────────────────────────


def test_pause_freezes_at_current_week():
    r = LiveRampAllocator()
    start = date(2026, 5, 1)
    r.start("X", today=start)
    pause_day = start + timedelta(days=10)
    r.pause("X", today=pause_day)
    # Week 2 cap (paused at day 10).
    assert r.current_pct("X", today=pause_day) == 0.0050
    # Even far in the future, paused → still week 2 cap.
    assert r.current_pct("X", today=start + timedelta(days=100)) == 0.0050


def test_resume_continues_at_same_week():
    r = LiveRampAllocator()
    start = date(2026, 5, 1)
    r.start("X", today=start)
    pause_day = start + timedelta(days=10)
    r.pause("X", today=pause_day)
    resume_day = pause_day + timedelta(days=14)
    r.resume("X", today=resume_day)
    # 10 days in when paused → still week 2 immediately after resume.
    assert r.current_pct("X", today=resume_day) == 0.0050
    # 4 more days → still week 2 (day 11, 12, 13 post-resume).
    assert r.current_pct("X", today=resume_day + timedelta(days=3)) == 0.0050


# ─────────────────────────── override ───────────────────────────


def test_override_takes_precedence_over_ramp():
    r = LiveRampAllocator()
    start = date(2026, 5, 1)
    r.start("X", today=start + timedelta(days=21))  # ramp would say 1.00%
    r.set_override("X", 0.0040)
    assert r.current_pct("X", today=start + timedelta(days=22)) == 0.0040


def test_override_validation():
    r = LiveRampAllocator()
    with pytest.raises(ValueError):
        r.set_override("X", 0.10)
    with pytest.raises(ValueError):
        r.set_override("X", -0.01)


def test_clear_override_returns_to_ramp_curve():
    r = LiveRampAllocator()
    start = date(2026, 5, 1)
    r.start("X", today=start)
    r.set_override("X", 0.0040)
    r.clear_override("X")
    # Day 14 → week 3 → 0.75%
    assert r.current_pct("X", today=start + timedelta(days=14)) == 0.0075


# ─────────────────────────── revert ───────────────────────────


def test_revert_one_week():
    r = LiveRampAllocator()
    start = date(2026, 5, 1)
    r.start("X", today=start)
    # We're at day 14 → week 3 cap 0.75%.
    today = start + timedelta(days=14)
    assert r.current_pct("X", today=today) == 0.0075
    # Revert one week → start_at moves forward 7 days, week becomes 2.
    r.revert("X", weeks=1)
    assert r.current_pct("X", today=today) == 0.0050


# ─────────────────────────── status ───────────────────────────


def test_status_returns_per_strategy_rows():
    r = LiveRampAllocator()
    start = date(2026, 5, 1)
    r.start("A", today=start)
    r.start("B", today=start)
    r.pause("A", today=start + timedelta(days=8))
    rows = r.status(today=start + timedelta(days=14))
    by_id = {row["strategy_id"]: row for row in rows}
    assert by_id["A"]["paused"] is True
    assert by_id["B"]["paused"] is False
    assert by_id["A"]["current_pct"] == 0.0050  # frozen at week 2
    assert by_id["B"]["current_pct"] == 0.0075  # week 3


def test_status_empty_when_no_strategies():
    r = LiveRampAllocator()
    assert r.status() == []


def test_status_unstarted_strategy_returns_zero():
    r = LiveRampAllocator()
    rows = r.status(["NEW_STRATEGY"])
    assert rows[0]["current_pct"] == 0.0
    assert rows[0]["week"] == 0


# ─────────────────────────── persistence round-trip ───────────────────────────


def test_dump_restore_round_trip():
    r = LiveRampAllocator()
    start = date(2026, 5, 1)
    r.start("X", today=start)
    r.pause("X", today=start + timedelta(days=8))
    r.set_override("Y", 0.0030)

    raw = r.dump()
    r2 = LiveRampAllocator.restore(raw)

    assert r2.current_pct("X", today=start + timedelta(days=20)) == 0.0050  # frozen
    assert r2.current_pct("Y") == 0.0030


def test_restore_from_none_returns_empty():
    r = LiveRampAllocator.restore(None)
    assert r.states == {}
    assert r.week_caps == LiveRampAllocator().week_caps
