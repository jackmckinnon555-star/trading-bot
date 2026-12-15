"""P.51 — strategy thought-trace instrumentation smoke tests.

Proves the wiring end-to-end at the strategy layer: gate failures
stream full-detail thoughts into the singleton trace, every tick ends
with a per-strategy summary, and ENGINE_VAR tags flow through the
StrategyBase helpers.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from zoneinfo import ZoneInfo

import pytest

from app.modules.strategies.base import PlatformCtx
from app.modules.strategies.better_momentum import BetterMomentumStrategy
from app.modules.strategies.momentum_demo import MomentumDemoStrategy
from app.modules.strategies.thought_trace import ENGINE_VAR, get_thought_trace

ET = ZoneInfo("America/New_York")


@pytest.fixture(autouse=True)
def _clean_trace():
    tr = get_thought_trace()
    tr.clear()
    yield tr
    tr.clear()


def _md(spreads: dict[str, float] | None = None) -> Any:
    md = MagicMock()
    md.update_subscriptions = AsyncMock()
    md.atr = MagicMock(return_value=1.0)
    md.closes = MagicMock(return_value=[])
    md.last_bar = MagicMock(return_value=None)
    if spreads is not None:
        md.median_spread_bps = MagicMock(side_effect=lambda s: spreads.get(s))
    return md


def _ctx(*, md=None, regime: str | None = "BULL", now_et=None) -> PlatformCtx:
    now_et = now_et or datetime(2026, 4, 27, 11, 0, tzinfo=ET)
    return PlatformCtx(
        tenant_id="default",
        now=now_et.astimezone(timezone.utc),
        equity=100_000.0,
        open_positions={},
        regime=regime,
        market_data=md or _md(),
        anthropic=None,
        finnhub=None,
        audit_logger=None,
    )


def _scored(symbol: str, score: float):
    obj = MagicMock()
    obj.symbol = symbol
    obj.score = score
    obj.last_price = 100.0
    obj.tags = ["momentum"]
    obj.rank = 1
    return obj


def _patch_engine(strategy: BetterMomentumStrategy, scored: list) -> None:
    eng = MagicMock()
    eng.set_regime = MagicMock()
    eng.score_universe = MagicMock(return_value=scored)
    strategy._signal_engine = eng


async def _drain(it) -> list:
    return [x async for x in it]


@pytest.mark.asyncio
async def test_spread_gate_failure_streams_thought_and_summary(_clean_trace):
    """The audit-prescribed case: a per-symbol gate failure must be
    visible — both as a streamed skip with the actual numbers AND in
    the tick summary."""
    s = BetterMomentumStrategy()
    _patch_engine(s, [_scored("AAPL", 9.0)])  # passes the score gate
    ctx = _ctx(md=_md(spreads={"AAPL": 99.0}))  # spread way over cap

    out = await _drain(s.emit_proposals(ctx))
    assert out == []  # gate held

    tr = _clean_trace
    skips = tr.snapshot(kind="skip", strategy="MOMENTUM_V2")
    assert any(
        "spread" in t.text and "99.0" in t.text for t in skips
    ), f"no spread-skip thought streamed: {[t.text for t in skips]}"

    summary = tr.latest_summaries()["MOMENTUM_V2"].text
    assert "spread ×1" in summary
    assert "no entry" in summary


@pytest.mark.asyncio
async def test_regime_block_records_blocked_summary(_clean_trace):
    s = BetterMomentumStrategy()
    out = await _drain(s.emit_proposals(_ctx(regime="CHOPPY")))
    assert out == []
    summary = _clean_trace.latest_summaries()["MOMENTUM_V2"].text
    assert summary.startswith("blocked: regime CHOPPY")
    # The block also streamed as a gate entry.
    gates = _clean_trace.snapshot(kind="gate", strategy="MOMENTUM_V2")
    assert gates and "CHOPPY" in gates[0].text


@pytest.mark.asyncio
async def test_momentum_demo_throttle_block(_clean_trace):
    s = MomentumDemoStrategy()
    ctx = _ctx()
    # Force the global emit throttle: pretend an emit just happened
    # (the gate compares against wall-clock now, not ctx.now).
    from datetime import UTC

    s._last_global_emit = datetime.now(UTC) - timedelta(seconds=1)

    out = await _drain(s.emit_proposals(ctx))
    assert out == []
    summary = _clean_trace.latest_summaries()["MOMENTUM_DEMO"].text
    assert summary.startswith("blocked:"), summary
    assert "interval" in summary or "waiting" in summary


@pytest.mark.asyncio
async def test_engine_var_tags_strategy_thoughts_baseline(_clean_trace):
    """The baseline runner sets ENGINE_VAR around its emit drain — the
    same strategy instance's thoughts must carry the baseline tag."""
    s = BetterMomentumStrategy()
    token = ENGINE_VAR.set("baseline")
    try:
        await _drain(s.emit_proposals(_ctx(regime="CHOPPY")))
    finally:
        ENGINE_VAR.reset(token)
    await _drain(s.emit_proposals(_ctx(regime="CHOPPY")))

    tr = _clean_trace
    assert [t.engine for t in tr.snapshot(kind="summary")] == [
        "primary",
        "baseline",
    ]  # newest first
    # The per-strategy line prefers the primary summary.
    assert tr.latest_summaries()["MOMENTUM_V2"].engine == "primary"


@pytest.mark.asyncio
async def test_summary_recorded_even_when_strategy_raises(_clean_trace):
    """The finally-based summary must fire even if a tick blows up
    mid-scan (the orchestrator catches the exception upstream)."""
    s = BetterMomentumStrategy()
    _patch_engine(s, [_scored("AAPL", 9.0)])
    md = _md(spreads={})
    md.atr = MagicMock(side_effect=RuntimeError("boom"))
    with pytest.raises(RuntimeError):
        await _drain(s.emit_proposals(_ctx(md=md)))
    assert "MOMENTUM_V2" in _clean_trace.latest_summaries()
