"""P.97 R-005 — TSMOM_ETF_BT (backtest-only) unit pins.

The spec is pre-registered in docs/RESEARCH_LOG.md (2026-09-01, before
any run); these tests pin the transcription, not the edge:
  * 12-1 momentum reads close[-22]/close[-253] − 1 and refuses short
    histories (<253 closes → excluded, never measured short);
  * the monthly budget is consumed by the first session whether or not
    the check succeeds (R2);
  * only positive-momentum, not-held names emit; brackets carry the
    registered 3×ATR catastrophe stop.
"""
from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.modules.strategies.tsmom_etf import (
    TsmomEtfStrategy,
    tsmom_12_1,
)

_NOW = datetime(2026, 9, 1, 15, 0, tzinfo=UTC)  # Tue, 11:00 ET


def _bars(closes):
    return [
        SimpleNamespace(high=c + 1.0, low=c - 1.0, close=c) for c in closes
    ]


class _MD:
    def __init__(self, closes_by_sym):
        self._c = closes_by_sym

    def daily_bars_cached(self, sym, n=2):
        return _bars(self._c.get(sym, []))[-n:]


def _ctx(md, held=None):
    return SimpleNamespace(
        tenant_id="default",
        now=_NOW,
        equity=100_000.0,
        open_positions=dict.fromkeys(held or []),
        regime=None,
        market_data=md,
        anthropic=None,
        finnhub=None,
    )


async def _drain(gen):
    return [p async for p in gen]


def test_tsmom_12_1_math_and_short_history():
    # 253 flat closes then check indices: close[-253]=100, close[-22]=110.
    closes = [100.0] * 300
    closes[-22] = 110.0
    closes[-253] = 100.0
    assert tsmom_12_1(closes) == pytest.approx(0.10)
    assert tsmom_12_1([100.0] * 252) is None  # < 253 → excluded
    assert tsmom_12_1([0.0] * 253) is None    # non-positive base


@pytest.mark.asyncio
async def test_positive_trend_emits_with_registered_bracket():
    up = [100.0 * (1.0 + 0.001) ** i for i in range(300)]
    flatd = [100.0] * 300
    md = _MD({"SPY": up, "TLT": flatd})
    s = TsmomEtfStrategy(universe=["SPY", "TLT"])

    props = await _drain(s.emit_proposals(_ctx(md)))

    assert [p.symbol for p in props] == ["SPY"]
    p = props[0]
    close = up[-1]
    assert p.side == "BUY"
    assert p.bracket.stop_price < close
    assert p.bracket.max_hold_seconds == 21 * 86400
    # 3×ATR stop: ATR of these bars is ~2 (high-low), so stop ≈ close-6.
    assert p.bracket.stop_price == pytest.approx(close - 3 * 2.0, abs=0.5)


@pytest.mark.asyncio
async def test_monthly_budget_consumed_even_on_failure():
    # No usable history at all — the check fails, the budget still burns.
    md = _MD({"SPY": [100.0] * 50})
    s = TsmomEtfStrategy(universe=["SPY"])
    assert await _drain(s.emit_proposals(_ctx(md))) == []
    assert s._emitted_month == "2026-09"
    # Later same-month session with plenty of history: still blocked (R2).
    up = [100.0 * 1.001 ** i for i in range(300)]
    assert await _drain(s.emit_proposals(_ctx(_MD({"SPY": up})))) == []


@pytest.mark.asyncio
async def test_held_symbol_is_skipped():
    up = [100.0 * 1.001 ** i for i in range(300)]
    md = _MD({"SPY": up})
    s = TsmomEtfStrategy(universe=["SPY"])
    props = await _drain(s.emit_proposals(_ctx(md, held=["SPY"])))
    assert props == []


@pytest.mark.asyncio
async def test_negative_trend_never_emits():
    down = [100.0 * (1.0 - 0.001) ** i for i in range(300)]
    md = _MD({"SPY": down})
    s = TsmomEtfStrategy(universe=["SPY"])
    assert await _drain(s.emit_proposals(_ctx(md))) == []
