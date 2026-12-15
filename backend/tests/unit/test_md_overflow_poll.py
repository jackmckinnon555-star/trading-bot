"""P.55.A1 — poll-only symbols: WS cap split + REST overflow polling.

Alpaca's free-plan websocket caps bar subscriptions (~30 symbols);
P.53 only WARNED. P.55 keeps the WS set at the core universe and
REST-polls the overflow (the 41-name small-cap set in PAPER) with one
batched bars() call per cycle — so SMALL_CAP_RUNNER finally gets
intraday bars on a real AlpacaClient without starving the core WS
subscriptions.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.modules.market_data.aggregator import MarketData
from app.modules.market_data.models import Bar


class AlpacaClient:  # noqa: N801 — name matters: cap-warn checks it
    """Fake with the same __name__ as the real client so the
    cap-warn / poll-only logic treats it as a real WS path."""

    def __init__(self):
        self.bar_cb = None
        self.started_with: list[str] | None = None
        self.updated_with: list[str] | None = None
        self.bars_calls: list[list[str]] = []
        self.bars_result: dict[str, list[Bar]] = {}

    def on_bar(self, cb):
        self.bar_cb = cb

    async def bars(self, symbols, *, timeframe="5Min", start=None, end=None):
        self.bars_calls.append(sorted(symbols))
        return {s: list(self.bars_result.get(s, [])) for s in symbols}

    async def start_streams(self, *, bar_symbols):
        self.started_with = sorted(bar_symbols)

    async def update_bar_subscriptions(self, symbols):
        self.updated_with = sorted(symbols)

    async def stop_streams(self):
        pass


def _bar(sym: str, ts: datetime, close: float = 10.0, vol: float = 100.0) -> Bar:
    return Bar(
        symbol=sym, timeframe="5Min", ts=ts,
        open=close, high=close + 0.1, low=close - 0.1,
        close=close, volume=vol,
    )


def _md():
    fake = AlpacaClient()
    md = MarketData(alpaca=fake)
    return md, fake


@pytest.mark.asyncio
async def test_start_excludes_poll_only_from_ws():
    md, fake = _md()
    md.mark_poll_only({"RGTI", "OKLO"})
    await md.start(symbols=["AAPL", "MSFT", "RGTI", "OKLO"])
    assert fake.started_with == ["AAPL", "MSFT"]
    # Backfill still covered the FULL union.
    assert fake.bars_calls and set(fake.bars_calls[0]) == {
        "AAPL", "MSFT", "RGTI", "OKLO",
    }


@pytest.mark.asyncio
async def test_update_subscriptions_excludes_poll_only():
    md, fake = _md()
    md.mark_poll_only({"RGTI"})
    await md.update_subscriptions(["AAPL", "RGTI"])
    assert fake.updated_with == ["AAPL"]


@pytest.mark.asyncio
async def test_poll_overflow_pushes_bars_and_dedupes():
    md, fake = _md()
    md.mark_poll_only({"RGTI"})
    await md.update_subscriptions(["AAPL", "RGTI"])
    ts = datetime(2026, 6, 12, 14, 0, tzinfo=UTC)
    fake.bars_result = {"RGTI": [_bar("RGTI", ts), _bar("RGTI", ts + timedelta(minutes=5))]}
    n1 = await md.poll_overflow_bars()
    assert n1 == 2
    assert len(md.rings.get("RGTI").bars_5m) == 2
    # Second poll returns the same window — ring dedupes by ts.
    await md.poll_overflow_bars()
    assert len(md.rings.get("RGTI").bars_5m) == 2
    # Only the poll-only symbol was requested.
    assert all(call == ["RGTI"] for call in fake.bars_calls[-2:])


@pytest.mark.asyncio
async def test_poll_overflow_noop_without_poll_only():
    md, fake = _md()
    await md.update_subscriptions(["AAPL"])
    n = await md.poll_overflow_bars()
    assert n == 0


@pytest.mark.asyncio
async def test_cap_warn_counts_ws_set_only(caplog):
    md, _ = _md()
    md.mark_poll_only({f"P{i}" for i in range(41)})
    # 18 WS + 41 poll-only = 59 total, but only 18 WS-bound → no warn.
    await md.start(
        symbols=[f"W{i}" for i in range(18)] + [f"P{i}" for i in range(41)]
    )
    assert md._sub_cap_warned is False
