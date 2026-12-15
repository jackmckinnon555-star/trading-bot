"""Pure weekly-resampling helpers for the P.95 research candidates.

Shared by the two BACKTEST-ONLY weekly candidates registered in
`docs/RESEARCH_LOG.md`:

  * R-001 `WEEKLY_INDEX_REVERSION_BT` — weekly index mean-reversion
  * R-003 `SECTOR_PAIR_RELVALUE_BT`   — sector-pair weekly relative value

Resampling convention (recorded with those candidates — chosen BEFORE
either run and never adjusted afterwards):

  * A "week" is the ISO calendar week (Mon-Sun) of the daily bar's date.
  * The weekly CLOSE is the LAST daily close inside that week; the weekly
    OPEN is the week's first open, HIGH the max high, LOW the min low.
  * Both callers only ACT on a Friday session, so at the moment a weekly
    series is read the current week's bar is already complete —
    there is no look-ahead. In a week whose Friday is a market holiday
    the week still contributes a (Thursday-closed) history bar but NO
    entry can fire, which is the conservative reading of the specs'
    "Friday close" language: fewer trades, never more.

Everything here is pure (no I/O, no clock) so the date/window math can be
unit-tested independently of the replay engine.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date


@dataclass(slots=True, frozen=True)
class WeeklyBar:
    """One ISO-week OHLC aggregate of daily bars."""

    iso_year: int
    iso_week: int
    open: float
    high: float
    low: float
    close: float
    end: date  # date of the LAST daily bar inside the week


def to_weekly(bars) -> list[WeeklyBar]:
    """Aggregate chronological daily ``Bar``s into ISO-week bars.

    Bars are assumed chronological (the replay's ``daily_bars_cached``
    guarantees it). Weeks with no bars simply do not appear.
    """
    out: list[WeeklyBar] = []
    cur_key: tuple[int, int] | None = None
    o = h = lo = c = 0.0
    end: date | None = None
    for b in bars:
        d = b.ts.date()
        iso = d.isocalendar()
        key = (iso[0], iso[1])
        if key != cur_key:
            if cur_key is not None and end is not None:
                out.append(
                    WeeklyBar(cur_key[0], cur_key[1], o, h, lo, c, end)
                )
            cur_key = key
            o = float(b.open)
            h = float(b.high)
            lo = float(b.low)
        else:
            h = max(h, float(b.high))
            lo = min(lo, float(b.low))
        c = float(b.close)
        end = d
    if cur_key is not None and end is not None:
        out.append(WeeklyBar(cur_key[0], cur_key[1], o, h, lo, c, end))
    return out


def weekly_closes(bars) -> list[float]:
    """Just the ISO-week closing prices, chronological."""
    return [w.close for w in to_weekly(bars)]


def weekly_atr(wbars: list[WeeklyBar], period: int = 14) -> float | None:
    """ATR over the last ``period`` WEEKLY bars.

    True Range = max(high-low, |high-prev_close|, |low-prev_close|).
    Returns None when fewer than 2 weekly bars are available.
    """
    if len(wbars) < 2:
        return None
    trs: list[float] = []
    for i in range(1, len(wbars)):
        h, lo, pc = wbars[i].high, wbars[i].low, wbars[i - 1].close
        trs.append(max(h - lo, abs(h - pc), abs(lo - pc)))
    window = trs[-period:]
    return sum(window) / len(window) if window else None
