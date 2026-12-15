"""P.101 F — portfolio risk + stress on the own book."""
from __future__ import annotations

import random
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.modules.analytics import daily_bars as db
from app.modules.analytics import portfolio_stress as ps
from app.modules.market_data.models import Bar


def _series(n, *, seed, beta=1.0, market=None, start=date(2025, 3, 3), drift=0.0003, crash=None):
    rng = random.Random(seed)
    out, px, d = [], 100.0, start
    mrets = []
    for i in range(n):
        while d.weekday() >= 5:
            d += timedelta(days=1)
        if market is None:
            r = rng.gauss(drift, 0.01)
            if crash and crash[0] <= i < crash[1]:
                r = -0.02
        else:
            r = beta * market[i] + rng.gauss(0, 0.004)
        mrets.append(r)
        px *= 1 + r
        out.append(Bar(symbol="X", timeframe="1Day", ts=datetime(d.year, d.month, d.day, 4, tzinfo=UTC),
                       open=px, high=px * 1.005, low=px * 0.995, close=px, volume=1e6))
        d += timedelta(days=1)
    return out, mrets


class _MD:
    def __init__(self, series):
        self.series = series

    def daily_bars_cached(self, s, n=2):
        return self.series.get(s, [])[-n:]


class _Trades:
    def __init__(self, rows):
        self.rows = rows

    async def list_open(self, *, source=None, symbol=None):
        return [r for r in self.rows if r.source == source]


def _row(i, sym, qty):
    return SimpleNamespace(id=i, symbol=sym, qty=qty, side="BUY", entry_price=100.0, source="PAPER",
                           signal_tags=["strat:RSI2_REVERSION"])


def _state(series, rows, positions, equity=100_000.0):
    class _B:
        async def list_positions(self):
            return positions

    return SimpleNamespace(
        settings=SimpleNamespace(mode="PAPER"), trades_repo=_Trades(rows), alpaca=_B(),
        market_data=_MD(series), yfinance=None,
        orchestrator=SimpleNamespace(_cached_equity=equity),
    )


@pytest.fixture(autouse=True)
def _clean():
    ps.reset_cache()
    db.reset_fallback_cache()
    yield


@pytest.mark.asyncio
async def test_beta_is_measured_and_the_shock_scales_by_it():
    spy, m = _series(200, seed=1)
    hi_beta, _ = _series(200, seed=2, beta=2.0, market=m)
    series = {"SPY": spy, "NVDA": hi_beta}
    price = hi_beta[-1].close
    st = _state(series, [_row(1, "NVDA", 100)],
                [SimpleNamespace(symbol="NVDA", qty=100, current_price=price, unrealized_pl=0.0)])
    out = await ps.build_portfolio_stress(st, shock=-0.20)
    row = out["positions"][0]
    assert row["beta_n"] >= 190 and row["beta"] == pytest.approx(2.0, abs=0.15)
    assert row["beta_ci"][0] < row["beta"] < row["beta_ci"][1]
    mv = 100 * price
    assert out["stress"]["estimate"] == pytest.approx(mv * row["beta"] * -0.20, rel=1e-3)
    assert out["stress"]["range"][0] <= out["stress"]["estimate"] <= out["stress"]["range"][1]
    assert out["stress"]["pct_of_equity"] < 0


@pytest.mark.asyncio
async def test_thin_history_gives_no_beta_and_is_listed_as_uncovered():
    spy, m = _series(200, seed=1)
    young, _ = _series(30, seed=3, beta=1.0, market=m[-30:], start=spy[-30].ts.date())
    st = _state({"SPY": spy, "IPO": young}, [_row(1, "IPO", 10), _row(2, "GONE", 5)],
                [SimpleNamespace(symbol="IPO", qty=10, current_price=young[-1].close, unrealized_pl=0.0)])
    out = await ps.build_portfolio_stress(st)
    by = {r["symbol"]: r for r in out["positions"]}
    assert by["IPO"]["beta"] is None and "needs 60" in by["IPO"]["beta_reason"]
    assert by["GONE"]["price"] is None
    # P.101 review S5/A8 — nothing measured is not "$0": estimate and % are None.
    assert out["stress"]["estimate"] is None and out["stress"]["range"] is None
    assert out["stress"]["pct_of_equity"] is None and out["stress"]["n_covered"] == 0
    assert {u["symbol"] for u in out["stress"]["uncovered"]} == {"IPO", "GONE"}
    assert out["stress"]["breaker_tier"] is None                  # nothing covered → no tier claimed
    assert any("no usable beta" in a["text"] for a in out["actions"])
    assert all(a["label"] == "not an order" for a in out["actions"])


