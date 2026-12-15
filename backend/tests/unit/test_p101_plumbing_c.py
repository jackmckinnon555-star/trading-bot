"""P.101 Batch C — read-only surfaces that reported something untrue.

  C3  the simulator substituted a random fixture when a "real" run had no
      trades, and returned results for it;
  C9  /api/analytics/stats beta: unscoped by mode, entry-date UTC binning,
      zero-filled SPY returns, unlabelled dollar units;
  C10 the equity writer never wrote spy_close / qqq_close;
  C11 /api/events/recent probed for methods EventRouter never had;
  C12 the yfinance earnings cache held one set-keyed entry and thrashed;
  C13 skip / HITL-park audit rows carried no mode.
"""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

# ─────────────────────────── C3 simulator ───────────────────────────


@pytest.mark.asyncio
async def test_a_real_simulation_with_no_trades_reports_insufficient_data(monkeypatch):
    from app.api import simulator

    monkeypatch.setattr(simulator, "historical_trades_from_db", AsyncMock(return_value=[]))
    eng = MagicMock()
    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(db=object(), alpaca=None, simulator=eng)))
    body = simulator.SimRunIn(start=date(2026, 1, 1), end=date(2026, 3, 1), data_source="real")
    out = await simulator.run(body, req)
    assert out["status"] == "insufficient_data" and out["sim_id"] is None
    eng.run.assert_not_called()


@pytest.mark.asyncio
async def test_a_real_simulation_without_a_database_is_refused():
    from app.api import simulator

    eng = MagicMock()
    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(db=None, alpaca=None, simulator=eng)))
    body = simulator.SimRunIn(start=date(2026, 1, 1), end=date(2026, 3, 1), data_source="db_trades")
    out = await simulator.run(body, req)
    assert out["status"] == "insufficient_data"
    eng.run.assert_not_called()


# ─────────────────────────── C9 stats beta ───────────────────────────


def _trade(i, *, day, pnl, source="PAPER", sid="RSI2_REVERSION"):
    exit_ = datetime(2026, 2, day, 20, 0)   # 15:00 ET, naive UTC like the DB
    return SimpleNamespace(
        id=i, signal_tags=[f"strat:{sid}"], entry_time=exit_ - timedelta(hours=2),
        exit_time=exit_, status="CLOSED", pnl=pnl, entry_price=100.0, qty=10,
        regime="BULL", source=source, reason="TARGET",
    )


class _Repo:
    def __init__(self, rows):
        self.rows = rows

    async def list_recent(self, limit=2000):
        return self.rows


class _YF:
    _available = True

    def __init__(self, closes):
        self.closes = closes

    async def daily(self, symbols, lookback_days=10):
        return {"SPY": [{"ts": d, "close": c} for d, c in self.closes]}


@pytest.mark.asyncio
async def test_stats_scope_to_the_mode_and_pair_only_real_spy_days():
    from app.api.analytics_stats import strategy_stats

    rows = [_trade(i, day=2 + i, pnl=10.0 + i) for i in range(12)]
    rows.append(_trade(99, day=3, pnl=5_000.0, source="DEMO"))      # other mode
    rows.append(_trade(98, day=4, pnl=-5_000.0, source="RECONCILED"))
    # SPY closes for Feb 1..10 only → returns for Feb 2..10 (9 days); the
    # strategy's Feb 11..13 days have no SPY return and must NOT be zero-filled.
    closes = [(f"2026-02-{d:02d}", 100.0 + d) for d in range(1, 11)]
    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        trades_repo=_Repo(rows), yfinance=_YF(closes), settings=SimpleNamespace(mode="PAPER"),
    )))
    out = await strategy_stats(req, strategy="RSI2_REVERSION", window="all")
    assert out["mode"] == "PAPER"
    assert out["n_trades"] == 12                    # DEMO + RECONCILED rows excluded
    assert out["capm_n_days"] == 9                  # only days with an SPY return
    assert out["capm_verdict"] == "Insufficient daily observations"
    assert out["capm_units"] == {"alpha": "usd_per_day", "beta": "usd_per_1.0_spy_return"}


