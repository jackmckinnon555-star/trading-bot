"""P.101 D1–D5 + E — the read-only analytics foundations and the technical
context built on them.

Parity tests pin the analytics indicators to the copies the strategies use,
so the dashboard can never show a different number than a strategy computes.
Structural tests pin the new modules as read-only: they never import the
executor, the sizers, the entry gates or the breaker class.
"""
from __future__ import annotations

import ast
import math
import pathlib
import random
import time
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.modules.analytics import indicators as ind
from app.modules.market_data.models import Bar

BACKEND = pathlib.Path(__file__).resolve().parents[2]


def _bars(n: int, *, seed: int = 7, start: date = date(2025, 1, 2), symbol: str = "AAA") -> list[Bar]:
    rng = random.Random(seed)
    px = 100.0
    out = []
    d = start
    for _ in range(n):
        while d.weekday() >= 5:
            d += timedelta(days=1)
        o = px * (1 + rng.gauss(0, 0.004))
        c = o * (1 + rng.gauss(0.0004, 0.012))
        h = max(o, c) * (1 + abs(rng.gauss(0, 0.004)))
        lo = min(o, c) * (1 - abs(rng.gauss(0, 0.004)))
        out.append(Bar(symbol=symbol, timeframe="1Day", ts=datetime(d.year, d.month, d.day, 4, tzinfo=UTC),
                       open=o, high=h, low=lo, close=c, volume=1_000_000 + rng.random() * 1e5))
        px = c
        d += timedelta(days=1)
    return out


# ─────────────────────────── D1 parity ───────────────────────────


def test_rsi_matches_the_strategy_copy():
    from app.modules.strategies.rsi2_reversion import _wilder_rsi

    closes = [b.close for b in _bars(120)]
    for period in (2, 14):
        assert ind.wilder_rsi(closes, period) == pytest.approx(_wilder_rsi(closes, period))
    assert ind.wilder_rsi(closes[:2], 2) is None


def test_tr_mean_atr_matches_the_daily_strategies():
    from app.modules.strategies.rsi2_reversion import _daily_atr

    bars = _bars(60)
    assert ind.tr_mean_atr(bars, 14) == pytest.approx(_daily_atr(bars, 14))


def test_wilder_atr_matches_the_risk_module():
    from app.modules.risk.atr import atr

    bars = _bars(60)
    series = atr([b.high for b in bars], [b.low for b in bars], [b.close for b in bars], 14)
    assert ind.wilder_atr(bars, 14) == pytest.approx(series[-1])
    assert ind.wilder_atr(bars[:5], 14) is None


def test_donchian_and_52w_high_match_the_strategy_forms():
    bars = _bars(300)
    hi, lo = ind.donchian(bars, 20)
    assert hi == max(b.high for b in bars[-21:-1]) and lo == min(b.low for b in bars[-21:-1])
    h52, n = ind.high_52w(bars, 252)
    assert n == 252 and h52 == max(b.high for b in bars[-252:])
    assert ind.high_52w(bars[:40], 252)[1] == 40         # fewer bars → says so


def test_returns_are_never_zero_filled_and_alignment_intersects():
    bars = _bars(10)
    bars[4] = Bar(symbol="AAA", timeframe="1Day", ts=bars[4].ts, open=1, high=1, low=1, close=float("nan"), volume=1)
    r = ind.daily_returns_by_date(bars)
    assert bars[4].ts.date() not in r and bars[5].ts.date() not in r
    keys, a, b = ind.aligned({1: 0.1, 2: 0.2, 3: 0.3}, {2: 1.0, 3: 2.0, 4: 3.0})
    assert keys == [2, 3] and a == [0.2, 0.3] and b == [1.0, 2.0]


