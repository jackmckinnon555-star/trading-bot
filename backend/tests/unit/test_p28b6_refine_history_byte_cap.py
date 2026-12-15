"""P.28.B6 — RefineHistory byte-cap tests.

Without a byte cap, a single critique with 10 proposals × long
outcome_summaries can be 50+ KB. After 16 entries that's 800 KB
in a single engine_state JSON value. The byte cap drops oldest
entries until total < 256 KB.
"""
from __future__ import annotations
import json

import pytest

from app.modules.strategies.llm.refine_history import (
    RefineEntry,
    RefineHistory,
)


class _FakeEngineState:
    def __init__(self) -> None:
        self.store: dict = {}

    async def get(self, key: str):
        return self.store.get(key)

    async def set(self, key: str, value):
        self.store[key] = value


def _entry(ts: str, summary_bytes: int = 100) -> RefineEntry:
    """Build a RefineEntry with a controllable byte size."""
    return RefineEntry(
        ts=ts,
        summary="x" * summary_bytes,
        n_proposals=1,
        kinds=["ADJUST_PARAM"],
    )


@pytest.mark.asyncio
async def test_byte_cap_drops_oldest_entries_when_total_exceeds_limit() -> None:
    es = _FakeEngineState()
    # Tight byte cap to force eviction with small fixtures.
    history = RefineHistory(
        engine_state_repo=es,
        max_entries=100,
        max_bytes=2_000,
    )
    # 5 entries × ~600 bytes = 3000 bytes; cap forces drops.
    for i in range(5):
        await history.append(_entry(ts=f"2026-05-{i:02d}", summary_bytes=500))

    rows = await history.all()
    # All remaining rows fit under the byte cap.
    serialized = json.dumps([r.to_dict() for r in rows])
    assert len(serialized.encode("utf-8")) <= 2_000
    # At least one entry was dropped from the front.
    assert len(rows) < 5


@pytest.mark.asyncio
async def test_count_cap_still_works_alongside_byte_cap() -> None:
    es = _FakeEngineState()
    # Loose byte cap, tight count cap.
    history = RefineHistory(
        engine_state_repo=es,
        max_entries=3,
        max_bytes=10_000_000,
    )
    for i in range(5):
        await history.append(_entry(ts=f"2026-05-{i:02d}", summary_bytes=50))

    rows = await history.all()
    assert len(rows) == 3
    # Most recent 3 retained (FIFO drop).
    timestamps = [r.ts for r in rows]
    assert timestamps == ["2026-05-02", "2026-05-03", "2026-05-04"]


@pytest.mark.asyncio
async def test_handles_empty_state_gracefully() -> None:
    """Appending to a never-touched store works without explosion."""
    es = _FakeEngineState()
    history = RefineHistory(engine_state_repo=es)
    await history.append(_entry(ts="2026-05-01"))
    rows = await history.all()
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_keeps_at_least_one_entry_even_when_oversized() -> None:
    """Defence: a single oversized entry shouldn't be silently dropped
    leaving the history empty after writing it."""
    es = _FakeEngineState()
    history = RefineHistory(
        engine_state_repo=es,
        max_entries=100,
        max_bytes=100,  # tiny — single entry will exceed
    )
    big = _entry(ts="2026-05-01", summary_bytes=500)
    await history.append(big)
    rows = await history.all()
    # The one entry survives — caller saved an oversized critique;
    # eviction normalizes on the next append.
    assert len(rows) == 1
