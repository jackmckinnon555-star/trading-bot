"""P.82.C — FIFTY_TWO_WEEK_HIGH_XS (backtest-only cross-sectional monthly
George-Hwang form). Pins the pure ranking/selection math, the monthly
gate, and that the variant stays OUT of the live roster with a runtime id
that can never join to the live strategy's track record."""
from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.modules.strategies.fifty_two_week_high_xs import (
    FiftyTwoWeekHighXSStrategy,
)


# ───────────────────── pure helpers ─────────────────────


def test_rank_by_proximity_descending_and_excludes_bad_highs():
    ranked = FiftyTwoWeekHighXSStrategy.rank_by_proximity(
        {
            "NEAR": (99.0, 100.0),    # 0.99
            "MID": (90.0, 100.0),     # 0.90
            "FAR": (70.0, 100.0),     # 0.70
            "BROKEN": (50.0, 0.0),    # excluded
        }
    )
    assert [s for s, _ in ranked] == ["NEAR", "MID", "FAR"]
    assert ranked[0][1] == pytest.approx(0.99)


def test_top_k_is_ceil_of_fraction():
    f = FiftyTwoWeekHighXSStrategy.top_k_for
    assert f(18, 0.30) == 6   # ceil(5.4)
    assert f(10, 0.30) == 3
    assert f(3, 0.30) == 1    # ceil(0.9)
    assert f(1, 0.30) == 1
    assert f(0, 0.30) == 0


# ───────────────────── emission behavior ─────────────────────


class _Bar(SimpleNamespace):
    pass


def _bars(n: int, *, close: float, high: float) -> list[_Bar]:
    return [_Bar(open=close, high=high, low=close * 0.9, close=close, volume=1)
            for _ in range(n)]


class _MD:
    def __init__(self, bars_by_sym):
        self._b = bars_by_sym

    def daily_bars_cached(self, sym, n):
        return self._b.get(sym, [])[-n:]


def _ctx(md, now=None):
    return SimpleNamespace(
        tenant_id="default",
        now=now or datetime(2026, 7, 1, 15, 55, tzinfo=UTC),
        equity=50_000.0,
        open_positions={},
        regime="BULL",
        market_data=md,
        anthropic=None,
        finnhub=None,
    )


async def _collect(strategy, ctx):
    return [p async for p in strategy.emit_proposals(ctx)]


@pytest.mark.asyncio
async def test_emits_top_30pct_once_per_month():
    # 10 rankable names → top_k = 3; proximity descends A > B > ... > J.
    bars = {
        chr(65 + i): _bars(260, close=100.0 - i * 5, high=100.0)
        for i in range(10)
    }
    s = FiftyTwoWeekHighXSStrategy(universe=sorted(bars))
    props = await _collect(s, _ctx(_MD(bars)))
    assert [p.symbol for p in props] == ["A", "B", "C"]
    for p in props:
        assert p.side == "BUY"
        assert p.strategy_id == "FIFTY_TWO_WEEK_HIGH_XS"
        # Pre-registered exits: 126 trading days, 0.80x stop, 1.50x target.
        assert p.bracket.max_hold_seconds == 126 * 86400
        assert p.bracket.stop_price == pytest.approx(
            p.bracket.entry_price * 0.80
        )
        assert p.bracket.target_price == pytest.approx(
            p.bracket.entry_price * 1.50
        )

    # Same month → the portfolio is already formed; nothing re-emits.
    assert await _collect(s, _ctx(_MD(bars))) == []

    # A NEW month re-forms the portfolio.
    aug = _ctx(_MD(bars), now=datetime(2026, 8, 3, 15, 55, tzinfo=UTC))
    assert [p.symbol for p in await _collect(s, aug)] == ["A", "B", "C"]


@pytest.mark.asyncio
async def test_insufficient_history_names_are_excluded_from_the_rank():
    bars = {
        "FULL": _bars(260, close=95.0, high=100.0),
        "THIN": _bars(50, close=99.9, high=100.0),  # would rank 1st if allowed
    }
    s = FiftyTwoWeekHighXSStrategy(universe=["FULL", "THIN"])
    props = await _collect(s, _ctx(_MD(bars)))
    assert [p.symbol for p in props] == ["FULL"]


@pytest.mark.asyncio
async def test_empty_universe_emits_nothing():
    s = FiftyTwoWeekHighXSStrategy(universe=[])
    assert await _collect(s, _ctx(_MD({}))) == []


# ───────────────────── roster isolation ─────────────────────


def test_not_registered_in_the_live_roster():
    from app.modules.strategies.registry import _build_suite

    class _Settings(SimpleNamespace):
        mode = "DEMO"

    suite = _build_suite(_Settings())
    ids = {s.id for s in suite}
    assert "FIFTY_TWO_WEEK_HIGH_XS" not in ids
    # P.84 — the daily form was ALSO retired from the live suite
    # (NO_EDGE backtest + net-negative post-cutover record), so BOTH
    # 52-week-high forms must now be absent.
    assert "FIFTY_TWO_WEEK_HIGH" not in ids


def test_runtime_id_distinct_from_live_strategy():
    from scripts.backtest import _runtime_id_for

    assert _runtime_id_for("FiftyTwoWeekHighXSStrategy") == (
        "FIFTY_TWO_WEEK_HIGH_XS"
    )
    assert _runtime_id_for("FiftyTwoWeekHighStrategy") == "FIFTY_TWO_WEEK_HIGH"
