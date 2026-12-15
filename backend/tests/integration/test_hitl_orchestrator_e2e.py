"""End-to-end HITL flow through the orchestrator (T1.D).

Sequence:
  1. Strategy emits a proposal with `requires_hitl=True`.
  2. Orchestrator's HITL gate parks it in `pending_review` instead of
     submitting → no trade row.
  3. Operator approves the row via `PendingReviewRepo.decide(...)`.
  4. Next orchestrator tick picks up the APPROVED row, re-dispatches
     through `_handle_proposal`, and the executor finally inserts a trade.

Also covers:
  - HITL audit row (`HITL_REVIEW_REQUESTED`) is written.
  - Re-dispatched proposal carries `extra._hitl_review_id` so the gate
    doesn't infinite-loop.
  - Rejected reviews never produce a trade.
"""
from __future__ import annotations
from datetime import datetime

import pytest
import pytest_asyncio
from unittest.mock import MagicMock

from app.modules.market_data.demo_broker import DemoBroker
from app.modules.strategies.base import (
    BracketSpec,
    SizeHint,
    TradeProposal,
)
from app.modules.strategies.orchestrator import StrategySlot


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

    # P.62.E4 — do NOT pre-create the schema here. lifespan's bootstrap owns it;
    # a Base.metadata.create_all without an alembic stamp made bootstrap re-run
    # migration 0001's CREATE TABLE trades against the populated DB → "table
    # trades already exists".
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
        # P.62.E4 — halt the background tick loop so these tests' direct
        # _handle_proposal / _dispatch_approved_reviews calls aren't raced by
        # the loop (which would also `await` the injected MagicMock slot). And
        # mark LLM_EVENT proven so the P.61 conviction gate (which runs BEFORE
        # the HITL park in DEMO) doesn't suppress the scored strategy to $0 —
        # these tests exercise the HITL routing layer, orthogonal to conviction.
        orch = app.state.orchestrator
        await orch.stop()
        if getattr(orch, "conviction_gate", None) is not None:
            orch.conviction_gate.proven.add("LLM_EVENT")
        yield app


def _hitl_proposal() -> TradeProposal:
    return TradeProposal(
        strategy_id="LLM_EVENT",
        tenant_id="default",
        symbol="AAPL",
        side="BUY",
        size_hint=SizeHint.fixed(10),
        bracket=BracketSpec(
            entry_price=100.0,
            stop_price=99.0,
            target_price=102.0,
            max_hold_seconds=3600,
        ),
        rationale="LLM thesis: 8-K reveals revenue beat",
        confidence=0.65,
    )


def _hitl_slot() -> StrategySlot:
    strategy = MagicMock()
    strategy.id = "LLM_EVENT"
    strategy.requires_hitl = True
    strategy.hitl_window_seconds = 900
    # P.62.E4 — a bare MagicMock returns a TRUTHY child for every attr, so the
    # P.61 visual-only gate (orchestrator._handle_proposal, "if
    # getattr(slot.strategy, 'visual_only', False)") would early-return the
    # proposal as a no-op heartbeat before the HITL park/dispatch ever runs.
    # Pin the boolean gates the orchestrator reads off the strategy.
    strategy.visual_only = False
    return StrategySlot(strategy=strategy)


# ─────────────────────────── PARK ───────────────────────────


@pytest.mark.asyncio
async def test_proposal_with_requires_hitl_is_parked_not_submitted(demo_app):
    """The orchestrator's HITL gate intercepts; no trade row created."""
    orch = demo_app.state.orchestrator
    orch.slots["LLM_EVENT"] = _hitl_slot()
    alpaca: DemoBroker = demo_app.state.alpaca
    alpaca._last_price["AAPL"] = 100.0

    await orch._handle_proposal(orch.slots["LLM_EVENT"], _hitl_proposal())

    # No trade row in trades table.
    trades = await orch.executor.trades.list_recent(limit=10)
    assert all(t.symbol != "AAPL" for t in trades), (
        "HITL gate failed — proposal was submitted before approval"
    )

    # Pending-review row created.
    from app.db.repos.pending_review_repo import PendingReviewRepo
    repo = PendingReviewRepo(orch.db)
    pending = await repo.list_pending(tenant_id="default")
    assert len(pending) == 1
    assert pending[0].strategy_id == "LLM_EVENT"
    assert pending[0].decision == "PENDING"


@pytest.mark.asyncio
async def test_hitl_review_requested_audit_row_written(demo_app):
    orch = demo_app.state.orchestrator
    orch.slots["LLM_EVENT"] = _hitl_slot()
    demo_app.state.alpaca._last_price["AAPL"] = 100.0

    await orch._handle_proposal(orch.slots["LLM_EVENT"], _hitl_proposal())

    rows = await demo_app.state.audit_repo.recent(limit=20)
    actions = [r.action for r in rows]
    assert "HITL_REVIEW_REQUESTED" in actions


# ─────────────────────────── APPROVE → DISPATCH → SUBMIT ───────────────────────────