@pytest.mark.asyncio
async def test_stats_without_market_data_pair_nothing():
    from app.api.analytics_stats import strategy_stats

    rows = [_trade(i, day=2 + i, pnl=10.0) for i in range(12)]
    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        trades_repo=_Repo(rows), yfinance=None, settings=SimpleNamespace(mode="PAPER"),
    )))
    out = await strategy_stats(req, strategy="RSI2_REVERSION", window="all")
    # Deliberate update (P.101 review A3): nothing paired → not measured.
    assert out["capm_n_days"] == 0 and out["capm_beta"] is None and out["capm_alpha"] is None


@pytest.mark.asyncio
async def test_stats_exclude_estimated_and_orphan_rows_and_fetch_spy_back_to_the_first_trade():
    from app.api.analytics_stats import strategy_stats

    rows = [_trade(i, day=2 + i, pnl=10.0 + i) for i in range(12)]
    est = _trade(50, day=20, pnl=-900.0)
    est.reason = "CLOSE_EST"
    orphan = _trade(51, day=21, pnl=400.0)
    orphan.reason = "ORPHAN_RECOVERED"
    rows += [est, orphan]
    seen = {}

    class _YFSpy(_YF):
        async def daily(self, symbols, lookback_days=10):
            seen["lookback"] = lookback_days
            return await super().daily(symbols, lookback_days)

    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        trades_repo=_Repo(rows), yfinance=_YFSpy([]), settings=SimpleNamespace(mode="PAPER"),
    )))
    out = await strategy_stats(req, strategy="RSI2_REVERSION", window="all")
    assert out["n_trades"] == 12
    assert out["excluded"] == {"estimated_mark": 1, "orphan_recovered": 1}
    first = datetime(2026, 2, 2).date()
    assert seen["lookback"] >= (datetime.now(UTC).date() - first).days


# ─────────────────────────── C10 benchmark closes ───────────────────────────


class _MD:
    def __init__(self, ring=None, daily=None):
        self.ring, self.daily = ring or {}, daily or {}

    def last_bar(self, symbol, *, timeframe="5Min"):
        return self.ring.get(symbol)

    def daily_bars_cached(self, symbol, n=2):
        return self.daily.get(symbol, [])[-n:]


def test_benchmark_close_prefers_a_fresh_ring_bar():
    from app.modules.analytics.benchmark_closes import benchmark_close

    now = datetime(2026, 9, 14, 15, 0, tzinfo=UTC)
    md = _MD(
        ring={"SPY": SimpleNamespace(ts=now - timedelta(minutes=5), close=600.0)},
        daily={"SPY": [{"ts": "2026-09-11", "close": 590.0}]},
    )
    assert benchmark_close(md, "SPY", now=now) == 600.0


def test_benchmark_close_falls_back_to_a_recent_daily_close_then_nothing():
    from app.modules.analytics.benchmark_closes import benchmark_close

    now = datetime(2026, 9, 14, 3, 0, tzinfo=UTC)
    # Deliberate update (P.101 review A6): a stale ring bar only loses to the
    # daily close when it is NOT a regular-session bar of a later session —
    # here an after-hours print from Friday 18:00 ET.
    stale_ring = SimpleNamespace(ts=datetime(2026, 9, 11, 22, 0, tzinfo=UTC), close=600.0)
    md = _MD(ring={"SPY": stale_ring}, daily={"SPY": [SimpleNamespace(ts=date(2026, 9, 11), close=590.0)]})
    assert benchmark_close(md, "SPY", now=now) == 590.0
    old = _MD(daily={"SPY": [SimpleNamespace(ts=date(2026, 9, 1), close=580.0)]})
    assert benchmark_close(old, "SPY", now=now) is None
    assert benchmark_close(None, "SPY", now=now) is None


