"""P.100 P0.1 — every broker call the kill switch depends on is BOUNDED.

Before this, `alpaca-py` built its own `requests.Session` and passed no
timeout, and `close_position` / `close_all_positions` / the cancels were
awaited with no deadline. A half-open socket could park the emergency
flatten forever: `POST /api/control/kill` never returned, and the rows the
flatten had not reached yet sat with their protective legs already
cancelled.

Three layers, each answering a different failure:

  1. SDK session timeout — a default ``(connect, read)`` supplied on the
     session the SDK builds, whenever the caller gave none.
  2. Per-call ``asyncio.wait_for`` on the close/cancel calls, raising a
     typed ``BrokerCallTimeout`` that counts as a breaker failure.
  3. Thread containment — the blocking call runs on its own daemon thread,
     so an abandoned call leaks ONE thread instead of occupying a slot in
     the shared default executor forever.
"""
from __future__ import annotations

import asyncio
import threading
import time
from unittest.mock import MagicMock, patch

import pytest

import app.modules.market_data.alpaca_client as ac


class _FakeSession:
    """Stands in for the `requests.Session` alpaca-py builds."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def request(self, method, url, **kwargs):  # noqa: ANN001
        self.calls.append({"method": method, "url": url, **kwargs})
        return "ok"


def _make_client(*, trading_session=None, data_session=None, data_only=False):
    trading = MagicMock()
    data = MagicMock()
    if trading_session is not None:
        trading._session = trading_session
    else:
        del trading._session  # MagicMock auto-creates attrs; force absence
    if data_session is not None:
        data._session = data_session
    else:
        del data._session
    with patch.object(ac, "_ALPACA_AVAILABLE", True), \
         patch.object(ac, "TradingClient", MagicMock(return_value=trading)), \
         patch.object(ac, "StockHistoricalDataClient", MagicMock(return_value=data)):
        return ac.AlpacaClient(
            api_key="PKx", secret_key="s", data_only=data_only
        )


# ───────────────────── layer 1: SDK session timeout ─────────────────────


def test_session_request_gets_a_default_timeout():
    sess = _FakeSession()
    _make_client(trading_session=sess)
    sess.request("GET", "https://api/x")
    assert sess.calls[-1]["timeout"] == (
        ac.SDK_CONNECT_TIMEOUT_S,
        ac.SDK_READ_TIMEOUT_S,
    )


def test_caller_supplied_timeout_is_not_overridden():
    sess = _FakeSession()
    _make_client(trading_session=sess)
    sess.request("GET", "https://api/x", timeout=3)
    assert sess.calls[-1]["timeout"] == 3


def test_both_trading_and_data_sessions_are_wrapped():
    t, d = _FakeSession(), _FakeSession()
    c = _make_client(trading_session=t, data_session=d)
    t.request("GET", "u")
    d.request("GET", "u")
    assert t.calls[-1]["timeout"] == (ac.SDK_CONNECT_TIMEOUT_S, ac.SDK_READ_TIMEOUT_S)
    assert d.calls[-1]["timeout"] == (ac.SDK_CONNECT_TIMEOUT_S, ac.SDK_READ_TIMEOUT_S)
    # P.100 review C22 — writes ride their own retry-free client, also wrapped.
    assert c.session_timeouts_installed == {"trading": True, "trading_writes": True, "data": True}


def test_missing_private_session_degrades_without_breaking_construction():
    """A private-attribute rename in a future alpaca-py must NOT break the
    constructor — it degrades to today's behaviour plus a warning."""
    c = _make_client()  # neither client exposes `_session`
    assert c.session_timeouts_installed == {"trading": False, "trading_writes": False, "data": False}


def test_wrapping_is_idempotent():
    sess = _FakeSession()
    c = _make_client(trading_session=sess)
    ac._install_session_timeout(c._trading_client, label="trading")
    ac._install_session_timeout(c._trading_client, label="trading")
    sess.request("GET", "u")
    assert sess.calls[-1]["timeout"] == (ac.SDK_CONNECT_TIMEOUT_S, ac.SDK_READ_TIMEOUT_S)


def test_health_reports_session_timeout_state():
    """A data-only client has no TradingClient to wrap — health must say so
    rather than imply every socket is bounded."""
    sess = _FakeSession()
    c = _make_client(data_session=sess, data_only=True)
    out = asyncio.run(c.health())
    assert out["session_timeouts"] == {"trading": False, "trading_writes": False, "data": True}


