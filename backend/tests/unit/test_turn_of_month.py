"""P.81 — TURN_OF_MONTH strategy: entry-window date math + gates + bracket.

The date math is the strategy's load-bearing logic (month boundaries,
weekends, month lengths) so it gets exhaustive pins; the emit gates follow
the IBS/RSI2 test pattern (fake MarketData over daily bars).
"""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.modules.strategies.turn_of_month import (
    TurnOfMonthConfig,
    TurnOfMonthStrategy,
    is_tom_entry_day,
    month_weekdays,
)

# ───────────────────────── pure date math ─────────────────────────


def test_month_weekdays_july_2026() -> None:
    days = month_weekdays(2026, 7)
    assert days[0] == date(2026, 7, 1)  # Wednesday
    assert days[-1] == date(2026, 7, 31)  # Friday
    assert all(d.weekday() < 5 for d in days)
    assert len(days) == 23


def test_tom_window_july_2026_last_four_weekdays() -> None:
    # July 2026 ends on Friday the 31st → window = Tue 28, Wed 29, Thu 30, Fri 31.
    for day in (28, 29, 30, 31):
        assert is_tom_entry_day(date(2026, 7, day))
    assert not is_tom_entry_day(date(2026, 7, 27))  # Monday — 5th-to-last
    assert not is_tom_entry_day(date(2026, 7, 15))  # mid-month


def test_tom_window_month_ending_on_weekend() -> None:
    # May 2026 ends Sunday the 31st; last weekday is Fri the 29th →
    # window = Tue 26, Wed 27, Thu 28, Fri 29.
    for day in (26, 27, 28, 29):
        assert is_tom_entry_day(date(2026, 5, day))
    assert not is_tom_entry_day(date(2026, 5, 30))  # Saturday
    assert not is_tom_entry_day(date(2026, 5, 31))  # Sunday
    assert not is_tom_entry_day(date(2026, 5, 25))  # Monday — 5th-to-last


def test_tom_window_february_short_month() -> None:
    # Feb 2026 ends Saturday the 28th; last weekday Fri the 27th →
    # window = Tue 24 .. Fri 27.
    for day in (24, 25, 26, 27):
        assert is_tom_entry_day(date(2026, 2, day))
    assert not is_tom_entry_day(date(2026, 2, 23))


def test_weekend_is_never_an_entry_day() -> None:
    assert not is_tom_entry_day(date(2026, 7, 26))  # Sunday inside the window span


# ───────────────────────── emit gates ─────────────────────────


def _bar(close: float, *, high: float | None = None, low: float | None = None):
    return SimpleNamespace(
        close=close,
        high=high if high is not None else close * 1.01,
        low=low if low is not None else close * 0.99,
        open=close,
        ts=datetime.now(UTC),
        volume=1_000_000.0,
    )


class _MD:
    def __init__(self, n_bars: int = 30, close: float = 500.0):
        self._bars = [
            _bar(close + i * 0.1) for i in range(n_bars)
        ]

    def daily_bars_cached(self, symbol: str, n: int):
        return self._bars[-n:]


def _ctx(now: datetime, *, regime: str | None = None, md=None,
         open_positions=None, engine_state_repo=None):
    return SimpleNamespace(
        now=now,
        regime=regime,
        market_data=md or _MD(),
        tenant_id="default",
        finnhub=None,
        open_positions=open_positions or {},
        engine_state_repo=engine_state_repo,
    )


class _StateRepo:
    """Minimal engine_state repo double for the P.62 persistence helpers."""

    def __init__(self):
        self.store: dict[str, object] = {}

    async def get(self, key: str):
        return self.store.get(key)

    async def set(self, key: str, value) -> None:
        self.store[key] = value


# A qualifying moment: Tue July 28 2026, 15:00 UTC = 11:00 ET (in window).
_TOM_NOW = datetime(2026, 7, 28, 15, 0, tzinfo=UTC)
# A non-TOM day: Wed July 15 2026.
_MID_MONTH_NOW = datetime(2026, 7, 15, 15, 0, tzinfo=UTC)


async def _collect(strategy, ctx):
    return [p async for p in strategy.emit_proposals(ctx)]


@pytest.mark.asyncio
async def test_emits_long_brackets_in_tom_window() -> None:
    s = TurnOfMonthStrategy()
    out = await _collect(s, _ctx(_TOM_NOW))
    assert {p.symbol for p in out} == {"SPY", "QQQ"}
    for p in out:
        assert p.side == "BUY"
        b = p.bracket
        assert b.stop_price < b.entry_price < b.target_price
        assert b.max_hold_seconds == 7 * 86400
        # Catastrophe stop 3×ATR below, far target 6×ATR above.
        assert (b.entry_price - b.stop_price) * 2 == pytest.approx(
            b.target_price - b.entry_price, rel=1e-6
        )


@pytest.mark.asyncio
async def test_no_emission_mid_month() -> None:
    s = TurnOfMonthStrategy()
    assert await _collect(s, _ctx(_MID_MONTH_NOW)) == []


