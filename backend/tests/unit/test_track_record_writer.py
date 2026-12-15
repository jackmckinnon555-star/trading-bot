"""TrackRecordWriter unit tests (P.16)."""
from __future__ import annotations
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import pytest_asyncio

from app.db.models import Base
from app.db.session import Database
from app.modules.strategies.track_record_writer import (
    TrackRecordWriter,
    _percentile,
)


@pytest_asyncio.fixture
async def db(tmp_path: Path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'tr.db'}"
    d = await Database.connect(url)
    await d.run_pragmas()
    async with d.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield d
    await d.close()


async def _seed_trade(db, **fields):
    """Insert one closed trade with sensible defaults."""
    from app.db.repos.trades_repo import TradesRepo

    repo = TradesRepo(db)
    base = dict(
        symbol="AAPL",
        side="BUY",
        entry_time=datetime.now(timezone.utc) - timedelta(hours=4),
        entry_price=100.0,
        qty=10,
        status="CLOSED",
        signal_tags=["strat:STRAT_A"],
        exit_time=datetime.now(timezone.utc) - timedelta(hours=2),
        exit_price=102.0,
        pnl=20.0,
        pnl_pct=0.02,
        slippage_bps=4.5,
        cost_drag_bps=12.0,
        source="LIVE",
    )
    base.update(fields)
    return await repo.insert(base)


# ─────────────────────── percentile helper ───────────────────────


def test_percentile_p50_returns_median():
    assert _percentile([1.0, 2.0, 3.0, 4.0, 5.0], 50) == pytest.approx(3.0)


@pytest.mark.asyncio
async def test_load_groups_excludes_non_scored_strategies(db):
    """P.60.A — MOMENTUM_DEMO / HELLO_WORLD are non-scored heartbeats; their
    synthetic P&L must never pollute the scored track record (/api/strategies +
    sleeve/promotion aggregates read it)."""
    w = TrackRecordWriter(db, tenant_id="default")
    await _seed_trade(db, signal_tags=["strat:MOMENTUM_V2"])
    await _seed_trade(db, signal_tags=["strat:MOMENTUM_DEMO"])
    await _seed_trade(db, signal_tags=["strat:HELLO_WORLD"])
    await _seed_trade(db, signal_tags=["strat:PAIRS_STAT_ARB"])

    groups = await w._load_groups(
        cutoff_dt=datetime.now(timezone.utc) - timedelta(days=1)
    )

    assert set(groups) == {"MOMENTUM_V2", "PAIRS_STAT_ARB"}
    assert "MOMENTUM_DEMO" not in groups
    assert "HELLO_WORLD" not in groups


def test_percentile_p95_interpolates():
    assert _percentile([1.0, 2.0, 3.0, 4.0, 5.0], 95) == pytest.approx(4.8)


def test_percentile_empty_returns_zero():
    assert _percentile([], 50) == 0.0


def test_percentile_singleton_returns_value():
    assert _percentile([7.0], 50) == 7.0


# ─────────────────────── strategy_id parsing ───────────────────────


def test_strategy_id_from_tags_extracts_strat():
    w = TrackRecordWriter(db=None)
    sid = w._strategy_id_from_tags(["foo", "strat:MOMENTUM_V2", "bar"])
    assert sid == "MOMENTUM_V2"


def test_strategy_id_from_tags_returns_none_when_missing():
    w = TrackRecordWriter(db=None)
    assert w._strategy_id_from_tags(["foo", "bar"]) is None
    assert w._strategy_id_from_tags(None) is None
    assert w._strategy_id_from_tags([]) is None


# ─────────────────────── snapshot computation ───────────────────────


@pytest.mark.asyncio
async def test_run_no_trades_returns_empty(db):
    w = TrackRecordWriter(db, tenant_id="default")
    snaps = await w.run(dry_run=True)
    assert snaps == []


@pytest.mark.asyncio
async def test_run_groups_by_strategy_id(db):
    await _seed_trade(db, signal_tags=["strat:STRAT_A"], pnl=20.0)
    await _seed_trade(db, signal_tags=["strat:STRAT_A"], pnl=15.0)
    await _seed_trade(db, signal_tags=["strat:STRAT_B"], pnl=-10.0)
    w = TrackRecordWriter(db, tenant_id="default")
    snaps = await w.run(dry_run=True)
    by_sid = {s.strategy_id: s for s in snaps}
    assert "STRAT_A" in by_sid and "STRAT_B" in by_sid
    assert by_sid["STRAT_A"].n_trades == 2
    assert by_sid["STRAT_B"].n_trades == 1


@pytest.mark.asyncio
async def test_run_skips_untagged_legacy_trades(db):
    await _seed_trade(db, signal_tags=None, pnl=5.0)
    await _seed_trade(db, signal_tags=["strat:STRAT_A"], pnl=10.0)
    w = TrackRecordWriter(db, tenant_id="default")
    snaps = await w.run(dry_run=True)
    assert len(snaps) == 1
    assert snaps[0].strategy_id == "STRAT_A"


@pytest.mark.asyncio
async def test_snapshot_basic_metrics(db):
    """5 trades with pnl [20, 15, -10, 8, 12] → win 4, loss 1, total 45."""
    for pnl in (20.0, 15.0, -10.0, 8.0, 12.0):
        await _seed_trade(db, pnl=pnl)
    w = TrackRecordWriter(db)
    snaps = await w.run(dry_run=True)
    assert len(snaps) == 1
    s = snaps[0]
    assert s.n_trades == 5
    assert s.wins == 4
    assert s.losses == 1
    assert s.total_pnl == pytest.approx(45.0)
    assert s.win_rate == pytest.approx(0.80, abs=0.01)
    assert s.profit_factor == pytest.approx(55.0 / 10.0, abs=0.01)