# ───────────────── layers 2+3: bounded close / cancel calls ─────────────────


def _hang(*_a, **_k):
    time.sleep(30)  # far past any budget under test


@pytest.mark.asyncio
async def test_bounded_thread_call_returns_result():
    c = _make_client()
    got = await c._bounded_thread_call(
        lambda a, b=0: a + b, 1, b=2, timeout_s=1.0, label="t"
    )
    assert got == 3


@pytest.mark.asyncio
async def test_bounded_thread_call_propagates_exception():
    c = _make_client()

    def boom():
        raise ValueError("nope")

    with pytest.raises(ValueError, match="nope"):
        await c._bounded_thread_call(boom, timeout_s=1.0, label="t")


@pytest.mark.asyncio
async def test_bounded_thread_call_raises_typed_timeout_and_returns_promptly():
    c = _make_client()
    t0 = time.monotonic()
    with pytest.raises(ac.BrokerCallTimeout):
        await c._bounded_thread_call(_hang, timeout_s=0.05, label="t")
    # Returns on ITS budget, not the hung call's duration.
    assert time.monotonic() - t0 < 5.0


@pytest.mark.asyncio
async def test_bounded_call_runs_off_the_default_executor():
    """A hung broker call must not occupy a slot in the shared default
    executor — otherwise a handful of them starve every other broker call."""
    c = _make_client()
    seen: dict[str, str] = {}

    def note() -> None:
        seen["thread"] = threading.current_thread().name

    await c._bounded_thread_call(note, timeout_s=1.0, label="probe")
    assert seen["thread"].startswith("alpaca-probe")


@pytest.mark.asyncio
async def test_close_position_timeout_is_typed_and_strikes_the_breaker(monkeypatch):
    monkeypatch.setattr(ac, "CLOSE_POSITION_TIMEOUT_S", 0.05)
    c = _make_client()
    c._trading_client.close_position = _hang
    with pytest.raises(ac.BrokerCallTimeout):
        await c.close_position("SPY", qty=1)
    # A timing-out broker is a failing broker.
    assert c._cb_failures == 1


@pytest.mark.asyncio
async def test_close_all_positions_timeout_is_typed_and_strikes_the_breaker(
    monkeypatch,
):
    monkeypatch.setattr(ac, "CLOSE_ALL_POSITIONS_TIMEOUT_S", 0.05)
    c = _make_client()
    c._trading_client.close_all_positions = _hang
    with pytest.raises(ac.BrokerCallTimeout):
        await c.close_all_positions()
    assert c._cb_failures == 1


@pytest.mark.asyncio
async def test_cancel_order_timeout_is_typed_and_strikes_the_breaker(monkeypatch):
    monkeypatch.setattr(ac, "CANCEL_TIMEOUT_S", 0.05)
    c = _make_client()
    c._trading_client.cancel_order_by_id = _hang
    with pytest.raises(ac.BrokerCallTimeout):
        await c.cancel_order("abc")
    assert c._cb_failures == 1


@pytest.mark.asyncio
async def test_cancel_all_orders_timeout_is_typed_and_strikes_the_breaker(monkeypatch):
    monkeypatch.setattr(ac, "CANCEL_TIMEOUT_S", 0.05)
    c = _make_client()
    c._trading_client.cancel_orders = _hang
    with pytest.raises(ac.BrokerCallTimeout):
        await c.cancel_all_orders()
    assert c._cb_failures == 1


@pytest.mark.asyncio
async def test_broker_call_timeout_is_a_timeout_error():
    """Callers that already treat TimeoutError as 'broker unreachable' keep
    working without knowing about the new type."""
    assert issubclass(ac.BrokerCallTimeout, TimeoutError)


@pytest.mark.asyncio
async def test_peek_quote_stays_breaker_neutral_on_the_shared_helper(monkeypatch):
    """`peek_quote` now rides `_bounded_thread_call`, but it is a
    MEASUREMENT: a hung data socket may never strike the trading breaker."""
    c = _make_client()
    c._data.get_stock_latest_quote = _hang
    got = await c.peek_quote("SPY", timeout_s=0.05)
    assert got is None
    assert c._cb_failures == 0
