"""P.40 — SupportHistory ring buffer + outcome backfill."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.modules.support_agent.history import SupportEntry, SupportHistory


class FakeRepo:
    def __init__(self) -> None:
        self.store: dict[str, object] = {}

    async def get(self, key):
        return self.store.get(key)

    async def set(self, key, value):
        self.store[key] = value


@pytest.mark.asyncio
async def test_append_round_trip():
    repo = FakeRepo()
    h = SupportHistory(engine_state_repo=repo)
    e = SupportEntry(
        ts=datetime.now(timezone.utc).isoformat(),
        mode="DIAGNOSE",
        question_summary="why is /api/foo 404?",
    )
    await h.append(e)
    rows = await h.all()
    assert len(rows) == 1
    assert rows[0].mode == "DIAGNOSE"
    assert rows[0].question_summary == "why is /api/foo 404?"


@pytest.mark.asyncio
async def test_count_cap():
    repo = FakeRepo()
    h = SupportHistory(engine_state_repo=repo, max_entries=3)
    for i in range(5):
        await h.append(SupportEntry(
            ts=f"2026-05-04T00:00:0{i}+00:00",
            mode="DIAGNOSE",
            question_summary=f"q{i}",
        ))
    rows = await h.all()
    assert len(rows) == 3
    assert rows[0].question_summary == "q2"  # oldest 2 dropped
    assert rows[-1].question_summary == "q4"


@pytest.mark.asyncio
async def test_record_outcome_idempotent():
    repo = FakeRepo()
    h = SupportHistory(engine_state_repo=repo)
    await h.append(SupportEntry(
        ts="2026-05-04T00:00:00+00:00",
        mode="PATCH",
        question_summary="fix x",
        review_id=42,
    ))
    ok = await h.record_outcome(review_id=42, decision="APPROVED",
                                 tests_passed=True, applied=True)
    assert ok is True

    rows = await h.all()
    assert rows[0].outcome["decision"] == "APPROVED"
    assert rows[0].outcome["tests_passed"] is True

    # Idempotent overwrite
    ok = await h.record_outcome(review_id=42, decision="REJECTED")
    assert ok is True
    rows = await h.all()
    assert rows[0].outcome["decision"] == "REJECTED"


@pytest.mark.asyncio
async def test_render_for_prompt_empty():
    repo = FakeRepo()
    h = SupportHistory(engine_state_repo=repo)
    out = await h.render_for_prompt(k=5)
    assert out == ""


@pytest.mark.asyncio
async def test_render_for_prompt_populated():
    repo = FakeRepo()
    h = SupportHistory(engine_state_repo=repo)
    await h.append(SupportEntry(
        ts="2026-05-04T00:00:00+00:00",
        mode="DIAGNOSE",
        question_summary="q",
        response_summary="a",
    ))
    out = await h.render_for_prompt(k=5)
    assert "<HISTORY>" in out
    assert "DIAGNOSE" in out
