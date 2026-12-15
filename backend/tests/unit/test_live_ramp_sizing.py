"""P.91 Batch 3 — the LiveRampAllocator finally SIZES something.

Before P.91 the 4-week ramp (0.25% → 0.50% → 0.75% → 1.00%) had ZERO sizing
consumers. Now, in LIVE:

  * `_handle_proposal` skips a strategy whose ramp has NOT started
    (`live_ramp_not_started`, audited) — 0% per-trade risk = no live orders;
    a MISSING allocator in LIVE is treated as not started (fail closed)
  * `_size_proposal` passes the ramp's current week cap into
    `SmartSizerInputs.base_risk_pct_override` (the SmartSizer's base risk
    for that call) and clamps the RiskSizer fallback's risk_pct to it
  * outside LIVE the ramp is ignored entirely (None → configured base)
  * `registry.build_sizer` clips the LIVE vol-target multiplier at
    `settings.live_vol_mult_clip_hi` (2.0), leaving PAPER/DEMO at 4.0
"""
from __future__ import annotations

from datetime import date, timedelta
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from app.modules.risk.cost_model import CostModel
from app.modules.risk.smart_sizer import SmartSizer, SmartSizerInputs
from app.modules.risk.sizing import RiskSizer
from app.modules.strategies.base import BracketSpec, PlatformCtx, SizeHint, TradeProposal
from app.modules.strategies.live_ramp import LiveRampAllocator
from app.modules.strategies.orchestrator import StrategyOrchestrator


def _md() -> Any:
    md = MagicMock()
    md.closes = MagicMock(return_value=[100, 101, 99, 102, 100, 101, 99, 100])
    md.atr = MagicMock(return_value=1.0)
    ring = MagicMock()
    ring.volumes = MagicMock(return_value=[10_000] * 400)
    md.rings = MagicMock()
    md.rings.get = MagicMock(return_value=ring)
    return md


class RecordingSmartSizer(SmartSizer):
    def __init__(self):
        super().__init__(cost_model=CostModel(), base_risk_per_trade_pct=0.01)
        object.__setattr__(self, "calls", [])

    def size(self, inputs):  # type: ignore[override]
        self.calls.append(inputs)  # type: ignore[attr-defined]
        return super().size(inputs)


def _orch(*, mode: str, sizer=None, ramp=None, sizing_flags=None) -> StrategyOrchestrator:
    executor = MagicMock()
    executor.mode = mode
    orch = StrategyOrchestrator(
        tenant_id="default", market_data=_md(), sizer=sizer or RecordingSmartSizer(),
        executor=executor, kill_switch=MagicMock(killed=False), broadcaster=None,
        audit_logger=None, anthropic=None, finnhub=None, edgar=None, db=None,
        regime_history=None, tick_seconds=5.0, rth_only=False,
        sizing_flags=sizing_flags,
    )
    orch.live_ramp = ramp
    return orch


def _proposal(sid="RSI2_REVERSION") -> TradeProposal:
    return TradeProposal(
        strategy_id=sid, tenant_id="default", symbol="AAPL", side="BUY",
        size_hint=SizeHint.by_equity_pct(0.02),
        bracket=BracketSpec(entry_price=100.0, atr_stop_mult=2.0, atr_target_mult=4.0,
                            max_hold_seconds=3600),
        rationale="t", confidence=0.6,
    )


def _ctx(md) -> PlatformCtx:
    return PlatformCtx(
        tenant_id="default", now=datetime.now(timezone.utc), equity=100_000.0,
        open_positions={}, regime="BULL", market_data=md, anthropic=None,
        finnhub=None, audit_logger=None, equity_history=[],
    )


# ───────────────────── _live_ramp_pct + the sizing override ─────────────────────


