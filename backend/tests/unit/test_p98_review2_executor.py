"""P.98 review 2 — executor group B: C3 (a close's reference quote can never
block the exit) and C5 (only the close order's own fill is ever measured).

C3  `executor.close()` read its pre-close slippage reference with the
    broker's `get_quote`, which shares the REST circuit breaker with the
    trading half. With the data half failing, the reference read itself
    opened the breaker and the cancels + `close_position` that followed were
    refused: the row stayed OPEN past its max hold for a measurement that was
    never going to exist. The reference now comes ONLY from a breaker-neutral,
    time-bounded `peek_quote`; a missing / hung / broken peek just leaves the
    measurement NULL.

C5  The branch for a row that closed while close() was in flight measured
    the ROW's `exit_price`. A reconciler pass landing in that window writes a
    quote MID as the exit price, and a mid measured against a mid reads ~0
    bps — a fabricated measurement. Only the close order's own broker fill is
    measured now.

Nothing here changes a gate, cap or threshold.
"""
from __future__ import annotations

import asyncio
import threading
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import app.modules.executor.paper as paper_mod
import app.modules.market_data.alpaca_client as ac
from app.db.repos.slippage_repo import SlippageRepo
from app.db.repos.trades_repo import TradesRepo
from app.modules.executor.paper import PaperExecutor
from app.modules.executor.reconciler import Reconciler, adverse_slippage_bps
from app.modules.market_data.alpaca_client import (
    CB_FAILURE_THRESHOLD,
    AlpacaCircuitOpen,
)
from app.modules.market_data.demo_broker import DemoBroker
from app.modules.market_data.models import Fill, OrderRef, Quote
from app.modules.risk.sizing import OrderPlan

SYMBOLS = ("AAA", "BBB", "CCC")


# ───────────────────────────── harness ─────────────────────────────


def _plan(symbol: str) -> OrderPlan:
    return OrderPlan(
        symbol=symbol,
        side="BUY",
        qty=10,
        entry_price=100.0,
        stop_price=98.0,
        target_price=104.0,
        stop_limit_price=97.51,
        max_hold_seconds=3600,
        price_tier="MID",
        atr_stop_mult=1.5,
        atr_target_mult=3.0,
        hold_mult=1.0,
        binding_cap="fixed_fractional",
    )


def _quote(symbol: str, bid: float, ask: float, *, age_s: float = 0.0) -> Quote:
    return Quote(
        symbol=symbol,
        ts=datetime.now(UTC) - timedelta(seconds=age_s),
        bid=bid,
        ask=ask,
    )


class _Broker:
    """PAPER-shaped fake broker: unique bracket ids per submit; every call
    that matters is appended to `events`, in order."""

    def __init__(self) -> None:
        self.n = 0
        self.book = (99.95, 100.05)
        self.close_fill: float | None = None
        self.events: list[str] = []
        self.parent_by_symbol: dict[str, str] = {}

    def _book_quote(self, symbol: str) -> Quote:
        return _quote(symbol, *self.book)

    async def submit_bracket(self, req):
        self.n += 1
        pid = f"p-{self.n}"
        self.parent_by_symbol[req.symbol] = pid
        now = datetime.now(UTC)
        exit_side = "SELL" if req.side == "BUY" else "BUY"

        def leg(lid: str, order_type: str) -> OrderRef:
            return OrderRef(
                id=lid, client_order_id="", symbol=req.symbol, side=exit_side,
                qty=req.qty, status="new", submitted_at=now, order_type=order_type,
            )

        return OrderRef(
            id=pid, client_order_id=f"coid-{pid}", symbol=req.symbol,
            side=req.side, qty=req.qty, status="new", submitted_at=now,
            legs=[leg(f"{pid}-tp", "limit"), leg(f"{pid}-sl", "stop_limit")],
        )

    async def get_account(self):
        return SimpleNamespace(equity=10_000_000.0)

    async def list_positions(self):
        return []

    async def list_orders(self, **kw):
        return []

    async def get_quote(self, symbol):
        self.events.append("get_quote")
        return self._book_quote(symbol)

    async def cancel_order(self, order_id):
        self.events.append("cancel_order")

    async def close_position(self, symbol, qty=None):
        self.events.append("close_position")
        return SimpleNamespace(id=f"close-{symbol}", filled_avg_price=self.close_fill)


