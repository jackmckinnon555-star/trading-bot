"""P.91 Batch 4 — `promotion_inputs`: REAL inputs for the LIVE PromotionGate.

  * PAPER-only sourcing (source=="PAPER", status=="CLOSED", `strat:` tag);
    DEMO / BASELINE / LIVE / OPEN rows never count
  * paper_start_date is the earliest PAPER entry, made tz-AWARE (the gate
    subtracts it from an aware `now`)
  * realized Sharpe = per-trade mean/pstdev over the same rows (n>=5)
  * backtest_sharpe comes from the most-recent GENUINE results JSON —
    `synthetic*` bar_source is skipped; `strategy_id` join key preferred
  * breaker fires = account-wide (NULL strategy_id) + this strategy's rows
  * a missing db / dir / repo yields the conservative empty inputs
  * record_summary carries n + verbatim backtest verdict/DSR
"""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.db.repos.trades_repo import TradesRepo
from app.modules.strategies.promotion_gate import (
    PromotionGate,
    PromotionPolicy,
    StrategyPromotionInputs,
)
from app.modules.strategies.promotion_inputs import (
    BREAKER_FIRES_UNKNOWN,
    build_all_promotion_inputs,
    build_promotion_inputs,
    count_breaker_fires,
    load_paper_records,
    record_summary,
)
from app.modules.strategies.track_record_writer import load_backtest_records


def _naive(days_ago: float, hour: int = 15) -> datetime:
    return (datetime.now(UTC) - timedelta(days=days_ago)).replace(
        hour=hour, minute=0, second=0, microsecond=0, tzinfo=None
    )


async def _closed(repo: TradesRepo, *, sid: str, source: str, days_ago: float, pnl: float,
                  slippage: float | None = 4.0, status: str = "CLOSED") -> int:
    tid = await repo.insert({
        "symbol": "AAPL", "side": "BUY", "qty": 10,
        "entry_time": _naive(days_ago, 10), "entry_price": 100.0,
        "status": "OPEN", "source": source, "signal_tags": [f"strat:{sid}", "x:y"],
        "slippage_bps": slippage,
    })
    if status == "CLOSED":
        await repo.mark_closed(
            tid, exit_time=_naive(days_ago, 15), exit_price=100.0 + pnl / 10.0,
            pnl=pnl, pnl_pct=pnl / 1000.0, reason="TARGET",
        )
    return tid


def _write_result(dir_, name: str, **fields) -> None:
    dir_.mkdir(parents=True, exist_ok=True)
    (dir_ / f"{name}-results.json").write_text(json.dumps(fields), encoding="utf-8")


class _Breaches:
    def __init__(self, rows):
        self.rows = rows
        self.calls: list[dict] = []

    async def range(self, *, tenant_id, window_start, window_end, breach_type=None, limit=500):
        self.calls.append({"start": window_start, "end": window_end})
        return list(self.rows)


# ───────────────────────── paper sourcing ─────────────────────────


@pytest.mark.asyncio
async def test_paper_records_are_paper_closed_tagged_only(db):
    repo = TradesRepo(db)
    for d in (40, 30, 20, 10, 5, 2):
        await _closed(repo, sid="RSI2_REVERSION", source="PAPER", days_ago=d, pnl=25.0)
    await _closed(repo, sid="RSI2_REVERSION", source="PAPER", days_ago=8, pnl=-15.0)
    # excluded rows
    await _closed(repo, sid="RSI2_REVERSION", source="DEMO", days_ago=3, pnl=900.0)
    await _closed(repo, sid="RSI2_REVERSION", source="BASELINE", days_ago=3, pnl=900.0)
    await _closed(repo, sid="RSI2_REVERSION", source="LIVE", days_ago=3, pnl=900.0)
    await _closed(repo, sid="RSI2_REVERSION", source="PAPER", days_ago=1, pnl=0.0, status="OPEN")
    await _closed(repo, sid="ORB_BREAKOUT", source="PAPER", days_ago=1, pnl=50.0)

    recs = await load_paper_records(db, strategy_ids=["RSI2_REVERSION", "ORB_BREAKOUT", "IBS_REVERSION"])
    r = recs["RSI2_REVERSION"]
    assert r.n == 7
    assert r.first_entry is not None and r.first_entry.tzinfo is not None
    assert (datetime.now(UTC) - r.first_entry).days in (39, 40)
    assert round(r.total_pnl, 2) == 6 * 25.0 - 15.0
    assert r.realized_sharpe is not None and r.realized_sharpe > 0
    assert r.realized_slippage_bps_p50 == 4.0
    assert recs["ORB_BREAKOUT"].n == 1 and recs["ORB_BREAKOUT"].realized_sharpe is None  # n<5
    assert recs["IBS_REVERSION"].n == 0 and recs["IBS_REVERSION"].first_entry is None