def test_session_vwap_and_sma():
    bars = [SimpleNamespace(high=11, low=9, close=10, volume=100), SimpleNamespace(high=21, low=19, close=20, volume=300)]
    assert ind.session_vwap(bars) == pytest.approx((10 * 100 + 20 * 300) / 400)
    assert ind.sma([1, 2, 3, 4], 2) == 3.5 and ind.sma([1], 2) is None


# ─────────────────────────── D2 own positions ───────────────────────────


class _Trades:
    def __init__(self, rows):
        self.rows = rows
        self.last_source = "unset"

    async def list_open(self, *, source=None, symbol=None):
        self.last_source = source
        return [r for r in self.rows if source is None or r.source == source]


def _row(i, sym, qty, side="BUY", entry=100.0, source="PAPER", sid="RSI2_REVERSION"):
    return SimpleNamespace(id=i, symbol=sym, qty=qty, side=side, entry_price=entry, source=source,
                           signal_tags=[f"strat:{sid}"])


class _Broker:
    def __init__(self, positions=None, fail=False):
        self.positions, self.fail = positions or [], fail

    async def list_positions(self):
        if self.fail:
            raise RuntimeError("down")
        return self.positions


@pytest.mark.asyncio
async def test_own_positions_pro_rate_a_shared_symbol_and_never_price_missing_as_zero():
    from app.modules.analytics.own_positions import own_positions_view

    trades = _Trades([_row(1, "SPY", 50), _row(2, "AAPL", 10), _row(3, "QQQ", 5, source="DEMO")])
    broker = _Broker([SimpleNamespace(symbol="SPY", qty=115, current_price=600.0, unrealized_pl=1150.0)])
    view = await own_positions_view(trades_repo=trades, broker=broker, mode="paper")
    assert trades.last_source == "PAPER"
    by = {p.symbol: p for p in view.positions}
    assert set(by) == {"SPY", "AAPL"}
    assert by["SPY"].market_value == pytest.approx(30_000.0)
    # Deliberate update (P.101 review A4): our 50 bought @ 100, now 600 — from
    # OUR entries, not 50/115 of an account figure priced off others' entries.
    assert by["SPY"].unrealized_pl == pytest.approx(25_000.0)
    assert by["AAPL"].price is None and by["AAPL"].market_value is None
    d = view.to_dict()
    assert d["n_unpriced"] == 1 and d["gross_exposure"] == pytest.approx(30_000.0)


@pytest.mark.asyncio
async def test_own_unrealized_uses_our_entries_on_a_shared_symbol():
    from app.modules.analytics.own_positions import own_positions_view

    # Same side, different entries: ours 10 @ 100, other installs 90 @ 150, price 120.
    same = _Broker([SimpleNamespace(symbol="AAA", qty=100, current_price=120.0, unrealized_pl=-2500.0)])
    v1 = await own_positions_view(trades_repo=_Trades([_row(1, "AAA", 10, entry=100.0)]), broker=same, mode="PAPER")
    assert v1.positions[0].unrealized_pl == pytest.approx(200.0)
    # Opposite side: our short 10 @ 100 while the account is net long; price 110.
    opp = _Broker([SimpleNamespace(symbol="BBB", qty=20, current_price=110.0, unrealized_pl=200.0)])
    v2 = await own_positions_view(trades_repo=_Trades([_row(2, "BBB", 10, side="SELL", entry=100.0)]),
                                  broker=opp, mode="PAPER")
    assert v2.positions[0].unrealized_pl == pytest.approx(-100.0)


@pytest.mark.asyncio
async def test_own_positions_survive_a_broker_outage():
    from app.modules.analytics.own_positions import own_positions_view

    view = await own_positions_view(trades_repo=_Trades([_row(1, "SPY", 5)]), broker=_Broker(fail=True), mode="PAPER")
    assert view.broker_read_ok is False and view.error.startswith("broker_read_failed")
    assert view.positions[0].price is None


# ─────────────────────────── D3 market schedule ───────────────────────────


