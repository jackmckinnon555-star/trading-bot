"""P.28.C4 — FreezeWindowsRepo + is_frozen tests."""
from __future__ import annotations
from datetime import datetime, timezone, timedelta

import pytest

from app.db.repos.freeze_windows_repo import (
    FreezeWindowsRepo,
    FreezeRow,
    is_frozen,
)


@pytest.mark.asyncio
async def test_add_then_list_active(db) -> None:
    repo = FreezeWindowsRepo(db)
    now = datetime.now(timezone.utc)
    fid = await repo.add(
        strategy_id="MOMENTUM_V2",
        param="max_spread_bps",
        from_iso=(now - timedelta(hours=1)).isoformat(),
        until_iso=(now + timedelta(days=7)).isoformat(),
        reason="FOMC week",
    )
    assert fid > 0
    active = await repo.list_active()
    assert len(active) == 1
    assert active[0].id == fid
    assert active[0].reason == "FOMC week"


@pytest.mark.asyncio
async def test_expired_freezes_not_in_active(db) -> None:
    repo = FreezeWindowsRepo(db)
    now = datetime.now(timezone.utc)
    await repo.add(
        strategy_id="X",
        param=None,
        from_iso=(now - timedelta(days=10)).isoformat(),
        until_iso=(now - timedelta(days=3)).isoformat(),
        reason="old",
    )
    await repo.add(
        strategy_id="Y",
        param=None,
        from_iso=now.isoformat(),
        until_iso=(now + timedelta(days=1)).isoformat(),
        reason="active",
    )
    active = await repo.list_active()
    assert len(active) == 1
    assert active[0].strategy_id == "Y"


@pytest.mark.asyncio
async def test_delete_idempotent(db) -> None:
    repo = FreezeWindowsRepo(db)
    fid = await repo.add(
        strategy_id="A",
        param="b",
        from_iso="2026-05-01T00:00:00",
        until_iso="2026-05-08T00:00:00",
        reason="x",
    )
    assert await repo.delete(fid) is True
    assert await repo.delete(fid) is False  # second delete is no-op


def test_is_frozen_strategy_param_match() -> None:
    rows = [
        FreezeRow(
            id=1,
            strategy_id="MOMENTUM_V2",
            param="max_spread_bps",
            from_iso="2026-05-01T00:00:00",
            until_iso="2026-05-08T00:00:00",
            reason="FOMC",
            by="operator",
            created_at=None,
        )
    ]
    now = datetime(2026, 5, 5, tzinfo=timezone.utc)
    blocked, reason = is_frozen(
        rows, strategy_id="MOMENTUM_V2", param="max_spread_bps", now=now
    )
    assert blocked is True
    assert reason == "FOMC"

    # Different param → not frozen
    blocked2, _ = is_frozen(
        rows, strategy_id="MOMENTUM_V2", param="min_score", now=now
    )
    assert blocked2 is False


def test_is_frozen_global_freeze_matches_anything() -> None:
    rows = [
        FreezeRow(
            id=1,
            strategy_id=None,  # global
            param=None,
            from_iso="2026-05-01T00:00:00",
            until_iso="2026-05-08T00:00:00",
            reason="market freeze",
            by="operator",
            created_at=None,
        )
    ]
    now = datetime(2026, 5, 5, tzinfo=timezone.utc)
    for sid, param in [
        ("MOMENTUM_V2", "min_score"),
        ("CALENDAR_SEASONALITY", "max_spread_bps"),
        ("PAIRS_STAT_ARB", "zscore_entry"),
    ]:
        blocked, _ = is_frozen(rows, strategy_id=sid, param=param, now=now)
        assert blocked is True


def test_is_frozen_outside_window_returns_false() -> None:
    rows = [
        FreezeRow(
            id=1,
            strategy_id="X",
            param="y",
            from_iso="2026-05-01T00:00:00",
            until_iso="2026-05-02T00:00:00",
            reason="r",
            by="operator",
            created_at=None,
        )
    ]
    now = datetime(2026, 6, 1, tzinfo=timezone.utc)
    blocked, _ = is_frozen(rows, strategy_id="X", param="y", now=now)
    assert blocked is False