@pytest.mark.asyncio
async def test_untagged_rows_and_unknown_strategies_are_ignored(db):
    repo = TradesRepo(db)
    await repo.insert({
        "symbol": "AAPL", "side": "BUY", "qty": 1, "entry_time": _naive(3), "entry_price": 1.0,
        "status": "CLOSED", "source": "PAPER", "signal_tags": ["momentum"], "pnl": 5.0,
        "exit_time": _naive(2),
    })
    await _closed(repo, sid="SOMETHING_ELSE", source="PAPER", days_ago=2, pnl=5.0)
    recs = await load_paper_records(db, strategy_ids=["RSI2_REVERSION"])
    assert set(recs) == {"RSI2_REVERSION"} and recs["RSI2_REVERSION"].n == 0


@pytest.mark.asyncio
async def test_no_db_is_conservative_empty():
    recs = await load_paper_records(None, strategy_ids=["A"])
    assert recs["A"].n == 0
    inp = await build_promotion_inputs(None, strategy_id="A", mode="LIVE", backtest_results_dir=None)
    assert inp.paper_trades_count == 0 and inp.paper_start_date is None
    assert inp.realized_sharpe is None and inp.backtest_sharpe is None
    # P.91 Batch 4 review R5 — an UNREADABLE breaker history is not evidence
    # of a clean one: the sentinel fails the gate instead of satisfying it.
    assert inp.breaker_fires_in_window == BREAKER_FIRES_UNKNOWN and inp.mode == "LIVE"
    # and the gate refuses it with the honest reasons
    d = PromotionGate(PromotionPolicy()).can_promote(inp)
    assert d.allowed is False and "no_paper_start_date" in d.reasons


# ───────────────────────── backtest join ─────────────────────────


def test_backtest_records_prefer_runtime_id_and_skip_synthetic(tmp_path):
    d = tmp_path / "bt"
    _write_result(d, "a1", strategy="RSI2ReversionStrategy", strategy_id="RSI2_REVERSION",
                  sharpe_net_annualized=0.9, dsr=0.41, verdict="NO_EDGE", bar_source="daily_replay",
                  n_trades=187, finished_at="2026-07-01T00:00:00+00:00")
    _write_result(d, "a2", strategy="RSI2ReversionStrategy", strategy_id="RSI2_REVERSION",
                  sharpe_net_annualized=5.0, dsr=0.99, verdict="EDGE_DETECTED",
                  bar_source="synthetic_realvol", n_trades=50, finished_at="2026-08-01T00:00:00+00:00")
    _write_result(d, "a0", strategy="RSI2ReversionStrategy", strategy_id="RSI2_REVERSION",
                  sharpe_net_annualized=0.2, verdict="NO_EDGE", bar_source="daily_replay",
                  finished_at="2026-01-01T00:00:00+00:00")
    _write_result(d, "b", strategy="ORBBreakoutStrategy", sharpe_net_annualized=1.1)  # legacy: no strategy_id
    _write_result(d, "c", strategy_id="BROKEN")  # no sharpe → skipped
    (d / "junk-results.json").write_text("{not json", encoding="utf-8")
    recs = load_backtest_records(d)
    assert set(recs) == {"RSI2_REVERSION", "ORBBreakoutStrategy"}
    r = recs["RSI2_REVERSION"]
    assert r.sharpe_net == 0.9 and r.verdict == "NO_EDGE" and r.dsr == 0.41 and r.n_trades == 187
    assert r.bar_source == "daily_replay"
    assert load_backtest_records(tmp_path / "missing") == {}
    assert load_backtest_records(None) == {}


# ───────────────────────── breaker fires ─────────────────────────


