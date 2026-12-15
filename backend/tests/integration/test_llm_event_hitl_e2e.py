"""End-to-end LlmEventStrategy → HITL → executor flow (P.C.S3 acceptance).

Per pivot plan §P.13.4: "End-to-end HITL test passes."

Sequence under test:
  1. EventRouter has a Filing event queued.
  2. LlmEventStrategy emits a TradeProposal (mocked Anthropic returns a
     pre-baked typed thesis).
  3. Orchestrator's HITL gate (T1.D) parks the proposal in pending_review
     because LlmEventStrategy.requires_hitl=True.
  4. Operator approves the row via PendingReviewRepo.decide.
  5. Orchestrator's _dispatch_approved_reviews picks it up on the next tick.
  6. Executor inserts a trade row.
  7. Cost-honest fields (P.14 F3) are populated on the trade row.

The whole loop uses the DEMO broker so no real network calls are made.
"""
from __future__ import annotations
import json
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio

from app.modules.market_data.events import Filing


@pytest_asyncio.fixture
async def demo_app(monkeypatch, tmp_path):
    """Boot the full demo lifespan with EDGAR enabled (event router wired)."""
    monkeypatch.setenv("ALPACA_KEY", "")
    monkeypatch.setenv("ALPACA_SECRET", "")
    monkeypatch.setenv("MODE", "DEMO")
    monkeypatch.setenv("DEMO_REPLAY_LOOP", "0")
    monkeypatch.setenv("EDGAR_USER_AGENT", "TRA Trading test@example.com")
    monkeypatch.setenv(
        "DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'app.db'}"
    )
    monkeypatch.chdir(tmp_path)

    from app.config import Settings
    from app.main import create_app

    # P.98 (integration sweep) — the P.62.E4 fixture fix, applied to this
    # sibling file, which never received it. Do NOT pre-create the schema:
    # lifespan's bootstrap owns it, and a create_all without an alembic stamp
    # made bootstrap re-run migration 0001 ("table trades already exists").
    app = create_app()
    app.state.settings = Settings(
        alpaca_key="",
        alpaca_secret="",
        mode="DEMO",
        demo_replay_loop=False,
        edgar_user_agent="TRA Trading test@example.com",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'app.db'}",
    )
    from app.lifespan import lifespan as lifespan_cm

    async with lifespan_cm(app):
        # P.62.E4 pattern — halt the background tick loop so these tests'
        # direct _handle_proposal / _dispatch_approved_reviews calls aren't
        # raced, and mark LLM_EVENT proven: the conviction gate runs BEFORE
        # the HITL park, and LLM_EVENT is not registered at boot without an
        # Anthropic key, so the P.76 one-time unlock never seeded it. These
        # tests exercise HITL routing, which is orthogonal to conviction.
        orch = app.state.orchestrator
        await orch.stop()
        if getattr(orch, "conviction_gate", None) is not None:
            orch.conviction_gate.proven.add("LLM_EVENT")
        yield app


def _aapl_filing() -> Filing:
    return Filing(
        cik="0000320193",
        ticker="AAPL",
        form="8-K",
        items=("2.02",),
        accession_number="0000320193-26-000001",
        filed_at=datetime(2026, 4, 29, 13, 30, tzinfo=timezone.utc),
        title="8-K - Apple Inc. (0000320193) (Filer)",
        url="https://example/aapl-8k",
        summary="Item 2.02: Q1 revenue $124B vs $120B est",
    )


def _buy_thesis_json() -> str:
    return json.dumps(
        {
            "direction": "BUY",
            "confidence": 0.78,
            "entry": 195.40,
            "stop": 190.51,
            "target": 204.42,
            "thesis": "Q1 beat: revenue $124B vs $120B est, +18% YoY services.",
            "risk_factors": ["Pre-market may have priced in"],
        }
    )


# ─────────────────────────── 1. event → park ───────────────────────────


