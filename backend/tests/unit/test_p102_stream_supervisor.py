"""P.102 — the Alpaca websocket streams actually run.

`AlpacaClient._supervise` used to do `await asyncio.to_thread(stream._run_forever)`.
In alpaca-py 0.43.3 `_run_forever` is a coroutine function, so that only built
a coroutine object nobody awaited ("coroutine 'DataStream._run_forever' was
never awaited"), returned at once, and the supervisor took it as a clean exit:
neither the trade-updates stream nor the market-data stream ever connected.

These tests drive `start_streams` / `update_bar_subscriptions` / `stop_streams`
against fake stream objects shaped like the SDK (including a coroutine
`_run_forever`), so they assert what matters — the stream really connects, on
the event loop, and backs off on a 406 — not which SDK method is called. Every
one of the behavioural tests fails on the pre-P.102 supervisor.
"""
from __future__ import annotations

import asyncio
import inspect
import threading
from unittest.mock import MagicMock, patch

import pytest
import pytest_asyncio

import app.modules.market_data.alpaca_client as ac

# Opt out of the conftest fixture that parks every stream cycle offline: this
# module drives the real cycle, against fake streams that never touch a socket.
USES_REAL_STREAM_CYCLE = True


class _FakeStream:
    """The slice of an alpaca-py stream the supervisor touches.

    `_run_forever` is a coroutine function exactly as in alpaca-py 0.43.3
    (minus the SDK's internal retry loop), so a supervisor that hands it to a
    thread never connects, and one that awaits it — or drives the cycle
    itself — does.
    """

    def __init__(self, *args, **kwargs):
        self._handlers: dict[str, dict] = {"bars": {}}
        self._running = False
        self._loop = None
        self._ws = None
        self._should_run = True
        self.connect_errors: list[BaseException] = []
        self.consume_errors: list[BaseException] = []
        self.hang_on_connect = 0
        self.start_ws_times: list[float] = []
        self.start_ws_threads: list[int] = []
        self.sent: list[tuple[str, list[str]]] = []
        self.closed = 0
        self.consuming = 0

    # public SDK surface used at construction (stream not running yet)
    def subscribe_bars(self, handler, *symbols):
        for s in symbols:
            self._handlers["bars"][s] = handler

    def subscribe_trade_updates(self, handler):
        self._trade_handler = handler

    def stop(self):  # sync in alpaca-py; must not be needed to stop
        pass

    async def stop_ws(self):
        self._should_run = False

    # coroutines
    async def _start_ws(self):
        self.start_ws_times.append(asyncio.get_running_loop().time())
        self.start_ws_threads.append(threading.get_ident())
        if self.hang_on_connect:
            self.hang_on_connect -= 1
            self._ws = object()  # socket opened, auth reply never comes
            await asyncio.Event().wait()
        if self.connect_errors:
            raise self.connect_errors.pop(0)
        self._ws = object()

    async def _send_subscribe_msg(self):
        self.sent.append(("subscribe", sorted(self._handlers["bars"])))

    async def _send_unsubscribe_msg(self, channel, symbols):
        self.sent.append(("unsubscribe", list(symbols)))

    async def _consume(self):
        self.consuming += 1
        if self.consume_errors:
            raise self.consume_errors.pop(0)
        await asyncio.Event().wait()  # a healthy, quiet stream

    async def close(self):
        self.closed += 1
        self._ws = None
        self._running = False

    async def _run_forever(self):
        self._loop = asyncio.get_running_loop()
        await self._start_ws()
        self._running = True
        await self._consume()

    @property
    def connects(self) -> int:
        return len(self.start_ws_times)


async def _wait_until(pred, timeout: float = 3.0) -> bool:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if pred():
            return True
        await asyncio.sleep(0.01)
    return pred()


def _make_client():
    with patch.object(ac, "_ALPACA_AVAILABLE", True), \
         patch.object(ac, "TradingClient", MagicMock()), \
         patch.object(ac, "StockHistoricalDataClient", MagicMock()):
        return ac.AlpacaClient(api_key="PKx", secret_key="s")


