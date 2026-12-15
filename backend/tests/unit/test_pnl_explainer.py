"""P.58.D — deterministic per-trade pnl explainer."""
from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

from app.modules.analytics.pnl_explainer import explain_trade_pnl


def _trade(**kw):
    base = dict(
        symbol="META", side="BUY", status="CLOSED",
        entry_price=600.0, exit_price=624.0, stop_price=588.0,
        target_price=624.0, pnl=480.0, pnl_pct=0.04, reason="TARGET",
        qty=20, regime="BULL", strategy_id="MOMENTUM_V2", slippage_bps=5.0,
        entry_time=datetime(2026, 6, 17, 14, 0, tzinfo=UTC),
        exit_time=datetime(2026, 6, 17, 14, 23, tzinfo=UTC),
    )
    base.update(kw)
    return SimpleNamespace(**base)


def test_winning_target_trade_narrative():
    e = explain_trade_pnl(_trade(), spy_move_pct=-0.004)
    n = e.narrative
    assert "BUY META" in n
    assert "target" in n.lower()
    assert "+$480.00" in n
    assert "+4.00%" in n
    assert "23 min" in n
    assert "headwind" in n.lower()  # SPY down while we were long
    assert e.drivers["won"] is True
    assert e.drivers["reason"] == "TARGET"
    assert e.drivers["spy_move_pct"] == -0.004


def test_stopped_out_loss_narrative():
    e = explain_trade_pnl(
        _trade(exit_price=588.0, pnl=-240.0, pnl_pct=-0.02, reason="STOP")
    )
    assert "stopped out" in e.narrative.lower()
    assert "−$240.00" in e.narrative
    assert e.drivers["won"] is False


def test_max_hold_narrative():
    e = explain_trade_pnl(
        _trade(exit_price=606.0, pnl=120.0, pnl_pct=0.01, reason="MAX_HOLD")
    )
    assert "time limit" in e.narrative.lower()
    assert e.drivers["reason"] == "MAX_HOLD"


def test_short_trade_profit_sign():
    # SELL (short): profit when exit is BELOW entry.
    e = explain_trade_pnl(
        _trade(side="SELL", entry_price=100.0, exit_price=96.0,
               stop_price=102.0, target_price=96.0, pnl=80.0, pnl_pct=0.04,
               reason="TARGET"),
        spy_move_pct=0.01,
    )
    assert "SELL META" in e.narrative
    assert e.drivers["won"] is True
    # SPY up while short = headwind.
    assert "headwind" in e.narrative.lower()


def test_open_trade_unrealized_framing():
    e = explain_trade_pnl(
        _trade(status="OPEN", exit_price=None, pnl=None, pnl_pct=None,
               exit_time=None)
    )
    assert "still open" in e.narrative.lower()


def test_entry_thesis_included():
    e = explain_trade_pnl(_trade(), entry_thesis="momentum z=2.10")
    assert "momentum z=2.10" in e.narrative


def test_sub_dollar_prices_formatted_with_precision():
    e = explain_trade_pnl(
        _trade(symbol="PRPL", entry_price=0.43, exit_price=0.47,
               stop_price=0.42, target_price=0.47, pnl=800.0, qty=20000)
    )
    assert "0.4300" in e.narrative  # 4-dp for sub-$1


def test_high_slippage_surfaced():
    e = explain_trade_pnl(_trade(slippage_bps=65.0))
    assert "slippage" in e.narrative.lower()
    assert e.drivers["slippage_bps"] == 65.0