class _PeekBroker(_Broker):
    """A broker that offers the breaker-neutral `peek_quote`."""

    def __init__(self, peek) -> None:
        super().__init__()
        self._peek = peek

    async def peek_quote(self, symbol):
        self.events.append("peek_quote")
        return await self._peek(symbol)


async def _open(db, broker, symbols=SYMBOLS):
    """Open one BUY 10 @ intended 100.00 per symbol; the entry fills 100.10
    (the row's entry slippage is +10 bps). Events are cleared afterwards."""
    trades = TradesRepo(db)
    ex = PaperExecutor(
        alpaca=broker, trades=trades, slippage=SlippageRepo(db), mode="PAPER"
    )
    tids: list[int] = []
    for sym in symbols:
        res = await ex.submit(_plan(sym), signal_score=0.7, signal_tags=["t"])
        assert res is not None, sym
        await ex.handle_fill(
            Fill(
                order_id=res.alpaca_order_id,
                client_order_id=res.client_order_id,
                symbol=sym,
                side="BUY",
                qty=10,
                price=100.1,
                ts=datetime.now(UTC),
                leg=None,
            ),
            signal_price=None,
        )
        tids.append(res.trade_id)
    broker.events.clear()
    return ex, trades, tids


def _real_client() -> ac.AlpacaClient:
    with patch.object(ac, "_ALPACA_AVAILABLE", True), \
         patch.object(ac, "TradingClient", MagicMock()), \
         patch.object(ac, "StockHistoricalDataClient", MagicMock()):
        return ac.AlpacaClient(api_key="PKx", secret_key="s", data_only=False)


def _raw_quotes(symbol: str, bid: float = 101.9, ask: float = 102.1) -> dict:
    return {
        symbol: SimpleNamespace(
            timestamp=datetime.now(UTC),
            bid_price=bid,
            ask_price=ask,
            bid_size=3,
            ask_size=4,
        )
    }


def _raw_close_order(symbol: str, price: float) -> SimpleNamespace:
    # Explicit attributes: a MagicMock raw order would let `_map_order`
    # fabricate a filled_avg_price of 1.0.
    now = datetime.now(UTC)
    return SimpleNamespace(
        id=f"close-{symbol}", client_order_id=f"cc-{symbol}", symbol=symbol,
        side="sell", qty="10", status="filled", submitted_at=now, filled_at=now,
        filled_avg_price=str(price), filled_qty="10", legs=None, order_type="market",
    )


# ═══════════════ C3 — a failing quote feed never blocks the exit ═══════════════


