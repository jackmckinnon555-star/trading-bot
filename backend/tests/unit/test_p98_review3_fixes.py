"""P.98 review 3 — fixes for the third review's confirmed findings.

Executor / broker (review of the sizing + close path):
  * A cancel the broker refused because of the ORDER's own state (already
    filled / gone — HTTP 422 / 404) no longer counts against the shared
    circuit breaker. `close()` cancels every order a trade owns, including its
    FILLED entry parent, so one failed close used to ratchet the breaker open
    on its own retries and every later close_position was refused.
  * A peek stuck past PEEK_QUOTE_ABANDON_S no longer disables peeks for the
    life of the process.
  * `close()` reads the close order's REAL fill back for a short bounded
    window instead of always marking the exit from the pre-close quote, so
    exit slippage is measured on PAPER/LIVE closes when the broker reports it.
  * The tick's open-positions map never lets another source's row hide this
    book's own row on the same symbol.

Regime (review of regime / holds / reports):
  * A reading taken just before the open is held to the SESSION freshness
    window once the session starts (it kept a label current for 90 minutes).
  * The loop wakes at the open instead of sleeping through it.
  * A refresh failure after the commit can no longer leave a duplicate open
    row.

Nothing here moves a gate, a cap or a threshold.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

import app.modules.executor.paper as paper_mod
import app.modules.market_data.alpaca_client as ac
from app.db.models import RegimeHistoryModel
from app.db.repos.slippage_repo import SlippageRepo
from app.db.repos.trades_repo import TradesRepo
from app.modules.executor.paper import PaperExecutor
from app.modules.executor.reconciler import adverse_slippage_bps
from app.modules.market_data.alpaca_client import CB_FAILURE_THRESHOLD
from app.modules.market_data.models import Fill, OrderRef, Quote
from app.modules.regime import loop as loop_mod
from app.modules.regime.detector import RegimeInputs, RegimeReading
from app.modules.regime.history import RegimeHistory
from app.modules.risk.sizing import OrderPlan
from app.modules.strategies.orchestrator import StrategyOrchestrator

ET = ZoneInfo("America/New_York")


# ───────────────────────────── harness ─────────────────────────────


def _plan(symbol: str = "AAA") -> OrderPlan:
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


def _quote(symbol: str, bid: float, ask: float) -> Quote:
    return Quote(symbol=symbol, ts=datetime.now(UTC), bid=bid, ask=ask)


def _order_ref(
    oid: str,
    status: str,
    price: float | None = None,
    *,
    filled_qty: int | None = None,
) -> OrderRef:
    return OrderRef(
        id=oid,
        client_order_id="",
        symbol="AAA",
        side="SELL",
        qty=10,
        status=status,
        submitted_at=datetime.now(UTC),
        filled_avg_price=price,
        filled_qty=filled_qty if filled_qty is not None else (10 if status == "filled" else 0),
    )


class _Broker:
    """PAPER-shaped fake broker (unique bracket ids per submit)."""

    def __init__(self) -> None:
        self.n = 0
        self.book = (99.95, 100.05)
        self.close_fill: float | None = None
        self.events: list[str] = []

    async def submit_bracket(self, req):
        self.n += 1
        pid = f"p-{self.n}"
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
        return _quote(symbol, *self.book)

    async def peek_quote(self, symbol):
        self.events.append("peek_quote")
        return _quote(symbol, *self.book)

    async def cancel_order(self, order_id):
        self.events.append("cancel_order")

    async def close_position(self, symbol, qty=None):
        self.events.append("close_position")
        return SimpleNamespace(id=f"close-{symbol}", filled_avg_price=self.close_fill)


class _PollBroker(_Broker):
    """A real-venue broker whose close order comes back ACCEPTED (no fill
    price) and whose `get_order` replays the given responses."""

    venue = "paper"

    def __init__(self, responses) -> None:
        super().__init__()
        self.responses = list(responses)
        self.get_calls: list[str] = []

    async def get_order(self, order_id, *, nested=False):
        if nested:
            # P.101 review 5 (deliberate update) — close() first reads the
            # entry order's bracket legs; these were cancelled and sold
            # nothing. Only close-order reads are recorded below.
            return OrderRef(
                id=order_id, client_order_id="", symbol="AAA", side="BUY",
                qty=10, status="filled", submitted_at=datetime.now(UTC),
                filled_qty=10, legs=[],
            )
        self.get_calls.append(order_id)
        r = self.responses.pop(0) if self.responses else _order_ref(order_id, "accepted")
        if isinstance(r, BaseException):
            raise r
        return r


async def _open(db, broker, symbol: str = "AAA"):
    """Open BUY 10 @ intended 100.00; the entry fills 100.10 (+10 bps)."""
    trades = TradesRepo(db)
    ex = PaperExecutor(
        alpaca=broker, trades=trades, slippage=SlippageRepo(db), mode="PAPER"
    )
    res = await ex.submit(_plan(symbol), signal_score=0.7, signal_tags=["t"])
    assert res is not None
    await ex.handle_fill(
        Fill(
            order_id=res.alpaca_order_id,
            client_order_id=res.client_order_id,
            symbol=symbol,
            side="BUY",
            qty=10,
            price=100.1,
            ts=datetime.now(UTC),
            leg=None,
        ),
        signal_price=None,
    )
    broker.events.clear()
    return ex, trades, res.trade_id


def _real_client() -> ac.AlpacaClient:
    with patch.object(ac, "_ALPACA_AVAILABLE", True), \
         patch.object(ac, "TradingClient", MagicMock()), \
         patch.object(ac, "StockHistoricalDataClient", MagicMock()):
        return ac.AlpacaClient(api_key="PKx", secret_key="s", data_only=False)


def _api_error(status: int, message: str):
    from alpaca.common.exceptions import APIError

    return APIError(
        json.dumps({"code": 42210000, "message": message}),
        http_error=SimpleNamespace(
            response=SimpleNamespace(status_code=status), request=None
        ),
    )


def _raw_close_order(symbol: str, price: float) -> SimpleNamespace:
    now = datetime.now(UTC)
    return SimpleNamespace(
        id=f"close-{symbol}", client_order_id=f"cc-{symbol}", symbol=symbol,
        side="sell", qty="10", status="filled", submitted_at=now, filled_at=now,
        filled_avg_price=str(price), filled_qty="10", legs=None, order_type="market",
    )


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


# ═══════════ a refused cancel of a FILLED order is not a broker outage ═══════════


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [422, 404])
async def test_a_cancel_refused_for_the_orders_own_state_is_breaker_neutral(status):
    c = _real_client()
    c._cb_failures = CB_FAILURE_THRESHOLD - 1
    c._trading_client.cancel_order_by_id.side_effect = _api_error(
        status, "order is not cancelable"
    )
    for _ in range(CB_FAILURE_THRESHOLD + 1):
        with pytest.raises(Exception):
            await c.cancel_order("filled-parent")
    assert c._cb_failures == CB_FAILURE_THRESHOLD - 1
    assert c._cb_open_until == 0.0


@pytest.mark.asyncio
async def test_a_cancel_the_broker_failed_on_still_counts():
    c = _real_client()
    c._trading_client.cancel_order_by_id.side_effect = _api_error(500, "internal error")
    with pytest.raises(Exception):
        await c.cancel_order("x")
    assert c._cb_failures == 1


@pytest.mark.asyncio
async def test_a_failed_close_is_not_refused_on_retry_by_its_own_cancels(db):
    """The finding end to end: every cancel is refused (the entry parent is
    FILLED; the legs were already released by the first attempt) and the
    first close attempt fails twice. Before, the three refused cancels alone
    opened the breaker and the retry's close_position was refused — every
    tick, for good. Now the retry goes through."""
    ex, trades, tid = await _open(db, _Broker())
    c = _real_client()
    c._data.get_stock_latest_quote.side_effect = RuntimeError("no quote")
    c._trading_client.cancel_order_by_id.side_effect = _api_error(
        422, "order is not cancelable"
    )
    c._trading_client.close_position.side_effect = [
        RuntimeError("insufficient qty available"),
        RuntimeError("insufficient qty available"),
        _raw_close_order("AAA", 101.95),
    ]
    ex.alpaca = c

    assert await ex.close(tid, reason="MAX_HOLD") is False
    assert c._cb_open_until == 0.0
    assert await ex.close(tid, reason="MAX_HOLD") is True

    t = await trades.get(tid)
    assert t.status == "CLOSED"
    assert t.exit_price == pytest.approx(101.95)
    assert c._trading_client.close_position.call_count == 3


# ═══════════════ a peek stuck forever no longer disables peeks ═══════════════


@pytest.mark.asyncio
async def test_a_peek_stuck_past_the_abandon_window_no_longer_disables_peeks():
    c = _real_client()
    loop = asyncio.get_running_loop()
    c._data.get_stock_latest_quote.return_value = _raw_quotes("AAPL")

    c._peek_future = concurrent.futures.Future()  # a read that never returns
    c._peek_started_at = loop.time() - 5.0
    assert await c.peek_quote("AAPL") is None  # still single-flight
    assert c._data.get_stock_latest_quote.call_count == 0

    c._peek_started_at = loop.time() - ac.PEEK_QUOTE_ABANDON_S - 1.0
    q = await c.peek_quote("AAPL")
    assert isinstance(q, Quote)
    assert q.mid == pytest.approx(102.0)


# ═══════════ the close order's real fill is read back and measured ═══════════


@pytest.mark.asyncio
async def test_close_reads_back_the_close_orders_real_fill(db, monkeypatch):
    monkeypatch.setattr(paper_mod, "CLOSE_FILL_POLL_DELAY_S", 0.0)
    broker = _PollBroker(
        [_order_ref("close-AAA", "new"), _order_ref("close-AAA", "filled", 101.9)]
    )
    ex, trades, tid = await _open(db, broker)
    broker.book = (101.9, 102.1)

    assert await ex.close(tid, reason="MAX_HOLD") is True

    t = await trades.get(tid)
    assert t.status == "CLOSED"
    assert t.reason == "MAX_HOLD"
    assert t.exit_price == pytest.approx(101.9)
    expected = adverse_slippage_bps("SELL", 102.0, 101.9)
    assert t.exit_slippage_bps == pytest.approx(expected, abs=1e-3)
    assert t.realized_slippage_bps_round_trip == pytest.approx(10.0 + expected, abs=1e-3)
    assert broker.get_calls == ["close-AAA", "close-AAA"]


@pytest.mark.asyncio
async def test_a_close_never_reported_filled_keeps_the_quote_mark_and_no_measurement(
    db, monkeypatch
):
    monkeypatch.setattr(paper_mod, "CLOSE_FILL_POLL_DELAY_S", 0.0)
    broker = _PollBroker(
        [_order_ref("close-AAA", "accepted")] * paper_mod.CLOSE_FILL_POLL_ATTEMPTS
    )
    ex, trades, tid = await _open(db, broker)
    broker.book = (101.9, 102.1)

    assert await ex.close(tid, reason="MAX_HOLD") is True

    t = await trades.get(tid)
    assert t.status == "CLOSED"
    assert t.exit_price == pytest.approx(102.0)  # the peeked mid, as before
    assert t.exit_slippage_bps is None
    assert len(broker.get_calls) == paper_mod.CLOSE_FILL_POLL_ATTEMPTS


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["raises", "partial", "canceled"])
async def test_an_unreadable_partial_or_cancelled_close_order_is_never_a_measurement(
    db, monkeypatch, case
):
    monkeypatch.setattr(paper_mod, "CLOSE_FILL_POLL_DELAY_S", 0.0)
    response = {
        "raises": RuntimeError("broker down"),
        "partial": _order_ref("close-AAA", "filled", 101.9, filled_qty=4),
        "canceled": _order_ref("close-AAA", "canceled"),
    }[case]
    broker = _PollBroker([response])
    ex, trades, tid = await _open(db, broker)
    broker.book = (101.9, 102.1)

    assert await ex.close(tid, reason="MAX_HOLD") is True

    t = await trades.get(tid)
    assert t.status == "CLOSED"
    assert t.exit_price == pytest.approx(102.0)
    assert t.exit_slippage_bps is None
    assert len(broker.get_calls) == 1


@pytest.mark.asyncio
async def test_a_broker_without_a_real_alpaca_venue_is_never_polled(db):
    class _NoVenue(_PollBroker):
        venue = None

    broker = _NoVenue([_order_ref("close-AAA", "filled", 101.9)])
    ex, trades, tid = await _open(db, broker)
    broker.book = (101.9, 102.1)

    assert await ex.close(tid, reason="MAX_HOLD") is True

    t = await trades.get(tid)
    assert broker.get_calls == []
    assert t.exit_price == pytest.approx(102.0)


# ═══════════ another source's row never hides this book's own row ═══════════


def test_the_own_row_is_never_hidden_by_another_sources_row():
    own = SimpleNamespace(symbol="SPY", source="PAPER", qty=50, entry_price=500.0)
    foreign = SimpleNamespace(symbol="SPY", source="RECONCILED", qty=65, entry_price=500.0)
    for rows in ([own, foreign], [foreign, own]):
        idx = StrategyOrchestrator._index_open_rows(rows, "PAPER")
        assert idx["SPY"] is own
    # With no own row the behaviour is unchanged: the row read is kept.
    assert StrategyOrchestrator._index_open_rows([foreign], "PAPER")["SPY"] is foreign


# ═══════════════════════════════ regime ═══════════════════════════════


class _Clock:
    def __init__(self, t: datetime) -> None:
        self.t = t

    def __call__(self) -> datetime:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t = self.t + timedelta(seconds=seconds)


def _reading(label: str) -> RegimeReading:
    return RegimeReading(
        regime=label,
        score=0.0,
        inputs=RegimeInputs(vix=15.0, spy_pct=0.01, breadth_pct=0.6, dispersion=0.005),
        reason="test",
    )


async def _rows(db) -> list[tuple]:
    async with db.session() as s:
        r = await s.execute(
            select(RegimeHistoryModel.regime, RegimeHistoryModel.ended_at).order_by(
                RegimeHistoryModel.id
            )
        )
        return [tuple(x) for x in r.all()]


@pytest.mark.asyncio
async def test_a_pre_open_reading_is_held_to_the_session_window_after_the_open(db):
    """A reading at 09:29:59 ET was stamped with the off-hours window
    (3 x 1800 s) and stayed current until ~11:00. From the open the RTH
    window (3 x 300 s) applies: current at 09:43:59, gone by 09:45:01."""
    t0 = datetime(2026, 9, 9, 9, 29, 59, tzinfo=ET).astimezone(UTC)
    clock = _Clock(t0)
    hist = RegimeHistory(db, clock=clock)
    await hist.note(_reading("RISK_OFF"))

    clock.advance(14 * 60)
    assert hist.current == "RISK_OFF"
    clock.advance(62)
    assert hist.current is None
    assert await _rows(db) == [("RISK_OFF", None)]  # staleness never writes


def test_the_loop_wakes_at_the_open_instead_of_sleeping_through_it():
    wed = lambda h, m, s=0: datetime(2026, 9, 9, h, m, s, tzinfo=ET)  # noqa: E731
    assert loop_mod.next_sleep_s(wed(9, 10)) == 20 * 60 + loop_mod.OPEN_WAKE_SLACK_S
    assert loop_mod.next_sleep_s(wed(9, 29, 55)) == 5 + loop_mod.OPEN_WAKE_SLACK_S
    assert loop_mod.next_sleep_s(wed(10, 0)) == loop_mod.INTERVAL_RTH_S
    assert loop_mod.next_sleep_s(wed(20, 0)) == loop_mod.INTERVAL_OFF_HOURS_S
    # Friday after the close and Sunday morning are far from an open.
    assert loop_mod.next_sleep_s(
        datetime(2026, 9, 11, 16, 30, tzinfo=ET)
    ) == loop_mod.INTERVAL_OFF_HOURS_S
    assert loop_mod.next_sleep_s(
        datetime(2026, 9, 13, 9, 15, tzinfo=ET)
    ) == loop_mod.INTERVAL_OFF_HOURS_S
    # Monday morning wakes at the open.
    assert loop_mod.next_sleep_s(
        datetime(2026, 9, 14, 9, 15, tzinfo=ET)
    ) == 15 * 60 + loop_mod.OPEN_WAKE_SLACK_S
    assert loop_mod.seconds_until_rth_open(wed(11, 0)) is None


def test_seconds_until_the_open_counts_a_daylight_time_change():
    # Sat Oct 31 2026 10:00 EDT -> Mon Nov 2 09:30 EST: 47.5 wall-clock hours,
    # 48.5 real hours (the clocks go back on Sun Nov 1).
    got = loop_mod.seconds_until_rth_open(datetime(2026, 10, 31, 10, 0, tzinfo=ET))
    assert got == pytest.approx(48.5 * 3600)


@pytest.mark.asyncio
async def test_a_refresh_failure_after_commit_never_leaves_a_duplicate_open_row(
    db, monkeypatch
):
    from sqlalchemy.ext.asyncio import AsyncSession

    clock = _Clock(datetime(2026, 9, 9, 14, 0, tzinfo=UTC))
    hist = RegimeHistory(db, clock=clock)
    await hist.note(_reading("RISK_OFF"))

    async def _boom(self, *a, **k):
        raise RuntimeError("refresh failed")

    monkeypatch.setattr(AsyncSession, "refresh", _boom)
    clock.advance(60)
    assert await hist.note(_reading("BULL")) is True
    assert hist.current == "BULL"

    clock.advance(60)
    assert await hist.note(_reading("BULL")) is False  # a repeat, not a transition
    rows = await _rows(db)
    assert [r[0] for r in rows] == ["RISK_OFF", "BULL"]
    assert rows[0][1] is not None  # RISK_OFF closed exactly once
    assert rows[1][1] is None  # one open BULL row
