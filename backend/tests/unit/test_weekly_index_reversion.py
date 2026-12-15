"""P.95 R-001 — WEEKLY_INDEX_REVERSION_BT (backtest-only).

Pins the pre-registered ENTRY predicate, the Friday-only gate, the
bracket/date math, and the roster isolation. Deliberately says nothing
about returns — the verdict comes from the one replay run recorded in
docs/RESEARCH_LOG.md, not from a test.
"""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.modules.strategies.weekly_index_reversion import (
    WeeklyIndexReversionConfig,
    WeeklyIndexReversionStrategy,
    above_weekly_sma,
    consecutive_down_weeks,
    weekly_reversion_signal,
)

MON = date(2024, 1, 1)  # a Monday


# ───────────────────── pure signal math ─────────────────────


def test_consecutive_down_weeks_requires_every_change_negative():
    # two consecutive DOWN weeks
    assert consecutive_down_weeks([10.0, 9.0, 8.0], 2) is True
    # last week down but the one before UP — the loose "below the close of
    # two weeks ago" reading would pass this; reading R2 must not.
    assert consecutive_down_weeks([10.0, 7.0, 8.5], 2) is False
    # flat is not down (strict inequality)
    assert consecutive_down_weeks([10.0, 9.0, 9.0], 2) is False
    # not enough history
    assert consecutive_down_weeks([9.0, 8.0], 2) is False
    assert consecutive_down_weeks([], 2) is False


def test_above_weekly_sma_is_strict_and_includes_the_current_week():
    assert above_weekly_sma([1.0, 2.0, 3.0], 3) is True     # 3 > 2.0
    assert above_weekly_sma([1.0, 2.0, 3.0, 2.0], 4) is False  # 2 == 2.0 mean
    assert above_weekly_sma([5.0, 5.0, 1.0], 3) is False
    assert above_weekly_sma([1.0, 2.0], 3) is False          # short window


def test_full_signal_needs_both_legs():
    down_then_above = [100.0] * 38 + [130.0, 120.0, 115.0]
    assert weekly_reversion_signal(down_then_above, down_weeks=2, sma_weeks=40)
    # same two down weeks but now BELOW the 40w SMA → falling knife, blocked
    down_then_below = [100.0] * 38 + [80.0, 70.0, 60.0]
    assert not weekly_reversion_signal(
        down_then_below, down_weeks=2, sma_weeks=40
    )


# ───────────────────── emission behavior ─────────────────────


def _bar(d: date, c: float):
    return SimpleNamespace(
        ts=datetime(d.year, d.month, d.day, 20, 0, tzinfo=UTC),
        open=c, high=c * 1.01, low=c * 0.99, close=c, volume=1.0,
    )


def _daily_from_weekly(friday_closes: list[float], *, start: date = MON):
    """Mon-Fri bars for each week; every bar in week i closes at
    friday_closes[i] so the ISO-week close is exactly that value."""
    out = []
    for i, c in enumerate(friday_closes):
        wk = start + timedelta(days=7 * i)
        for j in range(5):
            out.append(_bar(wk + timedelta(days=j), c))
    return out


def _last_friday(n_weeks: int, *, start: date = MON) -> date:
    return start + timedelta(days=7 * (n_weeks - 1) + 4)


class _MD:
    def __init__(self, bars_by_sym):
        self._b = bars_by_sym

    def daily_bars_cached(self, sym, n=2):
        v = self._b.get(sym, [])
        return v[-n:] if n else v


def _ctx(md, *, now, open_positions=None):
    return SimpleNamespace(
        tenant_id="default",
        now=now,
        equity=50_000.0,
        open_positions=open_positions or {},
        regime="BULL",
        market_data=md,
        anthropic=None,
        finnhub=None,
    )


async def _collect(strategy, ctx):
    return [p async for p in strategy.emit_proposals(ctx)]


# 44 weeks: a long flat base, then a rise, then two down weeks that leave
# the close above the 40-week SMA.
_SIGNAL_WEEKS = [100.0] * 41 + [130.0, 124.0, 118.0]
_NO_SIGNAL_WEEKS = [100.0] * 41 + [118.0, 124.0, 130.0]


def _friday_ctx(bars_by_sym, n_weeks: int, **kw):
    fri = _last_friday(n_weeks)
    now = datetime(fri.year, fri.month, fri.day, 15, 55, tzinfo=UTC)
    return _ctx(_MD(bars_by_sym), now=now, **kw)