def test_every_registered_strategy_yields_a_window_without_raising(tmp_path, monkeypatch):
    from app.config import Settings
    from app.modules.ops.market_schedule import strategy_window
    from app.modules.strategies.registry import _build_suite

    for mode in ("DEMO", "PAPER", "LIVE"):
        for s in _build_suite(Settings(mode=mode)):
            w = strategy_window(s)
            assert w["kind"] in {"declared", "undeclared", "event_driven"}
            assert w["strategy_id"] == s.id


def test_windows_come_from_config_not_guesses():
    from app.modules.ops.market_schedule import strategy_window
    from app.modules.strategies.orb_breakout import ORBBreakoutStrategy
    from app.modules.strategies.rsi2_reversion import RSI2ReversionStrategy
    from app.modules.strategies.vol_managed_spy import VolManagedSpyStrategy

    assert strategy_window(ORBBreakoutStrategy())["start_et"] == "10:00"      # 9:30 + 30-min range
    rsi = strategy_window(RSI2ReversionStrategy())
    assert (rsi["start_et"], rsi["end_et"]) == ("09:45", "15:30")
    assert strategy_window(VolManagedSpyStrategy())["kind"] == "undeclared"


def test_clock_uses_the_fresh_broker_clock_else_labels_the_wall_clock():
    from app.modules.market_data.models import MarketClock
    from app.modules.ops.market_schedule import fixed_events, market_clock_view

    now = datetime(2026, 9, 14, 14, 0, tzinfo=UTC)         # Monday 10:00 ET
    close = datetime(2026, 9, 14, 20, 0, tzinfo=UTC)
    fresh = SimpleNamespace(_market_clock=MarketClock(is_open=True, next_open=None, next_close=close, timestamp=now),
                            _market_clock_ts=time.monotonic())
    v = market_clock_view(fresh, now=now)
    assert v["source"] == "broker" and v["caveat"] is None
    ev = {e["event"]: e["at"] for e in fixed_events(v, now=now)}
    assert ev["unfilled_entry_cancel"] == (close - timedelta(minutes=10)).isoformat()
    assert ev["intraday_flatten"] == (close - timedelta(minutes=5)).isoformat()

    stale = SimpleNamespace(_market_clock=fresh._market_clock, _market_clock_ts=time.monotonic() - 999)
    w = market_clock_view(stale, now=now)
    assert w["source"] == "wall_clock" and "holidays" in w["caveat"] and w["is_open"] is True
    saturday = market_clock_view(None, now=datetime(2026, 9, 12, 15, 0, tzinfo=UTC))
    assert saturday["is_open"] is False and saturday["next_open"].startswith("2026-09-14")


# ─────────────────────────── D4 health summary ───────────────────────────


@pytest.mark.asyncio
async def test_the_summary_is_callable_without_a_request():
    import inspect

    from app.api import health

    assert "request" not in inspect.signature(health.build_health_summary).parameters
    src = inspect.getsource(health.health_summary)
    assert "build_health_summary(request.app.state)" in src


# ─────────────────────────── D5 daily bars ───────────────────────────


@pytest.mark.asyncio
async def test_daily_bars_prefer_the_cache_and_never_write_it():
    from app.modules.analytics import daily_bars as db

    db.reset_fallback_cache()
    bars = _bars(30, symbol="SPY")
    writes = []

    class _MD:
        def daily_bars_cached(self, s, n=2):
            return bars[-n:] if s == "SPY" else []

        def __setattr__(self, k, v):
            writes.append(k)

    fetched = []

    class _YF:
        _available = True

        async def daily(self, symbols, lookback_days=10):
            fetched.append(list(symbols))
            return {"ZZZ": [{"ts": "2026-09-11T04:00:00+00:00", "open": 1, "high": 2, "low": 0.5, "close": 1.5, "volume": 10}]}

    state = SimpleNamespace(market_data=_MD(), yfinance=_YF())
    got = await db.get_daily_bars(state, "spy", 10)
    assert got.source == "cache" and len(got.bars) == 10 and not fetched
    other = await db.get_daily_bars(state, "ZZZ", 10)
    again = await db.get_daily_bars(state, "ZZZ", 10)
    assert other.source == again.source == "yfinance" and fetched == [["ZZZ"]]   # fetched once
    assert writes == []
    none = await db.get_daily_bars(SimpleNamespace(market_data=None, yfinance=None), "QQQ", 10)
    assert none.source == "none" and none.bars == []


