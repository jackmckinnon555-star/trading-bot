"""P.62 — idempotent broker READS get ONE transient-drop retry before the
circuit counts a failure; order submission stays single-shot.

A transient `RemoteDisconnected`/`ConnectionError` on a read (get_account,
list_positions, bars, quotes) used to burn a circuit strike on the first
blip — three blips opened the 30s breaker and blacked out the reconciler /
account polls. Now a read retries once and only counts a failure if the
retry ALSO fails.
"""
from __future__ import annotations

import http.client
from unittest.mock import MagicMock, Mock, patch

import pytest

import app.modules.market_data.alpaca_client as ac


def _make_client():
    with patch.object(ac, "_ALPACA_AVAILABLE", True), \
         patch.object(ac, "TradingClient", MagicMock()), \
         patch.object(ac, "StockHistoricalDataClient", MagicMock()):
        return ac.AlpacaClient(api_key="PKx", secret_key="s", data_only=False)


# ───────────────────────── _is_transient_drop ─────────────────────────


def test_transient_detects_stdlib_connection_errors():
    assert ac._is_transient_drop(ConnectionResetError("reset"))
    assert ac._is_transient_drop(ConnectionAbortedError("aborted"))
    assert ac._is_transient_drop(TimeoutError("timed out"))
    # RemoteDisconnected subclasses ConnectionResetError.
    assert ac._is_transient_drop(http.client.RemoteDisconnected("server dropped"))


def test_transient_detects_requests_style_by_name():
    # requests/urllib3 errors are NOT stdlib ConnectionError — match by name.
    class ProtocolError(Exception):
        pass

    class ConnectionError(Exception):  # noqa: A001 — mimic requests.exceptions
        pass

    assert ac._is_transient_drop(ProtocolError("('Connection aborted.', ...)"))
    assert ac._is_transient_drop(ConnectionError("Max retries exceeded"))


def test_transient_walks_cause_chain():
    inner = ConnectionResetError("reset")
    outer = RuntimeError("wrapped")
    outer.__cause__ = inner
    assert ac._is_transient_drop(outer)


def test_non_transient_is_not_retried():
    assert not ac._is_transient_drop(ValueError("bad symbol"))
    assert not ac._is_transient_drop(KeyError("missing"))


# ───────────────────────── _read_to_thread ─────────────────────────


@pytest.mark.asyncio
async def test_read_retries_once_on_transient_then_succeeds():
    c = _make_client()
    fn = Mock(side_effect=[ConnectionResetError("blip"), "OK"])
    result = await c._read_to_thread(fn, label="t")
    assert result == "OK"
    assert fn.call_count == 2
    assert c._cb_failures == 0  # the transient blip did NOT count


@pytest.mark.asyncio
async def test_read_does_not_retry_non_transient():
    c = _make_client()
    fn = Mock(side_effect=ValueError("nope"))
    with pytest.raises(ValueError):
        await c._read_to_thread(fn, label="t")
    assert fn.call_count == 1          # no retry
    assert c._cb_failures == 1         # counted once


@pytest.mark.asyncio
async def test_read_counts_failure_when_retry_also_fails():
    c = _make_client()
    fn = Mock(side_effect=[ConnectionResetError("a"), ConnectionResetError("b")])
    with pytest.raises(ConnectionResetError):
        await c._read_to_thread(fn, label="t")
    assert fn.call_count == 2
    assert c._cb_failures == 1         # only the final failure counts


@pytest.mark.asyncio
async def test_list_positions_survives_one_transient_drop():
    c = _make_client()
    c._trading.get_all_positions = Mock(side_effect=[ConnectionResetError("x"), []])
    out = await c.list_positions()
    assert out == []
    assert c._cb_failures == 0


@pytest.mark.asyncio
async def test_submit_bracket_is_not_wrapped_in_retry():
    # Guard: order submission must never use _read_to_thread (duplicate-order
    # risk). Verified structurally — submit_bracket doesn't reference it.
    import inspect

    src = inspect.getsource(ac.AlpacaClient.submit_bracket)
    assert "_read_to_thread" not in src
