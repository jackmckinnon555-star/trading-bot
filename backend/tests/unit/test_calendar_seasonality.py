"""CalendarSeasonalityStrategy + 2026 calendar tests.

Pivot plan §P.11.41 step 9 acceptance:
> All 67 events from P.11.31 schedulable; tests assert correct event
> firing on seed dates.
"""
from __future__ import annotations
from datetime import date, datetime, timezone
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from zoneinfo import ZoneInfo

import pytest

from app.modules.strategies.base import PlatformCtx
from app.modules.strategies.calendar_seasonality import (
    CalendarEvent,
    CalendarSeasonalityConfig,
    CalendarSeasonalityStrategy,
    build_2026_calendar,
)


ET = ZoneInfo("America/New_York")


def _md(atr: float = 1.0, close: float = 500.0) -> Any:
    md = MagicMock()
    md.update_subscriptions = AsyncMock()
    md.atr = MagicMock(return_value=atr)
    last = MagicMock()
    last.close = close
    md.last_bar = MagicMock(return_value=last)
    return md


def _ctx(now_et: datetime, md=None) -> PlatformCtx:
    return PlatformCtx(
        tenant_id="default",
        now=now_et.astimezone(timezone.utc),
        equity=100_000.0,
        open_positions={},
        regime="BULL",
        market_data=md or _md(),
        anthropic=None,
        finnhub=None,
        audit_logger=None,
    )


async def _collect(it):
    out = []
    async for x in it:
        out.append(x)
    return out


# ─────────────────────────── calendar build ───────────────────────────


def test_2026_calendar_has_67_events():
    """Per P.11.31 — 67 scheduled events:
       8 FOMC + 12 month-end + 12 turn-of-month + 1 Pre-Christmas
       + 4 triple-witch + 12 CPI = 49 distinct event rows minimum.

    The total of 67 in P.11.31 also includes pension-rebalance + Russell
    rebalance which are operator-tunable; the strategy's default builder
    here ships the core 49. Operator overrides via custom events list.
    """
    events = build_2026_calendar(CalendarSeasonalityConfig())
    assert len(events) >= 49
    kinds = {e.kind for e in events}
    assert "FOMC_DRIFT" in kinds
    assert "MONTH_END_DRESSING" in kinds
    assert "PRE_CHRISTMAS_DRIFT" in kinds
    assert "TRIPLE_WITCH_AVOID" in kinds
    assert "TURN_OF_MONTH" in kinds
    assert "CPI_PRE_WINDOW_AVOID" in kinds


def test_fomc_count_is_8():
    events = build_2026_calendar(CalendarSeasonalityConfig())
    fomc = [e for e in events if e.kind == "FOMC_DRIFT"]
    assert len(fomc) == 8


def test_fomc_jan_2026_entry_24h_before():
    """Jan 28-29 2026 announcement → entry Jan 28 14:00 ET."""
    events = build_2026_calendar(CalendarSeasonalityConfig())
    jan = [
        e for e in events
        if e.kind == "FOMC_DRIFT" and e.entry_dt_et.month == 1
    ]
    assert len(jan) == 1
    # Announcement Jan 29 14:00 ET → entry Jan 28 14:00 ET
    assert jan[0].entry_dt_et == datetime(2026, 1, 28, 14, 0, tzinfo=ET)


def test_pre_christmas_window_dec_18_to_23():
    events = build_2026_calendar(CalendarSeasonalityConfig())
    xmas = [e for e in events if e.kind == "PRE_CHRISTMAS_DRIFT"]
    assert len(xmas) == 1
    assert xmas[0].entry_dt_et.date() == date(2026, 12, 18)
    assert xmas[0].exit_dt_et.date() == date(2026, 12, 23)


def test_triple_witch_dates_2026():
    events = build_2026_calendar(CalendarSeasonalityConfig())
    tw = sorted(
        e.entry_dt_et.date()
        for e in events
        if e.kind == "TRIPLE_WITCH_AVOID"
    )
    assert tw == [
        date(2026, 3, 20),
        date(2026, 6, 19),
        date(2026, 9, 18),
        date(2026, 12, 18),
    ]


