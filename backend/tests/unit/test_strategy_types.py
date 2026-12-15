"""Unit tests for the Strategy plugin contract (types only, no orchestrator)."""
from __future__ import annotations
from datetime import datetime, timezone

import pytest

from app.modules.strategies.base import (
    BracketSpec,
    PlatformCtx,
    SizeHint,
    Strategy,
    StrategyBase,
    TradeProposal,
)


def test_size_hint_validates_exactly_one_field():
    # Valid: exactly one field set.
    SizeHint(fraction_equity=0.005)
    SizeHint(target_dollars=1_000.0)
    SizeHint(fixed_qty=10)

    with pytest.raises(ValueError):
        SizeHint(fraction_equity=0.005, target_dollars=1_000)
    with pytest.raises(ValueError):
        SizeHint()


def test_size_hint_constructors():
    h1 = SizeHint.by_equity_pct(0.01)
    assert h1.fraction_equity == 0.01

    h2 = SizeHint.by_dollars(2_500)
    assert h2.target_dollars == 2_500

    h3 = SizeHint.fixed(50)
    assert h3.fixed_qty == 50


def test_trade_proposal_validates_confidence_range():
    bracket = BracketSpec(
        entry_price=100.0, atr_stop_mult=2.0, atr_target_mult=4.0,
    )
    with pytest.raises(ValueError):
        TradeProposal(
            strategy_id="X",
            tenant_id="default",
            symbol="AAPL",
            side="BUY",
            size_hint=SizeHint.by_equity_pct(0.005),
            bracket=bracket,
            rationale="test",
            confidence=1.5,  # out of range
        )


def test_trade_proposal_validates_side():
    bracket = BracketSpec(entry_price=100.0, atr_stop_mult=2.0, atr_target_mult=4.0)
    with pytest.raises(ValueError):
        TradeProposal(
            strategy_id="X",
            tenant_id="default",
            symbol="AAPL",
            side="HOLD",  # invalid
            size_hint=SizeHint.by_equity_pct(0.005),
            bracket=bracket,
            rationale="test",
            confidence=0.5,
        )


def test_bracket_has_absolute_levels():
    b1 = BracketSpec(entry_price=100, atr_stop_mult=2.0, atr_target_mult=4.0)
    assert not b1.has_absolute_levels()
    b2 = BracketSpec(entry_price=100, stop_price=98, target_price=104)
    assert b2.has_absolute_levels()


def test_strategy_base_default_health_keys():
    class Stub(StrategyBase):
        id = "STUB"

    s = Stub()
    h = s.health()
    for k in ("id", "last_emit_at", "n_emitted", "n_open", "errors_24h"):
        assert k in h


def test_strategy_base_satisfies_protocol():
    """StrategyBase is a runtime-checkable Protocol implementer."""
    class Concrete(StrategyBase):
        id = "C"

    assert isinstance(Concrete(), Strategy)


def test_platform_ctx_has_capability_checks():
    ctx = PlatformCtx(
        tenant_id="default",
        now=datetime.now(timezone.utc),
        equity=100_000.0,
        open_positions={},
        regime=None,
        market_data=None,
        anthropic=None,
        finnhub=None,
    )
    assert ctx.has("alpaca") is False
    assert ctx.has("anthropic") is False
    assert ctx.has("finnhub") is False
    assert ctx.has("edgar") is False
    assert ctx.has("nonexistent") is False