# ─────────────────────────── E technical context ───────────────────────────


def _walk_keys(obj, out):
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.append(k)
            _walk_keys(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _walk_keys(v, out)


@pytest.mark.asyncio
async def test_technical_context_is_descriptive_with_counts():
    from app.modules.analytics import daily_bars as db
    from app.modules.analytics.technical_context import build_technical_context

    db.reset_fallback_cache()
    bars = _bars(120, symbol="AAPL")

    class _MD:
        def daily_bars_cached(self, s, n=2):
            return bars[-n:]

        def today_bars(self, s):
            return []

        def historical_intraday_bars(self, s, days=20):
            return []

    state = SimpleNamespace(market_data=_MD(), yfinance=None, regime_history=SimpleNamespace(current="BULL"))
    out = await build_technical_context(state, "aapl")
    assert out["status"] == "ok" and out["n_daily"] == 120
    assert out["trend"]["sma50"]["insufficient"] is False
    assert out["trend"]["sma200"] == {**out["trend"]["sma200"], "value": None, "insufficient": True, "n_available": 120}
    assert out["range"]["high_52w"]["full_year"] is False and out["range"]["high_52w"]["n_sessions"] == 120
    assert out["volume"]["relative_volume"]["insufficient"] is True
    assert out["regime"]["label"] == "BULL"
    assert "not a signal" in out["disclaimer"].lower()
    keys: list[str] = []
    _walk_keys(out, keys)
    banned = ("rating", "signal", "buy", "sell", "target", "recommend")
    assert not [k for k in keys if any(b in k.lower() for b in banned)]


@pytest.mark.asyncio
async def test_technical_context_without_history_says_so():
    from app.modules.analytics import daily_bars as db
    from app.modules.analytics.technical_context import build_technical_context

    db.reset_fallback_cache()
    out = await build_technical_context(SimpleNamespace(market_data=None, yfinance=None), "NOPE")
    assert out["status"] == "no_data"


# ─────────────────────────── read-only structure ───────────────────────────

_NEW_MODULES = [
    "app/modules/analytics/indicators.py",
    "app/modules/analytics/own_positions.py",
    "app/modules/analytics/daily_bars.py",
    "app/modules/analytics/technical_context.py",
    "app/modules/ops/market_schedule.py",
]
_FORBIDDEN = (
    "app.modules.executor",
    "app.modules.risk.sizing",
    "app.modules.risk.smart_sizer",
    "app.modules.risk.entry_gates",
    "app.modules.risk.guardrails",
    "app.modules.risk.live_ceilings",
)


def test_new_analytics_modules_never_import_the_order_path():
    for rel in _NEW_MODULES:
        tree = ast.parse((BACKEND / rel).read_text(encoding="utf-8"))
        imported = []
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                imported.append(node.module)
                imported.extend(f"{node.module}.{a.name}" for a in node.names)
            elif isinstance(node, ast.Import):
                imported.extend(a.name for a in node.names)
        bad = [m for m in imported if m.startswith(_FORBIDDEN) or m.endswith("DailyLossBreaker")]
        assert not bad, (rel, bad)


def test_pearson_handles_degenerate_input():
    assert ind.pearson([1, 1, 1], [1, 2, 3]) is None
    assert ind.pearson([1, 2, 3], [2, 4, 6]) == pytest.approx(1.0)
    assert math.isclose(ind.pearson([1, 2, 3, 4], [4, 3, 2, 1]), -1.0)