def _record_backoff(monkeypatch, delay: float = 0.05) -> list[int]:
    attempts: list[int] = []

    def _fake(attempt: int) -> float:
        attempts.append(attempt)
        return delay

    monkeypatch.setattr(ac.AlpacaClient, "_backoff_delay", staticmethod(_fake))
    return attempts


@pytest_asyncio.fixture
async def client(monkeypatch):
    monkeypatch.setattr(ac, "TradingStream", _FakeStream)
    monkeypatch.setattr(ac, "StockDataStream", _FakeStream)
    c = _make_client()
    try:
        yield c
    finally:
        await asyncio.wait_for(c.stop_streams(), timeout=5)


# ───────────────────────── the stream really runs ─────────────────────────


@pytest.mark.asyncio
async def test_supervisor_awaits_the_stream_coroutine_on_the_event_loop(client):
    await client.start_streams(bar_symbols=["AAPL", "MSFT"])
    trade, data = client._trading_stream, client._data_stream

    assert await _wait_until(lambda: trade.consuming and data.consuming), (
        "streams never connected — the stream coroutine was not awaited "
        "(pre-P.102: asyncio.to_thread(stream._run_forever) built a coroutine "
        "object and dropped it)"
    )
    me = threading.get_ident()
    assert trade.start_ws_threads == [me]
    assert data.start_ws_threads == [me]
    assert data.sent == [("subscribe", ["AAPL", "MSFT"])]
    assert client.streams_connected() == {"trading_stream": True, "data_stream": True}
    assert client._live_stream_task_count() == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("which", ["trading_stream", "data_stream"])
async def test_406_connection_limit_backs_off_then_retries(client, monkeypatch, which):
    attempts = _record_backoff(monkeypatch, delay=0.05)

    # Only the stream under test gets the 406s.
    class _Limited(_FakeStream):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self.connect_errors = [
                ValueError("connection limit exceeded"),
                ValueError("connection limit exceeded"),
            ]

    monkeypatch.setattr(ac, "TradingStream" if which == "trading_stream" else "StockDataStream", _Limited)
    await client.start_streams(bar_symbols=["AAPL"])
    stream = getattr(client, f"_{which}")

    assert await _wait_until(lambda: stream.consuming == 1), (
        f"{which} never reconnected after 406 (connects={stream.connects})"
    )
    assert stream.connects == 3
    assert attempts == [1, 2]  # backoff escalates per consecutive failure
    gaps = [b - a for a, b in zip(stream.start_ws_times, stream.start_ws_times[1:], strict=False)]
    assert all(g >= 0.04 for g in gaps), f"retried without waiting: {gaps}"
    if which == "data_stream":
        # The retry re-subscribes the whole handler table.
        assert stream.sent == [("subscribe", ["AAPL"])]


def test_backoff_delay_escalates_with_jitter_to_the_cap():
    for attempt in range(1, 12):
        exp = min(ac.RECONNECT_CAP, ac.RECONNECT_BASE * 2 ** (attempt - 1))
        for _ in range(20):
            d = ac.AlpacaClient._backoff_delay(attempt)
            assert max(ac.RECONNECT_BASE, 0.75 * exp) <= d <= 1.25 * exp


@pytest.mark.asyncio
@pytest.mark.parametrize("which", ["trading_stream", "data_stream"])
async def test_connect_then_drop_flap_keeps_backoff_climbing(client, monkeypatch, which):
    """A socket that authenticates and drops at once must not reset the
    backoff — otherwise a flapping endpoint is hammered at the base delay.
    (A trade-stream `_consume` error is also the case where the SDK's own
    `_run_forever` silently stops reading forever.)"""
    attempts = _record_backoff(monkeypatch, delay=0.01)
    monkeypatch.setattr(ac, "STREAM_STABLE_S", 3600.0)

    class _Flappy(_FakeStream):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self.consume_errors = [
                RuntimeError("bad message"), OSError("reset"), OSError("reset")
            ]

    monkeypatch.setattr(
        ac, "TradingStream" if which == "trading_stream" else "StockDataStream", _Flappy
    )
    await client.start_streams(bar_symbols=["AAPL"])
    stream = getattr(client, f"_{which}")

    assert await _wait_until(lambda: stream.consuming == 4), stream.consuming
    assert stream.connects == 4
    assert attempts == [1, 2, 3]
    assert stream.closed == 3  # every dropped cycle released its socket


