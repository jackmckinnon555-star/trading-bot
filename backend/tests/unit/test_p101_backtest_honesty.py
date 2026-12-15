"""P.101 C6/C7/C8 — backtest + optimizer surfaces that reported things that
weren't true.

  * The dashboard's backtest API kept its own 7-entry id table, so it could
    not find or run a backtest for any strategy added since P.60.
  * It read results from `…/data/backtest` while the CLI writes to
    `…/backtest` (P.62), so current results were invisible.
  * In the installed app `/run` answered "started" for a subprocess that
    can't exist (scripts aren't bundled; sys.executable is the app exe).
  * Fixture replays (seeded-RNG pairs, curated earnings/8-K events) could
    print EDGE_DETECTED.
  * `/api/optimizer/run` acked a sweep nothing ever queued.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone

import pytest
from fastapi import HTTPException

from app.api import backtest as bt_api
from app.modules.strategies.backtest_ids import (
    CLI_TO_RUNTIME_ID,
    RUNTIME_ID_TO_CLI,
    cli_name_for,
    runtime_id_for,
)
from app.modules.strategies.bar_replay import FIXTURE_BAR_SOURCES, edge_verdict


def test_the_cli_and_the_api_share_one_id_map():
    import scripts.backtest as cli

    assert cli._CLI_TO_RUNTIME_ID is CLI_TO_RUNTIME_ID
    assert "_CLI_NAME" not in vars(bt_api)
    runnable = {
        "BetterMomentumStrategy", "CalendarSeasonalityStrategy", "MomentumStrategy",
        "LlmEventStrategy", "EarningsShortVolStrategy", "PairsStatArbStrategy",
        *cli._P60E_DAILY_STRATEGIES,
    }
    # every id the dashboard can ask for names a strategy the CLI accepts
    assert set(CLI_TO_RUNTIME_ID) <= runnable


def test_every_daily_strategy_is_reachable_from_the_dashboard():
    for rid in ("RSI2_REVERSION", "IBS_REVERSION", "TURN_OF_MONTH", "pairs_stat_arb"):
        assert cli_name_for(rid) is not None, rid
    assert cli_name_for("BETTER_MOMENTUM") == "BetterMomentumStrategy"
    assert cli_name_for("NOT_A_STRATEGY") is None
    assert runtime_id_for("IBSReversionStrategy") == "IBS_REVERSION"
    assert set(RUNTIME_ID_TO_CLI.values()) <= set(CLI_TO_RUNTIME_ID)


def test_results_are_read_from_where_the_cli_writes(tmp_path, monkeypatch):
    monkeypatch.setattr(bt_api.paths, "user_data_dir", lambda: tmp_path)
    out = tmp_path / "backtest"
    out.mkdir()
    (out / "IBSReversionStrategy-2021-01-01-2026-01-01-results.json").write_text(
        json.dumps({"strategy": "IBSReversionStrategy", "verdict": "NO_EDGE"})
    )
    assert bt_api._results_dir() == out
    assert bt_api._latest_result("IBS_REVERSION")["verdict"] == "NO_EDGE"
    assert "IBS_REVERSION" in bt_api._list_strategies()


@pytest.mark.asyncio
async def test_the_installed_app_refuses_to_start_a_backtest(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    caps = await bt_api.capabilities()
    assert caps["run_available"] is False and "isn't bundled" in caps["reason"]
    with pytest.raises(HTTPException) as ei:
        await bt_api.run_backtest(
            bt_api.BacktestRunRequest(
                strategy="RSI2_REVERSION", from_date="2025-01-01", to_date="2025-12-31"
            )
        )
    assert ei.value.status_code == 501


@pytest.mark.asyncio
async def test_a_source_checkout_can_still_start_one(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert (await bt_api.capabilities())["run_available"] is True


def test_fixture_replays_can_never_be_an_edge():
    # P.101 review A11 adds bars read from a --daily-bars-json file.
    assert FIXTURE_BAR_SOURCES == {"pairs_replay", "earnings_replay", "event_replay", "daily_replay_fixture"}
    for src in FIXTURE_BAR_SOURCES:
        assert edge_verdict(sharpe_net=34.9, dsr=0.9999, bar_source=src, n_trades=200) == "NO_EDGE"
    assert edge_verdict(sharpe_net=0.8, dsr=0.97, bar_source="daily_replay", n_trades=60) == "EDGE_DETECTED"


def test_the_legacy_results_path_also_refuses_fixtures():
    from app.modules.risk.cost_model import CostModel
    from scripts.backtest import BacktestTrade, _compute_results

    trades = []
    for i in range(80):
        d = f"2025-{1 + (i // 28) % 12:02d}-{1 + i % 28:02d}"
        trades.append(
            BacktestTrade(
                date=d, symbol="AAA", side="BUY", entry_price=100.0,
                exit_price=103.0, qty=10, gross_pnl=30.0, cost_dollars=0.1,
                net_pnl=29.9, holding_minutes=390,
            )
        )
    kw = dict(
        strategy="PairsStatArbStrategy", strategy_id="PAIRS_STAT_ARB",
        from_date="2025-01-01", to_date="2025-12-31", capital=50_000.0,
        trades=trades, cost_model=CostModel(),
        started_at=datetime.now(timezone.utc), realized_vol_observed=None,
    )
    assert _compute_results(bar_source="pairs_replay", **kw).verdict == "NO_EDGE"


def test_track_record_writer_uses_the_same_fixture_set():
    from app.modules.strategies import track_record_writer

    assert track_record_writer._FIXTURE_BAR_SOURCES is FIXTURE_BAR_SOURCES


@pytest.mark.asyncio
async def test_optimizer_run_no_longer_acks_a_sweep_nobody_queued():
    from app.api.optimizer import queue_run

    with pytest.raises(HTTPException) as ei:
        await queue_run()
    assert ei.value.status_code == 501