@pytest.mark.asyncio
async def test_breaker_fires_count_account_wide_and_own_rows_only():
    rows = [
        SimpleNamespace(strategy_id=None),          # daily-loss breaker (account-wide)
        SimpleNamespace(strategy_id="RSI2_REVERSION"),
        SimpleNamespace(strategy_id="ORB_BREAKOUT"),
    ]
    rep = _Breaches(rows)
    now = datetime.now(UTC)
    n = await count_breaker_fires(rep, strategy_id="RSI2_REVERSION", now=now)
    assert n == 2
    assert (now - rep.calls[0]["start"]).days == 30
    # P.91 Batch 4 review R5 — FAIL CLOSED. A missing repo and a query error
    # both used to return 0 ("no breaker fired"), silently SATISFYING a
    # real-money promotion criterion. Both now return the unknown sentinel.
    assert await count_breaker_fires(None, strategy_id="X", now=now) == BREAKER_FIRES_UNKNOWN

    class _Boom:
        async def range(self, **kw):
            raise RuntimeError("db")

    assert await count_breaker_fires(_Boom(), strategy_id="X", now=now) == BREAKER_FIRES_UNKNOWN
    # ...and the gate turns that into an explicit refusal reason.
    d = PromotionGate(PromotionPolicy()).can_promote(
        StrategyPromotionInputs(
            strategy_id="X", paper_start_date=now - timedelta(days=40),
            paper_trades_count=40, realized_sharpe=0.3,
            realized_sharpe_annualized=0.6, realized_slippage_bps_p50=4.0,
            backtest_sharpe=0.9, backtest_slippage_bps_estimate=None,
            breaker_fires_in_window=BREAKER_FIRES_UNKNOWN, now=now,
        )
    )
    assert d.allowed is False and "breaker_history_unavailable" in d.reasons


# ───────────────────────── end-to-end inputs → gate ─────────────────────────


@pytest.mark.asyncio
async def test_batch_inputs_feed_the_gate_with_real_numbers(db, tmp_path):
    repo = TradesRepo(db)
    # 32 PAPER round trips over 45 days, mostly winners → positive realized Sharpe
    for i in range(32):
        await _closed(repo, sid="IBS_REVERSION", source="PAPER", days_ago=45 - i, pnl=30.0 if i % 4 else -10.0)
    d = tmp_path / "bt"
    _write_result(d, "ibs", strategy_id="IBS_REVERSION", sharpe_net_annualized=0.8,
                  bar_source="daily_replay", verdict="NO_EDGE", dsr=0.3, finished_at="2026-07-01T00:00:00+00:00")
    inputs = await build_all_promotion_inputs(
        db, strategy_ids=["IBS_REVERSION", "RSI2_REVERSION"], mode="LIVE",
        backtest_results_dir=d, risk_breaches_repo=_Breaches([]),
    )
    ibs = inputs["IBS_REVERSION"]
    assert ibs.paper_trades_count == 32 and ibs.backtest_sharpe == 0.8
    assert ibs.paper_start_date is not None and ibs.paper_start_date.tzinfo is not None
    assert ibs.realized_sharpe is not None and ibs.realized_sharpe > 0
    assert ibs.backtest_slippage_bps_estimate is None  # never invented
    gate = PromotionGate(PromotionPolicy())
    d_ibs = gate.can_promote(ibs)
    # 32 trades over ~45 days, backtest 0.8 ≥ 0.5, realized/backtest ratio ≥ 0.5 → passes
    # (unless the per-trade Sharpe is tiny) — assert the DAYS/TRADES criteria specifically
    assert not any(r.startswith("insufficient_paper_days") for r in d_ibs.reasons)
    assert not any(r.startswith("insufficient_paper_trades") for r in d_ibs.reasons)
    assert "no_backtest_sharpe_recorded" not in d_ibs.reasons
    assert d_ibs.paper_days >= 44 and d_ibs.paper_trades == 32
    # the strategy with no record fails honestly
    d_rsi = gate.can_promote(inputs["RSI2_REVERSION"])
    assert d_rsi.allowed is False and "no_paper_start_date" in d_rsi.reasons


def test_record_summary_shape(tmp_path):
    from app.modules.strategies.promotion_inputs import PaperRecord

    p = PaperRecord(strategy_id="X", n=3, total_pnl=12.345,
                    first_entry=datetime(2026, 7, 1, tzinfo=UTC), last_exit=datetime(2026, 8, 1, tzinfo=UTC),
                    pnls=[1, 2, 3], slippage_bps=[2.0, 4.0])
    d = tmp_path / "bt"
    _write_result(d, "x", strategy_id="X", sharpe_net_annualized=0.7, verdict="NO_EDGE", dsr=0.2)
    s = record_summary(p, load_backtest_records(d)["X"])
    assert s["paper"]["n"] == 3 and s["paper"]["total_pnl"] == 12.35
    assert s["paper"]["realized_sharpe_per_trade"] is None  # n<5 → honest None
    assert s["paper"]["realized_slippage_bps_p50"] == 3.0
    assert s["backtest"]["verdict"] == "NO_EDGE" and s["backtest"]["dsr"] == 0.2
    assert record_summary(None, None)["backtest"] is None
