"""P.100 review — a write whose answer was lost is UNKNOWN, never "failed".

The adversarial review of p50.1 found that P0.1's core promise — a
timed-out close is never re-sent — only held for the rare case where our
own `wait_for` deadline expired. In practice the 15s socket read timeout
fires first, and it surfaces as a requests `ReadTimeout`: an OSError, not a
TimeoutError. It slid past every `except BrokerCallTimeout` into the
"refused, retry it" branches:

  * C00 — the kill switch cancelled every order on the symbol (manual ones
    included) and re-sent `close_position`; on a real account next to the
    operator's own shares, that sells shares the bot does not own.
  * C01 — `PaperExecutor.close` (max-hold, manual close) re-sent immediately,
    and the max-hold sweep would have kept re-sending every tick.
  * C21 — a slow LIVE submit was recorded as failed while the order could be
    live at the broker: no counters booked, no row, nothing blocking a second
    entry on the same symbol.
  * C22 — alpaca-py's own 429/504 retry loop ran inside the abandoned worker
    thread and could re-POST a close we had already reported as timed out.
"""
from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import requests
import urllib3

import app.modules.market_data.alpaca_client as ac
from app.modules.executor.kill_switch import KillSwitch
from app.modules.executor.paper import PaperExecutor
from app.modules.market_data.alpaca_client import (
    BrokerCallTimeout,
    BrokerSubmitAmbiguous,
    _mutation_outcome_unknown,
)
from tests.unit._live_executor_harness import (
    FakeEngineState,
    live_executor,
    live_plan,
    live_submit,
)


class _Status(Exception):
    def __init__(self, code: int, msg: str = "") -> None:
        super().__init__(msg or f"status {code}")
        self.status_code = code


# ───────────────────────── the classifier ─────────────────────────


def test_a_read_timeout_is_outcome_unknown():
    assert _mutation_outcome_unknown(requests.exceptions.ReadTimeout("Read timed out."))


def test_a_urllib3_read_timeout_is_outcome_unknown():
    assert _mutation_outcome_unknown(
        urllib3.exceptions.ReadTimeoutError(None, "/v2/positions", "Read timed out.")
    )


def test_a_connect_timeout_never_left_the_machine():
    assert not _mutation_outcome_unknown(
        requests.exceptions.ConnectTimeout("Connection to api timed out. (connect timeout=5)")
    )


def test_a_dns_failure_never_left_the_machine():
    """The operator's box intermittently fails DNS to Alpaca — that must stay
    a plain, retryable failure, not freeze every close."""
    err = requests.exceptions.ConnectionError(
        "HTTPSConnectionPool: Max retries exceeded (Caused by NameResolutionError("
        "Failed to resolve 'paper-api.alpaca.markets' ([Errno 11001] getaddrinfo failed)))"
    )
    assert not _mutation_outcome_unknown(err)


def test_a_dropped_response_is_outcome_unknown():
    err = requests.exceptions.ConnectionError(
        "('Connection aborted.', RemoteDisconnected('Remote end closed connection without response'))"
    )
    assert _mutation_outcome_unknown(err)


def test_any_5xx_is_outcome_unknown():
    """P.100 verification V01 — a 500/502/503 can follow an upstream that
    already processed the write."""
    for code in (500, 502, 503):
        assert _mutation_outcome_unknown(_Status(code, "upstream error"))


def test_a_tls_error_after_send_is_outcome_unknown_but_our_breaker_is_not():
    assert _mutation_outcome_unknown(requests.exceptions.SSLError("EOF occurred in violation of protocol"))
    assert _mutation_outcome_unknown(requests.exceptions.ConnectionError("broken pipe"))
    from app.modules.market_data.alpaca_client import AlpacaCircuitOpen

    assert not _mutation_outcome_unknown(AlpacaCircuitOpen("Alpaca REST circuit open (3 failures)"))
    assert not _mutation_outcome_unknown(ValueError("qty must be positive"))


def test_a_gateway_timeout_is_outcome_unknown_but_a_refusal_is_not():
    assert _mutation_outcome_unknown(_Status(504, "gateway timeout"))
    assert not _mutation_outcome_unknown(_Status(422, "insufficient qty"))
    assert not _mutation_outcome_unknown(_Status(403, "forbidden"))


