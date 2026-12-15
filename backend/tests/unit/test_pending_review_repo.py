"""PendingReviewRepo unit tests — create / list / decide / expire flow.

Per pivot plan §T1.D / §P.13.3.
"""
from __future__ import annotations
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import pytest_asyncio

from app.db.models import Base
from app.db.repos.pending_review_repo import (
    APPROVED,
    PENDING,
    PendingReviewRepo,
    REJECTED,
)
from app.db.session import Database


@pytest_asyncio.fixture
async def db(tmp_path: Path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'pr.db'}"
    d = await Database.connect(url)
    await d.run_pragmas()
    async with d.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield d
    await d.close()


def _payload(**overrides):
    base = dict(
        tenant_id="default",
        strategy_id="LLM_EVENT",
        symbol="AAPL",
        side="BUY",
        proposal_json={"symbol": "AAPL", "side": "BUY"},
        rationale="LLM thesis: 8-K shows revenue beat",
        confidence=0.65,
        extra_json={"thesis_source": "EDGAR"},
        window_seconds=900,
    )
    base.update(overrides)
    return base


# ─────────────────────── happy path ───────────────────────


@pytest.mark.asyncio
async def test_create_returns_id_and_persists_pending(db):
    repo = PendingReviewRepo(db)
    rid = await repo.create(**_payload())
    assert rid > 0
    row = await repo.get(rid)
    assert row is not None
    assert row.decision == PENDING
    assert row.symbol == "AAPL"
    assert row.confidence == 0.65


@pytest.mark.asyncio
async def test_list_pending_filters_by_decision(db):
    repo = PendingReviewRepo(db)
    rid_a = await repo.create(**_payload(symbol="AAPL"))
    rid_b = await repo.create(**_payload(symbol="MSFT"))
    rid_c = await repo.create(**_payload(symbol="NVDA"))
    await repo.decide(rid_b, decision=APPROVED, reason="trader confirmed")
    pending = await repo.list_pending(tenant_id="default")
    pending_ids = {r.id for r in pending}
    assert rid_a in pending_ids
    assert rid_c in pending_ids
    assert rid_b not in pending_ids


@pytest.mark.asyncio
async def test_list_pending_filters_by_strategy(db):
    repo = PendingReviewRepo(db)
    await repo.create(**_payload(strategy_id="LLM_EVENT", symbol="AAPL"))
    await repo.create(**_payload(strategy_id="OTHER", symbol="MSFT"))
    only_llm = await repo.list_pending(
        tenant_id="default", strategy_id="LLM_EVENT"
    )
    assert all(r.strategy_id == "LLM_EVENT" for r in only_llm)
    assert len(only_llm) == 1


# ─────────────────────── decide ───────────────────────


@pytest.mark.asyncio
async def test_decide_approve(db):
    repo = PendingReviewRepo(db)
    rid = await repo.create(**_payload())
    row = await repo.decide(rid, decision=APPROVED, by="alice")
    assert row.decision == APPROVED
    assert row.decided_by == "alice"
    assert row.decided_at is not None


@pytest.mark.asyncio
async def test_decide_reject(db):
    repo = PendingReviewRepo(db)
    rid = await repo.create(**_payload())
    row = await repo.decide(rid, decision=REJECTED, reason="weak thesis")
    assert row.decision == REJECTED
    assert row.decided_reason == "weak thesis"


@pytest.mark.asyncio
async def test_decide_idempotent_returns_existing_state(db):
    repo = PendingReviewRepo(db)
    rid = await repo.create(**_payload())
    await repo.decide(rid, decision=APPROVED, by="alice")
    # Second call returns the existing row unchanged.
    row = await repo.decide(rid, decision=REJECTED, by="bob")
    assert row.decision == APPROVED  # unchanged
    assert row.decided_by == "alice"  # unchanged


@pytest.mark.asyncio
async def test_decide_invalid_value_raises(db):
    repo = PendingReviewRepo(db)
    rid = await repo.create(**_payload())
    with pytest.raises(ValueError):
        await repo.decide(rid, decision="MAYBE")  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_decide_unknown_id_returns_none(db):
    repo = PendingReviewRepo(db)
    out = await repo.decide(99999, decision=APPROVED)
    assert out is None


# ─────────────────────── expire stale ───────────────────────


@pytest.mark.asyncio
async def test_expire_stale_flips_only_past_window(db):
    repo = PendingReviewRepo(db)
    # Past-window row
    rid_old = await repo.create(
        **_payload(window_seconds=1),
        proposed_at=datetime.now(timezone.utc) - timedelta(seconds=120),
    )
    # Fresh row (15 min window)
    rid_new = await repo.create(**_payload(window_seconds=900))

    n = await repo.expire_stale()
    assert n == 1

    old_row = await repo.get(rid_old)
    assert old_row.decision == "EXPIRED"
    assert old_row.decided_by == "system"

    new_row = await repo.get(rid_new)
    assert new_row.decision == PENDING


@pytest.mark.asyncio
async def test_expire_stale_idempotent(db):
    repo = PendingReviewRepo(db)
    await repo.create(
        **_payload(window_seconds=1),
        proposed_at=datetime.now(timezone.utc) - timedelta(seconds=120),
    )
    n1 = await repo.expire_stale()
    n2 = await repo.expire_stale()
    assert n1 == 1
    assert n2 == 0


# ─────────────────────── recent (audit pane) ───────────────────────


@pytest.mark.asyncio
async def test_list_recent_returns_decided_and_pending(db):
    repo = PendingReviewRepo(db)
    rid_a = await repo.create(**_payload(symbol="AAPL"))
    rid_b = await repo.create(**_payload(symbol="MSFT"))
    await repo.decide(rid_a, decision=APPROVED)
    rows = await repo.list_recent(tenant_id="default")
    assert {r.id for r in rows} >= {rid_a, rid_b}
