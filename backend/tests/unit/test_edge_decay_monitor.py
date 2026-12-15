"""EdgeDecayMonitor tests."""
from __future__ import annotations
from datetime import datetime, timedelta, timezone


from app.modules.strategies.edge_decay_monitor import (
    EdgeDecayInputs,
    EdgeDecayMonitor,
    EdgeDecayPolicy,
)


def _now() -> datetime:
    return datetime(2026, 4, 27, 12, 0, tzinfo=timezone.utc)


def _inp(**overrides) -> EdgeDecayInputs:
    base = dict(
        strategy_id="MOMENTUM_V2",
        realized_sharpe_30=0.55,  # vs backtest 0.60 → ratio 0.92 → OK
        realized_sharpe_100=0.50,
        backtest_sharpe=0.60,
        first_decay_flag_at=None,
        n_trades_30d=40,
        now=_now(),
    )
    base.update(overrides)
    return EdgeDecayInputs(**base)


def test_returns_ok_when_realized_close_to_backtest():
    decision = EdgeDecayMonitor().evaluate(_inp())
    assert decision.level == "OK"


def test_returns_watch_at_60pct_of_backtest():
    """0.36/0.60 = 0.60 → below 0.75 watch threshold but above 0.50 flag."""
    decision = EdgeDecayMonitor().evaluate(_inp(realized_sharpe_30=0.36))
    assert decision.level == "WATCH"


def test_returns_decay_flag_at_40pct_of_backtest():
    """0.24/0.60 = 0.40 → below 0.50 flag threshold."""
    decision = EdgeDecayMonitor().evaluate(_inp(realized_sharpe_30=0.24))
    assert decision.level == "DECAY_FLAG"


def test_auto_disable_requires_60_days_in_decay_and_negative_long_sharpe():
    """All three: 60+ days decay AND long_sharpe<0 AND ratio_30 < 0.30."""
    decision = EdgeDecayMonitor().evaluate(
        _inp(
            realized_sharpe_30=0.10,  # ratio 0.167 < 0.30
            realized_sharpe_100=-0.20,  # < 0
            first_decay_flag_at=_now() - timedelta(days=70),
        )
    )
    assert decision.level == "AUTO_DISABLE"


def test_auto_disable_does_not_fire_until_min_days():
    """Even if all sharpes are bad, < 60 days in decay yields DECAY_FLAG."""
    decision = EdgeDecayMonitor().evaluate(
        _inp(
            realized_sharpe_30=0.10,
            realized_sharpe_100=-0.20,
            first_decay_flag_at=_now() - timedelta(days=20),  # < 60
        )
    )
    assert decision.level != "AUTO_DISABLE"
    assert decision.level == "DECAY_FLAG"


def test_returns_ok_with_reason_when_no_backtest_baseline():
    decision = EdgeDecayMonitor().evaluate(_inp(backtest_sharpe=None))
    assert decision.level == "OK"
    assert "no_backtest_baseline" in decision.reasons


def test_returns_ok_when_insufficient_realized_data():
    decision = EdgeDecayMonitor().evaluate(_inp(realized_sharpe_30=None))
    assert decision.level == "OK"
    assert "insufficient_realized_data" in decision.reasons


def test_days_in_decay_calculated_from_first_flag():
    decision = EdgeDecayMonitor().evaluate(
        _inp(first_decay_flag_at=_now() - timedelta(days=42))
    )
    assert decision.days_in_decay == 42


def test_decay_flag_reason_includes_ratio():
    decision = EdgeDecayMonitor().evaluate(_inp(realized_sharpe_30=0.10))
    assert decision.level == "DECAY_FLAG"
    assert any("ratio" in r for r in decision.reasons)


def test_policy_thresholds_are_respected():
    """Tightening watch threshold to 0.95 catches a 0.92-ratio strategy."""
    p = EdgeDecayPolicy(watch_sharpe_ratio=0.95)
    # baseline _inp has ratio 0.55/0.60 = 0.917
    decision = EdgeDecayMonitor(p).evaluate(_inp())
    assert decision.level == "WATCH"