class _SharedBreakerBroker(_Broker):
    """ONE breaker shared by the data half (get_quote) and the trading half
    (cancel_order / close_position), with AlpacaClient's semantics: every call
    checks the circuit first; a failed quote read notes a breaker failure and
    returns None; the breaker opens at CB_FAILURE_THRESHOLD."""

    def __init__(self, *, reset_on_success: bool, prior_failures: int) -> None:
        super().__init__()
        self.reset_on_success = reset_on_success
        self.prior_failures = prior_failures
        self.failures = 0
        self.open = False
        self.quote_feed_down = False
        self.refused: list[str] = []

    def _check(self, what: str) -> None:
        if self.open:
            self.refused.append(what)
            raise AlpacaCircuitOpen(f"{what}: circuit open")

    def _failure(self) -> None:
        self.failures += 1
        if self.failures >= CB_FAILURE_THRESHOLD:
            self.open = True

    def _success(self) -> None:
        if self.reset_on_success:
            self.failures = 0

    def arm_outage(self) -> None:
        self.quote_feed_down = True
        self.failures = self.prior_failures

    async def get_quote(self, symbol):
        self._check("get_quote")
        self.events.append("get_quote")
        if self.quote_feed_down:
            self._failure()
            return None
        self._success()
        return self._book_quote(symbol)

    async def cancel_order(self, order_id):
        self._check("cancel_order")
        self.events.append("cancel_order")
        self._success()

    async def close_position(self, symbol, qty=None):
        self._check("close_position")
        self.events.append("close_position")
        self._success()
        return SimpleNamespace(id=f"close-{symbol}", filled_avg_price=self.close_fill)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reset_on_success", "prior_failures"),
    [(True, CB_FAILURE_THRESHOLD - 1), (False, 0)],
    ids=["client-breaker", "review-probe-breaker"],
)
async def test_c3_failing_quote_feed_never_blocks_three_consecutive_closes(
    db, reset_on_success, prior_failures
):
    broker = _SharedBreakerBroker(
        reset_on_success=reset_on_success, prior_failures=prior_failures
    )
    broker.close_fill = 101.95
    ex, trades, tids = await _open(db, broker)
    broker.arm_outage()

    results = [await ex.close(tid, reason="MAX_HOLD") for tid in tids]

    assert results == [True, True, True]
    assert broker.events.count("close_position") == 3
    assert broker.refused == []
    for tid in tids:
        t = await trades.get(tid)
        assert t.status == "CLOSED"
        assert t.exit_price == pytest.approx(101.95)
        # No breaker-neutral reference exists on this broker: NULL, never a
        # number bought with the exit.
        assert t.exit_slippage_bps is None


@pytest.mark.asyncio
async def test_c3_real_alpaca_client_data_half_down_closes_all_three(db):
    """The real client: its data half raises on every quote read and the
    breaker sits one failure below opening. Every close still goes through."""
    ex, trades, tids = await _open(db, _Broker())
    c = _real_client()
    c._data.get_stock_latest_quote.side_effect = RuntimeError("data feed down")
    c._trading_client.close_position.side_effect = (
        lambda **kw: _raw_close_order(kw["symbol_or_asset_id"], 101.95)
    )
    c._cb_failures = CB_FAILURE_THRESHOLD - 1
    ex.alpaca = c

    results = [await ex.close(tid, reason="MAX_HOLD") for tid in tids]

    assert results == [True, True, True]
    assert c._trading_client.close_position.call_count == 3
    assert c._cb_open_until == 0.0
    for tid in tids:
        t = await trades.get(tid)
        assert t.status == "CLOSED"
        assert t.exit_price == pytest.approx(101.95)


@pytest.mark.asyncio
async def test_c3_peek_quote_failure_is_breaker_neutral():
    c = _real_client()
    c._cb_failures = CB_FAILURE_THRESHOLD - 1
    c._data.get_stock_latest_quote.side_effect = RuntimeError("feed down")
    for _ in range(CB_FAILURE_THRESHOLD + 1):
        assert await c.peek_quote("AAPL") is None
    assert c._cb_failures == CB_FAILURE_THRESHOLD - 1
    assert c._cb_open_until == 0.0


@pytest.mark.asyncio
async def test_c3_peek_quote_maps_a_quote_and_never_resets_the_breaker():
    c = _real_client()
    c._cb_failures = CB_FAILURE_THRESHOLD - 1
    c._data.get_stock_latest_quote.return_value = _raw_quotes("AAPL")
    q = await c.peek_quote("AAPL")
    assert isinstance(q, Quote)
    assert (q.bid, q.ask, q.bid_size, q.ask_size) == (101.9, 102.1, 3, 4)
    assert q.mid == pytest.approx(102.0)
    assert c._cb_failures == CB_FAILURE_THRESHOLD - 1