def test_an_evening_snapshot_records_todays_close_not_an_earlier_session():
    from app.modules.analytics.benchmark_closes import benchmark_close

    now = datetime(2026, 9, 14, 23, 30, tzinfo=UTC)                       # 19:30 ET
    close_bar = SimpleNamespace(ts=datetime(2026, 9, 14, 19, 55, tzinfo=UTC), close=605.0)   # 15:55 ET
    after_hours = SimpleNamespace(ts=datetime(2026, 9, 14, 23, 20, tzinfo=UTC), close=607.0)  # 19:20 ET

    class _MDR(_MD):
        def recent_bars(self, symbol, n=2):
            return [close_bar, after_hours]

    md = _MDR(ring={"SPY": after_hours}, daily={"SPY": [SimpleNamespace(ts=date(2026, 9, 11), close=590.0)]})
    assert benchmark_close(md, "SPY", now=now) == 605.0


def test_the_equity_writer_passes_the_benchmark_closes():
    import inspect

    from app import lifespan

    src = inspect.getsource(lifespan)
    assert "benchmark_closes(" in src
    assert "spy_close=spy_close" in src and "qqq_close=qqq_close" in src


# ─────────────────────────── C11 event feed ───────────────────────────


def _news(i):
    from app.modules.market_data.events import NewsEvent

    return NewsEvent(
        symbol="AAPL", headline=f"headline {i}", summary=None, url=f"https://x/{i}",
        source="finnhub", published_at=datetime(2026, 9, 14, 14, i, tzinfo=UTC), event_id=f"n-{i}",
    )


@pytest.mark.asyncio
async def test_recent_is_a_bounded_copy_that_never_drains_the_strategy_queue():
    from app.modules.market_data.event_router import EventRouter

    r = EventRouter(finnhub=object(), recent_size=3)
    for i in range(5):
        await r._enqueue(_news(i), source="finnhub_news")
    assert r.queue_size() == 5
    assert [e.headline for e in r.recent(10)] == ["headline 4", "headline 3", "headline 2"]
    assert r.queue_size() == 5                       # untouched by recent()


@pytest.mark.asyncio
async def test_events_recent_endpoint_serves_the_feed():
    from app.api.events import events_recent
    from app.modules.market_data.event_router import EventRouter

    r = EventRouter(finnhub=object())
    await r._enqueue(_news(1), source="finnhub_news")
    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(event_router=r)))
    out = await events_recent(req, limit=20)
    assert out["status"] == "ok"
    item = out["items"][0]
    assert item["title"] == "headline 1" and item["symbol"] == "AAPL"
    assert item["source"] == "finnhub" and item["ts"] is not None


# ─────────────────────────── C12 earnings cache ───────────────────────────


@pytest.mark.asyncio
async def test_earnings_lookups_are_cached_per_symbol():
    import pandas as pd

    from app.modules.market_data.yfinance_client import YFinanceClient

    calls: list[str] = []

    class _Ticker:
        def __init__(self, sym):
            calls.append(sym)

        def get_earnings_dates(self, limit=8):
            return pd.DataFrame({"EPS Estimate": [1.0]}, index=[pd.Timestamp("2026-10-20 16:30")])

    c = YFinanceClient.__new__(YFinanceClient)
    c._available = True
    c._yf = SimpleNamespace(Ticker=_Ticker)

    await c.earnings_calendar(["AAPL", "MSFT"])
    await c.earnings_calendar(["MSFT", "NVDA"])     # a different set
    rows = await c.earnings_calendar(["AAPL", "NVDA"])
    assert sorted(calls) == ["AAPL", "MSFT", "NVDA"]  # each ticker fetched once
    assert {r["symbol"] for r in rows} == {"AAPL", "NVDA"}


# ─────────────────────────── C13 skip audit mode ───────────────────────────


@pytest.mark.asyncio
async def test_skip_audit_rows_carry_the_mode():
    from app.modules.strategies.orchestrator import StrategyOrchestrator

    audit = SimpleNamespace(record=AsyncMock())
    stub = SimpleNamespace(
        audit=audit, skip_counts=None, _think=lambda *a, **k: None,
        _executor_mode=lambda: "PAPER",
    )
    proposal = SimpleNamespace(strategy_id="RSI2_REVERSION", tenant_id="default", symbol="AAPL", side="BUY", confidence=0.6)
    await StrategyOrchestrator._audit_skip(stub, proposal, reason="conviction_gate: observing")
    assert audit.record.call_args.kwargs["payload"]["mode"] == "PAPER"
