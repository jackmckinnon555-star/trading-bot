"""P.91 Batch 3 — orchestrator-level vetoes.

  * OPTIONS proposals (`extra["options"]` / `extra["legs"]`) are refused in
    EVERY mode, BEFORE the HITL park — no options routing exists, and the
    proposal would otherwise reach the equity path as a naked short of
    N=contracts SHARES of the underlying (EARNINGS_SHORT_VOL's exact shape)
  * LIVE is LONG-ONLY: a SELL entry is vetoed + audited LIVE_SHORT_VETOED
    while `allow_shorts` is False (None config → still vetoed); PAPER/DEMO
    SELLs pass; LIVE with allow_shorts=True passes
  * a refused submit is audited `executor_blocked:<reasons>` when the
    executor recorded why (falls back to `executor_returned_none`)
  * CostModelInputs carry is_short / is_options into the sizer gate

Drives `_handle_proposal` as an unbound method with a stub `self`
(the test_orchestrator_symbol_guard.py pattern).
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.modules.strategies.base import BracketSpec, SizeHint, TradeProposal
from app.modules.strategies.orchestrator import StrategyOrchestrator


def _proposal(*, side="BUY", extra=None, sid="PAIRS_STAT_ARB", fixed_qty=None):
    return TradeProposal(
        strategy_id=sid, tenant_id="default", symbol="NVDA", side=side,
        size_hint=(SizeHint.fixed(fixed_qty) if fixed_qty else SizeHint.by_equity_pct(0.005)),
        bracket=BracketSpec(entry_price=100.0, stop_price=98.0, target_price=104.0),
        rationale="t", confidence=0.6, extra=extra or {},
    )


class _Audit:
    def __init__(self):
        self.rows: list[tuple[str, dict]] = []

    async def record(self, *, action, user, payload):
        self.rows.append((action, payload))


def _stub_self(*, mode: str, allow_shorts=False, cfg=True, requires_hitl=False,
               executor_result=SimpleNamespace(trade_id=1), block_reasons=None):
    skips: list[str] = []
    submits: list = []
    parks: list = []
    audit = _Audit()

    async def _build_ctx():
        return SimpleNamespace(open_positions={}, regime="BULL", market_data=None)

    async def _audit_skip(proposal, *, reason):
        skips.append(reason)

    async def _size_proposal(proposal, ctx):
        return SimpleNamespace(qty=1)

    async def _park_for_hitl(slot, proposal):
        parks.append(proposal.symbol)
        return 42

    async def _submit(*a, **kw):
        submits.append(a)
        return executor_result

    executor = SimpleNamespace(
        submit=_submit, trades=None, mode=mode,
        last_block_reasons=list(block_reasons or []),
    )
    self = SimpleNamespace(
        emit_watchdog=None, tenant_id="default", _symbol_proposal_dedupe={},
        _pending_open_symbols=set(), _build_ctx=_build_ctx, _audit_skip=_audit_skip,
        _size_proposal=_size_proposal, _park_for_hitl=_park_for_hitl,
        _think=lambda *a, **kw: None, executor=executor, audit=audit,
        live_ceiling_config=(SimpleNamespace(allow_shorts=allow_shorts) if cfg else None),
    )
    self._skips = skips
    self._submits = submits
    self._parks = parks
    self._audit_rows = audit.rows
    self._requires_hitl = requires_hitl
    return self


def _slot(self, sid="PAIRS_STAT_ARB"):
    strat = SimpleNamespace(id=sid, requires_hitl=self._requires_hitl)
    return SimpleNamespace(strategy=strat, open_trade_ids=set())


async def _run(self, proposal, sid=None):
    try:
        await StrategyOrchestrator._handle_proposal(
            self, _slot(self, sid or proposal.strategy_id), proposal
        )
    except AttributeError:
        pass  # post-submit path touches stubs we deliberately omit


# ───────────────────────── options rejection (ALL modes) ─────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["DEMO", "PAPER", "LIVE"])
async def test_options_proposal_refused_before_hitl_in_every_mode(mode):
    """EARNINGS_SHORT_VOL's exact proposal shape: symbol=underlying, side=SELL,
    fixed(contracts), extra={"options": True, "legs": [...]}, requires_hitl.
    It must NEVER reach the HITL park (an approval would submit a naked
    equity short) nor the executor."""
    self = _stub_self(mode=mode, requires_hitl=True)
    p = _proposal(side="SELL", sid="EARNINGS_SHORT_VOL", fixed_qty=3,
                  extra={"options": True, "legs": [{"contract": "AAPL240621C00200000"}]})
    await _run(self, p)
    assert "options_routing_unavailable" in self._skips
    assert self._parks == []      # refused BEFORE the HITL park
    assert self._submits == []
    # `legs` alone (no options flag) is enough
    self2 = _stub_self(mode=mode)
    await _run(self2, _proposal(extra={"legs": [1]}))
    assert "options_routing_unavailable" in self2._skips


# ───────────────────────── LIVE long-only SELL veto ─────────────────────────


@pytest.mark.asyncio
async def test_live_sell_entry_is_vetoed_and_audited():
    self = _stub_self(mode="LIVE", allow_shorts=False)
    await _run(self, _proposal(side="SELL"))
    assert self._submits == []
    assert "options_routing_unavailable" not in self._skips
    actions = [a for a, _ in self._audit_rows]
    assert actions == ["LIVE_SHORT_VETOED"]
    payload = self._audit_rows[0][1]
    assert payload["symbol"] == "NVDA" and payload["side"] == "SELL"
    assert payload["strategy_id"] == "PAIRS_STAT_ARB"


@pytest.mark.asyncio
async def test_live_sell_vetoed_when_config_missing():
    """No LiveCeilingConfig attached → still long-only (fail toward safety)."""
    self = _stub_self(mode="LIVE", cfg=False)
    await _run(self, _proposal(side="SELL"))
    assert self._submits == []
    assert [a for a, _ in self._audit_rows] == ["LIVE_SHORT_VETOED"]


@pytest.mark.asyncio
async def test_live_sell_passes_when_operator_allows_shorts():
    self = _stub_self(mode="LIVE", allow_shorts=True)
    await _run(self, _proposal(side="SELL"))
    assert len(self._submits) == 1
    assert self._audit_rows == []


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["DEMO", "PAPER"])
async def test_paper_and_demo_sells_are_not_vetoed(mode):
    self = _stub_self(mode=mode, allow_shorts=False)
    await _run(self, _proposal(side="SELL"))
    assert len(self._submits) == 1
    assert self._audit_rows == []


@pytest.mark.asyncio
async def test_live_buy_is_never_vetoed():
    self = _stub_self(mode="LIVE", allow_shorts=False)
    await _run(self, _proposal(side="BUY"))
    assert len(self._submits) == 1
    assert self._audit_rows == []


# ───────────────────────── executor_blocked:<reasons> audit ─────────────────────────


@pytest.mark.asyncio
async def test_refused_submit_audits_the_executor_reasons():
    self = _stub_self(mode="LIVE", executor_result=None,
                      block_reasons=["live_ceiling:pdt:no_headroom(count=3,src=broker)",
                                     "live_ceiling:margin:x"])
    await _run(self, _proposal(side="BUY"))
    assert any(
        r == "executor_blocked:live_ceiling:pdt:no_headroom(count=3,src=broker),live_ceiling:margin:x"
        for r in self._skips
    )
    assert "executor_returned_none" not in self._skips


@pytest.mark.asyncio
async def test_refused_submit_without_reasons_keeps_legacy_label():
    self = _stub_self(mode="PAPER", executor_result=None, block_reasons=[])
    await _run(self, _proposal(side="BUY"))
    assert "executor_returned_none" in self._skips


# ───────────────────────── CostModelInputs flags ─────────────────────────


@pytest.mark.asyncio
async def test_cost_model_inputs_carry_short_and_options_flags():
    """The sizer's cost-vs-edge gate now sees is_short / is_options (both
    were always False before P.91, so a SELL's borrow cost never entered
    the gate)."""
    from datetime import datetime, timezone
    from unittest.mock import MagicMock

    from app.modules.risk.cost_model import CostModel
    from app.modules.risk.smart_sizer import SmartSizer
    from app.modules.strategies.base import PlatformCtx

    seen: list = []

    class Recording(SmartSizer):
        def __init__(self):
            super().__init__(cost_model=CostModel())
            object.__setattr__(self, "calls", seen)

        def size(self, inputs):  # type: ignore[override]
            seen.append(inputs)
            return super().size(inputs)

    md = MagicMock()
    md.closes = MagicMock(return_value=[100, 101, 99, 102, 100, 101, 99, 100])
    md.atr = MagicMock(return_value=1.0)
    ring = MagicMock()
    ring.volumes = MagicMock(return_value=[10_000] * 400)
    md.rings = MagicMock()
    md.rings.get = MagicMock(return_value=ring)
    executor = MagicMock()
    executor.mode = "PAPER"
    orch = StrategyOrchestrator(
        tenant_id="default", market_data=md, sizer=Recording(), executor=executor,
        kill_switch=MagicMock(killed=False), broadcaster=None, audit_logger=None,
        anthropic=None, finnhub=None, edgar=None, db=None, regime_history=None,
        tick_seconds=5.0, rth_only=False,
    )
    ctx = PlatformCtx(
        tenant_id="default", now=datetime.now(timezone.utc), equity=100_000.0,
        open_positions={}, regime="BULL", market_data=md, anthropic=None,
        finnhub=None, audit_logger=None, equity_history=[],
    )
    p_short = TradeProposal(
        strategy_id="X", tenant_id="default", symbol="AAPL", side="SELL",
        size_hint=SizeHint.by_equity_pct(0.005),
        bracket=BracketSpec(entry_price=100.0, atr_stop_mult=2.0, atr_target_mult=4.0,
                            max_hold_seconds=3600),
        rationale="t", confidence=0.6, extra={"options": True},
    )
    await orch._size_proposal(p_short, ctx)
    ci = seen[-1].cost_inputs
    assert ci.is_short is True and ci.is_options is True
    p_long = TradeProposal(
        strategy_id="X", tenant_id="default", symbol="AAPL", side="BUY",
        size_hint=SizeHint.by_equity_pct(0.005),
        bracket=BracketSpec(entry_price=100.0, atr_stop_mult=2.0, atr_target_mult=4.0,
                            max_hold_seconds=3600),
        rationale="t", confidence=0.6,
    )
    await orch._size_proposal(p_long, ctx)
    ci = seen[-1].cost_inputs
    assert ci.is_short is False and ci.is_options is False