@pytest.mark.asyncio
async def test_approved_review_dispatches_on_next_tick(demo_app):
    """Operator approves a parked row; orchestrator dispatches on a tick
    and the executor inserts a trade row."""
    orch = demo_app.state.orchestrator
    # Pause the background tick loop so we can drive dispatch deterministically
    # — otherwise the loop runs every 10ms and races our explicit call.
    await orch.pause()
    orch.slots["LLM_EVENT"] = _hitl_slot()
    demo_app.state.alpaca._last_price["AAPL"] = 100.0

    await orch._handle_proposal(orch.slots["LLM_EVENT"], _hitl_proposal())

    from app.db.repos.pending_review_repo import APPROVED, PendingReviewRepo
    repo = PendingReviewRepo(orch.db)
    pending = await repo.list_pending(tenant_id="default")
    review_id = pending[0].id

    # Operator approves.
    await repo.decide(review_id, decision=APPROVED, by="operator")

    # Orchestrator dispatches on the explicit call (pause prevented the
    # background loop from beating us to it).
    n = await orch._dispatch_approved_reviews()
    assert n == 1

    trades = await orch.executor.trades.list_recent(limit=10)
    aapl = [t for t in trades if t.symbol == "AAPL"]
    assert len(aapl) == 1, "approved review did not produce a trade"

    trades = await orch.executor.trades.list_recent(limit=10)
    aapl = [t for t in trades if t.symbol == "AAPL"]
    assert len(aapl) == 1, "approved review did not produce a trade"


@pytest.mark.asyncio
async def test_rejected_review_does_not_dispatch(demo_app):
    orch = demo_app.state.orchestrator
    orch.slots["LLM_EVENT"] = _hitl_slot()
    demo_app.state.alpaca._last_price["AAPL"] = 100.0

    await orch._handle_proposal(orch.slots["LLM_EVENT"], _hitl_proposal())

    from app.db.repos.pending_review_repo import REJECTED, PendingReviewRepo
    repo = PendingReviewRepo(orch.db)
    pending = await repo.list_pending(tenant_id="default")
    await repo.decide(
        pending[0].id, decision=REJECTED, reason="thesis weak"
    )

    n = await orch._dispatch_approved_reviews()
    assert n == 0
    trades = await orch.executor.trades.list_recent(limit=10)
    assert all(t.symbol != "AAPL" for t in trades)


@pytest.mark.asyncio
async def test_dispatched_review_does_not_re_fire_on_subsequent_ticks(demo_app):
    """The dispatch marker prevents re-dispatch on the next tick."""
    orch = demo_app.state.orchestrator
    await orch.pause()  # deterministic dispatch — see explanatory comment in sibling test
    orch.slots["LLM_EVENT"] = _hitl_slot()
    demo_app.state.alpaca._last_price["AAPL"] = 100.0

    await orch._handle_proposal(orch.slots["LLM_EVENT"], _hitl_proposal())

    from app.db.repos.pending_review_repo import APPROVED, PendingReviewRepo
    repo = PendingReviewRepo(orch.db)
    pending = await repo.list_pending(tenant_id="default")
    await repo.decide(pending[0].id, decision=APPROVED)

    n_first = await orch._dispatch_approved_reviews()
    n_second = await orch._dispatch_approved_reviews()
    assert n_first == 1
    assert n_second == 0  # marker prevents replay


@pytest.mark.asyncio
async def test_approved_after_window_is_expired_not_dispatched(demo_app):
    """P.66 A3 — an approval acted on AFTER the review window must not
    dispatch a stale trade; the dispatch loop flips it to EXPIRED."""
    from datetime import UTC, timedelta

    from app.db.models import PendingReviewModel
    from app.db.repos.pending_review_repo import (
        APPROVED,
        EXPIRED,
        PendingReviewRepo,
    )

    orch = demo_app.state.orchestrator
    await orch.pause()
    orch.slots["LLM_EVENT"] = _hitl_slot()
    demo_app.state.alpaca._last_price["AAPL"] = 100.0
    await orch._handle_proposal(orch.slots["LLM_EVENT"], _hitl_proposal())

    repo = PendingReviewRepo(orch.db)
    review_id = (await repo.list_pending(tenant_id="default"))[0].id

    # Force the window into the past, THEN approve (a late approval / the
    # inter-tick gap). decide() does not re-check the window — the dispatch
    # guard must.
    async with orch.db.session() as s:
        obj = await s.get(PendingReviewModel, review_id)
        obj.decision_window_until = datetime.now(UTC).replace(
            tzinfo=None
        ) - timedelta(seconds=30)
        await s.commit()
    await repo.decide(review_id, decision=APPROVED, by="operator")

    n = await orch._dispatch_approved_reviews()
    assert n == 0  # stale approval NOT dispatched
    async with orch.db.session() as s:
        obj = await s.get(PendingReviewModel, review_id)
        assert obj.decision == EXPIRED
        assert "expired_after_window" in (obj.decided_reason or "")
    trades = await orch.executor.trades.list_recent(limit=10)
    assert all(t.symbol != "AAPL" for t in trades)


