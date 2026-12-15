"""Unit tests for the P.27.D RefineHistory ring buffer."""
from __future__ import annotations
from typing import Any

import pytest

from app.modules.strategies.llm.refine_history import (
    RefineEntry,
    RefineHistory,
)


class _FakeStateRepo:
    def __init__(self, store: dict[str, Any] | None = None) -> None:
        self.store: dict[str, Any] = dict(store or {})

    async def get(self, key: str):
        return self.store.get(key)

    async def set(self, key: str, value):
        self.store[key] = value


@pytest.mark.asyncio
async def test_append_then_read_returns_entry():
    repo = _FakeStateRepo()
    h = RefineHistory(engine_state_repo=repo)
    await h.append(
        RefineEntry(
            ts="2026-04-30T15:00:00+00:00",
            summary="ok",
            n_proposals=2,
            kinds=["ADJUST_PARAM", "NO_ACTION"],
            queued_review_ids=[5],
        )
    )
    out = await h.all()
    assert len(out) == 1
    assert out[0].summary == "ok"
    assert out[0].queued_review_ids == [5]


@pytest.mark.asyncio
async def test_last_k_returns_most_recent_first():
    repo = _FakeStateRepo()
    h = RefineHistory(engine_state_repo=repo)
    for i in range(3):
        await h.append(
            RefineEntry(
                ts=f"2026-04-30T1{i}:00:00+00:00",
                summary=f"call {i}",
                n_proposals=1,
            )
        )
    out = await h.last_k(k=2)
    assert len(out) == 2
    assert out[0].summary == "call 2"
    assert out[1].summary == "call 1"


@pytest.mark.asyncio
async def test_append_prunes_to_max_entries():
    repo = _FakeStateRepo()
    h = RefineHistory(engine_state_repo=repo, max_entries=3)
    for i in range(5):
        await h.append(
            RefineEntry(
                ts=f"2026-04-30T1{i}:00:00+00:00",
                summary=f"call {i}",
                n_proposals=1,
            )
        )
    out = await h.all()
    assert len(out) == 3
    # Oldest two pruned.
    summaries = [e.summary for e in out]
    assert summaries == ["call 2", "call 3", "call 4"]


@pytest.mark.asyncio
async def test_record_outcome_updates_correct_entry():
    repo = _FakeStateRepo()
    h = RefineHistory(engine_state_repo=repo)
    await h.append(
        RefineEntry(
            ts="2026-04-30T10:00:00+00:00",
            summary="had a tune",
            n_proposals=1,
            queued_review_ids=[42],
        )
    )
    ok = await h.record_outcome(
        review_id=42, decision="APPROVED", outcome_summary="cost-drag dropped"
    )
    assert ok is True
    out = await h.all()
    assert len(out[0].outcomes) == 1
    assert out[0].outcomes[0]["review_id"] == 42
    assert out[0].outcomes[0]["decision"] == "APPROVED"


@pytest.mark.asyncio
async def test_record_outcome_idempotent():
    """Recording the same review_id twice replaces the old entry,
    not append it."""
    repo = _FakeStateRepo()
    h = RefineHistory(engine_state_repo=repo)
    await h.append(
        RefineEntry(
            ts="2026-04-30T10:00:00+00:00",
            summary="x",
            n_proposals=1,
            queued_review_ids=[99],
        )
    )
    await h.record_outcome(review_id=99, decision="APPROVED")
    await h.record_outcome(review_id=99, decision="REJECTED")
    out = await h.all()
    assert len(out[0].outcomes) == 1
    assert out[0].outcomes[0]["decision"] == "REJECTED"


@pytest.mark.asyncio
async def test_record_outcome_returns_false_when_no_match():
    repo = _FakeStateRepo()
    h = RefineHistory(engine_state_repo=repo)
    ok = await h.record_outcome(review_id=42, decision="APPROVED")
    assert ok is False


@pytest.mark.asyncio
async def test_render_for_prompt_emits_history_block():
    repo = _FakeStateRepo()
    h = RefineHistory(engine_state_repo=repo)
    await h.append(
        RefineEntry(
            ts="2026-04-30T10:00:00+00:00",
            summary="prior critique",
            n_proposals=1,
            kinds=["ADJUST_PARAM"],
            queued_review_ids=[7],
            outcomes=[{"review_id": 7, "decision": "APPROVED"}],
        )
    )
    block = await h.render_for_prompt(k=8)
    assert "<HISTORY>" in block
    assert "</HISTORY>" in block
    assert "prior critique" in block
    assert "APPROVED" in block


@pytest.mark.asyncio
async def test_render_for_prompt_empty_when_no_history():
    repo = _FakeStateRepo()
    h = RefineHistory(engine_state_repo=repo)
    block = await h.render_for_prompt()
    assert block == ""


@pytest.mark.asyncio
async def test_no_repo_is_safe_noop():
    h = RefineHistory(engine_state_repo=None)
    await h.append(RefineEntry(ts="x", summary="y", n_proposals=0))
    assert await h.all() == []
    assert await h.last_k() == []
    assert (
        await h.record_outcome(review_id=1, decision="APPROVED")
    ) is False
