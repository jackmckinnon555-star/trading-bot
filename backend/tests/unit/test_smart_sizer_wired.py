"""SmartSizer-wired orchestrator path tests.

Per pivot plan §P.12.1 T1.A acceptance:
> Manual smoke: `assert app.state.sizer.__class__.__name__ == "SmartSizer"`
> in a unit test against `lifespan.py`. Existing 154-test suite still green.

Plus end-to-end checks that the orchestrator's `_dispatch_sizer`:
  - routes to `SmartSizer.size()` when `self.sizer` is a SmartSizer
  - falls back to legacy `RiskSizer` when wired with `RiskSizer`
  - honors correlation kill (returns None for highly-correlated book)
  - honors drawdown haircut (smaller qty in deeper drawdowns)
"""
from __future__ import annotations
from datetime import datetime, timezone
from typing import Any
from unittest.mock import MagicMock

import pytest

from app.modules.risk.cost_model import CostModel
from app.modules.risk.smart_sizer import SmartSizer
from app.modules.risk.sizing import RiskSizer
from app.modules.strategies.base import (
    BracketSpec,
    PlatformCtx,
    SizeHint,
    TradeProposal,
)
from app.modules.strategies.orchestrator import StrategyOrchestrator


# ───────────────────────── helpers ─────────────────────────


def _md(closes_per_symbol: dict[str, list[float]] | None = None) -> Any:
    """MarketData stub exposing only what _dispatch_sizer needs."""
    md = MagicMock()
    md.closes = MagicMock(
        side_effect=lambda s, timeframe="5Min": (closes_per_symbol or {}).get(s, [])
    )
    md.atr = MagicMock(return_value=1.0)
    # rings.get(sym).volumes("5Min")
    ring_stub = MagicMock()
    ring_stub.volumes = MagicMock(return_value=[10_000] * 400)
    md.rings = MagicMock()
    md.rings.get = MagicMock(return_value=ring_stub)
    return md


def _orch(*, sizer, market_data) -> StrategyOrchestrator:
    return StrategyOrchestrator(
        tenant_id="default",
        market_data=market_data,
        sizer=sizer,
        executor=MagicMock(),
        kill_switch=MagicMock(killed=False),
        broadcaster=None,
        audit_logger=None,
        anthropic=None,
        finnhub=None,
        edgar=None,
        db=None,
        regime_history=None,
        tick_seconds=5.0,
        rth_only=False,
    )


def _proposal(
    symbol: str = "AAPL",
    side: str = "BUY",
    entry: float = 100.0,
    confidence: float = 0.6,
) -> TradeProposal:
    return TradeProposal(
        strategy_id="TEST",
        tenant_id="default",
        symbol=symbol,
        side=side,
        size_hint=SizeHint.by_equity_pct(0.005),
        bracket=BracketSpec(
            entry_price=entry,
            atr_stop_mult=2.0,
            atr_target_mult=4.0,
            max_hold_seconds=3600,
        ),
        rationale="test",
        confidence=confidence,
    )


def _ctx(
    md: Any,
    *,
    open_positions: dict | None = None,
    equity: float = 100_000.0,
    equity_history: list[float] | None = None,
) -> PlatformCtx:
    return PlatformCtx(
        tenant_id="default",
        now=datetime.now(timezone.utc),
        equity=equity,
        open_positions=open_positions or {},
        regime="BULL",
        market_data=md,
        anthropic=None,
        finnhub=None,
        audit_logger=None,
        equity_history=equity_history or [],
    )


# ───────────────────────── routing ─────────────────────────


