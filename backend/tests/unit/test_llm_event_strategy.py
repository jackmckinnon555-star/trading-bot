"""LlmEventStrategy — event → thesis → proposal pipeline tests.

Per pivot plan §P.C session 2.
"""
from __future__ import annotations
import json
from datetime import datetime, timezone
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.modules.market_data.events import Filing, NewsEvent
from app.modules.strategies.base import PlatformCtx
from app.modules.strategies.llm_event import (
    LlmCostTracker,
    LlmEventConfig,
    LlmEventStrategy,
)


# ─────────────────────────── helpers ───────────────────────────


def _filing(ticker: str = "AAPL") -> Filing:
    return Filing(
        cik="0000320193",
        ticker=ticker,
        form="8-K",
        items=("2.02",),
        accession_number="0000320193-26-000001",
        filed_at=datetime(2026, 4, 29, 13, 30, tzinfo=timezone.utc),
        title="8-K - Apple Inc. (0000320193) (Filer)",
        url="https://example/aapl-8k",
        summary="Item 2.02: Results of Operations",
    )


def _news(symbol: str = "AAPL") -> NewsEvent:
    return NewsEvent(
        symbol=symbol,
        headline="Apple beats revenue expectations",
        summary="Q2 revenue +18% YoY",
        url="https://example/news",
        source="finnhub",
        published_at=datetime(2026, 4, 29, 14, 0, tzinfo=timezone.utc),
        event_id="finnhub-1",
    )


def _ctx(
    *,
    anthropic_response: str | None = None,
    events: list[Any] | None = None,
    audit: bool = False,
) -> PlatformCtx:
    anthropic = MagicMock()
    anthropic.available = True
    anthropic.synthesize = AsyncMock(return_value=anthropic_response)

    router = MagicMock()
    router.drain_available = AsyncMock(return_value=list(events or []))

    return PlatformCtx(
        tenant_id="default",
        now=datetime.now(timezone.utc),
        equity=100_000.0,
        open_positions={},
        regime="BULL",
        market_data=None,
        anthropic=anthropic,
        finnhub=None,
        edgar=None,
        event_router=router,
        audit_logger=(MagicMock(record=AsyncMock()) if audit else None),
    )


def _buy_response_json(**overrides) -> str:
    base = {
        "direction": "BUY",
        "confidence": 0.72,
        "entry": 195.40,
        "stop": 191.49,
        "target": 203.22,
        "thesis": "Item 2.02 reports 18% YoY revenue beat.",
        "risk_factors": ["Pre-market may have priced in"],
    }
    base.update(overrides)
    return json.dumps(base)


async def _collect(it):
    out = []
    async for x in it:
        out.append(x)
    return out


# ─────────────────────────── capability gating ───────────────────────────


@pytest.mark.asyncio
async def test_no_proposals_when_anthropic_unavailable():
    ctx = _ctx(anthropic_response=_buy_response_json(), events=[_filing()])
    ctx.anthropic.available = False
    s = LlmEventStrategy()
    assert await _collect(s.emit_proposals(ctx)) == []


@pytest.mark.asyncio
async def test_no_proposals_when_event_router_missing():
    ctx = _ctx(events=[_filing()])
    ctx.event_router = None
    s = LlmEventStrategy()
    assert await _collect(s.emit_proposals(ctx)) == []


# ─────────────────────────── happy path ───────────────────────────


@pytest.mark.asyncio
async def test_filing_event_produces_buy_proposal():
    ctx = _ctx(
        anthropic_response=_buy_response_json(),
        events=[_filing()],
    )
    s = LlmEventStrategy()
    proposals = await _collect(s.emit_proposals(ctx))
    assert len(proposals) == 1
    p = proposals[0]
    assert p.symbol == "AAPL"
    assert p.side == "BUY"
    assert p.strategy_id == "LLM_EVENT"
    assert p.confidence == 0.72
    assert "18% YoY" in p.rationale
    # Bracket carries the LLM's explicit levels.
    assert p.bracket.entry_price == 195.40
    assert p.bracket.stop_price == 191.49
    assert p.bracket.target_price == 203.22


@pytest.mark.asyncio
async def test_news_event_produces_sell_proposal():
    sell_json = json.dumps({
        "direction": "SELL",
        "confidence": 0.68,
        "entry": 100.0,
        "stop": 102.5,
        "target": 96.0,
        "thesis": "Vague rumor; expect retracement.",
        "risk_factors": ["Short squeeze risk"],
    })
    ctx = _ctx(anthropic_response=sell_json, events=[_news()])
    s = LlmEventStrategy()
    proposals = await _collect(s.emit_proposals(ctx))
    assert len(proposals) == 1
    assert proposals[0].side == "SELL"
    assert proposals[0].extra["news_source"] == "finnhub"


# ─────────────────────────── PASS / threshold / rejection ───────────────────────────


@pytest.mark.asyncio
async def test_pass_thesis_does_not_propose():
    pass_json = json.dumps({
        "direction": "PASS",
        "confidence": 0.5,
        "entry": None,
        "stop": None,
        "target": None,
        "thesis": "Procedural filing; no thesis.",
        "risk_factors": [],
    })
    ctx = _ctx(
        anthropic_response=pass_json,
        events=[_filing()],
        audit=True,
    )
    s = LlmEventStrategy()
    proposals = await _collect(s.emit_proposals(ctx))
    assert proposals == []
    # Audit row recorded.
    actions = [c.kwargs.get("action") for c in ctx.audit_logger.record.await_args_list]
    assert "LLM_THESIS_PASS" in actions