@pytest.mark.asyncio
async def test_c3_peek_quote_sends_nothing_while_the_circuit_is_open():
    c = _real_client()
    c._cb_open_until = asyncio.get_running_loop().time() + 30.0
    assert await c.peek_quote("AAPL") is None
    assert c._data.get_stock_latest_quote.call_count == 0


@pytest.mark.asyncio
async def test_c3_a_hung_peek_is_bounded_and_single_flight():
    c = _real_client()
    release = threading.Event()

    def _hang(req):
        release.wait(5.0)
        return _raw_quotes("AAPL")

    c._data.get_stock_latest_quote.side_effect = _hang
    try:
        t0 = time.monotonic()
        assert await c.peek_quote("AAPL", timeout_s=0.05) is None
        assert time.monotonic() - t0 < 1.0
        # The first read is still stuck on its socket: a second peek neither
        # queues behind it nor starts a second read.
        t1 = time.monotonic()
        assert await c.peek_quote("AAPL", timeout_s=0.05) is None
        assert time.monotonic() - t1 < 0.5
        assert c._data.get_stock_latest_quote.call_count == 1
    finally:
        release.set()


async def _hang_forever(symbol):
    await asyncio.sleep(3600)


async def _boom(symbol):
    raise RuntimeError("peek broke")


@pytest.mark.asyncio
@pytest.mark.parametrize("peek", [_hang_forever, _boom], ids=["hangs", "raises"])
async def test_c3_a_stuck_or_broken_peek_never_blocks_the_exit(db, monkeypatch, peek):
    monkeypatch.setattr(paper_mod, "CLOSE_REFERENCE_TIMEOUT_S", 0.05)
    broker = _PeekBroker(peek)
    broker.close_fill = 101.95
    ex, trades, (tid,) = await _open(db, broker, ("AAA",))

    t0 = time.monotonic()
    assert await ex.close(tid, reason="MAX_HOLD") is True
    assert time.monotonic() - t0 < 2.0
    t = await trades.get(tid)
    assert t.status == "CLOSED"
    assert t.exit_price == pytest.approx(101.95)
    assert t.exit_slippage_bps is None
    assert "get_quote" not in broker.events


@pytest.mark.asyncio
async def test_c3_healthy_close_reads_one_quote_and_never_get_quote_before_the_close(db):
    async def _fresh(symbol):
        return _quote(symbol, 101.9, 102.1)

    broker = _PeekBroker(_fresh)
    ex, trades, (tid,) = await _open(db, broker, ("AAA",))

    assert await ex.close(tid, reason="MAX_HOLD") is True
    assert broker.events.count("peek_quote") == 1
    assert broker.events.count("get_quote") == 0
    assert broker.events.index("peek_quote") < broker.events.index("close_position")
    t = await trades.get(tid)
    assert t.exit_price == pytest.approx(102.0)  # the peeked mid is the mark
    assert t.reason == "MAX_HOLD"
    assert t.exit_slippage_bps is None  # a quote mark is not a measurement


@pytest.mark.asyncio
async def test_c3_a_stale_peek_still_lets_the_exit_mark_read_a_fresh_quote(db):
    async def _stale(symbol):
        return _quote(symbol, 101.9, 102.1, age_s=600)

    broker = _PeekBroker(_stale)
    ex, trades, (tid,) = await _open(db, broker, ("AAA",))

    assert await ex.close(tid, reason="MAX_HOLD") is True
    # The P.56 / P.71 exit-mark fallback is preserved: one read, AFTER the close.
    assert broker.events.count("get_quote") == 1
    assert broker.events.index("close_position") < broker.events.index("get_quote")
    t = await trades.get(tid)
    assert t.exit_price == pytest.approx(100.0)
    assert t.reason == "MAX_HOLD"


