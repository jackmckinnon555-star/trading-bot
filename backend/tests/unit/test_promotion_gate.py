"""PromotionGate unit tests.

Pivot plan §P.11.41 step 4 acceptance:
> Refuses promotion when paper data missing; integrates with `lifespan.py`
> registration
"""
from __future__ import annotations
from datetime import datetime, timedelta, timezone

from app.modules.strategies.promotion_gate import (
    PromotionGate,
    PromotionPolicy,
    StrategyPromotionInputs,
)


def _now() -> datetime:
    return datetime(2026, 4, 27, 12, 0, tzinfo=timezone.utc)


def _inp(**overrides) -> StrategyPromotionInputs:
    base = dict(
        strategy_id="MOMENTUM_V2",
        paper_start_date=_now() - timedelta(days=35),  # > 30d
        paper_trades_count=50,  # > 30
        realized_sharpe=0.40,  # paper-realized, PER TRADE (display only)
        # P.91 Batch 4 review R3 — criterion 4 compares ANNUALIZED to
        # ANNUALIZED. The per-trade figure above and the annualized backtest
        # below are different units, so the gate reads this field instead.
        realized_sharpe_annualized=0.40,  # 0.40/0.60 = 0.67 > 0.5 ratio
        realized_slippage_bps_p50=8.0,
        backtest_sharpe=0.60,  # annualized net (harness sharpe_net_annualized)
        backtest_slippage_bps_estimate=8.0,  # 8/8 = 1.0 ≤ 1.25 ratio
        breaker_fires_in_window=0,
        now=_now(),
    )
    base.update(overrides)
    return StrategyPromotionInputs(**base)


# ────────────────────────── happy path ──────────────────────────


def test_allows_promotion_when_all_criteria_pass():
    gate = PromotionGate()
    decision = gate.can_promote(_inp())
    assert decision.allowed is True
    assert decision.reasons == []
    assert decision.paper_days == 35
    assert decision.paper_trades == 50


# ────────────────────────── individual gates ──────────────────────────


def test_refuses_when_no_paper_start_date():
    gate = PromotionGate()
    decision = gate.can_promote(_inp(paper_start_date=None))
    assert decision.allowed is False
    assert "no_paper_start_date" in decision.reasons


def test_refuses_when_paper_days_below_minimum():
    gate = PromotionGate()
    decision = gate.can_promote(
        _inp(paper_start_date=_now() - timedelta(days=10))
    )
    assert decision.allowed is False
    assert any("insufficient_paper_days" in r for r in decision.reasons)


def test_refuses_when_paper_trades_below_minimum():
    gate = PromotionGate()
    decision = gate.can_promote(_inp(paper_trades_count=5))
    assert decision.allowed is False
    assert any("insufficient_paper_trades" in r for r in decision.reasons)


def test_refuses_when_no_backtest_recorded():
    gate = PromotionGate()
    decision = gate.can_promote(_inp(backtest_sharpe=None))
    assert decision.allowed is False
    assert "no_backtest_sharpe_recorded" in decision.reasons


def test_refuses_when_backtest_sharpe_below_cost_net_floor():
    gate = PromotionGate(
        PromotionPolicy(min_backtest_sharpe_net_of_costs=0.5)
    )
    decision = gate.can_promote(_inp(backtest_sharpe=0.3))
    assert decision.allowed is False
    assert any("backtest_sharpe_below_floor" in r for r in decision.reasons)


def test_refuses_when_realized_sharpe_below_50pct_of_backtest():
    gate = PromotionGate()
    # backtest 0.60, realized ANNUALIZED 0.20 → ratio 0.33 < 0.5
    # (P.91 Batch 4 review R3 — criterion 4 reads the annualized field.)
    decision = gate.can_promote(_inp(realized_sharpe=0.20, realized_sharpe_annualized=0.20))
    assert decision.allowed is False
    assert any("realized_sharpe_below_ratio" in r for r in decision.reasons)


def test_refuses_when_realized_sharpe_missing():
    gate = PromotionGate()
    decision = gate.can_promote(_inp(realized_sharpe=None, realized_sharpe_annualized=None))
    assert decision.allowed is False
    assert "no_realized_sharpe_yet" in decision.reasons


