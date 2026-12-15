"""P.63.A — ConvictionSnapshotRepo round-trip (the conviction time series)."""
from __future__ import annotations

import pytest

from app.db.repos.conviction_snapshot_repo import ConvictionSnapshotRepo


@pytest.mark.asyncio
async def test_insert_batch_and_history_round_trip(db):
    repo = ConvictionSnapshotRepo(db)

    # Two eval cycles for MOMENTUM_V2 (improving), one for PAIRS (already proven).
    await repo.insert_batch([
        {"strategy_id": "MOMENTUM_V2", "n": 10, "expectancy": -2.0,
         "sharpe": -0.1, "source": "combined", "status": "OBSERVING", "proven": False},
        {"strategy_id": "PAIRS_STAT_ARB", "n": 25, "expectancy": 31.7,
         "sharpe": 1.1, "source": "primary", "status": "PROVEN", "proven": True},
    ])
    await repo.insert_batch([
        {"strategy_id": "MOMENTUM_V2", "n": 18, "expectancy": 0.5,
         "sharpe": 0.2, "source": "combined", "status": "OBSERVING", "proven": False},
    ])

    hist = await repo.history_for_strategy("MOMENTUM_V2")
    assert len(hist) == 2
    # most-recent-first
    assert hist[0].n == 18 and hist[0].expectancy == pytest.approx(0.5)
    assert hist[1].n == 10
    assert all(h.status == "OBSERVING" and h.proven is False for h in hist)

    pairs = await repo.history_for_strategy("PAIRS_STAT_ARB")
    assert len(pairs) == 1 and pairs[0].proven is True


@pytest.mark.asyncio
async def test_empty_batch_is_noop(db):
    repo = ConvictionSnapshotRepo(db)
    assert await repo.insert_batch([]) == 0
    assert await repo.history_for_strategy("NOPE") == []
