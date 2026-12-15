"""Unit tests for `replay_against_bars` — the real bar-by-bar exit-rule
simulation introduced in P.A.4.

Each test constructs a hand-crafted bar series and verifies the function
returns the expected (pnl, reason) pair. These tests are the ground-truth
spec for what "real bar replay" means.
"""
from __future__ import annotations
import pytest

from app.modules.optimizer.evaluator import (
    IntradayBar,
    TradeWithBars,
    replay_against_bars,
)
from app.modules.optimizer.grid import AtrCombo


def _trade(side: str, entry: float, atr: float, bars: list[IntradayBar]) -> TradeWithBars:
    return TradeWithBars(
        symbol="TEST",
        side=side,
        entry_price=entry,
        entry_atr=atr,
        bars=bars,
    )


def test_long_target_hit_first():
    """BUY at 100 with ATR=1.0, target_mult=4.0 → target at 104.
    A bar with high=105 should trigger target exit."""
    combo = AtrCombo(atr_stop_mult=2.0, atr_target_mult=4.0, hold_mult=2.0)
    bars = [
        IntradayBar(ts_offset_seconds=300, open=100, high=101, low=99.5, close=100.5),
        IntradayBar(ts_offset_seconds=600, open=100.5, high=105, low=100, close=104),
    ]
    pnl, reason = replay_against_bars(combo, _trade("BUY", 100.0, 1.0, bars))
    assert reason == "TARGET_HIT"
    assert pnl == pytest.approx(4.0)  # +4 ATR per share


def test_long_stop_hit_first():
    """BUY at 100 with ATR=1.0, stop_mult=2.0 → stop at 98.
    A bar with low=97 should trigger stop exit at 98 (the stop price)."""
    combo = AtrCombo(atr_stop_mult=2.0, atr_target_mult=4.0, hold_mult=2.0)
    bars = [
        IntradayBar(ts_offset_seconds=300, open=100, high=100.5, low=97, close=98.5),
    ]
    pnl, reason = replay_against_bars(combo, _trade("BUY", 100.0, 1.0, bars))
    assert reason == "STOP_ATR"
    assert pnl == pytest.approx(-2.0)


def test_long_stop_AND_target_in_same_bar_takes_stop():
    """Conservative: when a bar's range covers both stop and target, assume
    stop fires first (worst-case for trader)."""
    combo = AtrCombo(atr_stop_mult=2.0, atr_target_mult=4.0, hold_mult=2.0)
    bars = [
        IntradayBar(ts_offset_seconds=300, open=100, high=105, low=97, close=100),
    ]
    pnl, reason = replay_against_bars(combo, _trade("BUY", 100.0, 1.0, bars))
    assert reason == "STOP_ATR"
    assert pnl == pytest.approx(-2.0)


def test_long_time_exit_at_max_hold():
    """No stop or target hit; bar at offset > max_hold_seconds → time exit."""
    combo = AtrCombo(atr_stop_mult=2.0, atr_target_mult=4.0, hold_mult=2.0)
    # base_max_hold=60min → with hold_mult=2, exit at 7200s.
    bars = [
        IntradayBar(ts_offset_seconds=3600, open=100, high=101, low=99.5, close=100.3),
        IntradayBar(ts_offset_seconds=7300, open=100.3, high=100.5, low=100, close=100.2),
    ]
    pnl, reason = replay_against_bars(combo, _trade("BUY", 100.0, 1.0, bars))
    assert reason == "TIME_MAX_HOLD"
    # Exits at 100.2 close.
    assert pnl == pytest.approx(0.2)


def test_short_target_hit():
    """SELL: target is BELOW entry."""
    combo = AtrCombo(atr_stop_mult=2.0, atr_target_mult=4.0, hold_mult=2.0)
    # SELL at 100, ATR=1.0, target_mult=4.0 → target at 96.
    bars = [
        IntradayBar(ts_offset_seconds=300, open=100, high=100.5, low=95, close=96.5),
    ]
    pnl, reason = replay_against_bars(combo, _trade("SELL", 100.0, 1.0, bars))
    assert reason == "TARGET_HIT"
    assert pnl == pytest.approx(4.0)  # +4 per share gained on the short


def test_short_stop_hit():
    """SELL stop is ABOVE entry."""
    combo = AtrCombo(atr_stop_mult=2.0, atr_target_mult=4.0, hold_mult=2.0)
    # SELL at 100, ATR=1.0, stop_mult=2.0 → stop at 102.
    bars = [
        IntradayBar(ts_offset_seconds=300, open=100, high=103, low=99.5, close=101),
    ]
    pnl, reason = replay_against_bars(combo, _trade("SELL", 100.0, 1.0, bars))
    assert reason == "STOP_ATR"
    assert pnl == pytest.approx(-2.0)


def test_bad_input_returns_zero():
    combo = AtrCombo(atr_stop_mult=2.0, atr_target_mult=4.0, hold_mult=2.0)
    pnl, reason = replay_against_bars(combo, _trade("BUY", 0.0, 1.0, []))
    assert reason == "BAD_INPUT"
    assert pnl == 0.0


def test_no_trigger_force_close_at_last_bar():
    """If neither stop, target, nor max_hold fires within the bar series,
    exit at the last bar's close as TIME_FORCED_EOD."""
    combo = AtrCombo(atr_stop_mult=5.0, atr_target_mult=10.0, hold_mult=10.0)
    bars = [
        IntradayBar(ts_offset_seconds=300, open=100, high=101, low=99.5, close=100.4),
        IntradayBar(ts_offset_seconds=600, open=100.4, high=100.6, low=100.1, close=100.5),
    ]
    pnl, reason = replay_against_bars(combo, _trade("BUY", 100.0, 1.0, bars))
    assert reason == "TIME_FORCED_EOD"
    assert pnl == pytest.approx(0.5)
