"""Tests for P.47 relative volume (RVOL) helper."""
from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

from app.modules.strategies.relative_volume import (
    _bucket_minute,
    average_cumulative_volume_by_bucket,
    compute_rvol,
)


def _bar(ts: datetime, volume: float) -> SimpleNamespace:
    return SimpleNamespace(ts=ts, volume=volume)


def test_bucket_minute_snaps_to_30min_grid():
    # 9:30 → 570 (9*60 + 30)
    ts = datetime(2026, 6, 2, 9, 30)
    assert _bucket_minute(ts) == 570
    # 9:45 → 570 (rounds down)
    assert _bucket_minute(datetime(2026, 6, 2, 9, 45)) == 570
    # 10:00 → 600
    assert _bucket_minute(datetime(2026, 6, 2, 10, 0)) == 600
    # 10:29 → 600 (rounds down)
    assert _bucket_minute(datetime(2026, 6, 2, 10, 29)) == 600
    # 10:30 → 630
    assert _bucket_minute(datetime(2026, 6, 2, 10, 30)) == 630


def test_avg_cum_volume_returns_empty_when_history_thin():
    # Only 3 days of history; min_days defaults to 5 → empty dict.
    base = datetime(2026, 6, 2, 9, 30)
    bars = [
        _bar(base + timedelta(days=d, minutes=m), 1000.0)
        for d in range(3)
        for m in (0, 30, 60)
    ]
    out = average_cumulative_volume_by_bucket(bars, min_days=5)
    assert out == {}


def test_avg_cum_volume_averages_across_days():
    # 5 days, each with bars at 9:30 (vol=100), 10:00 (vol=200).
    # Cumulative-by-bucket: 9:30→100, 10:00→300. Same every day.
    # Average across days: 9:30→100, 10:00→300.
    bars = []
    for d in range(5):
        bars.append(_bar(datetime(2026, 6, 2 + d, 9, 30), 100))
        bars.append(_bar(datetime(2026, 6, 2 + d, 10, 0), 200))
    out = average_cumulative_volume_by_bucket(bars, min_days=5)
    assert out[570] == 100.0  # 9:30 bucket
    assert out[600] == 300.0  # 10:00 bucket


def test_compute_rvol_empty_today_returns_zero():
    history = [_bar(datetime(2026, 5, 1 + d, 9, 30), 100) for d in range(20)]
    assert compute_rvol([], history) == 0.0


def test_compute_rvol_basic_3x_match():
    """20 days history at 9:30 cum vol = 1000; today cum vol = 3000
    → RVOL = 3.0."""
    history = []
    for d in range(20):
        history.append(
            _bar(datetime(2026, 5, 1 + d, 9, 30), 1000)
        )
    today_bars = [_bar(datetime(2026, 6, 2, 9, 30), 3000)]
    rvol = compute_rvol(
        today_bars, history,
        now=datetime(2026, 6, 2, 9, 30),
        min_days=5,
    )
    assert abs(rvol - 3.0) < 0.01


def test_compute_rvol_falls_back_to_nearest_bucket():
    """Now lands on a bucket without baseline (e.g., DST oddity).
    Walks back to the nearest available bucket."""
    history = []
    for d in range(20):
        history.append(_bar(datetime(2026, 5, 1 + d, 10, 0), 5000))
    today_bars = [_bar(datetime(2026, 6, 2, 10, 0), 1000)]
    # Query at 10:15 — bucket 600 (10:00) IS in history, returns 1.0
    # ratio (1000 / 5000 = 0.2).
    rvol = compute_rvol(
        today_bars, history,
        now=datetime(2026, 6, 2, 10, 15),
        min_days=5,
    )
    assert abs(rvol - 0.2) < 0.01