@pytest.mark.asyncio
async def test_a_stable_connection_resets_the_backoff(client, monkeypatch):
    attempts = _record_backoff(monkeypatch, delay=0.01)
    monkeypatch.setattr(ac, "STREAM_STABLE_S", 0.0)

    class _Drops(_FakeStream):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self.consume_errors = [OSError("reset")] * 3

    monkeypatch.setattr(ac, "StockDataStream", _Drops)
    await client.start_streams(bar_symbols=["AAPL"])
    stream = client._data_stream
    assert await _wait_until(lambda: stream.consuming == 4)
    assert attempts == [1, 1, 1]


@pytest.mark.asyncio
async def test_a_hung_auth_times_out_closes_the_socket_and_retries(client, monkeypatch):
    attempts = _record_backoff(monkeypatch, delay=0.01)
    monkeypatch.setattr(ac, "STREAM_CONNECT_TIMEOUT_S", 0.1)

    class _Hangs(_FakeStream):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self.hang_on_connect = 1

    monkeypatch.setattr(ac, "TradingStream", _Hangs)
    await client.start_streams(bar_symbols=["AAPL"])
    stream = client._trading_stream
    assert await _wait_until(lambda: stream.consuming == 1)
    assert stream.connects == 2
    assert stream.closed == 1
    assert attempts == [1]


@pytest.mark.asyncio
async def test_insufficient_subscription_stops_only_that_stream(client, monkeypatch):
    attempts = _record_backoff(monkeypatch, delay=0.01)

    class _NoPlan(_FakeStream):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self.connect_errors = [ValueError("insufficient subscription")]

    monkeypatch.setattr(ac, "StockDataStream", _NoPlan)
    await client.start_streams(bar_symbols=["AAPL"])
    trade, data = client._trading_stream, client._data_stream
    assert await _wait_until(lambda: trade.consuming == 1)
    assert await _wait_until(lambda: client._live_stream_task_count() == 1)
    await asyncio.sleep(0.1)
    assert data.connects == 1
    assert attempts == []
    assert client.streams_connected() == {"trading_stream": True, "data_stream": False}


@pytest.mark.asyncio
async def test_data_stream_waits_for_symbols_before_connecting(client):
    await client.start_streams(bar_symbols=[])
    data = client._data_stream
    await asyncio.sleep(0.3)
    assert data.connects == 0
    await client.update_bar_subscriptions(["AAPL"])
    assert await _wait_until(lambda: data.consuming == 1)
    assert data.sent == [("subscribe", ["AAPL"])]


# ───────────────────────────────── stop ─────────────────────────────────


@pytest.mark.asyncio
async def test_stop_streams_cancels_connected_streams_and_closes_sockets(client):
    await client.start_streams(bar_symbols=["AAPL"])
    trade, data = client._trading_stream, client._data_stream
    assert await _wait_until(lambda: trade.consuming and data.consuming)

    await asyncio.wait_for(client.stop_streams(), timeout=1.0)

    assert (trade.closed, data.closed) == (1, 1)
    assert (trade._running, data._running) == (False, False)
    assert client._stream_tasks == []
    assert (client._trading_stream, client._data_stream) == (None, None)


@pytest.mark.asyncio
async def test_stop_during_backoff_returns_promptly(client, monkeypatch):
    _record_backoff(monkeypatch, delay=30.0)

    class _AlwaysLimited(_FakeStream):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self.connect_errors = [ValueError("connection limit exceeded")] * 10

    monkeypatch.setattr(ac, "TradingStream", _AlwaysLimited)
    await client.start_streams(bar_symbols=["AAPL"])
    trade = client._trading_stream
    assert await _wait_until(lambda: trade.connects == 1)
    await asyncio.sleep(0.05)
    t0 = asyncio.get_running_loop().time()
    await asyncio.wait_for(client.stop_streams(), timeout=2.0)
    assert asyncio.get_running_loop().time() - t0 < 1.0
    assert trade.connects == 1


# ───────────────────────── subscription updates ─────────────────────────