@pytest.mark.asyncio
async def test_orchestrator_routes_to_smart_sizer():
    """When configured with a SmartSizer, the orchestrator must call its
    .size() method (not construct an ad-hoc RiskSizer).

    A SmartSizer subclass records inputs.__class__.__name__ so we can
    confirm SmartSizerInputs (not legacy SizerInputs) reach the sizer.
    """

    class RecordingSmartSizer(SmartSizer):
        def __init__(self):
            super().__init__(cost_model=CostModel())
            object.__setattr__(self, "_calls", [])

        def size(self, inputs):  # type: ignore[override]
            self._calls.append(inputs)  # type: ignore[attr-defined]
            return super().size(inputs)

    sz = RecordingSmartSizer()
    md = _md(closes_per_symbol={"AAPL": [100, 101, 99, 102, 100, 101, 99, 100]})
    orch = _orch(sizer=sz, market_data=md)

    plan = await orch._size_proposal(_proposal(), _ctx(md))
    assert plan is not None
    assert len(sz._calls) == 1  # type: ignore[attr-defined]
    assert sz._calls[0].__class__.__name__ == "SmartSizerInputs"  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_cost_gate_edge_uses_atr_target_not_share_price():
    """P.90 review — for an ATR-only bracket (target_price=None), the
    cost-vs-edge estimate must derive the target distance from
    atr * atr_target_mult, NOT from `(target_price or 0) - entry` (which
    equals the FULL SHARE PRICE and inflated the edge ~40-100x, making
    the gate decorative for the momentum/calendar strategies)."""

    class RecordingSmartSizer(SmartSizer):
        def __init__(self):
            super().__init__(cost_model=CostModel())
            object.__setattr__(self, "_calls", [])

        def size(self, inputs):  # type: ignore[override]
            self._calls.append(inputs)  # type: ignore[attr-defined]
            return super().size(inputs)

    sz = RecordingSmartSizer()
    md = _md(closes_per_symbol={"AAPL": [100, 101, 99, 102, 100, 101, 99, 100]})
    orch = _orch(sizer=sz, market_data=md)
    await orch._size_proposal(_proposal(), _ctx(md))
    inp = sz._calls[0]  # type: ignore[attr-defined]
    atr = md.atr("AAPL")
    assert atr is not None and atr > 0
    # Honest upper bound: hit<=0.95, target distance = 4x ATR, qty from
    # the estimated risk sizing. The OLD bug's edge was ~0.55 * entry *
    # qty (share-price scale) — orders of magnitude above this bound.
    per_share_risk = 2.0 * atr
    est_qty = max(1, int((0.005 * 100_000) / max(per_share_risk, 0.01)))
    honest_bound = 0.95 * (4.0 * atr) * est_qty + 1.0
    assert 0 < inp.expected_edge_dollars <= honest_bound


@pytest.mark.asyncio
async def test_orchestrator_falls_back_to_risksizer_when_legacy():
    """When sizer is a legacy RiskSizer, dispatch path uses the fallback
    branch — returns a sized OrderPlan via the 4-cap chain."""
    legacy = RiskSizer(risk_per_trade_pct=0.005)
    md = _md(closes_per_symbol={"AAPL": [100, 101, 99, 102]})
    orch = _orch(sizer=legacy, market_data=md)
    plan = await orch._size_proposal(_proposal(), _ctx(md))
    assert plan is not None
    assert plan.qty >= 1


# ───────────────────────── correlation kill ─────────────────────────


@pytest.mark.asyncio
async def test_correlation_kill_blocks_high_corr_proposal():
    """If the book has a perfectly correlated open position, SmartSizer
    refuses (returns None) — orchestrator's plan is None."""
    sz = SmartSizer(correlation_kill=0.85, cost_model=CostModel())
    # Identical close series for AAPL and MSFT → corr = 1.0
    closes = [100, 102, 104, 106, 108, 110, 108, 109, 111, 112]
    md = _md(closes_per_symbol={"AAPL": closes, "MSFT": closes})
    orch = _orch(sizer=sz, market_data=md)
    # MSFT is open — proposing AAPL should be killed by correlation.
    open_positions = {"MSFT": MagicMock()}
    plan = await orch._size_proposal(
        _proposal(symbol="AAPL"),
        _ctx(md, open_positions=open_positions),
    )
    assert plan is None


@pytest.mark.asyncio
async def test_correlation_kill_passes_when_book_uncorrelated():
    """Different (orthogonal-ish) close series → correlation below 0.85
    → SmartSizer permits the trade."""
    sz = SmartSizer(correlation_kill=0.85, cost_model=CostModel())
    aapl = [100, 101, 100, 101, 100, 101, 100, 101, 100, 101]  # zig-zag
    msft = [50, 51, 52, 53, 54, 55, 56, 57, 58, 59]  # monotonic
    md = _md(closes_per_symbol={"AAPL": aapl, "MSFT": msft})
    orch = _orch(sizer=sz, market_data=md)
    plan = await orch._size_proposal(
        _proposal(symbol="AAPL"),
        _ctx(md, open_positions={"MSFT": MagicMock()}),
    )
    assert plan is not None


# ───────────────────────── drawdown haircut ─────────────────────────