def test_a_wrapped_timeout_is_found_down_the_chain():
    try:
        try:
            raise requests.exceptions.ReadTimeout("Read timed out.")
        except requests.exceptions.ReadTimeout as inner:
            raise RuntimeError("SDK wrapper") from inner
    except RuntimeError as outer:
        assert _mutation_outcome_unknown(outer)


def test_broker_call_timeout_is_always_unknown():
    assert _mutation_outcome_unknown(BrokerCallTimeout("x"))


# ─────────────────── the bounded call converts writes ───────────────────


def _client():
    trading = MagicMock()
    del trading._session
    data = MagicMock()
    del data._session
    with patch.object(ac, "_ALPACA_AVAILABLE", True), \
         patch.object(ac, "TradingClient", MagicMock(return_value=trading)), \
         patch.object(ac, "StockHistoricalDataClient", MagicMock(return_value=data)):
        return ac.AlpacaClient(api_key="PKx", secret_key="s")


@pytest.mark.asyncio
async def test_a_mutating_call_turns_a_read_timeout_into_broker_call_timeout():
    c = _client()

    def _boom():
        raise requests.exceptions.ReadTimeout("Read timed out.")

    with pytest.raises(BrokerCallTimeout):
        await c._bounded_thread_call(_boom, timeout_s=5.0, label="t", mutating=True)


@pytest.mark.asyncio
async def test_a_read_keeps_its_real_exception():
    c = _client()

    def _boom():
        raise requests.exceptions.ReadTimeout("Read timed out.")

    with pytest.raises(requests.exceptions.ReadTimeout):
        await c._bounded_thread_call(_boom, timeout_s=5.0, label="t")


@pytest.mark.asyncio
async def test_a_refused_write_is_still_a_plain_failure():
    c = _client()

    def _refuse():
        raise _Status(422, "insufficient qty available")

    with pytest.raises(_Status):
        await c._bounded_thread_call(_refuse, timeout_s=5.0, label="t", mutating=True)


@pytest.mark.asyncio
async def test_close_position_read_timeout_raises_broker_call_timeout_and_strikes_breaker():
    c = _client()
    c._trading_mutations_client.close_position.side_effect = (
        requests.exceptions.ReadTimeout("Read timed out.")
    )
    before = c._cb_failures
    with pytest.raises(BrokerCallTimeout):
        await c.close_position("SPY", qty=10)
    assert c._cb_failures == before + 1


# ───────────────── C00 end to end: the kill switch never re-sends ─────────────────


class _TimingOutBroker:
    """A broker whose close SENDS and then loses the answer — the real shape
    (a requests ReadTimeout) converted by the real AlpacaClient rules."""

    def __init__(self) -> None:
        self.close_calls = 0
        self.listed = 0
        self.cancelled: list[str] = []
        self._client = _client()
        self._client._trading_mutations_client.close_position.side_effect = (
            requests.exceptions.ReadTimeout("Read timed out.")
        )

    async def close_position(self, symbol, qty=None):
        self.close_calls += 1
        return await self._client.close_position(symbol, qty=qty)

    async def list_orders(self, *, status="all", limit=100):
        self.listed += 1
        return [SimpleNamespace(id="manual-1", symbol="SPY", client_order_id="operator-manual")]

    async def cancel_order(self, oid):
        self.cancelled.append(str(oid))

    async def get_order(self, oid, *, nested=False):
        return SimpleNamespace(status="filled", filled_qty=10)

    async def list_positions(self):
        return []


class _Repo:
    def __init__(self, rows):
        self._rows = rows

    async def list_open(self, **kwargs):
        return list(self._rows)


@pytest.mark.asyncio
async def test_kill_switch_counts_a_read_timeout_and_never_resends_or_cancels_manual_orders():
    broker = _TimingOutBroker()
    ks = KillSwitch(
        alpaca=broker,  # type: ignore[arg-type]
        trades_repo=_Repo([SimpleNamespace(symbol="SPY", qty=10)]),
        mode="LIVE",
    )
    ks._verify_delay_s = 0.0
    result = await ks.engage(reason="TEST")
    assert broker.close_calls == 1, "a timed-out close was re-sent"
    assert "manual-1" not in broker.cancelled, "the operator's manual order was cancelled"
    assert result["timeouts"] == 1
    # `complete` is derived by the API from `unverified`; the timed-out row must be in it.
    assert (result["unverified"] or 0) >= 1


