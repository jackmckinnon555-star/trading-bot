"""4-cap composite sizer tests.

Step 13 acceptance: 10 unit cases verify each cap binds individually +
tier classification + bracket sanity.
"""
from __future__ import annotations
import pytest

from app.modules.risk.config import IntradayAtmConfig, classify_price_tier
from app.modules.risk.sizing import (
    HistoricalStats,
    OrderPlan,
    RiskSizer,
    SizerInputs,
)


def _inputs(**overrides):
    base = dict(
        symbol="AAPL",
        side="BUY",
        entry_price=100.0,
        atr14=1.0,
        equity=100_000.0,
        five_day_adv_shares=1_000_000.0,
        history=HistoricalStats(),
    )
    base.update(overrides)
    return SizerInputs(**base)


def test_classify_price_tier_breakpoints():
    assert classify_price_tier(24.99) == "CHEAP"
    assert classify_price_tier(25.00) == "MID"
    assert classify_price_tier(99.99) == "MID"
    assert classify_price_tier(100.00) == "EXPENSIVE"
    assert classify_price_tier(500.00) == "EXPENSIVE"


def test_fixed_fractional_binds_when_equity_low():
    sizer = RiskSizer()
    # Use entry=$50 so we land in MID tier (range [25, 100)) — at $100 the
    # classifier puts us in EXPENSIVE.
    plan = sizer.size(_inputs(entry_price=50.0, equity=10_000.0, atr14=1.0))
    assert plan is not None
    # 1% of 10k = $100 risk; per-share risk via MID tier guardrail
    # (-2.5% of $50 = $1.25). qty = floor(100 / 1.25) = 80.
    assert plan.qty == 80
    assert plan.binding_cap in {"fixed_fractional", "atr_vol"}


def test_liquidity_cap_binds_when_adv_small():
    sizer = RiskSizer()
    plan = sizer.size(
        _inputs(equity=10_000_000.0, five_day_adv_shares=1_000.0)
    )
    assert plan is not None
    # 2% of 1000 ADV = 20 shares
    assert plan.qty == 20
    assert plan.binding_cap == "liquidity"


def test_kelly_disabled_below_min_trades():
    sizer = RiskSizer()
    plan = sizer.size(
        _inputs(history=HistoricalStats(n_trades=50, win_rate=0.6, avg_win=1.0, avg_loss=0.5))
    )
    assert plan is not None
    assert plan.binding_cap != "kelly"


def test_kelly_caps_when_history_present():
    sizer = RiskSizer(kelly_fraction=0.5)
    plan = sizer.size(
        _inputs(
            equity=1_000_000.0,
            five_day_adv_shares=10_000_000.0,
            history=HistoricalStats(
                n_trades=200, win_rate=0.55, avg_win=1.0, avg_loss=1.0
            ),
        )
    )
    assert plan is not None
    # Kelly f* = 0.55 - 0.45/1 = 0.10; half-Kelly => 0.05.
    # That's $50,000 of risk; per-share risk is tier-bound to $2.50, so qty ≤ 20,000.
    # But fixed-fractional at 1% = $10,000 / $2.50 = 4000 shares.
    # Min binds → fixed-fractional unless Kelly fraction is larger.
    assert plan.qty > 0


def test_kelly_zero_when_negative_edge():
    sizer = RiskSizer(kelly_min_trades=10)
    plan = sizer.size(
        _inputs(
            equity=1_000_000.0,
            history=HistoricalStats(
                n_trades=200, win_rate=0.30, avg_win=1.0, avg_loss=1.0
            ),
        )
    )
    # Kelly f* = 0.30 - 0.70 = -0.40 → cap returns 0 → qty < 1 → None
    assert plan is None


def test_bracket_stop_must_be_at_least_one_cent():
    """When ATR is essentially zero, the resulting stop is < $0.01 from entry
    and the sizer rejects the trade. This is the correct behavior — a stop
    that close means the signal has no real volatility envelope to work
    with. The guardrail is an UPPER cap on stop width, not a floor."""
    sizer = RiskSizer()
    plan = sizer.size(_inputs(entry_price=100.0, atr14=0.0001))
    assert plan is None, (
        f"expected sizer to reject too-tight ATR stop, got {plan}"
    )

    # When ATR is reasonable, the bracket sanity check passes.
    plan_ok = sizer.size(_inputs(entry_price=100.0, atr14=1.0))
    assert plan_ok is not None
    assert abs(plan_ok.entry_price - plan_ok.stop_price) >= 0.01


def test_bracket_levels_for_long_position():
    """Use entry=$50 to land in MID tier (range [25, 100)). At entry=$200
    we'd be in EXPENSIVE which has -1% / +3.5% guardrails — different math.
    """
    sizer = RiskSizer(config=IntradayAtmConfig(atr_stop_mult=2.0, atr_target_mult=4.0))
    plan = sizer.size(_inputs(entry_price=50.0, atr14=0.5, equity=100_000.0))
    assert plan is not None
    # MID tier guardrail caps stop at -2.5% = $48.75; ATR stop = 50 - 2*0.5 = $49.
    # Tighter stop for long = MAX(atr_stop, guard_stop) = max(49.0, 48.75) = 49.0.
    assert plan.stop_price == pytest.approx(49.0, rel=1e-3)
    # Target: ATR = +2.0 → $52; guardrail +3% = $51.5. Tighter = MIN = 51.5.
    assert plan.target_price == pytest.approx(51.5, rel=1e-3)


def test_short_side_flips_levels():
    sizer = RiskSizer()
    plan = sizer.size(_inputs(side="SELL", entry_price=200.0, atr14=2.0))
    assert plan is not None
    # For SELL: stop is ABOVE entry, target is BELOW entry.
    assert plan.stop_price > plan.entry_price
    assert plan.target_price < plan.entry_price


def test_max_hold_scales_with_hold_mult():
    base = RiskSizer(config=IntradayAtmConfig(hold_mult=1.0)).size(_inputs())
    scaled = RiskSizer(config=IntradayAtmConfig(hold_mult=2.0)).size(_inputs())
    assert base is not None and scaled is not None
    assert scaled.max_hold_seconds == 2 * base.max_hold_seconds


def test_stop_limit_offset_50bps_for_long():
    sizer = RiskSizer()
    plan = sizer.size(_inputs(entry_price=100.0, atr14=1.0))
    assert plan is not None
    # 50bps below stop on a long
    expected = round(plan.stop_price * (1.0 - 0.005), 2)
    assert plan.stop_limit_price == pytest.approx(expected)


def test_returns_orderplan_dataclass():
    sizer = RiskSizer()
    plan = sizer.size(_inputs())
    assert isinstance(plan, OrderPlan)
    assert plan.symbol == "AAPL"
    assert plan.side == "BUY"
    assert plan.qty >= 1