@pytest.mark.asyncio
async def test_update_bar_subscriptions_sends_the_delta_on_a_connected_stream(client):
    await client.start_streams(bar_symbols=["AAPL", "MSFT"])
    data = client._data_stream
    assert await _wait_until(lambda: data.consuming == 1)

    await client.update_bar_subscriptions(["MSFT", "NVDA"])

    assert sorted(data._handlers["bars"]) == ["MSFT", "NVDA"]
    assert data.sent[1:] == [("subscribe", ["MSFT", "NVDA"]), ("unsubscribe", ["AAPL"])]
    # No change → nothing on the wire.
    await client.update_bar_subscriptions(["NVDA", "MSFT"])
    assert len(data.sent) == 3


def test_update_bar_subscriptions_on_a_running_sdk_stream_does_not_deadlock():
    """The REAL alpaca-py StockDataStream: once `_running`, its public
    `subscribe_bars` blocks on `run_coroutine_threadsafe(...).result()`. Called
    from the loop thread (the strategy warmups do exactly that) the loop waits
    on itself forever. Run in a helper thread so a regression fails instead of
    hanging the test session."""
    import msgpack
    from alpaca.data.enums import DataFeed
    from alpaca.data.live import StockDataStream

    outcome: dict = {}

    class _WS:
        def __init__(self):
            self.msgs: list[dict] = []

        async def send(self, payload):
            if not isinstance(payload, (bytes, str)):
                payload = b"".join(payload)
            self.msgs.append(msgpack.unpackb(payload))

    async def body():
        c = _make_client()
        s = StockDataStream("k", "s", feed=DataFeed.IEX)
        s.subscribe_bars(c._on_bar, "AAPL")  # not running yet → table only
        s._loop = asyncio.get_running_loop()
        s._running = True
        s._ws = _WS()
        c._data_stream = s
        c._subscribed_bar_symbols = {"AAPL"}
        await c.update_bar_subscriptions({"AAPL", "MSFT"})
        await c.update_bar_subscriptions({"MSFT"})
        outcome["msgs"] = s._ws.msgs
        outcome["bars"] = sorted(s._handlers["bars"])

    def runner():
        try:
            asyncio.run(body())
        except BaseException as e:  # surfaced below
            outcome["err"] = e

    t = threading.Thread(target=runner, daemon=True)
    t.start()
    t.join(5.0)
    assert not t.is_alive(), (
        "update_bar_subscriptions blocked the event loop (SDK "
        "run_coroutine_threadsafe(...).result() called on the loop thread)"
    )
    assert "err" not in outcome, outcome.get("err")
    assert outcome["bars"] == ["MSFT"]
    subscribe, unsubscribe = outcome["msgs"]
    assert subscribe["action"] == "subscribe"
    assert sorted(subscribe["bars"]) == ["AAPL", "MSFT"]
    assert unsubscribe == {"action": "unsubscribe", "bars": ["AAPL"]}


# ───────────────────────── SDK surface pin ─────────────────────────


def test_alpaca_py_stream_surface_the_supervisor_relies_on():
    """`_run_stream_cycle` / `update_bar_subscriptions` drive alpaca-py's
    private stream coroutines directly (see the alpaca_client module
    docstring for why not `_run_forever`). An SDK upgrade that renames or
    de-async-ifies any of them must fail here, not silently kill the feed."""
    from alpaca.data.enums import DataFeed
    from alpaca.data.live import StockDataStream
    from alpaca.trading.stream import TradingStream

    for cls, names in (
        (StockDataStream, ("_start_ws", "_send_subscribe_msg", "_send_unsubscribe_msg", "_consume", "close", "_run_forever")),
        (TradingStream, ("_start_ws", "_consume", "close", "_run_forever")),
    ):
        for n in names:
            assert inspect.iscoroutinefunction(getattr(cls, n)), f"{cls.__name__}.{n}"

    d = StockDataStream("k", "s", feed=DataFeed.IEX)
    assert isinstance(d._handlers["bars"], dict)
    t = TradingStream("k", "s", paper=True)
    for obj in (d, t):
        for attr in ("_running", "_loop", "_ws", "_should_run"):
            assert hasattr(obj, attr), f"{type(obj).__name__}.{attr}"