# ───────────────── C22: SDK retry off on writes, late closes recorded ─────────────────


def test_sdk_retry_is_disabled_on_the_write_client_only():
    c = _client()
    assert c._trading_mutations_client._retry == 0
    assert c._sdk_retry_disabled_on_writes is True


def test_disable_sdk_retry_degrades_when_the_attribute_is_gone():
    assert ac.AlpacaClient._disable_sdk_retry(SimpleNamespace()) is False
    assert ac.AlpacaClient._disable_sdk_retry(None) is False


def test_the_write_client_falls_back_to_the_trading_client_for_test_doubles():
    c = ac.AlpacaClient.__new__(ac.AlpacaClient)
    c._trading_client = object()
    assert c._trading_mut is c._trading_client


@pytest.mark.asyncio
async def test_a_close_that_lands_after_the_deadline_is_still_recorded():
    c = _client()

    def _slow_close(**kwargs):
        time.sleep(0.4)
        return SimpleNamespace(id="late-close-1", symbol="SPY")

    with pytest.raises(BrokerCallTimeout):
        await c._bounded_thread_call(
            _slow_close,
            timeout_s=0.05,
            label="close_position",
            mutating=True,
            on_late_result=lambda r: c._record_late_close(r, label="close_position"),
        )
    for _ in range(40):
        if "late-close-1" in c._liquidation_order_id_set:
            break
        await asyncio.sleep(0.05)
    assert "late-close-1" in c._liquidation_order_id_set


@pytest.mark.asyncio
async def test_an_on_time_close_does_not_log_a_late_landing():
    c = _client()
    delivered: list = []
    out = await c._bounded_thread_call(
        lambda: SimpleNamespace(id="on-time"),
        timeout_s=5.0,
        label="close_position",
        mutating=True,
        on_late_result=delivered.append,
    )
    await asyncio.sleep(0.05)
    assert out.id == "on-time"
    assert delivered == []


# ───────────────── C21: a submit whose answer was lost ─────────────────


def _bracket_req():
    from app.modules.market_data.models import BracketRequest

    return BracketRequest(
        symbol="AAPL", side="BUY", qty=5, entry_type="market", limit_price=None,
        take_profit_price=120.0, stop_price=90.0, stop_limit_price=None,
        tif="day", client_order_id="tra-test-coid-1",
    )


def _raw_order(oid="ord-9"):
    return SimpleNamespace(
        id=oid, client_order_id="tra-test-coid-1", symbol="AAPL", side="buy",
        qty="5", status="accepted", submitted_at=datetime.now(UTC),
        filled_at=None, filled_avg_price=None, filled_qty=None, legs=[],
    )


@pytest.mark.asyncio
async def test_a_timed_out_submit_the_broker_accepted_resolves_to_the_order():
    c = _client()
    c._trading_mutations_client.submit_order.side_effect = requests.exceptions.ReadTimeout("x")
    c._trading_client.get_order_by_client_id.return_value = _raw_order()
    ref = await c.submit_bracket(_bracket_req())
    assert ref.id == "ord-9"
    assert c._trading_mutations_client.submit_order.call_count == 1


@pytest.mark.asyncio
async def test_a_timed_out_submit_not_found_twice_is_still_ambiguous(monkeypatch):
    """P.100 verification V00 (deliberate update) — a 404 after a read
    timeout is not proof the order never landed: a slow write can create it
    after the lookups. It is booked as ambiguous, never as a plain failure."""
    c = _client()
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    c._trading_mutations_client.submit_order.side_effect = requests.exceptions.ReadTimeout("x")
    c._trading_client.get_order_by_client_id.side_effect = _Status(404, "order not found")
    with pytest.raises(BrokerSubmitAmbiguous):
        await c.submit_bracket(_bracket_req())
    assert c._trading_client.get_order_by_client_id.call_count == 2
    assert c._trading_mutations_client.submit_order.call_count == 1