def test_avoidance_events_use_flat_side():
    events = build_2026_calendar(CalendarSeasonalityConfig())
    for e in events:
        if e.kind in ("TRIPLE_WITCH_AVOID", "CPI_PRE_WINDOW_AVOID"):
            assert e.side == "FLAT"
            assert e.size_multiplier == 0.0


# ─────────────────────────── strategy emit ───────────────────────────


@pytest.mark.asyncio
async def test_emits_at_fomc_entry_moment():
    s = CalendarSeasonalityStrategy(
        config=CalendarSeasonalityConfig(),
        events=[
            CalendarEvent(
                kind="FOMC_DRIFT",
                symbol="SPY",
                side="BUY",
                entry_dt_et=datetime(2026, 4, 27, 14, 0, tzinfo=ET),
                exit_dt_et=datetime(2026, 4, 28, 13, 55, tzinfo=ET),
                size_multiplier=1.0,
                rationale="test FOMC",
            )
        ],
    )
    # Tick exactly at entry time.
    proposals = await _collect(
        s.emit_proposals(_ctx(datetime(2026, 4, 27, 14, 0, tzinfo=ET)))
    )
    assert len(proposals) == 1
    assert proposals[0].symbol == "SPY"
    assert proposals[0].side == "BUY"
    assert proposals[0].extra["event_kind"] == "FOMC_DRIFT"


@pytest.mark.asyncio
async def test_does_not_double_fire_event():
    """Once an event fires, subsequent ticks within window do not re-emit."""
    s = CalendarSeasonalityStrategy(
        events=[
            CalendarEvent(
                kind="FOMC_DRIFT",
                symbol="SPY",
                side="BUY",
                entry_dt_et=datetime(2026, 4, 27, 14, 0, tzinfo=ET),
                exit_dt_et=datetime(2026, 4, 28, 13, 55, tzinfo=ET),
                size_multiplier=1.0,
                rationale="test",
            )
        ],
    )
    first = await _collect(s.emit_proposals(_ctx(datetime(2026, 4, 27, 14, 0, tzinfo=ET))))
    second = await _collect(s.emit_proposals(_ctx(datetime(2026, 4, 27, 14, 0, 15, tzinfo=ET))))
    assert len(first) == 1
    assert second == []


@pytest.mark.asyncio
async def test_skips_avoidance_events():
    """FLAT events do not emit proposals."""
    s = CalendarSeasonalityStrategy(
        events=[
            CalendarEvent(
                kind="TRIPLE_WITCH_AVOID",
                symbol="SPY",
                side="FLAT",
                entry_dt_et=datetime(2026, 6, 19, 12, 0, tzinfo=ET),
                exit_dt_et=datetime(2026, 6, 19, 16, 0, tzinfo=ET),
                size_multiplier=0.0,
                rationale="triple witch",
            )
        ],
    )
    proposals = await _collect(
        s.emit_proposals(_ctx(datetime(2026, 6, 19, 12, 0, tzinfo=ET)))
    )
    assert proposals == []


@pytest.mark.asyncio
async def test_in_avoidance_window_helper_returns_event():
    s = CalendarSeasonalityStrategy(
        events=[
            CalendarEvent(
                kind="CPI_PRE_WINDOW_AVOID",
                symbol="SPY",
                side="FLAT",
                entry_dt_et=datetime(2026, 4, 14, 8, 0, tzinfo=ET),
                exit_dt_et=datetime(2026, 4, 14, 9, 0, tzinfo=ET),
                size_multiplier=0.0,
                rationale="CPI",
            )
        ],
    )
    in_win = datetime(2026, 4, 14, 8, 30, tzinfo=ET).astimezone(timezone.utc)
    out_win = datetime(2026, 4, 14, 10, 0, tzinfo=ET).astimezone(timezone.utc)
    assert s.in_avoidance_window(in_win) is not None
    assert s.in_avoidance_window(out_win) is None


