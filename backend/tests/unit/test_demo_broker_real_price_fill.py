"""P.44 — DemoBroker real-data mode.

When a yfinance client is wired, DEMO fills happen at the real
market price and `data_source` reports "live". When yfinance returns
nothing, the broker falls back to the synthetic random walk and
reports "simulated" — DEMO never hard-breaks.
"""
from __future__ import annotations
from datetime import UTC, datetime, timedelta

import pytest

from app.modules.market_data.demo_broker import DemoBroker
from app.modules.market_data.models import BracketRequest


class _FakeYFinance:
    """Stub yfinance client returning a fixed real-ish bar series."""

    def __init__(self, *, price: float = 250.0, fail: bool = False) -> None:
        self._price = price
        self._fail = fail

    async def intraday_bars(self, symbols, *, interval="5m", lookback_days=5):
        if self._fail:
            return {}
        base = datetime(2026, 5, 21, 14, 0, tzinfo=UTC)
        out = {}
        for sym in symbols:
            out[sym.upper()] = [
                {
                    "ts": base + timedelta(minutes=5 * i),
                    "open": self._price,
                    "high": self._price * 1.002,
                    "low": self._price * 0.998,
                    "close": self._price + i,  # last close = price + 2
                    "volume": 10_000,
                }
                for i in range(3)
            ]
        return out


@pytest.mark.asyncio
async def test_demo_broker_loads_real_prices():
    """With a yfinance client, _prefill_replay_cache loads real bars
    and data_source flips to 'live'."""
    broker = DemoBroker(yfinance=_FakeYFinance(price=250.0))
    await broker._prefill_replay_cache(["AAPL"])
    assert broker.data_source == "live"
    # Latest close from the stub is 250.0 + 2.
    assert broker._last_price["AAPL"] == pytest.approx(252.0)


@pytest.mark.asyncio
async def test_demo_broker_fills_at_real_price():
    """A virtual bracket entry fills at the real market price (+/- the
    slippage model), not a synthetic $100 walk."""
    broker = DemoBroker(yfinance=_FakeYFinance(price=250.0), slippage_bps=5.0)
    await broker._prefill_replay_cache(["AAPL"])

    ref = await broker.submit_bracket(
        BracketRequest(
            symbol="AAPL",
            side="BUY",
            qty=10,
            entry_type="market",
            limit_price=None,
            stop_price=240.0,
            take_profit_price=260.0,
            stop_limit_price=None,
            client_order_id="t1",
        )
    )
    # Real price was ~252; fill is within a hair of it (5 bps slippage),
    # nowhere near the synthetic $100 default.
    assert 251.0 < ref.filled_avg_price < 253.0


@pytest.mark.asyncio
async def test_demo_broker_falls_back_to_simulated():
    """When yfinance returns nothing, the broker stays on the
    synthetic walk and reports data_source='simulated'."""
    broker = DemoBroker(yfinance=_FakeYFinance(fail=True))
    await broker._prefill_replay_cache(["AAPL"])
    assert broker.data_source == "simulated"
    # _next_bar still produces a (synthetic) bar — DEMO never breaks.
    bar = broker._next_bar("AAPL")
    assert bar is not None
    assert bar.symbol == "AAPL"


@pytest.mark.asyncio
async def test_demo_broker_no_yfinance_is_legacy_behavior():
    """With no yfinance client (legacy), data_source stays 'simulated'
    and the parquet/synthetic path is unchanged."""
    broker = DemoBroker()
    assert broker.data_source == "simulated"
    await broker._prefill_replay_cache(["AAPL"])
    assert broker.data_source == "simulated"
