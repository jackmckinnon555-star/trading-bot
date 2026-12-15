"""P.91 Batch 4 — `register_all_strategies(..., promotion_inputs=)`.

  * LIVE registers EVERY scored strategy DISABLED regardless of the gate
    verdict ("connect only — enable nothing" day 1), with
    `LIVE_OPERATOR_ENABLE_REQUIRED` FIRST in `report.disabled[sid]` and the
    gate's own reasons appended when it fails (so the UI can still say
    whether the paper-consistency gate would allow it)
  * a gate-ALLOWED strategy (real inputs clearing 30d/30 trades/etc.) is
    STILL disabled in LIVE — only the operator-enable marker, no reasons
  * `promotion_inputs=None` → the historical null inputs (LIVE refusal)
  * DEMO / PAPER are unaffected by real inputs (their bypass enables)
  * the structural disables (options / shorting) still win first
  * HELLO_WORLD + MOMENTUM_DEMO stay always-enabled
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.modules.risk.live_ceilings import LiveCeilingConfig
from app.modules.strategies.promotion_gate import StrategyPromotionInputs
from app.modules.strategies.registry import (
    LIVE_OPERATOR_ENABLE_REQUIRED,
    OPTIONS_ROUTING_UNAVAILABLE,
    REQUIRES_SHORTING_LIVE_LONG_ONLY,
    _build_suite,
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


def _passing_inputs(sid: str, mode: str = "LIVE") -> StrategyPromotionInputs:
    """Clears every PromotionPolicy default: 45 paper days, 40 trades,
    realized 0.6 vs backtest 0.8 (ratio 0.75 ≥ 0.5), backtest ≥ 0.5,
    slippage 4 vs 5 (ratio 0.8 ≤ 1.25), no breaker fires."""
    return StrategyPromotionInputs(
        strategy_id=sid,
        paper_start_date=datetime.now(UTC) - timedelta(days=45),
        paper_trades_count=40,
        realized_sharpe=0.6,
        # P.91 Batch 4 review R3 — criterion 4 compares ANNUALIZED to
        # ANNUALIZED (the per-trade figure above is display-only).
        realized_sharpe_annualized=0.6,
        realized_slippage_bps_p50=4.0,
        backtest_sharpe=0.8,
        backtest_slippage_bps_estimate=5.0,
        breaker_fires_in_window=0,
        mode=mode,
    )


def _failing_inputs(sid: str, mode: str = "LIVE") -> StrategyPromotionInputs:
    return StrategyPromotionInputs(
        strategy_id=sid, paper_start_date=None, paper_trades_count=0,
        realized_sharpe=None, realized_slippage_bps_p50=None,
        backtest_sharpe=None, backtest_slippage_bps_estimate=None,
        breaker_fires_in_window=0, mode=mode,
    )


def _scored_ids(mode: str) -> list[str]:
    """Scored strategies the promotion machinery can actually arm.

    P.98 E — DELIBERATE UPDATE: `baseline_only` joins the structural
    exclusions beside options-routing and LIVE-shorting. ORB_SIP is
    registered in every mode but never ENABLED in the primary (its $10k
    validation book is deliberately its only evidence path), so it is not a
    candidate for the promotion gates these tests exercise. The exclusion is
    pinned by `test_baseline_only_probe_is_structurally_disabled` below.
    """
    return [
        s.id for s in _build_suite(_settings(mode))
        if s.id not in {"HELLO_WORLD", "MOMENTUM_DEMO"}
        and not getattr(s, "requires_options_routing", False)
        and not getattr(s, "baseline_only", False)
        and not (mode == "LIVE" and getattr(s, "requires_shorting", False))
    ]


@pytest.mark.parametrize("mode", ["DEMO", "PAPER", "LIVE"])
def test_baseline_only_probe_is_structurally_disabled(mode):
    """P.98 E — ORB_SIP registers in every mode and is NEVER enabled in the
    primary orchestrator: it must not reach the real paper or live book."""
    from app.modules.strategies.orchestrator import BASELINE_ONLY_PROBE

    orch = _StubOrchestrator()
    kw = {"live_ceiling_config": LiveCeilingConfig()} if mode == "LIVE" else {}
    report = register_all_strategies(orch, settings=_settings(mode), **kw)
    assert "ORB_SIP" in report.registered
    assert "ORB_SIP" not in report.enabled
    assert report.disabled["ORB_SIP"] == [BASELINE_ONLY_PROBE]
    assert orch.slots["ORB_SIP"].enabled is False


def test_live_null_inputs_disable_everything_with_marker_first():
    orch = _StubOrchestrator()
    report = register_all_strategies(
        orch, settings=_settings("LIVE"), live_ceiling_config=LiveCeilingConfig(),
    )
    for sid in _scored_ids("LIVE"):
        assert sid in report.registered
        assert sid not in report.enabled
        reasons = report.disabled[sid]
        assert reasons[0] == LIVE_OPERATOR_ENABLE_REQUIRED
        assert len(reasons) > 1  # the null-input gate reasons follow
        assert "no_paper_start_date" in reasons
        assert orch.disabled[sid] == LIVE_OPERATOR_ENABLE_REQUIRED
        assert orch.slots[sid].enabled is False
    # the always-on pair are unaffected
    assert "HELLO_WORLD" in report.enabled
    # structural disables win first, untouched by the marker
    assert report.disabled["EARNINGS_SHORT_VOL"] == [OPTIONS_ROUTING_UNAVAILABLE]
    assert report.disabled["PAIRS_STAT_ARB"] == [REQUIRES_SHORTING_LIVE_LONG_ONLY]


def test_live_gate_allowed_is_still_disabled_but_carries_no_gate_reasons():
    """The verdict is RECORDED, never ENABLES: a passing strategy shows only
    the operator-enable marker (the UI reads "gate would allow — enable in
    the readiness panel")."""
    orch = _StubOrchestrator()
    ids = _scored_ids("LIVE")
    passing, failing = ids[0], ids[1]
    inputs = {passing: _passing_inputs(passing), failing: _failing_inputs(failing)}
    report = register_all_strategies(
        orch, settings=_settings("LIVE"), live_ceiling_config=LiveCeilingConfig(),
        promotion_inputs=inputs,
    )
    assert report.disabled[passing] == [LIVE_OPERATOR_ENABLE_REQUIRED]
    assert passing not in report.enabled
    assert orch.slots[passing].enabled is False
    assert report.disabled[failing][0] == LIVE_OPERATOR_ENABLE_REQUIRED
    assert "no_paper_start_date" in report.disabled[failing]
    # a strategy with NO entry in the dict falls back to the nulls
    other = ids[2]
    assert report.disabled[other][0] == LIVE_OPERATOR_ENABLE_REQUIRED
    assert "no_paper_start_date" in report.disabled[other]


@pytest.mark.parametrize("mode", ["DEMO", "PAPER"])
def test_demo_paper_bypass_unaffected_by_real_inputs(mode):
    """Real inputs (even failing ones) never disable a strategy under the
    DEMO/PAPER bypass, and the LIVE marker never appears there."""
    orch = _StubOrchestrator()
    ids = _scored_ids(mode)
    inputs = {sid: _failing_inputs(sid, mode=mode) for sid in ids}
    report = register_all_strategies(
        orch, settings=_settings(mode), promotion_inputs=inputs,
    )
    for sid in ids:
        assert sid in report.enabled, sid
        assert sid not in report.disabled
    assert LIVE_OPERATOR_ENABLE_REQUIRED not in {
        r for rs in report.disabled.values() for r in rs
    }


def test_promotion_inputs_kwarg_is_optional_and_a_dict():
    orch = _StubOrchestrator()
    r1 = register_all_strategies(orch, settings=_settings("PAPER"))
    orch2 = _StubOrchestrator()
    r2 = register_all_strategies(orch2, settings=_settings("PAPER"), promotion_inputs={})
    assert r1.enabled == r2.enabled and r1.disabled == r2.disabled