@pytest.mark.asyncio
async def test_drawdown_haircut_smaller_qty_when_deep_dd():
    """At simulated 12% portfolio DD, the SmartSizer haircut interpolates
    between (10%, 0.5x) and (15%, 0.25x) to ~0.40x. The resulting plan
    must have a smaller qty than the no-DD baseline."""
    sz = SmartSizer(cost_model=CostModel())
    closes = [100 + 0.01 * i for i in range(40)]  # low realized vol
    md = _md(closes_per_symbol={"AAPL": closes})
    orch = _orch(sizer=sz, market_data=md)

    # P.90 review — the cost-vs-edge gate now measures the HONEST
    # ATR-derived target distance (it used to read the full share price
    # for ATR-only brackets), and this fixture's 0.6-confidence trade
    # sits marginally below the 2x-cost bar. This test is about the DD
    # haircut, not the cost gate — give it a trade that clearly clears.
    p = _proposal(confidence=0.75)
    base_plan = await orch._size_proposal(p, _ctx(md))
    # Simulated equity history: peak 100k, current 88k → 12% DD
    history_ctx = _ctx(
        md,
        equity_history=[100_000, 105_000, 100_000, 95_000, 88_000],
    )
    dd_plan = await orch._size_proposal(p, history_ctx)
    assert base_plan is not None and dd_plan is not None
    assert dd_plan.qty < base_plan.qty


# ───────────────────────── lifespan smoke ─────────────────────────


# ───────────────── P.61 — sleeve scales position size ─────────────────


from app.modules.strategies.orchestrator import (  # noqa: E402
    StrategySlot,
    _sleeve_risk_multiplier,
)


class _SleeveStrat:
    """Minimal strategy with a class-default (base) sleeve the throttle can cut
    on the instance."""

    id = "SLEEVE_TEST"
    sleeve_pct = 0.20  # base (class default)


def test_sleeve_multiplier_relative_to_base():
    s = _SleeveStrat()
    assert _sleeve_risk_multiplier(s) == pytest.approx(1.0)  # at base → no-op
    s.sleeve_pct = 0.10  # throttle cut to half base
    assert _sleeve_risk_multiplier(s) == pytest.approx(0.5)
    s.sleeve_pct = 0.0  # fully throttled
    assert _sleeve_risk_multiplier(s) == pytest.approx(0.0)
    s.sleeve_pct = 0.40  # reallocated ABOVE base → clamped, never up-sizes
    assert _sleeve_risk_multiplier(s) == pytest.approx(1.0)


def test_sleeve_multiplier_base_zero_is_noop():
    class _Zero:
        sleeve_pct = 0.0

    assert _sleeve_risk_multiplier(_Zero()) == pytest.approx(1.0)


@pytest.mark.asyncio
async def test_throttled_sleeve_reduces_order_qty():
    """The headline P.61 risk-control proof: cutting a strategy's sleeve below
    base (what the DrawdownThrottle does) measurably shrinks the OrderPlan.qty
    the sizer produces. At the base sleeve sizing is unchanged."""
    legacy = RiskSizer(risk_per_trade_pct=0.005)
    md = _md(closes_per_symbol={"AAPL": [100, 101, 99, 102, 100, 101]})
    orch = _orch(sizer=legacy, market_data=md)

    strat = _SleeveStrat()
    orch.slots["SLEEVE_TEST"] = StrategySlot(strategy=strat)
    p = _proposal()
    p = TradeProposal(
        strategy_id="SLEEVE_TEST",
        tenant_id="default",
        symbol=p.symbol,
        side=p.side,
        size_hint=p.size_hint,
        bracket=p.bracket,
        rationale=p.rationale,
        confidence=p.confidence,
    )

    base_plan = await orch._size_proposal(p, _ctx(md))
    strat.sleeve_pct = 0.05  # throttle to quarter base
    throttled_plan = await orch._size_proposal(p, _ctx(md))

    assert base_plan is not None and throttled_plan is not None
    assert throttled_plan.qty < base_plan.qty  # the throttle now bites


def test_lifespan_default_setting_uses_smart_sizer():
    """Top-level guarantee: by default the configured sizer class is
    SmartSizer (settings.smart_sizer_enabled defaults to True)."""
    from app.config import Settings

    s = Settings()
    assert s.smart_sizer_enabled is True
    # The two SmartSizer-specific knobs must be present + non-zero.
    assert s.target_portfolio_vol_pct_daily > 0
    assert s.smart_sizer_correlation_kill == pytest.approx(0.85)
