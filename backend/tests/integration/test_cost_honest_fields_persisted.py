"""Cost-honest fields are persisted to the trades table.

P.14 F3 acceptance:
> Submit one proposal, verify `trades.expected_edge_dollars IS NOT NULL`
> and matches what `_dispatch_sizer` computed.

Without this fix, the migration 0008 columns added in P.11 stayed NULL
forever — `EdgeAttributionPanel` and `CostDragPanel` always rendered "—".
"""
from __future__ import annotations
from unittest.mock import MagicMock

import pytest
import pytest_asyncio

from app.modules.market_data.demo_broker import DemoBroker
from app.modules.strategies.base import (
    BracketSpec,
    SizeHint,
    TradeProposal,
)


@pytest_asyncio.fixture
async def demo_app(monkeypatch, tmp_path):
    monkeypatch.setenv("ALPACA_KEY", "")
    monkeypatch.setenv("ALPACA_SECRET", "")
    monkeypatch.setenv("MODE", "DEMO")
    monkeypatch.setenv("DEMO_REPLAY_LOOP", "0")
    monkeypatch.setenv(
        "DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'app.db'}"
    )
    monkeypatch.chdir(tmp_path)

    from app.config import Settings
    from app.main import create_app

    # P.62.E4 — let lifespan bootstrap own the schema (no pre-create_all, which
    # collided with the alembic upgrade → "table trades already exists").
    app = create_app()
    app.state.settings = Settings(
        alpaca_key="",
        alpaca_secret="",
        mode="DEMO",
        demo_replay_loop=False,
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'app.db'}",
    )
    from app.lifespan import lifespan as lifespan_cm

    async with lifespan_cm(app):
        # P.62.E4 — stop the background tick loop so the direct _handle_proposal
        # call isn't raced, and mark the synthetic "TEST" strategy proven so the
        # P.61 conviction gate (DEMO) doesn't suppress it to $0 before the
        # cost-honest writeback under test runs.
        orch = app.state.orchestrator
        await orch.stop()
        if getattr(orch, "conviction_gate", None) is not None:
            orch.conviction_gate.proven.add("TEST")
        yield app


@pytest.mark.asyncio
async def test_proposal_writeback_populates_cost_honest_fields(demo_app):
    """End-to-end: a proposal goes through orchestrator → executor.submit →
    DB row insert; the writeback step then fills in expected_edge_dollars,
    expected_costs_dollars, cost_drag_bps, vol_target_mult, regime_at_entry.
    """
    orch = demo_app.state.orchestrator
    alpaca: DemoBroker = demo_app.state.alpaca
    alpaca._last_price["AAPL"] = 100.0

    # Build a proposal as a real strategy would.
    # Absolute stop/target levels so the test doesn't depend on
    # MarketData's ATR (which is empty in a fresh-boot demo).
    proposal = TradeProposal(
        strategy_id="TEST",
        tenant_id="default",
        symbol="AAPL",
        side="BUY",
        size_hint=SizeHint.fixed(10),  # bypass equity-based sizer
        bracket=BracketSpec(
            entry_price=100.0,
            stop_price=99.0,
            target_price=102.0,
            max_hold_seconds=3600,
        ),
        rationale="cost-honest test",
        confidence=0.6,
        extra={"vol_mult": 0.75},
    )

    # Manually fabricate a slot for this strategy (the orchestrator's
    # _handle_proposal expects an open StrategySlot).
    from app.modules.strategies.orchestrator import StrategySlot

    slot = StrategySlot(strategy=MagicMock())
    slot.strategy.id = "TEST"
    # MagicMock auto-creates truthy attributes; pin the booleans the
    # orchestrator reads off the strategy: requires_hitl=False so the HITL gate
    # (T1.D) doesn't park this proposal, and visual_only=False so the P.61
    # visual-only gate doesn't early-return it as a no-op heartbeat.
    slot.strategy.requires_hitl = False
    slot.strategy.visual_only = False

    await orch._handle_proposal(slot, proposal)

    # Pull the row back; verify the new columns are non-null.
    rows = await orch.executor.trades.list_recent(limit=10)
    aapl_rows = [r for r in rows if r.symbol == "AAPL"]
    assert aapl_rows, "expected at least one AAPL trade row"
    row = aapl_rows[0]
    assert row.expected_edge_dollars is not None, (
        "expected_edge_dollars should be populated by the writeback"
    )
    assert row.expected_costs_dollars is not None
    assert row.cost_drag_bps is not None
    assert row.vol_target_mult == pytest.approx(0.75)
    # `regime_at_entry` is only populated when the regime detector wires
    # a current regime into ctx.regime; tests without a wired detector
    # see None, which is acceptable per migration 0008's nullable shape.