def test_live_ramp_pct_semantics():
    ramp = LiveRampAllocator()
    o = _orch(mode="LIVE", ramp=ramp)
    assert o._live_ramp_pct("RSI2_REVERSION") == 0.0          # never started
    ramp.start("RSI2_REVERSION")
    assert o._live_ramp_pct("RSI2_REVERSION") == pytest.approx(0.0025)  # week 1
    ramp.states["RSI2_REVERSION"].started_at = date.today() - timedelta(days=15)
    assert o._live_ramp_pct("RSI2_REVERSION") == pytest.approx(0.0075)  # week 3
    ramp.set_override("RSI2_REVERSION", 0.004)
    assert o._live_ramp_pct("RSI2_REVERSION") == pytest.approx(0.004)
    # outside LIVE the ramp is ignored → None
    assert _orch(mode="PAPER", ramp=ramp)._live_ramp_pct("RSI2_REVERSION") is None
    assert _orch(mode="DEMO", ramp=ramp)._live_ramp_pct("RSI2_REVERSION") is None
    # LIVE with NO allocator attached → 0.0 (fail closed: no live orders)
    assert _orch(mode="LIVE", ramp=None)._live_ramp_pct("X") == 0.0


@pytest.mark.asyncio
async def test_live_week_cap_becomes_smart_sizer_base_risk():
    ramp = LiveRampAllocator()
    ramp.start("RSI2_REVERSION")  # week 1 → 0.25%
    sz = RecordingSmartSizer()
    o = _orch(mode="LIVE", sizer=sz, ramp=ramp)
    plan = await o._size_proposal(_proposal(), _ctx(o.md))
    assert plan is not None
    inp: SmartSizerInputs = sz.calls[-1]
    assert inp.base_risk_pct_override == pytest.approx(0.0025)
    # and the sizer honoured it: effective base is the ramp cap, NOT the
    # configured 1% — a PAPER-mode sizing of the same proposal is larger.
    sz2 = RecordingSmartSizer()
    o2 = _orch(mode="PAPER", sizer=sz2, ramp=ramp)
    plan_paper = await o2._size_proposal(_proposal(), _ctx(o2.md))
    # P.98 A2 — DELIBERATE UPDATE. The override used to be None outside LIVE;
    # it is now always set, to min(designed SizeHint, LIVE ramp cap, sizer
    # base) — a CUT-ONLY base. The ramp is still ignored outside LIVE, which
    # is what this assertion guards: with a 2% SizeHint against a 1% sizer
    # base the result is the sizer's OWN base (a no-op for effective size),
    # NOT the ramp's 0.25%.
    assert sz2.calls[-1].base_risk_pct_override == pytest.approx(0.01)
    assert plan_paper is not None and plan_paper.qty > plan.qty


@pytest.mark.asyncio
async def test_risk_sizer_fallback_clamps_to_the_ramp_cap():
    # P.98 A1 — DELIBERATE UPDATE: the notional caps are switched OFF for this
    # comparison so it keeps measuring exactly what it always measured (the
    # ramp clamp) rather than the new PAPER position-value cap, which would
    # otherwise bind first (10% of $100k = $10k = 100sh at $100) and invert
    # the comparison. The caps get their own coverage in
    # tests/unit/test_p98_sizing_chain.py.
    no_caps = {"notional_caps_enabled": False}
    ramp = LiveRampAllocator()
    ramp.start("RSI2_REVERSION")  # 0.25%
    o = _orch(
        mode="LIVE", sizer=RiskSizer(risk_per_trade_pct=0.01), ramp=ramp,
        sizing_flags=no_caps,
    )
    plan_live = await o._size_proposal(_proposal(), _ctx(o.md))
    o2 = _orch(
        mode="PAPER", sizer=RiskSizer(risk_per_trade_pct=0.01), ramp=ramp,
        sizing_flags=no_caps,
    )
    plan_paper = await o2._size_proposal(_proposal(), _ctx(o2.md))
    assert plan_live is not None and plan_paper is not None
    # 2% proposal risk clamped to 0.25% in LIVE → materially smaller qty
    assert plan_live.qty < plan_paper.qty


def test_smart_sizer_base_override_math():
    sz = SmartSizer(cost_model=CostModel(), base_risk_per_trade_pct=0.01)
    from app.modules.risk.sizing import HistoricalStats

    def run(override):
        return sz.size(SmartSizerInputs(
            symbol="AAPL", side="BUY", entry_price=100.0, atr14=1.0, equity=100_000.0,
            five_day_adv_shares=1_000_000.0, history=HistoricalStats(),
            base_risk_pct_override=override,
        ))

    full = run(None)
    quarter = run(0.0025)
    assert full is not None and quarter is not None
    assert quarter.qty == pytest.approx(full.qty * 0.25, rel=0.05)
    assert run(0.0) is None  # a zero base sizes to nothing


