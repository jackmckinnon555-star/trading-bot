"""P.53 — MarketData subscription UNION semantics.

Root cause: `MarketData.update_subscriptions` used to forward straight
to the broker's `update_bar_subscriptions`, which REPLACES the whole
subscription set (both AlpacaClient and DemoBroker). Five strategy
warmups each called it with only their own universe, sequentially — so
the LAST warmup won and silently unsubscribed everyone else's symbols.

The facade now owns a cumulative `_subscribed` set, seeds it in
`start()`, unions every `update_subscriptions` call into it, and always
forwards the FULL union. Broker replace semantics stay untouched.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.modules.market_data.aggregator import MarketData


class _RecordingBroker:
    """Minimal AlpacaClient-shaped stub that records subscription calls."""

    def __init__(self) -> None:
        self.sub_calls: list[list[str]] = []
        self.stream_symbols: list[str] | None = None

    def on_bar(self, fn) -> None:  # MarketData.__init__ hook
        pass

    async def bars(self, symbols, *, timeframe="5Min", start=None, end=None):
        return {}

    async def start_streams(self, *, bar_symbols=()) -> None:
        self.stream_symbols = sorted(bar_symbols)

    async def update_bar_subscriptions(self, symbols) -> None:
        self.sub_calls.append(sorted(symbols))


def _md(broker) -> MarketData:
    return MarketData(
        alpaca=broker,
        yfinance=SimpleNamespace(),
        flexis=SimpleNamespace(),
    )


@pytest.mark.asyncio
async def test_sequential_updates_forward_the_union():
    """Two warmups with disjoint universes must each forward the UNION —
    the second call may not clobber the first call's symbols."""
    broker = _RecordingBroker()
    md = _md(broker)

    await md.update_subscriptions(["AAPL"])
    await md.update_subscriptions(["SOFI"])

    assert broker.sub_calls == [["AAPL"], ["AAPL", "SOFI"]]
    assert md._subscribed == {"AAPL", "SOFI"}


@pytest.mark.asyncio
async def test_start_seeds_the_cumulative_set():
    """`start(symbols)` seeds `_subscribed`, so a later warmup union
    still includes the boot universe."""
    broker = _RecordingBroker()
    md = _md(broker)

    await md.start(symbols=["SPY", "QQQ"])
    assert md._subscribed == {"SPY", "QQQ"}
    assert broker.stream_symbols == ["QQQ", "SPY"]

    await md.update_subscriptions(["AAPL"])
    assert broker.sub_calls[-1] == ["AAPL", "QQQ", "SPY"]


@pytest.mark.asyncio
async def test_demo_broker_keeps_both_universes(tmp_path):
    """Integration-ish: against a REAL DemoBroker (replace semantics
    untouched), two warmup-style calls through the facade leave BOTH
    symbols subscribed on the broker."""
    from app.modules.market_data.demo_broker import DemoBroker

    # Minimal construction: no yfinance / alpaca_data → the prefill
    # path reads the (empty) parquet cache under tmp_path only.
    broker = DemoBroker(cache_root=tmp_path)
    md = _md(broker)

    await md.update_subscriptions(["AAPL"])
    await md.update_subscriptions(["SOFI"])

    assert {"AAPL", "SOFI"} <= broker._subscribed_bar_symbols


@pytest.mark.asyncio
async def test_cap_warn_fires_once_and_only_for_real_alpaca():
    """The >30-symbol WARN is one-time and gated on the broker actually
    being an AlpacaClient (free-plan websocket cap observability)."""
    # Stub broker → never warns no matter how many symbols.
    md = _md(_RecordingBroker())
    await md.update_subscriptions([f"S{i:03d}" for i in range(40)])
    assert md._sub_cap_warned is False

    # A broker whose type LOOKS like the real client → one-time warn.
    class AlpacaClient(_RecordingBroker):
        pass

    md2 = _md(AlpacaClient())
    await md2.update_subscriptions([f"S{i:03d}" for i in range(40)])
    assert md2._sub_cap_warned is True
    # One-time: a second over-cap call must not re-warn (flag stays set).
    await md2.update_subscriptions(["ONEMORE"])
    assert md2._sub_cap_warned is True