@pytest.mark.asyncio
async def test_dispatch_failure_closes_review_to_expired_not_zombie(
    demo_app, monkeypatch
):
    """P.66 A2 — a dispatch failure closes the APPROVED row to the terminal
    EXPIRED state (with a [dispatch_failed:] reason) instead of leaving a
    silent APPROVED+[dispatched] zombie skipped forever."""
    from app.db.models import PendingReviewModel
    from app.db.repos.pending_review_repo import (
        APPROVED,
        EXPIRED,
        PendingReviewRepo,
    )

    orch = demo_app.state.orchestrator
    await orch.pause()
    orch.slots["LLM_EVENT"] = _hitl_slot()
    demo_app.state.alpaca._last_price["AAPL"] = 100.0
    await orch._handle_proposal(orch.slots["LLM_EVENT"], _hitl_proposal())

    repo = PendingReviewRepo(orch.db)
    review_id = (await repo.list_pending(tenant_id="default"))[0].id
    await repo.decide(review_id, decision=APPROVED, by="operator")

    async def _boom(*a, **k):
        raise RuntimeError("simulated dispatch failure")

    monkeypatch.setattr(orch, "_handle_proposal", _boom)

    n = await orch._dispatch_approved_reviews()
    assert n == 0
    async with orch.db.session() as s:
        obj = await s.get(PendingReviewModel, review_id)
        assert obj.decision == EXPIRED
        assert "dispatch_failed" in (obj.decided_reason or "")


# ─────────────────────────── P.101 B3 — MODE STAMP ───────────────────────────


@pytest.mark.asyncio
async def test_park_stamps_the_proposal_mode(demo_app):
    """P.101 B3 — the parked row records the mode the proposal was made in."""
    from app.db.repos.pending_review_repo import PendingReviewRepo

    orch = demo_app.state.orchestrator
    orch.slots["LLM_EVENT"] = _hitl_slot()
    demo_app.state.alpaca._last_price["AAPL"] = 100.0
    await orch._handle_proposal(orch.slots["LLM_EVENT"], _hitl_proposal())

    row = (await PendingReviewRepo(orch.db).list_pending(tenant_id="default"))[0]
    assert (row.extra_json or {}).get("mode") == "DEMO"


@pytest.mark.asyncio
async def test_approval_from_another_mode_is_refused_not_dispatched(demo_app):
    """P.101 B3 — a proposal approved after a mode switch never dispatches
    into the new mode; the row closes to EXPIRED [mode_mismatch]."""
    from app.db.models import PendingReviewModel
    from app.db.repos.pending_review_repo import (
        APPROVED,
        EXPIRED,
        PendingReviewRepo,
    )

    orch = demo_app.state.orchestrator
    await orch.pause()
    orch.slots["LLM_EVENT"] = _hitl_slot()
    demo_app.state.alpaca._last_price["AAPL"] = 100.0
    await orch._handle_proposal(orch.slots["LLM_EVENT"], _hitl_proposal())

    repo = PendingReviewRepo(orch.db)
    review_id = (await repo.list_pending(tenant_id="default"))[0].id
    async with orch.db.session() as s:
        obj = await s.get(PendingReviewModel, review_id)
        obj.extra_json = {**(obj.extra_json or {}), "mode": "PAPER"}
        await s.commit()
    await repo.decide(review_id, decision=APPROVED, by="operator")

    n = await orch._dispatch_approved_reviews()
    assert n == 0
    async with orch.db.session() as s:
        obj = await s.get(PendingReviewModel, review_id)
        assert obj.decision == EXPIRED
        assert "[mode_mismatch]" in (obj.decided_reason or "")
    trades = await orch.executor.trades.list_recent(limit=10)
    assert all(t.symbol != "AAPL" for t in trades)


@pytest.mark.asyncio
async def test_unstamped_approval_is_refused_in_live_only(demo_app, monkeypatch):
    """P.101 B3 — a pre-p50.1 row (no mode stamp) is refused when the engine
    is in LIVE; in DEMO/PAPER it still dispatches as before."""
    from app.db.models import PendingReviewModel
    from app.db.repos.pending_review_repo import (
        APPROVED,
        EXPIRED,
        PendingReviewRepo,
    )

    orch = demo_app.state.orchestrator
    await orch.pause()
    orch.slots["LLM_EVENT"] = _hitl_slot()
    demo_app.state.alpaca._last_price["AAPL"] = 100.0
    await orch._handle_proposal(orch.slots["LLM_EVENT"], _hitl_proposal())

    repo = PendingReviewRepo(orch.db)
    review_id = (await repo.list_pending(tenant_id="default"))[0].id
    async with orch.db.session() as s:
        obj = await s.get(PendingReviewModel, review_id)
        obj.extra_json = {
            k: v for k, v in (obj.extra_json or {}).items() if k != "mode"
        }
        await s.commit()
    await repo.decide(review_id, decision=APPROVED, by="operator")

    monkeypatch.setattr(orch, "_executor_mode", lambda: "LIVE")
    assert await orch._dispatch_approved_reviews() == 0
    async with orch.db.session() as s:
        obj = await s.get(PendingReviewModel, review_id)
        assert obj.decision == EXPIRED
        assert "[mode_unstamped]" in (obj.decided_reason or "")