@pytest.mark.asyncio
async def test_event_drives_full_hitl_pipeline(demo_app):
    orch = demo_app.state.orchestrator
    # Pause the background tick loop — we drive everything explicitly so
    # there's no race between us and `_dispatch_approved_reviews`.
    await orch.pause()

    # Boot is missing the LLM_EVENT slot when anthropic isn't wired (real
    # demo behavior). Inject our own with a stubbed strategy that emits
    # one proposal then nothing — same shape as LlmEventStrategy after
    # parsing the canned thesis.
    from app.modules.strategies.llm_event import LlmEventStrategy
    from app.modules.strategies.orchestrator import StrategySlot

    # Construct a real LlmEventStrategy and wire a fake Anthropic client.
    strategy = LlmEventStrategy()
    orch.slots["LLM_EVENT"] = StrategySlot(strategy=strategy)

    # Inject the AAPL filing into the EventRouter.
    router = demo_app.state.event_router
    assert router is not None
    await router._enqueue(_aapl_filing(), source="edgar")

    # Override the anthropic client with a stub that returns the canned thesis.
    fake_anthropic = MagicMock()
    fake_anthropic.available = True
    fake_anthropic.synthesize = AsyncMock(return_value=_buy_thesis_json())
    orch.anthropic = fake_anthropic
    demo_app.state.anthropic = fake_anthropic

    # Drive one strategy tick — the event drains, the LLM is called, the
    # parser succeeds, the orchestrator's HITL gate parks the proposal.
    ctx = await orch._build_ctx()
    proposals = []
    async for p in strategy.emit_proposals(ctx):
        proposals.append(p)
    # The strategy yielded a proposal; now route it through the orchestrator.
    assert len(proposals) == 1
    await orch._handle_proposal(orch.slots["LLM_EVENT"], proposals[0])

    # The proposal should NOT be a trade yet — it's parked in pending_review.
    trades_open = await orch.executor.trades.list_recent(limit=10)
    assert all(t.symbol != "AAPL" for t in trades_open), (
        "HITL gate failed — proposal submitted before approval"
    )

    from app.db.repos.pending_review_repo import PendingReviewRepo

    repo = PendingReviewRepo(orch.db)
    pending = await repo.list_pending(tenant_id="default")
    assert len(pending) == 1
    assert pending[0].strategy_id == "LLM_EVENT"
    assert pending[0].symbol == "AAPL"
    assert pending[0].decision == "PENDING"


# ─────────────────────────── 2. approve → dispatch ───────────────────────────


@pytest.mark.asyncio
async def test_approval_dispatches_to_executor_and_persists_cost_honest(
    demo_app,
):
    orch = demo_app.state.orchestrator
    await orch.pause()
    from app.modules.strategies.llm_event import LlmEventStrategy
    from app.modules.strategies.orchestrator import StrategySlot

    strategy = LlmEventStrategy()
    orch.slots["LLM_EVENT"] = StrategySlot(strategy=strategy)

    router = demo_app.state.event_router
    await router._enqueue(_aapl_filing(), source="edgar")

    fake_anthropic = MagicMock()
    fake_anthropic.available = True
    fake_anthropic.synthesize = AsyncMock(return_value=_buy_thesis_json())
    orch.anthropic = fake_anthropic
    demo_app.state.anthropic = fake_anthropic

    # Drive emit + park.
    ctx = await orch._build_ctx()
    proposals = []
    async for p in strategy.emit_proposals(ctx):
        proposals.append(p)
    await orch._handle_proposal(orch.slots["LLM_EVENT"], proposals[0])

    # Operator approves.
    from app.db.repos.pending_review_repo import APPROVED, PendingReviewRepo

    repo = PendingReviewRepo(orch.db)
    pending = await repo.list_pending(tenant_id="default")
    await repo.decide(pending[0].id, decision=APPROVED, by="operator")

    # Orchestrator dispatches.
    n = await orch._dispatch_approved_reviews()
    assert n == 1

    # Trade row exists.
    trades = await orch.executor.trades.list_recent(limit=10)
    aapl = [t for t in trades if t.symbol == "AAPL"]
    assert len(aapl) == 1, "approved review did not produce a trade"
    trade = aapl[0]
    # Cost-honest fields populated (P.14 F3 lives downstream of this path).
    assert trade.expected_edge_dollars is not None
    assert trade.expected_costs_dollars is not None


# ─────────────────────────── 3. malformed thesis path ───────────────────────────


@pytest.mark.asyncio
async def test_malformed_anthropic_response_audits_rejected_no_park(
    demo_app,
):
    orch = demo_app.state.orchestrator
    await orch.pause()
    from app.modules.strategies.llm_event import LlmEventStrategy
    from app.modules.strategies.orchestrator import StrategySlot

    strategy = LlmEventStrategy()
    orch.slots["LLM_EVENT"] = StrategySlot(strategy=strategy)

    router = demo_app.state.event_router
    await router._enqueue(_aapl_filing(), source="edgar")

    fake_anthropic = MagicMock()
    fake_anthropic.available = True
    fake_anthropic.synthesize = AsyncMock(return_value="this is not JSON")
    orch.anthropic = fake_anthropic
    demo_app.state.anthropic = fake_anthropic

    ctx = await orch._build_ctx()
    proposals = []
    async for p in strategy.emit_proposals(ctx):
        proposals.append(p)
    assert proposals == []

    # No park, no trade — and an LLM_THESIS_REJECTED audit row.
    rows = await demo_app.state.audit_repo.recent(limit=20)
    actions = [r.action for r in rows]
    assert "LLM_THESIS_REJECTED" in actions

    from app.db.repos.pending_review_repo import PendingReviewRepo

    repo = PendingReviewRepo(orch.db)
    pending = await repo.list_pending(tenant_id="default")
    assert pending == []