@pytest.mark.asyncio
async def test_one_entry_per_symbol_per_month() -> None:
    s = TurnOfMonthStrategy()
    first = await _collect(s, _ctx(_TOM_NOW))
    assert len(first) == 2
    # The next qualifying day of the SAME month → nothing new.
    next_day = _TOM_NOW + timedelta(days=1)
    assert await _collect(s, _ctx(next_day)) == []
    # A qualifying day of the NEXT month re-arms (Aug 2026 ends Mon the
    # 31st → Wed 26 is in the window).
    aug = datetime(2026, 8, 26, 15, 0, tzinfo=UTC)
    again = await _collect(s, _ctx(aug))
    assert {p.symbol for p in again} == {"SPY", "QQQ"}


@pytest.mark.asyncio
async def test_crash_regime_blocks() -> None:
    s = TurnOfMonthStrategy()
    assert await _collect(s, _ctx(_TOM_NOW, regime="CRASH")) == []


@pytest.mark.asyncio
async def test_risk_off_regime_does_not_block() -> None:
    # Pre-registered: only CRASH is blacklisted (TOM is near-unconditional
    # in the literature; the roster's usual RISK_OFF skip is deliberately
    # NOT applied).
    s = TurnOfMonthStrategy()
    out = await _collect(s, _ctx(_TOM_NOW, regime="RISK_OFF"))
    assert len(out) == 2


@pytest.mark.asyncio
async def test_thin_history_skips() -> None:
    s = TurnOfMonthStrategy()
    out = await _collect(s, _ctx(_TOM_NOW, md=_MD(n_bars=5)))
    assert out == []


@pytest.mark.asyncio
async def test_weekend_blocks_even_in_window_span() -> None:
    # Sunday July 26 2026 sits between window weekdays — never an entry.
    sunday = datetime(2026, 7, 26, 15, 0, tzinfo=UTC)
    s = TurnOfMonthStrategy()
    assert await _collect(s, _ctx(sunday)) == []


@pytest.mark.asyncio
async def test_outside_session_window_blocks() -> None:
    # 21:30 UTC = 17:30 ET — after emit_until.
    late = datetime(2026, 7, 28, 21, 30, tzinfo=UTC)
    s = TurnOfMonthStrategy()
    assert await _collect(s, _ctx(late)) == []


@pytest.mark.asyncio
async def test_custom_universe_respected() -> None:
    s = TurnOfMonthStrategy(universe=["SPY"])
    out = await _collect(s, _ctx(_TOM_NOW))
    assert [p.symbol for p in out] == ["SPY"]


# ───────────── P.81 review fixes: budget lifecycle ─────────────


@pytest.mark.asyncio
async def test_already_open_symbol_skips_without_burning_the_month() -> None:
    """F1 — another strategy holding SPY on day 1 of the window must NOT
    burn TOM's monthly budget; a later window session still enters."""
    s = TurnOfMonthStrategy(universe=["SPY"])
    day1 = await _collect(s, _ctx(_TOM_NOW, open_positions={"SPY": object()}))
    assert day1 == []
    # Next window day, position gone → the entry still happens.
    day2 = await _collect(s, _ctx(_TOM_NOW + timedelta(days=1)))
    assert [p.symbol for p in day2] == ["SPY"]


@pytest.mark.asyncio
async def test_emit_persists_month_to_engine_state() -> None:
    """F2 — a successful entry records the strategy-level month via the
    P.62 helpers (restart safety)."""
    repo = _StateRepo()
    s = TurnOfMonthStrategy()
    out = await _collect(s, _ctx(_TOM_NOW, engine_state_repo=repo))
    assert len(out) == 2
    assert repo.store.get("strategy_TURN_OF_MONTH_last_rebalance") == [2026, 7]


@pytest.mark.asyncio
async def test_warmup_restores_persisted_month_and_stands_down() -> None:
    """F2 — a rebuilt instance (restart / soft_restart) mid-window must not
    re-enter a month that was already entered."""
    repo = _StateRepo()
    repo.store["strategy_TURN_OF_MONTH_last_rebalance"] = [2026, 7]
    s = TurnOfMonthStrategy()
    await s.warmup(_ctx(_TOM_NOW, engine_state_repo=repo))
    assert await _collect(s, _ctx(_TOM_NOW, engine_state_repo=repo)) == []
    # A NEW month re-arms normally (Aug 26 2026 is in Aug's window).
    aug = datetime(2026, 8, 26, 15, 0, tzinfo=UTC)
    assert len(await _collect(s, _ctx(aug, engine_state_repo=repo))) == 2


@pytest.mark.asyncio
async def test_warmup_ignores_stale_prior_month_persistence() -> None:
    repo = _StateRepo()
    repo.store["strategy_TURN_OF_MONTH_last_rebalance"] = [2026, 6]  # June
    s = TurnOfMonthStrategy()
    await s.warmup(_ctx(_TOM_NOW, engine_state_repo=repo))
    assert len(await _collect(s, _ctx(_TOM_NOW, engine_state_repo=repo))) == 2


def test_scored_and_registered_shape() -> None:
    from app.modules.strategies.base import is_scored_strategy

    s = TurnOfMonthStrategy()
    assert s.id == "TURN_OF_MONTH"
    assert s.timeframe == "MULTI_DAY"
    assert is_scored_strategy(s.id)
    assert isinstance(s.config, TurnOfMonthConfig)