@pytest.mark.asyncio
async def test_emits_on_the_registered_signal_with_the_registered_bracket():
    bars = {"SPY": _daily_from_weekly(_SIGNAL_WEEKS)}
    s = WeeklyIndexReversionStrategy(universe=["SPY"])
    props = await _collect(s, _friday_ctx(bars, len(_SIGNAL_WEEKS)))
    assert [p.symbol for p in props] == ["SPY"]
    p = props[0]
    assert p.side == "BUY"
    assert p.strategy_id == "WEEKLY_INDEX_REVERSION_BT"
    # Reading R4 — the 5-trading-day time exit.
    assert p.bracket.max_hold_seconds == 5 * 86400
    # Registered bracket: stop 2.5 x daily ATR, target 5 x ATR.
    entry = p.bracket.entry_price
    atr = p.extra["daily_atr"]
    assert atr > 0
    assert p.bracket.stop_price == pytest.approx(entry - 2.5 * atr, abs=1e-4)
    assert p.bracket.target_price == pytest.approx(entry + 5.0 * atr, abs=1e-4)
    assert entry == pytest.approx(_SIGNAL_WEEKS[-1])


@pytest.mark.asyncio
async def test_no_signal_when_the_week_is_up():
    bars = {"SPY": _daily_from_weekly(_NO_SIGNAL_WEEKS)}
    s = WeeklyIndexReversionStrategy(universe=["SPY"])
    assert await _collect(s, _friday_ctx(bars, len(_NO_SIGNAL_WEEKS))) == []


@pytest.mark.asyncio
async def test_below_the_40_week_sma_is_blocked():
    weeks = [100.0] * 41 + [70.0, 65.0, 60.0]   # two down weeks, but a rout
    bars = {"SPY": _daily_from_weekly(weeks)}
    s = WeeklyIndexReversionStrategy(universe=["SPY"])
    assert await _collect(s, _friday_ctx(bars, len(weeks))) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("offset", [0, 1, 2, 3, 6])  # Mon..Thu and Sunday
async def test_only_fires_on_a_friday(offset):
    bars = {"SPY": _daily_from_weekly(_SIGNAL_WEEKS)}
    fri = _last_friday(len(_SIGNAL_WEEKS))
    d = fri - timedelta(days=4) + timedelta(days=offset)
    now = datetime(d.year, d.month, d.day, 15, 55, tzinfo=UTC)
    s = WeeklyIndexReversionStrategy(universe=["SPY"])
    assert await _collect(s, _ctx(_MD(bars), now=now)) == []


@pytest.mark.asyncio
async def test_stale_bar_blocks_the_entry():
    """Reading R1 — a Friday with no bar for the symbol (market holiday)
    can never produce an entry, even though the history is complete."""
    bars = {"SPY": _daily_from_weekly(_SIGNAL_WEEKS)}
    next_fri = _last_friday(len(_SIGNAL_WEEKS)) + timedelta(days=7)
    now = datetime(next_fri.year, next_fri.month, next_fri.day, 15, 55, tzinfo=UTC)
    s = WeeklyIndexReversionStrategy(universe=["SPY"])
    assert await _collect(s, _ctx(_MD(bars), now=now)) == []


@pytest.mark.asyncio
async def test_already_held_symbol_is_skipped():
    bars = {"SPY": _daily_from_weekly(_SIGNAL_WEEKS)}
    s = WeeklyIndexReversionStrategy(universe=["SPY"])
    ctx = _friday_ctx(bars, len(_SIGNAL_WEEKS), open_positions={"SPY": object()})
    assert await _collect(s, ctx) == []


@pytest.mark.asyncio
async def test_thin_weekly_history_is_skipped():
    weeks = [100.0] * 20 + [130.0, 124.0, 118.0]   # < 40 weekly closes
    bars = {"SPY": _daily_from_weekly(weeks)}
    s = WeeklyIndexReversionStrategy(universe=["SPY"])
    assert await _collect(s, _friday_ctx(bars, len(weeks))) == []


@pytest.mark.asyncio
async def test_empty_universe_emits_nothing():
    s = WeeklyIndexReversionStrategy(universe=[])
    assert await _collect(s, _friday_ctx({}, 44)) == []


def test_default_universe_and_config_match_the_registration():
    cfg = WeeklyIndexReversionConfig()
    assert cfg.universe == ("SPY", "QQQ")
    assert (cfg.down_weeks, cfg.sma_weeks, cfg.hold_days) == (2, 40, 5)
    assert (cfg.atr_stop_mult, cfg.atr_target_mult) == (2.5, 5.0)
    assert cfg.atr_period == 14


# ───────────────────── roster isolation ─────────────────────


def test_not_registered_in_the_live_roster():
    from app.modules.strategies.registry import _build_suite

    class _Settings(SimpleNamespace):
        mode = "DEMO"

    ids = {s.id for s in _build_suite(_Settings())}
    assert "WEEKLY_INDEX_REVERSION_BT" not in ids


def test_runtime_id_is_distinct_and_backtest_only():
    from scripts.backtest import _CLI_TO_RUNTIME_ID, _runtime_id_for

    rid = _runtime_id_for("WeeklyIndexReversionStrategy")
    assert rid == "WEEKLY_INDEX_REVERSION_BT"
    # no other CLI entry maps to the same runtime id
    assert list(_CLI_TO_RUNTIME_ID.values()).count(rid) == 1
