"""P.60.B — generic bar-by-bar replay engine.

Verifies the engine drives a daily strategy's emit_proposals point-in-time
(no look-ahead) and simulates bracket fills path-dependently (TARGET / STOP
/ MAX_HOLD), with costs applied. A minimal fixture strategy stands in for
the (not-yet-built) P.60.E daily strategies.
"""
from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest

from app.modules.market_data.models import Bar
from app.modules.strategies.bar_replay import (
    BarReplayBacktest,
    ReplayMarketData,
    edge_verdict,
    needs_intraday_history,
)
from app.modules.strategies.base import (
    BracketSpec,
    PlatformCtx,
    SizeHint,
    StrategyBase,
    TradeProposal,
)


def _bars(symbol: str, closes: list[float], *, hi=None, lo=None) -> list[Bar]:
    """Daily bars from a close series. hi/lo offsets default to ±0 so the
    fill tests can control exactly when stop/target are touched."""
    start = datetime(2025, 1, 6, tzinfo=UTC)  # a Monday
    out = []
    d = start
    for i, c in enumerate(closes):
        while d.weekday() >= 5:
            d += timedelta(days=1)
        h = hi[i] if hi else c
        lwr = lo[i] if lo else c
        o = closes[i - 1] if i else c
        out.append(Bar(symbol=symbol, timeframe="1D", ts=d, open=o,
                        high=max(h, o, c), low=min(lwr, o, c), close=c,
                        volume=1_000_000))
        d += timedelta(days=1)
    return out


class _OneShotBuy(StrategyBase):
    """Emits a single BUY on day index `fire_on` with absolute bracket
    levels, then never again."""

    id = "FIXTURE_DAILY"
    timeframe = "MULTI_DAY"

    def __init__(self, *, symbol: str, fire_on: int, stop: float, target: float,
                 max_hold_days: int = 30):
        super().__init__()
        self.symbol = symbol
        self.fire_on = fire_on
        self.stop = stop
        self.target = target
        self.max_hold_days = max_hold_days
        self._fired = False

    async def emit_proposals(self, ctx: PlatformCtx) -> AsyncIterator[TradeProposal]:
        bars = ctx.market_data.daily_bars_cached(self.symbol, 0)
        if self._fired or len(bars) != self.fire_on + 1:
            return
        last = ctx.market_data.last_bar(self.symbol)
        self._fired = True
        yield TradeProposal(
            strategy_id=self.id, tenant_id=ctx.tenant_id, symbol=self.symbol,
            side="BUY", size_hint=SizeHint.by_equity_pct(0.01),
            bracket=BracketSpec(
                entry_price=last.close, stop_price=self.stop,
                target_price=self.target,
                max_hold_seconds=self.max_hold_days * 86400,
            ),
            rationale="fixture", confidence=0.6,
        )


@pytest.mark.asyncio
async def test_replay_target_hit_produces_winning_trade():
    # Close rises 100→106; fire BUY on day0 (entry 100), target 105, stop 95.
    bars = _bars("AAA", [100, 101, 103, 106], hi=[100, 101, 103, 106])
    strat = _OneShotBuy(symbol="AAA", fire_on=0, stop=95.0, target=105.0)
    trades = await BarReplayBacktest(
        strategy=strat, daily_bars={"AAA": bars}, capital=100_000
    ).run()
    assert len(trades) == 1
    t = trades[0]
    assert t.reason == "TARGET"
    assert t.exit_price == pytest.approx(105.0)
    assert t.gross_pnl > 0
    assert t.cost_dollars > 0
    assert t.net_pnl == pytest.approx(t.gross_pnl - t.cost_dollars)


@pytest.mark.asyncio
async def test_replay_stop_hit_produces_losing_trade():
    # Close falls; the low on day2 pierces the 95 stop.
    bars = _bars("BBB", [100, 98, 96, 97], lo=[100, 98, 94, 97])
    strat = _OneShotBuy(symbol="BBB", fire_on=0, stop=95.0, target=120.0)
    trades = await BarReplayBacktest(
        strategy=strat, daily_bars={"BBB": bars}, capital=100_000
    ).run()
    assert len(trades) == 1
    assert trades[0].reason == "STOP"
    assert trades[0].exit_price == pytest.approx(95.0)
    assert trades[0].gross_pnl < 0


@pytest.mark.asyncio
async def test_replay_gap_through_stop_fills_at_open_not_stop():
    """A bar that GAPS down through the stop must fill at the (worse) open,
    not the stop price — else backtest P&L is inflated."""
    d0 = datetime(2025, 1, 6, tzinfo=UTC)
    d1 = datetime(2025, 1, 7, tzinfo=UTC)
    bars = [
        Bar(symbol="GAP", timeframe="1D", ts=d0, open=100, high=100, low=100,
            close=100, volume=1_000_000),
        # Gap down: opens at 92 (below the 95 stop), low 90.
        Bar(symbol="GAP", timeframe="1D", ts=d1, open=92, high=93, low=90,
            close=93, volume=1_000_000),
    ]
    strat = _OneShotBuy(symbol="GAP", fire_on=0, stop=95.0, target=130.0)
    trades = await BarReplayBacktest(
        strategy=strat, daily_bars={"GAP": bars}, capital=100_000
    ).run()
    assert len(trades) == 1
    assert trades[0].reason == "STOP"
    # Filled at the gap-open (92), NOT the stop (95).
    assert trades[0].exit_price == pytest.approx(92.0)