@pytest.mark.asyncio
async def test_c3_demo_broker_peek_is_its_in_memory_quote():
    b = DemoBroker.__new__(DemoBroker)
    b._last_price = {"AAPL": 100.0}
    q = await b.peek_quote("AAPL")
    ref = await b.get_quote("AAPL")
    assert isinstance(q, Quote)
    assert (q.bid, q.ask) == (ref.bid, ref.ask)
    assert await b.peek_quote("MSFT") is None


# ═══════════ C5 — only the close order's own fill is a measurement ═══════════


class _ReconcilingBroker(_PeekBroker):
    """close_position runs a REAL reconciler pass inside the close window (its
    30 s tick landing between the send and close()'s re-read of the row) and
    returns no fill."""

    def __init__(self, peek, trades) -> None:
        super().__init__(peek)
        self.trades = trades

    async def close_position(self, symbol, qty=None):
        self.events.append("close_position")
        await Reconciler(alpaca=self, trades=self.trades).run_once()
        return SimpleNamespace(id=f"close-{symbol}", filled_avg_price=None)


@pytest.mark.asyncio
async def test_c5_reconciled_external_quote_mid_close_is_never_an_exit_measurement(db):
    async def _book(symbol):
        return _quote(symbol, 101.9, 102.1)

    broker = _ReconcilingBroker(_book, TradesRepo(db))
    ex, trades, (tid,) = await _open(db, broker, ("AAA",))
    broker.book = (101.9, 102.1)  # the reconciler's get_quote reads the same book

    assert await ex.close(tid, reason="MAX_HOLD") is True
    t = await trades.get(tid)
    assert t.status == "CLOSED"
    assert t.reason == "RECONCILED_EXTERNAL"
    assert t.exit_price == pytest.approx(102.0)
    assert t.slippage_bps == pytest.approx(10.0, abs=1e-3)
    assert t.exit_slippage_bps is None
    assert t.realized_slippage_bps_round_trip is None


class _SyncFillBroker(_PeekBroker):
    """close_position emits the flipped-side PARENT fill through handle_fill
    (the row closes as CLOSE) and returns the close order with — or without —
    the price of that fill (DemoBroker's close order carries it)."""

    def __init__(self, peek, *, carries_fill: bool) -> None:
        super().__init__(peek)
        self.carries_fill = carries_fill
        self.ex: PaperExecutor | None = None

    async def close_position(self, symbol, qty=None):
        self.events.append("close_position")
        parent = self.parent_by_symbol[symbol]
        await self.ex.handle_fill(
            Fill(
                order_id=parent,
                client_order_id=f"coid-{parent}",
                symbol=symbol,
                side="SELL",
                qty=10,
                price=101.9,
                ts=datetime.now(UTC),
                leg=None,
            ),
            signal_price=None,
        )
        return SimpleNamespace(
            id=parent, filled_avg_price=101.9 if self.carries_fill else None
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "carries_fill", [True, False], ids=["close-order-fill", "no-close-order-fill"]
)
async def test_c5_synchronous_close_measures_only_the_fill_close_holds(db, carries_fill):
    async def _book(symbol):
        return _quote(symbol, 101.9, 102.1)

    broker = _SyncFillBroker(_book, carries_fill=carries_fill)
    ex, trades, (tid,) = await _open(db, broker, ("AAA",))
    broker.ex = ex

    assert await ex.close(tid, reason="MAX_HOLD") is True
    t = await trades.get(tid)
    assert t.status == "CLOSED"
    assert t.reason == "CLOSE"
    assert t.exit_price == pytest.approx(101.9)
    if carries_fill:
        expected = adverse_slippage_bps("SELL", 102.0, 101.9)
        assert t.exit_slippage_bps == pytest.approx(expected, abs=1e-3)
        assert t.realized_slippage_bps_round_trip == pytest.approx(10.0 + expected, abs=1e-3)
    else:
        assert t.exit_slippage_bps is None
        assert t.realized_slippage_bps_round_trip is None
