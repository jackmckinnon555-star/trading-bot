"""P.63.D — TradesRepo.slippage_p50_by_symbol (cost context for conflict
resolution)."""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from app.db.repos.trades_repo import TradesRepo


async def _closed(repo, *, symbol, slip, exit_dt):
    tid = await repo.insert({
        "symbol": symbol,
        "side": "BUY",
        "entry_time": exit_dt - timedelta(hours=1),
        "entry_price": 100.0,
        "qty": 1,
        "status": "OPEN",
        "slippage_bps": slip,
    })
    await repo.mark_closed(
        tid, exit_time=exit_dt, exit_price=101.0, pnl=1.0, pnl_pct=0.01,
        reason="TARGET",
    )


@pytest.mark.asyncio
async def test_p50_per_symbol(db):
    repo = TradesRepo(db)
    now = datetime.now().replace(microsecond=0)
    # AAPL slippages 10, 20, 30 → median 20; MSFT -5,-15 → median |abs| 10.
    await _closed(repo, symbol="AAPL", slip=10.0, exit_dt=now)
    await _closed(repo, symbol="AAPL", slip=20.0, exit_dt=now)
    await _closed(repo, symbol="AAPL", slip=30.0, exit_dt=now)
    await _closed(repo, symbol="MSFT", slip=-5.0, exit_dt=now)
    await _closed(repo, symbol="MSFT", slip=-15.0, exit_dt=now)

    out = await repo.slippage_p50_by_symbol()
    assert out["AAPL"] == pytest.approx(20.0)
    assert out["MSFT"] == pytest.approx(10.0)  # abs median


@pytest.mark.asyncio
async def test_since_filter_and_empty(db):
    repo = TradesRepo(db)
    assert await repo.slippage_p50_by_symbol() == {}
    old = datetime.now().replace(microsecond=0) - timedelta(days=120)
    await _closed(repo, symbol="NVDA", slip=12.0, exit_dt=old)
    # 60-day window excludes the 120-day-old trade.
    recent = await repo.slippage_p50_by_symbol(
        since=datetime.now() - timedelta(days=60)
    )
    assert "NVDA" not in recent