@pytest.mark.asyncio
async def test_replay_max_hold_exit():
    # Never hits stop/target; closes after max_hold_days at that day's close.
    bars = _bars("CCC", [100, 100.5, 101, 100.8, 101.2])
    strat = _OneShotBuy(symbol="CCC", fire_on=0, stop=80.0, target=130.0,
                        max_hold_days=2)
    trades = await BarReplayBacktest(
        strategy=strat, daily_bars={"CCC": bars}, capital=100_000
    ).run()
    assert len(trades) == 1
    assert trades[0].reason in ("MAX_HOLD", "EOD_FORCE")


@pytest.mark.asyncio
async def test_replay_market_data_is_point_in_time():
    """The stub must never reveal future bars."""
    bars = _bars("DDD", [10, 11, 12, 13, 14])
    md = ReplayMarketData({"DDD": bars})
    md.set_cursor_by_date(bars[2].ts.date())
    visible = md.closes("DDD")
    assert visible == [10, 11, 12]  # days 3 and 4 hidden
    assert md.prior_close("DDD") == 11
    assert md.last_bar("DDD").close == 12


@pytest.mark.asyncio
async def test_replay_one_position_per_symbol():
    """A second fire while the first is open must not double-stack."""
    # Flat prices so the first position stays open the whole window.
    bars = _bars("EEE", [100, 100, 100, 100, 100])

    class _DoubleFire(_OneShotBuy):
        async def emit_proposals(self, ctx):  # fire every day
            last = ctx.market_data.last_bar(self.symbol)
            if last is None:
                return
            yield TradeProposal(
                strategy_id=self.id, tenant_id=ctx.tenant_id, symbol=self.symbol,
                side="BUY", size_hint=SizeHint.by_equity_pct(0.01),
                bracket=BracketSpec(entry_price=last.close, stop_price=90.0,
                                    target_price=110.0, max_hold_seconds=99 * 86400),
                rationale="x", confidence=0.6,
            )

    strat = _DoubleFire(symbol="EEE", fire_on=0, stop=90.0, target=110.0)
    trades = await BarReplayBacktest(
        strategy=strat, daily_bars={"EEE": bars}, capital=100_000
    ).run()
    # Only ONE position ever opens (force-closed at EOD); no stacking.
    assert len(trades) == 1


def test_replay_atr_computed_from_visible_bars():
    bars = _bars("FFF", [100, 102, 101, 103, 104],
                 hi=[101, 103, 102, 104, 105], lo=[99, 101, 100, 102, 103])
    md = ReplayMarketData({"FFF": bars})
    md.set_cursor_by_date(bars[-1].ts.date())
    atr = md.atr("FFF")
    assert atr is not None and atr > 0


# ─────────────────────────── honesty gates ───────────────────────────


def test_edge_verdict_requires_real_bars():
    # Strong Sharpe but synthetic → never an edge.
    assert edge_verdict(sharpe_net=1.5, dsr=0.99, bar_source="synthetic",
                        n_trades=100) == "NO_EDGE"


def test_edge_verdict_detected_on_real_bars():
    assert edge_verdict(sharpe_net=0.8, dsr=0.97, bar_source="daily_replay",
                        n_trades=60) == "EDGE_DETECTED"


def test_edge_verdict_insufficient_sample():
    assert edge_verdict(sharpe_net=2.0, dsr=0.99, bar_source="real",
                        n_trades=5) == "INSUFFICIENT_SAMPLE"


def test_edge_verdict_fails_below_sharpe_floor():
    assert edge_verdict(sharpe_net=0.3, dsr=0.99, bar_source="real",
                        n_trades=60) == "NO_EDGE"


def test_edge_verdict_honesty_gate_time_of_day_bias():
    # Strong Sharpe but it's a time-of-day overfit → rejected.
    assert edge_verdict(sharpe_net=1.0, dsr=0.99, bar_source="real",
                        n_trades=60, time_of_day_bias=0.5) == "NO_EDGE"


def test_edge_verdict_honesty_gate_cost_drag():
    assert edge_verdict(sharpe_net=1.0, dsr=0.99, bar_source="real",
                        n_trades=60, cost_drag_pct=3.0) == "NO_EDGE"


def test_needs_intraday_history():
    assert needs_intraday_history("INTRADAY") is True
    assert needs_intraday_history("MULTI_DAY") is False
    assert needs_intraday_history("EVENT_DRIVEN") is False
