"""P.29 — CounterfactualForkRunner unit tests."""
from __future__ import annotations
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.db.repos.counterfactual_fork_repo import CounterfactualForkRepo
from app.modules.learning.counterfactual_fork import CounterfactualForkRunner


class _FakeAudit:
    def __init__(self):
        self.calls: list[dict] = []

    async def record(self, *, action, user="", payload=None):
        self.calls.append({"action": action, "payload": payload or {}})


@pytest.mark.asyncio
async def test_open_for_review_creates_fork(db) -> None:
    repo = CounterfactualForkRepo(db)
    audit = _FakeAudit()
    runner = CounterfactualForkRunner(
        repo=repo, trades_repo=None, audit_logger=audit
    )
    fid = await runner.open_for_review(
        review_id=1,
        strategy_id="MOMENTUM_V2",
        proposal_kind="PARAM_ADJUSTMENT",
        proposed_change={"param": "min_score", "to_value": 1.7},
    )
    assert fid > 0
    actions = [c["action"] for c in audit.calls]
    assert "COUNTERFACTUAL_FORK_OPENED" in actions
    active = await repo.list_active()
    assert len(active) == 1


@pytest.mark.asyncio
async def test_collapse_due_skips_fresh_forks(db) -> None:
    repo = CounterfactualForkRepo(db)
    audit = _FakeAudit()
    runner = CounterfactualForkRunner(
        repo=repo, trades_repo=None, audit_logger=audit, ttl_days=7
    )
    await runner.open_for_review(
        review_id=1,
        strategy_id="X",
        proposal_kind="PARAM_ADJUSTMENT",
        proposed_change={},
    )
    # Fresh fork — should NOT be collapsed.
    collapsed = await runner.collapse_due()
    assert collapsed == []
    active = await repo.list_active()
    assert len(active) == 1


@pytest.mark.asyncio
async def test_collapse_due_collapses_after_ttl(db) -> None:
    repo = CounterfactualForkRepo(db)
    audit = _FakeAudit()
    # TTL = 0 days so any fork is immediately due.
    runner = CounterfactualForkRunner(
        repo=repo, trades_repo=None, audit_logger=audit, ttl_days=0
    )
    fid = await runner.open_for_review(
        review_id=1,
        strategy_id="X",
        proposal_kind="STRATEGY_DISABLE",
        proposed_change={"reason": "test"},
    )
    # Force "now" forward by 1 day
    future = datetime.now(timezone.utc) + timedelta(days=1)
    collapsed = await runner.collapse_due(now=future)
    assert len(collapsed) == 1
    assert collapsed[0].id == fid
    assert collapsed[0].ts_collapsed is not None
    actions = [c["action"] for c in audit.calls]
    assert "COUNTERFACTUAL_FORK_COLLAPSED" in actions


@pytest.mark.asyncio
async def test_strategy_disable_verdict_sets_counterfactual_zero(db) -> None:
    repo = CounterfactualForkRepo(db)

    # Trades repo with a couple of fixture trades
    class _FakeTrades:
        async def list_recent(self, limit=2000):
            # Trades AFTER fork open (the runner filters by entry_time >= ts_started).
            base = datetime.now(timezone.utc) + timedelta(hours=1)
            return [
                SimpleNamespace(
                    pnl=50.0,
                    entry_time=base,
                    signal_tags=["strat:X"],
                ),
                SimpleNamespace(
                    pnl=-20.0,
                    entry_time=base + timedelta(minutes=30),
                    signal_tags=["strat:X"],
                ),
            ]

    runner = CounterfactualForkRunner(
        repo=repo,
        trades_repo=_FakeTrades(),
        audit_logger=None,
        ttl_days=0,
    )
    await runner.open_for_review(
        review_id=1,
        strategy_id="X",
        proposal_kind="STRATEGY_DISABLE",
        proposed_change={},
    )
    # Force forward
    future = datetime.now(timezone.utc) + timedelta(days=1)
    collapsed = await runner.collapse_due(now=future)
    assert len(collapsed) == 1
    row = collapsed[0]
    # Canonical = strategy DID run = 50 + (-20) = 30
    assert row.canonical_pnl == pytest.approx(30.0)
    # Counterfactual for STRATEGY_DISABLE = 0
    assert row.counterfactual_pnl == pytest.approx(0.0)
    assert row.delta == pytest.approx(-30.0)