@pytest.mark.asyncio
async def test_snapshot_sharpe_requires_min_trades(db):
    """Fewer than 5 trades → sharpe stays None (not enough data)."""
    for pnl in (20.0, 15.0, -10.0):
        await _seed_trade(db, pnl=pnl)
    w = TrackRecordWriter(db)
    snaps = await w.run(dry_run=True)
    assert snaps[0].sharpe is None


@pytest.mark.asyncio
async def test_snapshot_slippage_percentiles(db):
    bps_values = [1.0, 2.0, 4.0, 6.0, 10.0, 20.0]
    for bps, pnl in zip(bps_values, [10, 10, 10, 10, 10, 10]):
        await _seed_trade(db, slippage_bps=bps, pnl=float(pnl))
    w = TrackRecordWriter(db)
    snaps = await w.run(dry_run=True)
    s = snaps[0]
    assert s.realized_slippage_bps_p50 is not None
    assert s.realized_slippage_bps_p95 is not None
    # p95 of [1,2,4,6,10,20] is much higher than p50.
    assert s.realized_slippage_bps_p95 > s.realized_slippage_bps_p50


@pytest.mark.asyncio
async def test_snapshot_cost_drag_avg(db):
    drag_values = [10.0, 12.0, 14.0, 16.0, 18.0]
    for drag in drag_values:
        await _seed_trade(db, cost_drag_bps=drag, pnl=10.0)
    w = TrackRecordWriter(db)
    snaps = await w.run(dry_run=True)
    assert snaps[0].cost_drag_bps_avg == pytest.approx(14.0)


@pytest.mark.asyncio
async def test_snapshot_filters_by_lookback_window(db):
    # Trade outside 30-day window
    old = datetime.now(timezone.utc) - timedelta(days=45)
    await _seed_trade(db, exit_time=old, pnl=100.0)
    # Trade inside window
    new = datetime.now(timezone.utc) - timedelta(days=3)
    await _seed_trade(db, exit_time=new, pnl=10.0)
    w = TrackRecordWriter(db, lookback_days=30)
    snaps = await w.run(dry_run=True)
    assert snaps[0].n_trades == 1
    assert snaps[0].total_pnl == pytest.approx(10.0)


# ─────────────────────── persistence ───────────────────────


@pytest.mark.asyncio
async def test_run_persists_when_not_dry(db):
    """Non-dry-run writes a strategy_track_record row."""
    for pnl in (20.0, 15.0, -10.0, 8.0, 12.0):
        await _seed_trade(db, pnl=pnl)
    w = TrackRecordWriter(db)
    snaps = await w.run(dry_run=False)
    assert len(snaps) == 1

    from app.db.repos.strategy_repo import StrategyRepo
    repo = StrategyRepo(db)
    latest = await repo.latest_snapshot(
        tenant_id="default", strategy_id="STRAT_A"
    )
    assert latest is not None
    assert latest.n_trades == 5


# ─────────────────────── backtest sharpe lookup ───────────────────────


@pytest.mark.asyncio
async def test_backtest_sharpe_pulled_from_results_dir(db, tmp_path):
    # Seed trades.
    for pnl in (20.0, 15.0, -10.0, 8.0, 12.0):
        await _seed_trade(db, pnl=pnl)

    # Drop a backtest JSON in the results dir.
    bt_dir = tmp_path / "backtest"
    bt_dir.mkdir()
    (bt_dir / "STRAT_A-2025-04-01-2026-04-01-results.json").write_text(
        json.dumps({
            "strategy": "STRAT_A",
            "sharpe_net_annualized": 0.65,
            "finished_at": datetime.now(timezone.utc).isoformat(),
        }),
        encoding="utf-8",
    )

    w = TrackRecordWriter(db, backtest_results_dir=bt_dir)
    snaps = await w.run(dry_run=True)
    s = snaps[0]
    assert s.backtest_sharpe == pytest.approx(0.65)
    # expected_vs_realized_sharpe_ratio = realized/backtest.
    assert s.expected_vs_realized_sharpe_ratio is not None
    if s.sharpe is not None:
        assert s.expected_vs_realized_sharpe_ratio == pytest.approx(
            s.sharpe / 0.65, abs=0.01
        )


@pytest.mark.asyncio
async def test_backtest_sharpe_picks_most_recent(db, tmp_path):
    """When multiple backtest JSONs exist for the same strategy, the
    most recent `finished_at` wins."""
    for pnl in (10.0, 10.0, 10.0, 10.0, 10.0):
        await _seed_trade(db, pnl=pnl)
    bt_dir = tmp_path / "backtest"
    bt_dir.mkdir()
    (bt_dir / "STRAT_A-old-results.json").write_text(
        json.dumps({
            "strategy": "STRAT_A",
            "sharpe_net_annualized": 0.30,
            "finished_at": "2025-01-01T00:00:00+00:00",
        }),
        encoding="utf-8",
    )
    (bt_dir / "STRAT_A-new-results.json").write_text(
        json.dumps({
            "strategy": "STRAT_A",
            "sharpe_net_annualized": 0.80,
            "finished_at": "2026-04-01T00:00:00+00:00",
        }),
        encoding="utf-8",
    )
    w = TrackRecordWriter(db, backtest_results_dir=bt_dir)
    snaps = await w.run(dry_run=True)
    assert snaps[0].backtest_sharpe == pytest.approx(0.80)


@pytest.mark.asyncio
async def test_backtest_sharpe_missing_dir_returns_none(db):
    for pnl in (10.0, 10.0, 10.0, 10.0, 10.0):
        await _seed_trade(db, pnl=pnl)
    w = TrackRecordWriter(db, backtest_results_dir=None)
    snaps = await w.run(dry_run=True)
    assert snaps[0].backtest_sharpe is None