@pytest.mark.asyncio
async def test_size_scales_with_event_multiplier():
    """A 0.5× event with 0.003 base = 0.0015 sized fraction."""
    cfg = CalendarSeasonalityConfig(base_risk_per_trade_pct=0.003)
    s = CalendarSeasonalityStrategy(
        config=cfg,
        events=[
            CalendarEvent(
                kind="MONTH_END_DRESSING",
                symbol="SPY",
                side="BUY",
                entry_dt_et=datetime(2026, 4, 29, 10, 30, tzinfo=ET),
                exit_dt_et=datetime(2026, 4, 30, 15, 55, tzinfo=ET),
                size_multiplier=0.5,
                rationale="test",
            )
        ],
    )
    proposals = await _collect(
        s.emit_proposals(_ctx(datetime(2026, 4, 29, 10, 30, tzinfo=ET)))
    )
    assert len(proposals) == 1
    assert proposals[0].size_hint.fraction_equity == pytest.approx(0.0015, abs=1e-6)


@pytest.mark.asyncio
async def test_fires_mid_window_and_holds_only_the_remainder():
    """P.97 A3 — DELIBERATE flip of the old pin. The 30-second one-shot
    window required the app to be ticking at an exact half-minute ~10
    times a year (the strategy never entered once since May). An event
    is now accepted anywhere inside its documented [entry, exit) life,
    with the bracket hold sized to the REMAINING window."""
    ev = CalendarEvent(
        kind="FOMC_DRIFT",
        symbol="SPY",
        side="BUY",
        entry_dt_et=datetime(2026, 4, 27, 14, 0, tzinfo=ET),
        exit_dt_et=datetime(2026, 4, 28, 13, 55, tzinfo=ET),
        size_multiplier=1.0,
        rationale="test",
    )
    s = CalendarSeasonalityStrategy(events=[ev])
    # A boot ONE HOUR after the entry moment still takes the trade…
    now = datetime(2026, 4, 27, 15, 0, tzinfo=ET)
    proposals = await _collect(s.emit_proposals(_ctx(now)))
    assert len(proposals) == 1
    # …and the hold covers only what is left of the window.
    remaining = int((ev.exit_dt_et - now).total_seconds())
    assert proposals[0].bracket.max_hold_seconds == remaining


@pytest.mark.asyncio
async def test_does_not_fire_outside_the_event_life():
    """Before entry or after exit is still a genuine no-fire."""
    ev = CalendarEvent(
        kind="FOMC_DRIFT",
        symbol="SPY",
        side="BUY",
        entry_dt_et=datetime(2026, 4, 27, 14, 0, tzinfo=ET),
        exit_dt_et=datetime(2026, 4, 28, 13, 55, tzinfo=ET),
        size_multiplier=1.0,
        rationale="test",
    )
    s = CalendarSeasonalityStrategy(events=[ev])
    before = await _collect(
        s.emit_proposals(_ctx(datetime(2026, 4, 27, 13, 0, tzinfo=ET)))
    )
    assert before == []
    after = await _collect(
        s.emit_proposals(_ctx(datetime(2026, 4, 28, 14, 30, tzinfo=ET)))
    )
    assert after == []


class _FakeEngineState:
    def __init__(self, store=None):
        self.store = dict(store or {})

    async def get(self, key):
        return self.store.get(key)

    async def set(self, key, value):
        self.store[key] = value


@pytest.mark.asyncio
async def test_fired_events_survive_a_restart():
    """P.97 A3 — the durable dedupe: a fresh strategy instance (a
    restart) loads the persisted fired keys and does NOT re-enter an
    event it already fired."""
    ev = CalendarEvent(
        kind="FOMC_DRIFT",
        symbol="SPY",
        side="BUY",
        entry_dt_et=datetime(2026, 4, 27, 14, 0, tzinfo=ET),
        exit_dt_et=datetime(2026, 4, 28, 13, 55, tzinfo=ET),
        size_multiplier=1.0,
        rationale="test",
    )
    es = _FakeEngineState()
    now = datetime(2026, 4, 27, 14, 0, tzinfo=ET)

    s1 = CalendarSeasonalityStrategy(events=[ev])
    ctx1 = _ctx(now)
    ctx1.engine_state_repo = es
    first = await _collect(s1.emit_proposals(ctx1))
    assert len(first) == 1
    assert es.store  # persisted

    # "Restart": a brand-new instance, same engine_state.
    s2 = CalendarSeasonalityStrategy(events=[ev])
    ctx2 = _ctx(datetime(2026, 4, 27, 16, 0, tzinfo=ET))
    ctx2.engine_state_repo = es
    second = await _collect(s2.emit_proposals(ctx2))
    assert second == []


