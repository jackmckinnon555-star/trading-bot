"""OptionsSizer — defined-risk credit spread sizing tests (P.D.1)."""
from __future__ import annotations
import pytest

from app.modules.risk.options_sizer import (
    OptionsSizer,
    OptionsSizerOutput,
    OptionsSpreadInputs,
)


def _inp(**overrides) -> OptionsSpreadInputs:
    base = dict(
        underlying="AAPL",
        spread_kind="call_credit",
        strike_width=5.0,
        net_credit=1.40,
        equity=100_000.0,
        risk_per_trade_pct=0.005,
        multiplier=100,
        n_legs=2,
    )
    base.update(overrides)
    return OptionsSpreadInputs(**base)


# ─────────────────────────── happy path ───────────────────────────


def test_sizes_one_contract_at_baseline():
    """Default inputs: max_loss = (5.0 - 1.40) × 100 = $360.
    Risk budget = 0.5% × $100k = $500. floor($500 / $360) = 1 contract."""
    out = OptionsSizer().size(_inp())
    assert out is not None
    assert out.contracts == 1
    assert out.max_loss_per_spread == pytest.approx(360.0, abs=0.01)
    assert out.max_loss_dollars == pytest.approx(360.0, abs=0.01)
    assert out.net_credit_dollars == pytest.approx(140.0, abs=0.01)


def test_higher_equity_sizes_more_contracts():
    out = OptionsSizer().size(_inp(equity=1_000_000.0))
    # $1M × 0.005 = $5000 / $360 = 13 contracts
    assert out is not None
    assert out.contracts == 13


def test_wider_spread_keeps_dollar_risk_bounded_by_budget():
    """At fixed equity, max_loss_dollars is bounded by the budget. Wider
    spreads with same ratio mean fewer contracts (and at small budgets,
    may not fit at all → None, which is correct conservative behavior)."""
    s = OptionsSizer()
    # At $1M equity ($5k budget), both widths fit.
    out_5 = s.size(
        _inp(strike_width=5.0, net_credit=1.40, equity=1_000_000.0)
    )
    out_10 = s.size(
        _inp(strike_width=10.0, net_credit=2.80, equity=1_000_000.0)
    )
    assert out_5 is not None and out_10 is not None
    # Both should fit within the $5k budget.
    assert out_5.max_loss_dollars <= 5_000.0 + 0.01
    assert out_10.max_loss_dollars <= 5_000.0 + 0.01


# ─────────────────────────── reject paths ───────────────────────────


def test_rejects_when_credit_below_min_ratio():
    """Default min ratio is 0.10 — credit < 0.10 × width is too thin."""
    out = OptionsSizer().size(_inp(strike_width=5.0, net_credit=0.30))  # 0.06
    assert out is None


def test_rejects_when_credit_above_max_ratio():
    """Default max ratio is 0.55 — credit > 0.55 × width is suspicious."""
    out = OptionsSizer().size(_inp(strike_width=5.0, net_credit=3.00))  # 0.60
    assert out is None


def test_rejects_negative_or_zero_credit():
    assert OptionsSizer().size(_inp(net_credit=0.0)) is None
    assert OptionsSizer().size(_inp(net_credit=-0.5)) is None


def test_rejects_zero_or_negative_width():
    assert OptionsSizer().size(_inp(strike_width=0.0)) is None
    assert OptionsSizer().size(_inp(strike_width=-1.0)) is None


def test_rejects_when_budget_too_small_for_one_contract():
    """At $5k equity × 0.5% = $25 budget, max_loss_per_spread $360 →
    contracts < 1 → None."""
    out = OptionsSizer().size(_inp(equity=5_000.0))
    assert out is None


# ─────────────────────────── commissions / cost gate ───────────────────────────


def test_expected_commissions_round_trip():
    s = OptionsSizer()
    # 1 contract × 2 legs × $0.65 × 2 (round trip) = $2.60
    assert s.expected_commissions(contracts=1, n_legs=2) == pytest.approx(2.60)


def test_edge_clears_costs_passes_when_credit_3x_commission():
    s = OptionsSizer()
    out = OptionsSizerOutput(
        contracts=10,
        max_loss_dollars=3600.0,
        net_credit_dollars=140.0,
        max_loss_per_spread=360.0,
        rationale="",
    )
    # 10 contracts × 2 legs × $0.65 × 2 = $26 commissions.
    # Credit $140 >= 3 × $26 = $78 → passes.
    assert s.edge_clears_costs(output=out, n_legs=2) is True


def test_edge_clears_costs_fails_when_credit_too_thin():
    s = OptionsSizer()
    out = OptionsSizerOutput(
        contracts=10,
        max_loss_dollars=3600.0,
        net_credit_dollars=70.0,  # below 3x commission
        max_loss_per_spread=360.0,
        rationale="",
    )
    assert s.edge_clears_costs(output=out, n_legs=2) is False


# ─────────────────────────── policy customization ───────────────────────────


def test_min_credit_ratio_threshold_can_be_relaxed():
    s_default = OptionsSizer()
    s_relaxed = OptionsSizer(min_credit_to_width_ratio=0.05)
    inp = _inp(strike_width=5.0, net_credit=0.40)  # 0.08 ratio
    assert s_default.size(inp) is None
    assert s_relaxed.size(inp) is not None


def test_max_credit_ratio_threshold_can_be_tightened():
    s_default = OptionsSizer()
    s_tight = OptionsSizer(max_credit_to_width_ratio=0.20)
    inp = _inp(strike_width=5.0, net_credit=1.40)  # 0.28 ratio
    assert s_default.size(inp) is not None
    assert s_tight.size(inp) is None


# ─────────────────────────── rationale ───────────────────────────


def test_rationale_includes_key_numbers():
    out = OptionsSizer().size(_inp())
    assert out is not None
    r = out.rationale
    assert "AAPL" in r
    assert "call_credit" in r
    assert "$5.00" in r
    assert "$1.40" in r
    assert "max_loss" in r
