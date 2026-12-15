"""P.62 — the backtest_sharpe → track-record JOIN must key on the RUNTIME id.

The backtest writes `strategy` = the CLI class name ("RSI2ReversionStrategy")
but live trades are tagged + grouped by the runtime id ("RSI2_REVERSION").
Before P.62 the writer keyed on the class name → never matched → backtest_sharpe
stayed NULL → the LIVE PromotionGate (backtest_sharpe>=0.5) was permanently
blocked. The fix writes a `strategy_id` field + the writer prefers it.
"""
from __future__ import annotations

import json

from app.modules.strategies.track_record_writer import TrackRecordWriter


def _write_results(d, *, strategy, strategy_id=None, sharpe=0.8, finished="2026-06-01T00:00:00"):
    payload = {"strategy": strategy, "sharpe_net_annualized": sharpe,
               "finished_at": finished}
    if strategy_id is not None:
        payload["strategy_id"] = strategy_id
    (d / f"{strategy}-2021-2026-results.json").write_text(
        json.dumps(payload), encoding="utf-8"
    )


def test_join_keys_on_runtime_strategy_id(tmp_path):
    # New-style JSON: class name != runtime id. Must key on the runtime id.
    _write_results(tmp_path, strategy="RSI2ReversionStrategy",
                   strategy_id="RSI2_REVERSION", sharpe=0.81)
    w = TrackRecordWriter(db=None, backtest_results_dir=tmp_path)
    sharpes = w._load_backtest_sharpes()
    assert sharpes == {"RSI2_REVERSION": 0.81}  # runtime id, NOT the class name


def test_falls_back_to_class_name_for_legacy_json(tmp_path):
    # Old JSON without strategy_id → key on `strategy` (back-compat preserved).
    _write_results(tmp_path, strategy="PAIRS_STAT_ARB", sharpe=0.6)
    w = TrackRecordWriter(db=None, backtest_results_dir=tmp_path)
    assert w._load_backtest_sharpes() == {"PAIRS_STAT_ARB": 0.6}


def test_most_recent_per_strategy_wins(tmp_path):
    _write_results(tmp_path, strategy="RSI2ReversionStrategy",
                   strategy_id="RSI2_REVERSION", sharpe=0.3,
                   finished="2026-01-01T00:00:00")
    (tmp_path / "RSI2ReversionStrategy-2022-2026-results.json").write_text(
        json.dumps({"strategy": "RSI2ReversionStrategy",
                    "strategy_id": "RSI2_REVERSION",
                    "sharpe_net_annualized": 0.9,
                    "finished_at": "2026-06-01T00:00:00"}),
        encoding="utf-8",
    )
    w = TrackRecordWriter(db=None, backtest_results_dir=tmp_path)
    assert w._load_backtest_sharpes()["RSI2_REVERSION"] == 0.9  # newest


def test_cli_to_runtime_id_matches_live_class_id():
    # Drift guard: the backtest's CLI→runtime-id map must match each daily
    # strategy's actual live `.id`, or the join silently breaks again.
    from scripts.backtest import (  # noqa: PLC0415
        _P60E_DAILY_STRATEGIES,
        _build_daily_strategy,
        _runtime_id_for,
    )

    for cli_name in _P60E_DAILY_STRATEGIES:
        strat, _uni, _kind = _build_daily_strategy(cli_name)
        assert _runtime_id_for(cli_name) == strat.id, cli_name