@pytest.mark.asyncio
async def test_replay_uses_the_worst_spy_fall_or_says_not_in_history():
    calm, m = _series(200, seed=4)
    st = _state({"SPY": calm, "AAA": _series(200, seed=5, market=m)[0]}, [_row(1, "AAA", 10)],
                [SimpleNamespace(symbol="AAA", qty=10, current_price=100.0, unrealized_pl=0.0)])
    out = await ps.build_portfolio_stress(st)
    assert out["historical_replay"]["status"] == "not_in_history"

    ps.reset_cache()
    crash, m2 = _series(200, seed=6, crash=(100, 115))      # ~26% fall
    name, _ = _series(200, seed=7, beta=1.0, market=m2)
    st2 = _state({"SPY": crash, "AAA": name}, [_row(1, "AAA", 10)],
                 [SimpleNamespace(symbol="AAA", qty=10, current_price=name[-1].close, unrealized_pl=0.0)])
    out2 = await ps.build_portfolio_stress(st2)
    rep = out2["historical_replay"]
    assert rep["status"] == "ok" and rep["spy_decline_pct"] >= 20
    assert rep["positions"][0]["return_pct"] < -15


@pytest.mark.asyncio
async def test_replay_with_no_holding_covering_the_window_is_not_a_zero_replay():
    crash, m2 = _series(200, seed=6, crash=(100, 115))
    # A name listed after the crash window started: no close on the peak date.
    young, _ = _series(40, seed=9, beta=1.0, market=m2[-40:], start=crash[-40].ts.date())
    st = _state({"SPY": crash, "NEW": young}, [_row(1, "NEW", 10)],
                [SimpleNamespace(symbol="NEW", qty=10, current_price=young[-1].close, unrealized_pl=0.0)])
    rep = (await ps.build_portfolio_stress(st))["historical_replay"]
    assert rep["status"] == "not_covered" and rep["total_pnl"] is None and rep["n_covered"] == 0


@pytest.mark.asyncio
async def test_concentration_flags_a_position_over_the_paper_cap():
    spy, m = _series(200, seed=1)
    aaa, _ = _series(200, seed=8, market=m)
    px = aaa[-1].close
    qty = int(20_000 / px)                         # ~20% of 100k equity
    st = _state({"SPY": spy, "AAA": aaa}, [_row(1, "AAA", qty)],
                [SimpleNamespace(symbol="AAA", qty=qty, current_price=px, unrealized_pl=0.0)])
    out = await ps.build_portfolio_stress(st)
    assert out["concentration"]["over_position_cap"] == ["AAA"]
    assert any("per-position cap" in a["text"] for a in out["actions"])


@pytest.mark.asyncio
async def test_flat_book_and_shock_clamping():
    st = _state({}, [], [])
    out = await ps.build_portfolio_stress(st, shock=-3.0)
    assert out["status"] == "flat" and out["shock"] == -0.50
    assert ps.clamp_shock(0.5) == -0.01


def test_portfolio_stress_never_imports_the_order_path():
    import ast
    import pathlib

    src = pathlib.Path(ps.__file__).read_text(encoding="utf-8")
    mods = [n.module for n in ast.walk(ast.parse(src)) if isinstance(n, ast.ImportFrom) and n.module]
    assert not [m for m in mods if m.startswith(("app.modules.executor", "app.modules.risk.sizing",
                                                  "app.modules.risk.smart_sizer", "app.modules.risk.entry_gates"))]