# ───────────────────── the _handle_proposal ramp gate ─────────────────────


def _stub_self(*, mode: str, ramp_pct):
    skips: list[str] = []
    submits: list = []

    async def _build_ctx():
        return SimpleNamespace(open_positions={}, regime="BULL", market_data=None)

    async def _audit_skip(proposal, *, reason):
        skips.append(reason)

    async def _size_proposal(proposal, ctx):
        return SimpleNamespace(qty=1)

    async def _submit(*a, **kw):
        submits.append(a)
        return SimpleNamespace(trade_id=1)

    self = SimpleNamespace(
        emit_watchdog=None, tenant_id="default", _symbol_proposal_dedupe={},
        _pending_open_symbols=set(), _build_ctx=_build_ctx, _audit_skip=_audit_skip,
        _size_proposal=_size_proposal, _think=lambda *a, **kw: None,
        executor=SimpleNamespace(submit=_submit, trades=None, mode=mode),
        audit=None, live_ceiling_config=None,
        _live_ramp_pct=lambda sid: ramp_pct,
    )
    self._skips = skips
    self._submits = submits
    return self


def _slot():
    strat = SimpleNamespace(id="RSI2_REVERSION", requires_hitl=False)
    return SimpleNamespace(strategy=strat, open_trade_ids=set())


@pytest.mark.asyncio
async def test_live_ramp_not_started_skips_before_sizing():
    self = _stub_self(mode="LIVE", ramp_pct=0.0)
    await StrategyOrchestrator._handle_proposal(self, _slot(), _proposal())
    assert "live_ramp_not_started" in self._skips
    assert self._submits == []


@pytest.mark.asyncio
async def test_live_ramp_started_proceeds_to_submit():
    self = _stub_self(mode="LIVE", ramp_pct=0.0025)
    try:
        await StrategyOrchestrator._handle_proposal(self, _slot(), _proposal())
    except AttributeError:
        pass  # post-submit path touches stubs we deliberately omit
    assert "live_ramp_not_started" not in self._skips
    assert len(self._submits) == 1


@pytest.mark.asyncio
async def test_paper_ignores_the_ramp_gate():
    self = _stub_self(mode="PAPER", ramp_pct=None)  # _live_ramp_pct → None outside LIVE
    try:
        await StrategyOrchestrator._handle_proposal(self, _slot(), _proposal())
    except AttributeError:
        pass
    assert "live_ramp_not_started" not in self._skips
    assert len(self._submits) == 1


# ───────────────────── registry: LIVE vol-clip ─────────────────────


def test_build_sizer_clips_vol_mult_in_live_only():
    from app.modules.strategies.registry import build_sizer

    base = dict(
        smart_sizer_enabled=True, target_portfolio_vol_pct_daily=0.005,
        risk_per_trade_pct=0.01, smart_sizer_vol_mult_clip_lo=0.25,
        smart_sizer_vol_mult_clip_hi=4.0, smart_sizer_correlation_kill=0.85,
        smart_sizer_min_edge_to_cost_ratio=2.0, live_vol_mult_clip_hi=2.0,
    )
    live = build_sizer(SimpleNamespace(mode="LIVE", **base))
    paper = build_sizer(SimpleNamespace(mode="PAPER", **base))
    demo = build_sizer(SimpleNamespace(mode="DEMO", **base))
    assert live.vol_mult_clip_hi == 2.0
    assert paper.vol_mult_clip_hi == 4.0 and demo.vol_mult_clip_hi == 4.0
    # the LIVE clip never LOOSENS a tighter global clip
    tight = build_sizer(SimpleNamespace(mode="LIVE", **{**base, "smart_sizer_vol_mult_clip_hi": 1.5}))
    assert tight.vol_mult_clip_hi == 1.5