@pytest.mark.asyncio
async def test_below_threshold_thesis_skipped():
    low_conf = _buy_response_json(confidence=0.40)
    ctx = _ctx(anthropic_response=low_conf, events=[_filing()], audit=True)
    s = LlmEventStrategy(config=LlmEventConfig(min_confidence=0.55))
    proposals = await _collect(s.emit_proposals(ctx))
    assert proposals == []
    actions = [c.kwargs.get("action") for c in ctx.audit_logger.record.await_args_list]
    assert "LLM_THESIS_BELOW_THRESHOLD" in actions


@pytest.mark.asyncio
async def test_malformed_response_logged_to_audit():
    ctx = _ctx(anthropic_response="not json", events=[_filing()], audit=True)
    s = LlmEventStrategy()
    proposals = await _collect(s.emit_proposals(ctx))
    assert proposals == []
    actions = [c.kwargs.get("action") for c in ctx.audit_logger.record.await_args_list]
    assert "LLM_THESIS_REJECTED" in actions


@pytest.mark.asyncio
async def test_malformed_response_increments_rejected_count():
    ctx = _ctx(anthropic_response="garbage", events=[_filing()])
    s = LlmEventStrategy()
    await _collect(s.emit_proposals(ctx))
    assert s.cost.rejected_count == 1


# ─────────────────────────── unresolved-symbol filing skipped ───────────────────────────


@pytest.mark.asyncio
async def test_filing_with_unresolved_ticker_skipped():
    f = Filing(
        cik="9999999999",
        ticker=None,
        form="8-K",
        items=("2.02",),
        accession_number="9999999999-26-000001",
        filed_at=datetime(2026, 4, 29, 13, 30, tzinfo=timezone.utc),
        title="8-K - Unknown Co",
        url="https://example/x",
        summary=None,
    )
    ctx = _ctx(
        anthropic_response=_buy_response_json(),
        events=[f],
        audit=True,
    )
    s = LlmEventStrategy()
    proposals = await _collect(s.emit_proposals(ctx))
    assert proposals == []
    actions = [c.kwargs.get("action") for c in ctx.audit_logger.record.await_args_list]
    assert "LLM_THESIS_SKIPPED" in actions


# ─────────────────────────── HITL gate ───────────────────────────


def test_strategy_declares_requires_hitl():
    """Per pivot plan §P.C.7 — first 30 days of live the strategy MUST
    be HITL-gated. The orchestrator (T1.D) parks proposals when this
    flag is True."""
    s = LlmEventStrategy()
    assert s.requires_hitl is True
    assert s.hitl_window_seconds > 0


# ─────────────────────────── cost tracker ───────────────────────────


def test_cost_tracker_accumulates():
    t = LlmCostTracker()
    t.record(input_tokens=2000, output_tokens=400)
    t.record(input_tokens=200, cache_read_tokens=2000, output_tokens=300)
    assert t.cumulative_input_tokens == 2200
    assert t.cumulative_output_tokens == 700
    assert t.cumulative_cache_read_tokens == 2000
    # 2200 input × $1/1M + 700 output × $5/1M + 2000 cache_read × $0.10/1M
    expected = 2200e-6 + 700 * 5e-6 + 2000 * 0.10e-6
    assert t.estimated_spend_usd == pytest.approx(expected, abs=1e-9)


def test_cost_tracker_snapshot_fields():
    t = LlmCostTracker()
    t.record(input_tokens=1000, output_tokens=200)
    t.reject()
    s = t.snapshot()
    assert s["calls"] == 1
    assert s["rejected"] == 1
    assert s["input_tokens"] == 1000
    assert "estimated_spend_usd" in s


# ─────────────────────────── multi-event drain ───────────────────────────


@pytest.mark.asyncio
async def test_multiple_events_processed_per_tick():
    ctx = _ctx(
        anthropic_response=_buy_response_json(),
        events=[_filing(), _news(), _filing("MSFT")],
    )
    # MSFT filing has no ticker resolved → wait, we passed ticker="MSFT"
    # so all three should produce proposals.
    s = LlmEventStrategy()
    proposals = await _collect(s.emit_proposals(ctx))
    assert len(proposals) == 3


@pytest.mark.asyncio
async def test_drain_max_items_respected():
    s = LlmEventStrategy(config=LlmEventConfig(max_events_per_tick=2))
    ctx = _ctx(
        anthropic_response=_buy_response_json(),
        events=[_filing()],
    )
    await _collect(s.emit_proposals(ctx))
    # The strategy passes max_events_per_tick to drain_available.
    ctx.event_router.drain_available.assert_awaited_with(max_items=2)


# ─────────────────────────── health() snapshot ───────────────────────────


def test_health_includes_cost_and_config():
    s = LlmEventStrategy()
    h = s.health()
    assert "cost" in h
    assert h["requires_hitl"] is True
    assert "min_confidence" in h
    assert "prompt_version" in h