@pytest.mark.asyncio
async def test_a_timed_out_submit_that_cannot_be_looked_up_is_ambiguous():
    c = _client()
    c._trading_mutations_client.submit_order.side_effect = requests.exceptions.ReadTimeout("x")
    c._trading_client.get_order_by_client_id.side_effect = requests.exceptions.ReadTimeout("y")
    with pytest.raises(BrokerSubmitAmbiguous) as ei:
        await c.submit_bracket(_bracket_req())
    assert ei.value.client_order_id == "tra-test-coid-1"
    assert c._trading_mutations_client.submit_order.call_count == 1


@pytest.mark.asyncio
async def test_a_refused_submit_is_not_looked_up():
    c = _client()
    c._trading_mutations_client.submit_order.side_effect = _Status(422, "bad request")
    with pytest.raises(_Status):
        await c.submit_bracket(_bracket_req())
    assert c._trading_client.get_order_by_client_id.call_count == 0


@pytest.mark.asyncio
async def test_executor_books_an_ambiguous_live_submit_and_blocks_the_symbol():
    audit = SimpleNamespace(record=AsyncMock())
    es = FakeEngineState()
    amb = BrokerSubmitAmbiguous("x", client_order_id="c1", symbol="AAPL", qty=100)
    ex = live_executor(
        engine_state_repo=es,
        audit_logger=audit,
        submit_bracket=AsyncMock(side_effect=amb),
    )
    trades_before = ex._live_trades_today
    out = await live_submit(ex, live_plan(symbol="AAPL"))
    assert out is None
    assert ex.last_block_reasons == ["broker_submit_ambiguous"]
    assert "AAPL" in ex.untracked_symbols()
    assert ex._live_trades_today == trades_before + 1
    assert ex._live_risk_today > 0
    actions = [c.kwargs.get("action") for c in audit.record.await_args_list]
    assert "LIVE_SUBMIT_OUTCOME_UNKNOWN" in actions


def test_the_new_outcome_unknown_audits_are_critical():
    from app.api.health import is_critical_audit_action

    assert is_critical_audit_action("LIVE_SUBMIT_OUTCOME_UNKNOWN")
    assert is_critical_audit_action("TRADE_CLOSE_OUTCOME_UNKNOWN")


# ───────────────── C01: executor.close never re-sends a timed-out close ─────────────────


class _CloseBroker:
    def __init__(self, *, first_error, orders=(), positions=()):
        self.close_calls = 0
        self._first_error = first_error
        self.orders = list(orders)
        self.list_calls = 0
        # P.101 review 6 (deliberate update) — a close found only by symbol,
        # side and qty closes the row only when the position shows the
        # row's shares gone. This account holds none (the close landed).
        self.positions = list(positions)

    async def list_positions(self):
        return list(self.positions)

    async def close_position(self, symbol, qty=None):
        self.close_calls += 1
        if self.close_calls == 1 and self._first_error is not None:
            raise self._first_error
        return SimpleNamespace(id=f"close-{self.close_calls}", filled_avg_price=None, status="accepted")

    async def list_orders(self, *, status="all", limit=100, after=None):
        self.list_calls += 1
        return list(self.orders)


def _close_executor(broker, *, mode="PAPER"):
    row = SimpleNamespace(
        id=7, symbol="SPY", side="BUY", qty=10, status="OPEN", sm_state="ENTERED",
        alpaca_order_id="", entry_price=500.0,
    )
    trades = MagicMock()
    trades.get = AsyncMock(return_value=row)
    trades.update_fields = AsyncMock()
    # P.101 review 5 (deliberate update) — since P.102 close() writes the row
    # through `close_if_open`; the bare MagicMock made every accepted close
    # here a failed row write, which now (correctly) keeps its guard.
    trades.close_if_open = AsyncMock(return_value=True)
    ex = PaperExecutor(
        alpaca=broker, trades=trades, slippage=MagicMock(), mode=mode,
        audit_logger=SimpleNamespace(record=AsyncMock()),
    )
    return ex, row


@pytest.mark.asyncio
async def test_a_timed_out_close_is_sent_exactly_once():
    broker = _CloseBroker(first_error=BrokerCallTimeout("close_position outcome unknown"))
    ex, _ = _close_executor(broker)
    assert await ex.close(7, reason="MAX_HOLD") is False
    assert broker.close_calls == 1
    assert 7 in ex._close_unverified