def test_refuses_when_realized_sharpe_not_yet_annualizable():
    """P.91 Batch 4 review R3 — a per-trade Sharpe exists but too few trading
    DAYS to build the annualized series the backtest side uses. The gate says
    so rather than comparing per-trade against annualized (which it used to
    do, deflating every ratio by ~sqrt(trades/year) and making criterion 4
    unsatisfiable for any normal-cadence strategy)."""
    gate = PromotionGate()
    decision = gate.can_promote(_inp(realized_sharpe=0.40, realized_sharpe_annualized=None))
    assert decision.allowed is False
    assert "realized_sharpe_not_annualizable_yet" in decision.reasons
    assert not any("realized_sharpe_below_ratio" in r for r in decision.reasons)


def test_refuses_when_slippage_blew_out():
    gate = PromotionGate()
    # backtest est 8 bps, realized 15 bps → ratio 1.875 > 1.25
    decision = gate.can_promote(_inp(realized_slippage_bps_p50=15.0))
    assert decision.allowed is False
    assert any("realized_slippage_above_ratio" in r for r in decision.reasons)


def test_refuses_when_breaker_fired():
    gate = PromotionGate()
    decision = gate.can_promote(_inp(breaker_fires_in_window=1))
    assert decision.allowed is False
    assert any("breaker_fires_in_window" in r for r in decision.reasons)


# ────────────────────────── compound failure ──────────────────────────


def test_collects_all_reasons_for_multi_failure():
    """If multiple criteria fail simultaneously, the decision lists every
    violated rule — operator sees the full picture, not just the first."""
    gate = PromotionGate()
    decision = gate.can_promote(
        _inp(
            paper_start_date=_now() - timedelta(days=5),
            paper_trades_count=2,
            realized_sharpe=0.05,
            realized_sharpe_annualized=0.05,
        )
    )
    assert decision.allowed is False
    assert len(decision.reasons) >= 3


# ────────────────────────── policy customization ──────────────────────────


def test_policy_thresholds_are_respected():
    """Tightening the ratio threshold tightens the gate."""
    base_inp = _inp(realized_sharpe=0.35, backtest_sharpe=0.60)
    # Default ratio 0.5 → 0.35/0.60 = 0.583 → passes
    assert PromotionGate().can_promote(base_inp).allowed is True
    # Stricter ratio 0.7 → 0.583 fails
    decision = PromotionGate(
        PromotionPolicy(realized_sharpe_min_ratio_to_backtest=0.7)
    ).can_promote(base_inp)
    assert decision.allowed is False


def test_policy_can_disable_breaker_check():
    """Some operators want to evaluate after a breaker fire — make this opt-in."""
    inp = _inp(breaker_fires_in_window=1)
    assert PromotionGate(PromotionPolicy(no_breaker_fires=False)).can_promote(
        inp
    ).allowed is True


# ──────────────── P.53 — PAPER bypass (validation arena) ────────────────


def test_paper_mode_bypasses_gate():
    """PAPER commits no real capital and IS the validation phase the
    gate's criteria measure — requiring 30 paper-days before allowing
    paper trading was an unbootstrappable cycle."""
    gate = PromotionGate(PromotionPolicy())
    decision = gate.can_promote(
        StrategyPromotionInputs(
            strategy_id="MOMENTUM_V2",
            paper_start_date=None,
            paper_trades_count=0,
            realized_sharpe=None,
            realized_slippage_bps_p50=None,
            backtest_sharpe=None,
            backtest_slippage_bps_estimate=None,
            mode="PAPER",
        )
    )
    assert decision.allowed is True
    assert decision.reasons == ["mode_paper_bypass"]


def test_live_mode_with_zeroed_inputs_still_refused():
    """REGRESSION PIN: the paper bypass must not weaken LIVE — zeroed
    track-record inputs keep the strategy blocked with real capital."""
    gate = PromotionGate(PromotionPolicy())
    decision = gate.can_promote(
        StrategyPromotionInputs(
            strategy_id="MOMENTUM_V2",
            paper_start_date=None,
            paper_trades_count=0,
            realized_sharpe=None,
            realized_slippage_bps_p50=None,
            backtest_sharpe=None,
            backtest_slippage_bps_estimate=None,
            mode="LIVE",
        )
    )
    assert decision.allowed is False
    assert "mode_paper_bypass" not in decision.reasons


def test_paper_bypass_can_be_disabled_by_policy():
    gate = PromotionGate(PromotionPolicy(bypass_in_paper=False))
    decision = gate.can_promote(
        StrategyPromotionInputs(
            strategy_id="MOMENTUM_V2",
            paper_start_date=None,
            paper_trades_count=0,
            realized_sharpe=None,
            realized_slippage_bps_p50=None,
            backtest_sharpe=None,
            backtest_slippage_bps_estimate=None,
            mode="PAPER",
        )
    )
    assert decision.allowed is False
