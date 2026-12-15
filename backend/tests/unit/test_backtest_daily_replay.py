"""P.60.B — the real daily bar-replay CLI path (offline + deterministic).

Exercises `scripts/backtest.py`'s `--bar-source` daily-replay wiring without
any network: a synthetic daily-bars JSON fixture is injected via
`--daily-bars-json`, so the test is fully reproducible. (The live path fetches
the same shape from yfinance.) Proves the engine drives a P.60.E strategy
bar-by-bar, maps ReplayTrade→BacktestTrade, and honesty-gates the verdict.
"""
from __future__ import annotations

import json
import math
from datetime import date, datetime, timedelta, timezone

from scripts.backtest import (
    _build_cost_model,
    _replay_to_backtest,
    _run_daily_replay,
)


def _trending_series(n: int, *, base: float = 100.0, slope: float = 1.2,
                     amp: float = 3.0) -> list[float]:
    """Steady uptrend + a small oscillation so there are both fresh channel
    highs (DONCHIAN breakouts) and oversold pullbacks (RSI2)."""
    return [base + slope * i + amp * math.sin(i / 5.0) for i in range(n)]


def _write_daily_json(path, series_by_symbol: dict[str, list[float]]) -> None:
    # A tight 0.3% intraday range: enough TR for a usable daily ATR while
    # keeping the new-high barrier below the trend's daily gain so DONCHIAN
    # breakouts actually fire across the whole price range (a 1% range would
    # block breakouts once price climbs past ~2× the daily slope).
    start = datetime(2021, 1, 4, tzinfo=timezone.utc)
    raw: dict[str, list[dict]] = {}
    for sym, closes in series_by_symbol.items():
        rows = []
        d = start
        for c in closes:
            while d.weekday() >= 5:
                d += timedelta(days=1)
            rows.append({
                "ts": d.isoformat(), "open": c, "high": c * 1.003,
                "low": c * 0.997, "close": c, "volume": 1_000_000,
            })
            d += timedelta(days=1)
        raw[sym] = rows
    path.write_text(json.dumps(raw), encoding="utf-8")


def test_daily_replay_donchian_produces_trades(tmp_path):
    # The fixture symbols must be in DONCHIAN's universe (it scans
    # self.universe = the large-cap set), so use real members.
    fx = tmp_path / "bars.json"
    _write_daily_json(fx, {
        "AAPL": _trending_series(300, slope=1.4),
        "MSFT": _trending_series(300, slope=1.0),
    })
    trades, bar_source, extras = _run_daily_replay(
        "DonchianSwingStrategy",
        from_d=date(2021, 1, 1), to_d=date(2026, 12, 31),
        capital=100_000.0, cost_model=_build_cost_model("realistic"),
        lookback_days=0, daily_bars_json=fx,
    )
    assert bar_source == "daily_replay_fixture"   # P.101 review A11: a file is not market data
    assert len(trades) >= 1
    assert extras["bars_loaded"] > 0
    for t in trades:
        assert t.symbol in ("AAPL", "MSFT")
        assert t.side in ("BUY", "SELL")
        # field-compatible BacktestTrade (no `reason` field)
        assert not hasattr(t, "reason")


def test_daily_replay_no_data_returns_no_data(tmp_path):
    fx = tmp_path / "empty.json"
    fx.write_text(json.dumps({}), encoding="utf-8")
    trades, bar_source, _extras = _run_daily_replay(
        "RSI2ReversionStrategy",
        from_d=date(2021, 1, 1), to_d=date(2026, 12, 31),
        capital=100_000.0, cost_model=_build_cost_model("realistic"),
        lookback_days=0, daily_bars_json=fx,
    )
    assert bar_source == "no_data"
    assert trades == []


def test_daily_replay_overnight_uses_direct_close_to_open(tmp_path):
    """OVERNIGHT_DRIFT bypasses the bracket engine — one nightly trade per
    ETF computed close[t]→open[t+1]."""
    fx = tmp_path / "etf.json"
    _write_daily_json(fx, {
        "SPY": _trending_series(120, slope=0.3),
        "QQQ": _trending_series(120, slope=0.4),
        "IWM": _trending_series(120, slope=0.2),
    })
    trades, bar_source, _extras = _run_daily_replay(
        "OvernightDriftStrategy",
        from_d=date(2021, 1, 1), to_d=date(2026, 12, 31),
        capital=100_000.0, cost_model=_build_cost_model("realistic"),
        lookback_days=0, daily_bars_json=fx,
    )
    assert bar_source == "daily_replay_fixture"   # P.101 review A11: a file is not market data
    # ~119 nights × 3 ETFs, minus any c<=0 skips → comfortably > 3
    assert len(trades) >= 3
    assert {t.symbol for t in trades} <= {"SPY", "QQQ", "IWM"}


def test_replay_to_backtest_mapping_drops_reason():
    from app.modules.strategies.bar_replay import ReplayTrade

    rt = ReplayTrade(
        date="2025-01-02", symbol="AAA", side="BUY", entry_price=100.0,
        exit_price=105.0, qty=10, gross_pnl=50.0, cost_dollars=2.0,
        net_pnl=48.0, holding_minutes=390, reason="TARGET",
    )
    bt = _replay_to_backtest(rt)
    assert bt.symbol == "AAA"
    assert bt.net_pnl == 48.0
    assert bt.holding_minutes == 390
    assert not hasattr(bt, "reason")


def test_main_cli_daily_replay_writes_honest_verdict(tmp_path):
    """End-to-end through main(): the daily-replay routing + honesty-gated
    verdict + output files, fully offline."""
    from scripts.backtest import main

    fx = tmp_path / "bars.json"
    _write_daily_json(fx, {"AAPL": _trending_series(320, slope=1.4)})
    rc = main([
        "DonchianSwingStrategy",
        "--from", "2021-01-01", "--to", "2026-12-31",
        "--capital", "100000",
        "--daily-bars-json", str(fx),
        "--results-dir", str(tmp_path / "out"),
    ])
    assert rc == 0
    results = list((tmp_path / "out").glob("*-results.json"))
    assert results
    data = json.loads(results[0].read_text(encoding="utf-8"))
    # Deliberate update (P.101 review A11): hand-made bars are a fixture and
    # can never earn EDGE_DETECTED, whatever their Sharpe.
    assert data["bar_source"] == "daily_replay_fixture"
    assert data["n_trades"] >= 1
    assert data["verdict"] in ("NO_EDGE", "INSUFFICIENT_SAMPLE")


def test_synthetic_ledger_can_never_claim_edge(tmp_path):
    """P.77.B2 — a parametric (assumed-win-rate) ledger must NEVER print
    EDGE_DETECTED: its Sharpe restates the assumption, it does not measure
    an edge. Regression for the hole where CalendarSeasonalityStrategy's
    synthetic_fallback ledger cleared the ungated Sharpe/DSR-only rule."""
    from scripts.backtest import main

    rc = main([
        "CalendarSeasonalityStrategy",
        "--from", "2021-01-01", "--to", "2026-06-01",
        "--capital", "50000",
        "--bar-source", "real",  # no parquet cache -> synthetic_fallback
        "--results-dir", str(tmp_path / "out"),
        "--seed", "9",
    ])
    assert rc == 0
    results = list((tmp_path / "out").glob("*-results.json"))
    assert results
    data = json.loads(results[0].read_text(encoding="utf-8"))
    assert data["bar_source"] == "synthetic_fallback"
    # The assumed 58%-win-rate ledger clears Sharpe/DSR numerically —
    # the bar_source gate must still refuse the edge claim.
    assert data["verdict"] == "NO_EDGE"
