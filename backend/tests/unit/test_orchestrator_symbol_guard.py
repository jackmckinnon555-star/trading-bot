"""P.60.A — cross-strategy / cross-tick open-symbol guard.

The orchestrator's intra-tick dedupe only blocks the same (symbol, side)
within one tick and is cleared every tick. Across ticks (or across sides)
multiple strategies could each open a position on the SAME symbol — the
mechanism that let three momentum strategies stack META. The open-symbol
guard in `_handle_proposal` rejects a proposal whenever the symbol is
already held (`ctx.open_positions`) OR was accepted earlier this tick
(`_pending_open_symbols`).

These tests drive `_handle_proposal` as an unbound method with a minimal
stub `self`, mirroring the pattern in test_orchestrator_batch_intraday.py.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.modules.strategies.base import BracketSpec, SizeHint, TradeProposal
from app.modules.strategies.orchestrator import StrategyOrchestrator


def _proposal(symbol: str, side: str = "BUY") -> TradeProposal:
    return TradeProposal(
        strategy_id="MOMENTUM_V2",
        tenant_id="default",
        symbol=symbol,
        side=side,
        size_hint=SizeHint.by_equity_pct(0.005),
        bracket=BracketSpec(entry_price=100.0, stop_price=98.0, target_price=104.0),
        rationale="t",
        confidence=0.6,
    )


def _stub_self(*, open_positions: dict, pending: set, sized) -> SimpleNamespace:
    skips: list[tuple[str, str]] = []
    submits: list = []

    async def _build_ctx():
        return SimpleNamespace(
            open_positions=open_positions, regime="BULL", market_data=None
        )

    async def _audit_skip(proposal, *, reason):
        skips.append((proposal.symbol, reason))

    async def _size_proposal(proposal, ctx):
        return sized  # None → stop after the guard; obj → proceed to submit

    async def _submit(*a, **kw):
        submits.append(a)
        return SimpleNamespace(trade_id=1)

    self = SimpleNamespace(
        emit_watchdog=None,
        tenant_id="default",
        _symbol_proposal_dedupe={},
        _pending_open_symbols=pending,
        _build_ctx=_build_ctx,
        _audit_skip=_audit_skip,
        _size_proposal=_size_proposal,
        _think=lambda *a, **kw: None,
        executor=SimpleNamespace(submit=_submit, trades=None),
        audit=None,
    )
    self._skips = skips  # type: ignore[attr-defined]
    self._submits = submits  # type: ignore[attr-defined]
    return self


def _slot():
    strat = SimpleNamespace(id="MOMENTUM_V2", requires_hitl=False)
    return SimpleNamespace(strategy=strat, open_trade_ids=set())


@pytest.mark.asyncio
async def test_guard_rejects_when_symbol_already_open():
    """A symbol already in the shared book is not opened again — by ANY
    strategy. This is the META-stacking fix."""
    self = _stub_self(
        open_positions={"META": object()}, pending=set(), sized=None
    )
    await StrategyOrchestrator._handle_proposal(self, _slot(), _proposal("META"))
    assert ("META", "symbol_already_open") in self._skips
    assert self._submits == []


@pytest.mark.asyncio
async def test_guard_rejects_when_symbol_pending_this_tick():
    """A symbol accepted earlier this same tick (not yet filled) blocks a
    second strategy from stacking it before the fill lands."""
    self = _stub_self(
        open_positions={}, pending={"NVDA"}, sized=None
    )
    await StrategyOrchestrator._handle_proposal(self, _slot(), _proposal("NVDA"))
    assert ("NVDA", "symbol_already_open") in self._skips
    assert self._submits == []


@pytest.mark.asyncio
async def test_guard_allows_fresh_symbol_and_marks_pending():
    """A fresh symbol passes the guard, submits, and is recorded in the
    pending set so the NEXT proposal on it this tick is blocked. (We only
    exercise up to the submit + pending-mark; the post-submit broadcast /
    cost-writeback machinery is covered by the e2e tests, so we tolerate a
    stub AttributeError beyond that point.)"""
    self = _stub_self(
        open_positions={}, pending=set(), sized=SimpleNamespace()  # non-None → submit
    )
    try:
        await StrategyOrchestrator._handle_proposal(
            self, _slot(), _proposal("AAPL")
        )
    except AttributeError:
        pass  # post-submit path touches stubs we deliberately omit
    # Passed the guard → reached submit + recorded pending; no skip.
    assert not any(r == "symbol_already_open" for _s, r in self._skips)
    assert len(self._submits) == 1
    assert "AAPL" in self._pending_open_symbols


# ───────────────── P.61 — conviction gate + visual-only ─────────────────


def _proposal_sid(strategy_id: str, symbol: str = "AAPL") -> TradeProposal:
    return TradeProposal(
        strategy_id=strategy_id,
        tenant_id="default",
        symbol=symbol,
        side="BUY",
        size_hint=SizeHint.by_equity_pct(0.005),
        bracket=BracketSpec(entry_price=100.0, stop_price=98.0, target_price=104.0),
        rationale="t",
        confidence=0.6,
    )


@pytest.mark.asyncio
async def test_visual_only_heartbeat_never_submits():
    """MOMENTUM_DEMO (visual_only) emits a thought but places no order."""
    self = _stub_self(open_positions={}, pending=set(), sized=SimpleNamespace())
    slot = SimpleNamespace(
        strategy=SimpleNamespace(
            id="MOMENTUM_DEMO", requires_hitl=False, visual_only=True
        ),
        open_trade_ids=set(),
    )
    await StrategyOrchestrator._handle_proposal(
        self, slot, _proposal_sid("MOMENTUM_DEMO")
    )
    assert self._submits == []  # heartbeat never trades
    assert self._skips == []    # uses _think, not a skip-audit


@pytest.mark.asyncio
async def test_conviction_gate_skips_unproven_strategy():
    """An OBSERVING (unproven) strategy is skipped before sizing/submit."""
    from app.modules.strategies.conviction_gate import ConvictionGate

    self = _stub_self(open_positions={}, pending=set(), sized=SimpleNamespace())
    self.conviction_gate = ConvictionGate(mode="PAPER")  # RSI2 not in seed
    slot = SimpleNamespace(
        strategy=SimpleNamespace(id="RSI2_REVERSION", requires_hitl=False),
        open_trade_ids=set(),
    )
    await StrategyOrchestrator._handle_proposal(
        self, slot, _proposal_sid("RSI2_REVERSION")
    )
    assert any("conviction_gate" in r for _s, r in self._skips)
    assert self._submits == []  # observing → $0 primary


@pytest.mark.asyncio
async def test_conviction_gate_allows_proven_strategy():
    """A PROVEN strategy (seeded ORB) passes the gate and reaches submit."""
    from app.modules.strategies.conviction_gate import ConvictionGate

    self = _stub_self(open_positions={}, pending=set(), sized=SimpleNamespace())
    self.conviction_gate = ConvictionGate(mode="PAPER")  # ORB is seeded proven
    slot = SimpleNamespace(
        strategy=SimpleNamespace(id="ORB_BREAKOUT", requires_hitl=False),
        open_trade_ids=set(),
    )
    try:
        await StrategyOrchestrator._handle_proposal(
            self, slot, _proposal_sid("ORB_BREAKOUT")
        )
    except AttributeError:
        pass  # post-submit path touches stubs we omit
    assert not any("conviction_gate" in r for _s, r in self._skips)
    assert len(self._submits) == 1