@pytest.mark.asyncio
async def test_the_max_hold_sweep_does_not_resend_during_the_holdoff():
    broker = _CloseBroker(first_error=BrokerCallTimeout("x"))
    ex, _ = _close_executor(broker)
    await ex.close(7)
    for _ in range(3):
        assert await ex.close(7) is False
    assert broker.close_calls == 1
    assert broker.list_calls == 0


@pytest.mark.asyncio
async def test_a_working_close_at_the_broker_blocks_a_resend():
    broker = _CloseBroker(
        first_error=BrokerCallTimeout("x"),
        orders=[SimpleNamespace(id="c-1", symbol="SPY", side="SELL", qty=10, status="new",
                                filled_qty=0, filled_avg_price=None)],
    )
    ex, _ = _close_executor(broker)
    await ex.close(7)
    ex._close_unverified[7] = datetime.now(UTC) - timedelta(seconds=ex.CLOSE_UNVERIFIED_HOLDOFF_S + 5)
    assert await ex.close(7) is False
    assert broker.close_calls == 1
    assert broker.list_calls == 1


@pytest.mark.asyncio
async def test_a_filled_close_at_the_broker_closes_the_row_from_its_fill():
    """P.100 verification V02 (deliberate update) — a FILLED match used to
    refuse forever. When other shares keep the symbol's position alive the
    reconciler cannot close the row, so it held a LIVE slot indefinitely. The
    row is now closed from that order's own fill, and nothing is re-sent."""
    broker = _CloseBroker(
        first_error=BrokerCallTimeout("x"),
        orders=[SimpleNamespace(id="c-1", symbol="SPY", side="SELL", qty=10, status="filled",
                                filled_qty=10, filled_avg_price=505.0)],
    )
    ex, _ = _close_executor(broker)
    await ex.close(7)
    ex._close_unverified[7] = datetime.now(UTC) - timedelta(seconds=ex.CLOSE_UNVERIFIED_HOLDOFF_S + 5)
    assert await ex.close(7) is True
    assert broker.close_calls == 1
    # P.101 review 6 (deliberate update) — the recovered close is written
    # through the conditional close_if_open.
    fields = ex.trades.close_if_open.await_args.kwargs
    assert fields["status"] == "CLOSED" and fields["exit_price"] == 505.0
    assert fields["pnl"] == 50.0 and fields["reason"] == "CLOSE_OUTCOME_RECOVERED"
    assert 7 not in ex._close_unverified


@pytest.mark.asyncio
async def test_no_close_at_the_broker_after_the_holdoff_allows_one_resend():
    broker = _CloseBroker(
        first_error=BrokerCallTimeout("x"),
        orders=[
            SimpleNamespace(id="other", symbol="QQQ", side="SELL", qty=10, status="filled"),
            SimpleNamespace(id="dead", symbol="SPY", side="SELL", qty=10, status="canceled"),
            SimpleNamespace(id="diffqty", symbol="SPY", side="SELL", qty=3, status="filled"),
        ],
    )
    ex, _ = _close_executor(broker)
    await ex.close(7)
    ex._close_unverified[7] = datetime.now(UTC) - timedelta(seconds=ex.CLOSE_UNVERIFIED_HOLDOFF_S + 5)
    await ex.close(7)
    assert broker.close_calls == 2
    assert 7 not in ex._close_unverified


@pytest.mark.asyncio
async def test_an_unreadable_order_list_keeps_refusing():
    broker = _CloseBroker(first_error=BrokerCallTimeout("x"))

    async def _fail(**kw):
        raise RuntimeError("broker down")

    broker.list_orders = _fail  # type: ignore[assignment]
    ex, _ = _close_executor(broker)
    await ex.close(7)
    ex._close_unverified[7] = datetime.now(UTC) - timedelta(seconds=ex.CLOSE_UNVERIFIED_HOLDOFF_S + 5)
    assert await ex.close(7) is False
    assert broker.close_calls == 1


@pytest.mark.asyncio
async def test_a_refused_close_still_gets_its_one_retry():
    """The retry exists for a close the broker REFUSED — keep it."""
    broker = _CloseBroker(first_error=_Status(422, "some refusal"))
    ex, _ = _close_executor(broker)
    await ex.close(7)
    assert broker.close_calls == 2
    assert 7 not in ex._close_unverified
