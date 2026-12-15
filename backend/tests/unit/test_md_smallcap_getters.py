"""P.55.A1 — the four MarketData getters SMALL_CAP_RUNNER probes.

`recent_bars` / `today_bars` / `historical_intraday_bars` never
existed on the facade — the strategy's breakout-confirm gate (needs
the prior 5-min bar) and RVOL gate (needs ≥5 prior days of history)
hard-skipped every symbol in EVERY mode since P.47. These tests pin
the new getters' ET-date semantics and prove `compute_rvol` is
satisfiable end-to-end through the (enlarged) ring buffers.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from app.modules.market_data.aggregator import MarketData
from app.modules.market_data.models import Bar
from app.modules.strategies.relative_volume import compute_rvol

ET = ZoneInfo("America/New_York")


class _FakeAlpaca:
    def on_bar(self, cb):
        pass


def _bar(sym: str, ts: datetime, vol: float = 1000.0) -> Bar:
    return Bar(
        symbol=sym, timeframe="5Min", ts=ts,
        open=10.0, high=10.2, low=9.8, close=10.1, volume=vol,
    )


def _md_with_days(sym: str, *, n_days: int, bars_per_day: int = 12,
                  today_bars: int = 6) -> tuple[MarketData, datetime]:
    """Push `n_days` prior ET days of 5-min bars + `today_bars` bars
    for 'today', all RTH-morning timestamps. Returns (md, now_utc)."""
    md = MarketData(alpaca=_FakeAlpaca())
    ring = md.rings.get(sym)
    # "today" = the ACTUAL current ET date — the getters filter by
    # datetime.now(ET).date(), so a hardcoded date goes stale the next
    # day. Anchor to a morning time on today's date for determinism
    # within the run.
    today_et = datetime.now(ET).replace(
        hour=10, minute=0, second=0, microsecond=0
    )
    for d in range(n_days, 0, -1):
        day_start = (today_et - timedelta(days=d)).replace(hour=9, minute=30)
        for i in range(bars_per_day):
            ts = (day_start + timedelta(minutes=5 * i)).astimezone(UTC)
            ring.push_5m(_bar(sym, ts))
    day_start = today_et.replace(hour=9, minute=30)
    for i in range(today_bars):
        ts = (day_start + timedelta(minutes=5 * i)).astimezone(UTC)
        ring.push_5m(_bar(sym, ts, vol=3000.0))  # elevated volume today
    now = (day_start + timedelta(minutes=5 * today_bars)).astimezone(UTC)
    return md, now


def test_recent_bars_returns_tail():
    md, _ = _md_with_days("RGTI", n_days=1, today_bars=3)
    out = md.recent_bars("RGTI", n=2)
    assert len(out) == 2
    assert out[-1].ts > out[-2].ts
    # Unknown symbol → empty, never raises.
    assert md.recent_bars("NOPE", n=2) == []


def test_today_bars_only_includes_todays_et_date():
    md, _ = _md_with_days("RGTI", n_days=2, bars_per_day=4, today_bars=5)
    out = md.today_bars("RGTI")
    assert len(out) == 5
    today = out[-1].ts.astimezone(ET).date()
    assert all(b.ts.astimezone(ET).date() == today for b in out)


def test_historical_intraday_bars_excludes_today():
    md, _ = _md_with_days("RGTI", n_days=3, bars_per_day=4, today_bars=5)
    hist = md.historical_intraday_bars("RGTI", days=20)
    assert len(hist) == 12  # 3 days × 4 bars
    today = md.today_bars("RGTI")[-1].ts.astimezone(ET).date()
    assert all(b.ts.astimezone(ET).date() < today for b in hist)


def test_compute_rvol_satisfiable_through_rings():
    """6 prior days through the ring → compute_rvol returns a real
    ratio (>0) instead of the 0.0 'no history' sentinel. With the old
    250-bar cap + 5-day backfill this was structurally impossible."""
    # Today covers the SAME 12-bar window as each history day so the
    # cumulative-at-time-of-day comparison is apples-to-apples; per-bar
    # volume is 3× → RVOL ≈ 3.
    md, now = _md_with_days("RGTI", n_days=6, bars_per_day=12, today_bars=12)
    history = md.historical_intraday_bars("RGTI", days=20)
    today = md.today_bars("RGTI")
    rvol = compute_rvol(today, history, now=now)
    assert rvol > 0.0
    assert 2.5 < rvol < 3.5


def test_ring_capacity_holds_at_least_nine_days():
    from app.modules.market_data.ring import CAP_5M

    # 78 RTH bars/day × 9 days = 702 ≈ the new cap; the old 250 only
    # held ~3.2 days — below compute_rvol's min_days=5.
    assert CAP_5M >= 700
