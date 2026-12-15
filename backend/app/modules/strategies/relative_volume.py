"""Relative Volume (RVOL) helper for SMALL_CAP_RUNNER (P.47).

Computes the ratio of today's cumulative trading volume against the
20-day average cumulative volume at the same time-of-day. RVOL >> 1
is THE classic signal for a stock that's catching unusual attention
(catalyst, news, viral retail flow). Values:

  RVOL = 1.0  → average volume so far today
  RVOL = 3.0  → 3× normal — start of an interesting move
  RVOL = 5.0+ → likely catalyst-driven, worth attention
  RVOL = 10+  → genuine runner (INNO-style)

Why time-of-day bucketing matters: volume isn't uniform through the
session. The open + close are 2-3× heavier than mid-day. Comparing
today's 10:00 ET cumulative volume to the FULL prior day's volume
would always read low; comparing it to "average cumulative volume
by 10:00 ET over the last 20 sessions" is the right baseline.

This module is intentionally a pure function library: no I/O, no
state. Callers (the strategy, backtest, tests) supply bar arrays
and get a float back. The strategy class wraps it with a small
engine_state cache so the 20-day average doesn't need to be
recomputed every tick.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any


@dataclass(slots=True, frozen=True)
class BarLike:
    """Minimal protocol for what `compute_rvol` needs from a bar.

    `ts` is the bar's timestamp (UTC or naive ET — caller's choice,
    but BE CONSISTENT across today's bars + history). `volume` is
    the trades-count or share-count for that bar (the strategy uses
    share count, but the math is the same for either).
    """
    ts: datetime
    volume: float


def _bucket_minute(ts: datetime, bucket_minutes: int = 30) -> int:
    """Bucket a timestamp into a 30-minute slot of the trading day.

    Returns minutes since midnight, snapped to the bucket boundary.
    9:30 → 570 (9*60+30). 9:45 → 570 (rounds down to 9:30 bucket).
    10:00 → 600. 10:14 → 600. 10:15 → 600 (rounds down).
    """
    total_minutes = ts.hour * 60 + ts.minute
    return (total_minutes // bucket_minutes) * bucket_minutes


def _cumulative_volume_by_bucket(
    bars: Sequence[BarLike],
    *,
    bucket_minutes: int = 30,
) -> dict[int, float]:
    """Return cumulative volume reached at the END of each bucket.

    Walking through bars in chronological order, sum volume into a
    running cumulative. For each unique time-of-day bucket, record
    the cumulative-so-far at the LAST bar in that bucket.

    Result: `{bucket_minute: cumulative_volume_at_that_point}`.
    Useful for the RVOL denominator (average across N days of "what
    cumulative volume had we hit by 10:00 ET?").
    """
    if not bars:
        return {}
    # Group bars by (date, bucket).
    out: dict[int, float] = {}
    running = 0.0
    for b in bars:
        try:
            vol = float(b.volume)
        except (TypeError, ValueError):
            continue
        running += max(0.0, vol)
        bucket = _bucket_minute(b.ts, bucket_minutes=bucket_minutes)
        out[bucket] = running
    return out


def _split_by_session_date(
    bars: Sequence[BarLike],
) -> list[list[BarLike]]:
    """Group bars by their trading-date (ts.date())."""
    if not bars:
        return []
    grouped: dict[Any, list[BarLike]] = {}
    for b in bars:
        d = b.ts.date()
        grouped.setdefault(d, []).append(b)
    # Preserve chronological order across days.
    return [grouped[d] for d in sorted(grouped.keys())]


def average_cumulative_volume_by_bucket(
    history_bars: Sequence[BarLike],
    *,
    bucket_minutes: int = 30,
    min_days: int = 5,
) -> dict[int, float]:
    """Return `{bucket: avg_cum_volume}` averaged over historical days.

    `history_bars` should be ≥ `min_days` days of bars (typically
    20). Within each day's bars, we compute the cumulative-volume
    curve; then we average that curve across days bucket-by-bucket.

    Returns `{}` when fewer than `min_days` days of history are
    available (caller treats as "RVOL unavailable → fail the gate").
    """
    days = _split_by_session_date(history_bars)
    if len(days) < min_days:
        return {}
    per_day_curves: list[dict[int, float]] = []
    for day_bars in days:
        per_day_curves.append(
            _cumulative_volume_by_bucket(
                day_bars, bucket_minutes=bucket_minutes
            )
        )
    # Average bucket-by-bucket across all observed days.
    all_buckets: set[int] = set()
    for curve in per_day_curves:
        all_buckets.update(curve.keys())
    out: dict[int, float] = {}
    for bucket in all_buckets:
        values = [
            curve[bucket] for curve in per_day_curves if bucket in curve
        ]
        if values:
            out[bucket] = sum(values) / len(values)
    return out


def compute_rvol(
    today_bars: Sequence[BarLike],
    history_bars: Sequence[BarLike],
    *,
    now: datetime | None = None,
    bucket_minutes: int = 30,
    min_days: int = 5,
) -> float:
    """Return `today's cumulative volume / avg cumulative at same TOD`.

    Returns `0.0` (a "fail this gate" sentinel) when:
      * `today_bars` is empty
      * `history_bars` has fewer than `min_days` days
      * The current bucket has no history baseline (markets closed,
        DST boundary, etc.)

    Caller (the strategy) interprets 0.0 as "no signal; skip" rather
    than "no volume" — the math is correct on its face but the
    semantic distinction matters for tests.
    """
    if not today_bars:
        return 0.0
    avg_curve = average_cumulative_volume_by_bucket(
        history_bars,
        bucket_minutes=bucket_minutes,
        min_days=min_days,
    )
    if not avg_curve:
        return 0.0
    # Today's cumulative volume so far.
    today_cum = 0.0
    for b in today_bars:
        try:
            today_cum += max(0.0, float(b.volume))
        except (TypeError, ValueError):
            continue
    # Determine the current bucket: prefer the explicit `now` arg,
    # else use the last bar's ts.
    ts_ref = now or today_bars[-1].ts
    bucket = _bucket_minute(ts_ref, bucket_minutes=bucket_minutes)
    # Walk back to nearest available bucket if exact one is missing
    # (e.g., the cron fires between buckets). Try a few buckets back
    # before giving up.
    baseline: float | None = None
    for offset in range(0, 4):
        candidate = bucket - offset * bucket_minutes
        if candidate in avg_curve:
            baseline = avg_curve[candidate]
            break
    if baseline is None or baseline <= 0:
        return 0.0
    return today_cum / baseline


__all__ = [
    "BarLike",
    "compute_rvol",
    "average_cumulative_volume_by_bucket",
]
