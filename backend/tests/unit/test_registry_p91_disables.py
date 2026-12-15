"""P.91 Batch 3 — the two STRUCTURAL registration disables.

  * `requires_options_routing` (EARNINGS_SHORT_VOL) → disabled in EVERY mode
    with reason `options_routing_unavailable` (no options execution path;
    its proposal would reach the equity path as a naked short)
  * `requires_shorting` (PAIRS_STAT_ARB) → disabled in LIVE ONLY while the
    shared LiveCeilingConfig has `allow_shorts=False`; a config with
    allow_shorts=True re-admits it to the normal PromotionGate flow; a
    MISSING config → long-only (fail toward safety); PAPER/DEMO unaffected
  * the class attributes are declared where the design lives
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.modules.risk.live_ceilings import LiveCeilingConfig
from app.modules.strategies.earnings_short_vol import EarningsShortVolStrategy
from app.modules.strategies.pairs_stat_arb import PairsStatArbStrategy
from app.modules.strategies.registry import (
    OPTIONS_ROUTING_UNAVAILABLE,
    REQUIRES_SHORTING_LIVE_LONG_ONLY,
    register_all_strategies,
)


class _StubOrchestrator:
    def __init__(self) -> None:
        self.slots: dict[str, SimpleNamespace] = {}
        self.disabled: dict[str, str] = {}

    def register(self, strategy) -> None:
        self.slots[strategy.id] = SimpleNamespace(strategy=strategy, enabled=True)

    def disable(self, strategy_id: str, *, reason: str = "") -> None:
        self.disabled[strategy_id] = reason
        if strategy_id in self.slots:
            self.slots[strategy_id].enabled = False


def _settings(mode: str) -> SimpleNamespace:
    return SimpleNamespace(
        mode=mode, risk_per_trade_pct=0.5, tick_period_seconds=5.0,
        smart_sizer_enabled=False,
    )


def test_class_attributes_declare_the_structural_needs():
    assert EarningsShortVolStrategy.requires_options_routing is True
    assert EarningsShortVolStrategy.requires_shorting is False
    assert PairsStatArbStrategy.requires_shorting is True
    assert PairsStatArbStrategy.requires_options_routing is False
    # the base default is False for both (every other strategy)
    from app.modules.strategies.orb_breakout import ORBBreakoutStrategy

    assert ORBBreakoutStrategy.requires_shorting is False
    assert ORBBreakoutStrategy.requires_options_routing is False


@pytest.mark.parametrize("mode", ["DEMO", "PAPER", "LIVE"])
def test_options_strategy_disabled_in_every_mode(mode):
    orch = _StubOrchestrator()
    report = register_all_strategies(orch, settings=_settings(mode))
    assert "EARNINGS_SHORT_VOL" in report.registered   # still visible in the roster
    assert report.disabled["EARNINGS_SHORT_VOL"] == [OPTIONS_ROUTING_UNAVAILABLE]
    assert "EARNINGS_SHORT_VOL" not in report.enabled
    assert orch.disabled["EARNINGS_SHORT_VOL"] == OPTIONS_ROUTING_UNAVAILABLE
    assert orch.slots["EARNINGS_SHORT_VOL"].enabled is False


def test_pairs_disabled_in_live_when_long_only():
    orch = _StubOrchestrator()
    report = register_all_strategies(
        orch, settings=_settings("LIVE"), live_ceiling_config=LiveCeilingConfig(),
    )
    assert report.disabled["PAIRS_STAT_ARB"] == [REQUIRES_SHORTING_LIVE_LONG_ONLY]
    assert orch.disabled["PAIRS_STAT_ARB"] == REQUIRES_SHORTING_LIVE_LONG_ONLY


def test_pairs_disabled_in_live_when_config_missing():
    """No LiveCeilingConfig handed in → long-only (never loosens by omission)."""
    orch = _StubOrchestrator()
    report = register_all_strategies(orch, settings=_settings("LIVE"))
    assert report.disabled["PAIRS_STAT_ARB"] == [REQUIRES_SHORTING_LIVE_LONG_ONLY]


def test_pairs_readmitted_to_promotion_flow_when_operator_allows_shorts():
    orch = _StubOrchestrator()
    report = register_all_strategies(
        orch, settings=_settings("LIVE"),
        live_ceiling_config=LiveCeilingConfig(allow_shorts=True),
    )
    # Not the shorting reason any more — it falls through to the normal
    # PromotionGate (still disabled in LIVE with zeroed inputs, but for the
    # promotion reasons, i.e. the operator's decision was honoured).
    assert report.disabled["PAIRS_STAT_ARB"] != [REQUIRES_SHORTING_LIVE_LONG_ONLY]
    assert "PAIRS_STAT_ARB" in report.disabled
    assert not orch.disabled["PAIRS_STAT_ARB"].startswith("requires_shorting")


@pytest.mark.parametrize("mode", ["DEMO", "PAPER"])
def test_pairs_untouched_outside_live(mode):
    orch = _StubOrchestrator()
    report = register_all_strategies(
        orch, settings=_settings(mode), live_ceiling_config=LiveCeilingConfig(),
    )
    assert "PAIRS_STAT_ARB" in report.enabled
    assert "PAIRS_STAT_ARB" not in report.disabled