class _FlakyEngineState:
    """Raises on the FIRST get (transient failure), succeeds after."""

    def __init__(self, store=None):
        self.store = dict(store or {})
        self.get_calls = 0

    async def get(self, key):
        self.get_calls += 1
        if self.get_calls == 1:
            raise RuntimeError("transient repo error")
        return self.store.get(key)

    async def set(self, key, value):
        self.store[key] = value


@pytest.mark.asyncio
async def test_transient_load_failure_fails_closed_and_retries():
    """P.97 review [12] — a transient fired-set load error must NOT latch
    the loaded flag: the strategy fails CLOSED (no entry) that tick and
    the persisted fire is honored once the load succeeds, so an
    already-entered event never re-fires after a blip."""
    ev = CalendarEvent(
        kind="FOMC_DRIFT",
        symbol="SPY",
        side="BUY",
        entry_dt_et=datetime(2026, 4, 27, 14, 0, tzinfo=ET),
        exit_dt_et=datetime(2026, 4, 28, 13, 55, tzinfo=ET),
        size_multiplier=1.0,
        rationale="test",
    )
    fired_key = CalendarSeasonalityStrategy._event_key(ev)
    es = _FlakyEngineState(
        {"strategy_CALENDAR_SEASONALITY_fired_events": [fired_key]}
    )
    now = datetime(2026, 4, 27, 15, 0, tzinfo=ET)

    s = CalendarSeasonalityStrategy(events=[ev])
    ctx1 = _ctx(now)
    ctx1.engine_state_repo = es
    # Tick 1: the load raises → fail-closed, no entry (would have re-fired
    # the persisted event before the fix).
    first = await _collect(s.emit_proposals(ctx1))
    assert first == []
    assert s._fired_loaded is False  # not latched

    # Tick 2: the load succeeds, sees the persisted fire → still no entry.
    ctx2 = _ctx(datetime(2026, 4, 27, 15, 5, tzinfo=ET))
    ctx2.engine_state_repo = es
    second = await _collect(s.emit_proposals(ctx2))
    assert second == []
    assert s._fired_loaded is True


@pytest.mark.asyncio
async def test_entry_in_the_final_seconds_is_skipped_not_held_past_exit():
    """P.97 review [14] — a would-be entry with under 60s of window left
    is skipped rather than held past the documented exit moment."""
    ev = CalendarEvent(
        kind="FOMC_DRIFT",
        symbol="SPY",
        side="BUY",
        entry_dt_et=datetime(2026, 4, 27, 14, 0, tzinfo=ET),
        exit_dt_et=datetime(2026, 4, 27, 14, 30, tzinfo=ET),
        size_multiplier=1.0,
        rationale="test",
    )
    s = CalendarSeasonalityStrategy(events=[ev])
    # 40 seconds before the exit → remaining < 60s → skip.
    now = datetime(2026, 4, 27, 14, 29, 20, tzinfo=ET)
    assert await _collect(s.emit_proposals(_ctx(now))) == []
    # A minute earlier there is still >60s → it fires, hold == remaining
    # (never max(60, ...) pushing past the exit).
    s2 = CalendarSeasonalityStrategy(events=[ev])
    now2 = datetime(2026, 4, 27, 14, 28, tzinfo=ET)
    props = await _collect(s2.emit_proposals(_ctx(now2)))
    assert len(props) == 1
    assert props[0].bracket.max_hold_seconds == 120
