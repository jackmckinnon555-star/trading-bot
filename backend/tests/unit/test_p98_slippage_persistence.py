"""P.98 B2 — measured slippage persisted on the trade row (entry + exit +
round trip) + migration 0025 / bootstrap self-heal.

Before this `trades.slippage_bps` was NULL on every real row: handle_fill's
writer needed a `signal_price` that every production fanout passes as None,
and the reconciler's P.82 recovery wrote only slippage_log. These tests pin:

  * ENTRY — an entry fill with signal_price=None measures against the row's
    own INTENDED entry_price (the reference the reconciler uses), signed
    adverse-positive on BOTH sides (BUY pays up = +, SELL fills low = +,
    a favorable fill is negative);
  * EXIT — a bracket STOP leg measures vs the row's stop_price, a TARGET
    leg vs target_price, and the round trip is entry + exit; a CLOSE (no
    bracket reference) stays NULL;
  * executor.close() measures the close order's REAL fill against the
    two-sided FRESH quote mid captured BEFORE the close — read via the
    broker's breaker-neutral `peek_quote` (P.98 review2 C3) — else the last
    ring close; a one-sided / stale quote with no ring close leaves NULL, and
    only the close ORDER's own fill is ever measured (review2 C5): a
    quote-mid MARK used as the exit price would read 0 by construction;
  * the reconciler's entry recovery writes the row (not just the log) and
    its exit recovery writes exit + round trip; a failing row write never
    breaks the tick;
  * migration 0001→0025 on a scratch SQLite file adds both columns, and the
    bootstrap schema reconciler heals them on a DB that lacks them.

The two new columns are NULLABLE and additive; `cost_drag_bps` (the model
ESTIMATE) is untouched.
"""
from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine

from app.db.bootstrap import _build_alembic_config, _current_head, _reconcile_schema
from app.db.models import Base
from app.db.repos.slippage_repo import SlippageRepo
from app.db.repos.trades_repo import TradesRepo
from app.modules.executor.paper import PaperExecutor
from app.modules.executor.reconciler import (
    Reconciler,
    adverse_slippage_bps,
    round_trip_slippage_bps,
)
from app.modules.market_data.models import Bar, Quote

from tests.unit.test_p80_fill_sync import (
    _Alpaca,
    _AuditRecorder,
    _leg,
    _open_pending_trade,
    _parent,
)
from tests.unit.test_paper_bracket_leg_close import (
    PARENT_ID,
    SL_ID,
    TP_ID,
    _BracketAlpaca,
)
from tests.unit.test_paper_bracket_leg_close import _fill as _leg_fill
from tests.unit.test_paper_bracket_leg_close import _plan as _bracket_plan
from tests.unit.test_paper_executor_exit_fill import (
    _FakeAlpaca,
    _fill,
    _submit,
)

_BPS = 10_000.0


def _bps(ref: float, px: float, *, side: str) -> float:
    """Expected adverse-positive bps for a fill of `side` at `px` vs `ref`."""
    raw = (px - ref) / ref * _BPS
    return -raw if side == "SELL" else raw


# ───────────────────────── the sign convention itself ─────────────────────────


def test_adverse_slippage_bps_sign_convention_both_sides():
    # BUY above reference = paid up = adverse = positive.
    assert adverse_slippage_bps("BUY", 100.0, 100.2) == pytest.approx(20.0)
    # BUY below reference = price improvement = negative.
    assert adverse_slippage_bps("BUY", 100.0, 99.9) == pytest.approx(-10.0)
    # SELL below reference = received less = adverse = positive.
    assert adverse_slippage_bps("SELL", 100.0, 99.8) == pytest.approx(20.0)
    # SELL above reference = improvement = negative.
    assert adverse_slippage_bps("sell", 100.0, 100.05) == pytest.approx(-5.0)


def test_adverse_slippage_bps_never_fabricates():
    assert adverse_slippage_bps("BUY", None, 100.0) is None
    assert adverse_slippage_bps("BUY", 0.0, 100.0) is None
    assert adverse_slippage_bps("BUY", 100.0, None) is None
    assert adverse_slippage_bps("BUY", 100.0, 0.0) is None
    assert adverse_slippage_bps("BUY", "n/a", 100.0) is None
    assert round_trip_slippage_bps(None, 5.0) is None
    assert round_trip_slippage_bps(5.0, None) is None
    assert round_trip_slippage_bps(5.0, -2.5) == pytest.approx(2.5)


# ───────────────────────── ENTRY — handle_fill, signal_price=None ─────────────────────────


@pytest.fixture
def executor(db):
    trades = TradesRepo(db)
    alpaca = _FakeAlpaca()
    ex = PaperExecutor(
        alpaca=alpaca, trades=trades, slippage=SlippageRepo(db), mode="DEMO"
    )
    return ex, trades, alpaca


@pytest.mark.asyncio
async def test_entry_fill_without_signal_price_measures_vs_intended_buy(executor):
    """Intended 100.00 (the plan's entry_price persisted at submit), BUY
    filled 100.20 → +20 bps adverse; entry_price becomes the real fill."""
    ex, trades, alpaca = executor
    res = await _submit(ex)
    assert (await trades.get(res.trade_id)).slippage_bps is None

    await ex.handle_fill(
        _fill(alpaca.order_id, side="BUY", price=100.2, leg="entry"),
        signal_price=None,
    )
    t = await trades.get(res.trade_id)
    assert t.entry_price == pytest.approx(100.2)
    assert t.sm_state == "ENTERED"
    assert t.slippage_bps == pytest.approx(_bps(100.0, 100.2, side="BUY"), abs=1e-3)
    assert t.slippage_bps > 0
    # Exit-side columns are untouched by an entry.
    assert t.exit_slippage_bps is None
    assert t.realized_slippage_bps_round_trip is None


@pytest.mark.asyncio
async def test_entry_fill_favorable_buy_is_negative(executor):
    ex, trades, alpaca = executor
    res = await _submit(ex)
    await ex.handle_fill(
        _fill(alpaca.order_id, side="BUY", price=99.9, leg="entry"),
        signal_price=None,
    )
    t = await trades.get(res.trade_id)
    assert t.slippage_bps == pytest.approx(-10.0, abs=1e-3)


@pytest.mark.asyncio
async def test_entry_fill_without_signal_price_measures_vs_intended_sell(executor):
    """SELL entry filling BELOW the intended price received less → adverse
    → positive under the P.82 convention."""
    ex, trades, alpaca = executor
    res = await _submit(ex, side="SELL")
    await ex.handle_fill(
        _fill(alpaca.order_id, side="SELL", price=99.8, leg="entry"),
        signal_price=None,
    )
    t = await trades.get(res.trade_id)
    assert t.slippage_bps == pytest.approx(_bps(100.0, 99.8, side="SELL"), abs=1e-3)
    assert t.slippage_bps > 0


@pytest.mark.asyncio
async def test_entry_fill_with_signal_price_uses_it_signed(executor):
    """The legacy signal_price path still works and now carries the same
    signed convention as every other writer (a BUY under the signal price
    is a negative, favorable number — not an abs())."""
    ex, trades, alpaca = executor
    res = await _submit(ex)
    await ex.handle_fill(
        _fill(alpaca.order_id, side="BUY", price=100.1, leg="entry"),
        signal_price=100.3,
    )
    t = await trades.get(res.trade_id)
    assert t.slippage_bps == pytest.approx(_bps(100.3, 100.1, side="BUY"), abs=1e-3)
    assert t.slippage_bps < 0


@pytest.mark.asyncio
async def test_second_partial_entry_keeps_first_measurement(executor):
    """After the first fill the row is ENTERED and entry_price is a FILL
    price — a later partial has no honest reference, so the first
    measurement is kept rather than re-measured against a fill."""
    ex, trades, alpaca = executor
    res = await _submit(ex)
    await ex.handle_fill(
        _fill(alpaca.order_id, side="BUY", price=100.2, leg="entry", qty=4),
        signal_price=None,
    )
    first = (await trades.get(res.trade_id)).slippage_bps
    assert first == pytest.approx(20.0, abs=1e-3)
    await ex.handle_fill(
        _fill(alpaca.order_id, side="BUY", price=100.5, leg="entry", qty=6),
        signal_price=None,
    )
    t = await trades.get(res.trade_id)
    assert t.slippage_bps == pytest.approx(first)


# ───────────────────────── EXIT — bracket child legs (handle_fill) ─────────────────────────


async def _open_bracket(db, *, side: str = "BUY"):
    """A PAPER trade with parent + child-leg ids registered (P.57 fixtures);
    plan entry 100 / stop 98 / target 104 (SELL: stop 102 / target 96)."""
    trades = TradesRepo(db)
    ex = PaperExecutor(
        alpaca=_BracketAlpaca(side),
        trades=trades,
        slippage=SlippageRepo(db),
        mode="PAPER",
    )
    res = await ex.submit(_bracket_plan(side), signal_score=0.7, signal_tags=["t"])
    assert res is not None
    return ex, trades, res.trade_id


@pytest.mark.asyncio
async def test_stop_leg_exit_writes_exit_slippage_vs_stop_and_round_trip(db):
    """BUY entry 100.10 vs intended 100 (+10 bps); the STOP leg (SELL)
    fills 97.90 through the 98.00 stop → +10.204 bps adverse; round trip
    = entry + exit."""
    ex, trades, tid = await _open_bracket(db)
    await ex.handle_fill(_leg_fill(PARENT_ID, side="BUY", price=100.1), signal_price=None)
    entry = (await trades.get(tid)).slippage_bps
    assert entry == pytest.approx(10.0, abs=1e-3)

    await ex.handle_fill(_leg_fill(SL_ID, side="SELL", price=97.9), signal_price=None)
    t = await trades.get(tid)
    assert t.status == "CLOSED"
    assert t.reason == "STOP"
    expected_exit = _bps(98.0, 97.9, side="SELL")
    assert t.exit_slippage_bps == pytest.approx(expected_exit, abs=1e-3)
    assert t.exit_slippage_bps > 0
    assert t.realized_slippage_bps_round_trip == pytest.approx(entry + expected_exit, abs=1e-3)
    # pnl still books off the real fill — the measurement is additive.
    assert t.pnl == pytest.approx(round((97.9 - 100.1) * 10, 2))


@pytest.mark.asyncio
async def test_target_leg_exit_writes_exit_slippage_vs_target(db):
    """TARGET leg (limit 104.00) fills 104.05 — price improvement on a
    SELL is NEGATIVE (favorable); round trip nets it against the entry."""
    ex, trades, tid = await _open_bracket(db)
    await ex.handle_fill(_leg_fill(PARENT_ID, side="BUY", price=100.1), signal_price=None)
    await ex.handle_fill(_leg_fill(TP_ID, side="SELL", price=104.05), signal_price=None)
    t = await trades.get(tid)
    assert t.reason == "TARGET"
    expected_exit = _bps(104.0, 104.05, side="SELL")
    assert expected_exit < 0
    assert t.exit_slippage_bps == pytest.approx(expected_exit, abs=1e-3)
    assert t.realized_slippage_bps_round_trip == pytest.approx(10.0 + expected_exit, abs=1e-3)


@pytest.mark.asyncio
async def test_short_bracket_stop_leg_signs(db):
    """SELL entry 99.90 vs 100 (+10 adverse); the STOP leg is a BUY at
    102.20 through the 102.00 stop → paid up → positive."""
    ex, trades, tid = await _open_bracket(db, side="SELL")
    await ex.handle_fill(_leg_fill(PARENT_ID, side="SELL", price=99.9), signal_price=None)
    assert (await trades.get(tid)).slippage_bps == pytest.approx(10.0, abs=1e-3)
    await ex.handle_fill(_leg_fill(SL_ID, side="BUY", price=102.2), signal_price=None)
    t = await trades.get(tid)
    assert t.reason == "STOP"
    expected_exit = _bps(102.0, 102.2, side="BUY")
    assert t.exit_slippage_bps == pytest.approx(expected_exit, abs=1e-3)
    assert t.exit_slippage_bps > 0
    assert t.realized_slippage_bps_round_trip == pytest.approx(10.0 + expected_exit, abs=1e-3)


@pytest.mark.asyncio
async def test_round_trip_null_when_entry_leg_unmeasured(db):
    """A row whose entry was never measured (pre-P.98 row) gets an exit
    measurement but NO round trip — half a round trip is not a number."""
    ex, trades, tid = await _open_bracket(db)
    await ex.handle_fill(_leg_fill(PARENT_ID, side="BUY", price=100.1), signal_price=None)
    await trades.update_fields(tid, slippage_bps=None)
    await ex.handle_fill(_leg_fill(SL_ID, side="SELL", price=97.9), signal_price=None)
    t = await trades.get(tid)
    assert t.exit_slippage_bps == pytest.approx(_bps(98.0, 97.9, side="SELL"), abs=1e-3)
    assert t.realized_slippage_bps_round_trip is None


@pytest.mark.asyncio
async def test_parent_flipped_close_has_no_bracket_reference(db):
    """A flipped-side fill on the PARENT id (max-hold / close-all) is a
    CLOSE — no stop/target reference → exit + round trip stay NULL."""
    ex, trades, tid = await _open_bracket(db)
    await ex.handle_fill(_leg_fill(PARENT_ID, side="BUY", price=100.1), signal_price=None)
    await ex.handle_fill(_leg_fill(PARENT_ID, side="SELL", price=101.5), signal_price=None)
    t = await trades.get(tid)
    assert t.status == "CLOSED"
    assert t.reason == "CLOSE"
    assert t.slippage_bps == pytest.approx(10.0, abs=1e-3)
    assert t.exit_slippage_bps is None
    assert t.realized_slippage_bps_round_trip is None


# ───────────────────────── EXIT — executor.close() ─────────────────────────


class _CloseAlpaca(_BracketAlpaca):
    """PAPER-style broker: close_position returns an order with a REAL
    filled_avg_price (or none); get_quote and the breaker-neutral peek_quote
    serve a configurable quote. P.98 review2 [C3] — close() reads its
    pre-close reference ONLY via peek_quote, so that is what records whether
    a reference was read BEFORE the close was sent."""

    def __init__(self, *, quote: Quote | None, close_fill: float | None) -> None:
        super().__init__("BUY")
        self.quote = quote
        self.close_fill = close_fill
        self.quote_reads_before_close = 0
        self.closed = False

    async def peek_quote(self, symbol):
        if not self.closed:
            self.quote_reads_before_close += 1
        return self.quote

    async def get_quote(self, symbol):
        return self.quote

    async def close_position(self, symbol, qty=None):
        self.closed = True
        if self.close_fill is None:
            return SimpleNamespace(id="close-1", filled_avg_price=None)
        return SimpleNamespace(id="close-1", filled_avg_price=self.close_fill)


def _fresh_quote(bid: float, ask: float) -> Quote:
    return Quote(symbol="AAPL", ts=datetime.now(UTC), bid=bid, ask=ask)


async def _open_for_close(db, alpaca) -> tuple[PaperExecutor, TradesRepo, int]:
    trades = TradesRepo(db)
    ex = PaperExecutor(alpaca=alpaca, trades=trades, slippage=SlippageRepo(db), mode="PAPER")
    # The ENTRY must be opened against a healthy book: P.70.B's marketable-limit
    # gate reads the same quote and skips the entry on a blown-out spread, and a
    # one-sided book (bid=0) computes as ~20,000 bps. The quote under test here
    # is the CLOSE reference, so install it only after the position exists.
    _close_quote, alpaca.quote = alpaca.quote, _fresh_quote(99.95, 100.05)
    res = await ex.submit(_bracket_plan("BUY"), signal_score=0.7, signal_tags=["t"])
    alpaca.quote = _close_quote
    assert res is not None
    await ex.handle_fill(_leg_fill(PARENT_ID, side="BUY", price=100.1), signal_price=None)
    return ex, trades, res.trade_id


@pytest.mark.asyncio
async def test_close_with_two_sided_fresh_quote_measures_vs_mid(db):
    """Mid 102.00 captured BEFORE close_position; the close order's real
    fill 101.95 (a SELL) → +4.902 bps adverse; round trip = entry + exit."""
    alpaca = _CloseAlpaca(quote=_fresh_quote(101.9, 102.1), close_fill=101.95)
    ex, trades, tid = await _open_for_close(db, alpaca)

    assert await ex.close(tid, reason="MANUAL") is True
    assert alpaca.quote_reads_before_close >= 1
    t = await trades.get(tid)
    assert t.status == "CLOSED"
    assert t.reason == "MANUAL"
    assert t.exit_price == pytest.approx(101.95)
    expected_exit = _bps(102.0, 101.95, side="SELL")
    assert t.exit_slippage_bps == pytest.approx(expected_exit, abs=1e-3)
    assert t.exit_slippage_bps > 0
    assert t.realized_slippage_bps_round_trip == pytest.approx(10.0 + expected_exit, abs=1e-3)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "quote",
    [
        pytest.param(_fresh_quote(0.0, 102.1), id="one-sided"),
        pytest.param(
            Quote(
                symbol="AAPL",
                ts=datetime.now(UTC) - timedelta(minutes=10),
                bid=101.9,
                ask=102.1,
            ),
            id="stale",
        ),
        pytest.param(None, id="no-quote"),
    ],
)
async def test_close_without_usable_reference_leaves_null(db, quote):
    """A one-sided / stale / missing quote and no ring close → no honest
    reference → exit + round trip stay NULL, while the close itself still
    books the real fill and pnl."""
    alpaca = _CloseAlpaca(quote=quote, close_fill=101.95)
    ex, trades, tid = await _open_for_close(db, alpaca)
    assert getattr(ex, "market_data", None) is None

    assert await ex.close(tid, reason="MANUAL") is True
    t = await trades.get(tid)
    assert t.status == "CLOSED"
    assert t.exit_price == pytest.approx(101.95)
    assert t.pnl == pytest.approx(round((101.95 - 100.1) * 10, 2))
    assert t.exit_slippage_bps is None
    assert t.realized_slippage_bps_round_trip is None


@pytest.mark.asyncio
async def test_close_falls_back_to_last_ring_close(db):
    """Stale quote but an attached market-data ring with a last 5-min close
    of 102.00 → measured against the ring close."""
    stale = Quote(
        symbol="AAPL", ts=datetime.now(UTC) - timedelta(minutes=10), bid=101.9, ask=102.1
    )
    alpaca = _CloseAlpaca(quote=stale, close_fill=101.95)
    ex, trades, tid = await _open_for_close(db, alpaca)
    bar = Bar(
        symbol="AAPL", timeframe="5Min", ts=datetime.now(UTC),
        open=101.8, high=102.2, low=101.7, close=102.0, volume=1000.0,
    )
    ex.market_data = SimpleNamespace(last_bar=lambda symbol, **kw: bar)

    assert await ex.close(tid, reason="MANUAL") is True
    t = await trades.get(tid)
    assert t.exit_slippage_bps == pytest.approx(_bps(102.0, 101.95, side="SELL"), abs=1e-3)


@pytest.mark.asyncio
async def test_close_quote_mark_is_not_a_measurement(db):
    """No close fill: the exit PRICE falls back to the fresh quote mid (P.56
    behaviour, unchanged) but exit slippage stays NULL — a mid measured
    against itself would read 0 by construction."""
    alpaca = _CloseAlpaca(quote=_fresh_quote(101.9, 102.1), close_fill=None)
    ex, trades, tid = await _open_for_close(db, alpaca)

    assert await ex.close(tid, reason="MANUAL") is True
    t = await trades.get(tid)
    assert t.exit_price == pytest.approx(102.0)
    assert t.reason == "MANUAL"
    assert t.exit_slippage_bps is None
    assert t.realized_slippage_bps_round_trip is None


@pytest.mark.asyncio
async def test_demo_synchronous_close_fill_measures_vs_pre_close_mid(db):
    """DEMO: close_position emits the exit fill synchronously; handle_fill
    closes the row as CLOSE (no bracket reference) and close() then writes
    the exit slippage against the mid it captured BEFORE the close."""
    trades = TradesRepo(db)
    alpaca = _FakeAlpaca()
    ex = PaperExecutor(alpaca=alpaca, trades=trades, slippage=SlippageRepo(db), mode="DEMO")
    res = await _submit(ex)
    await ex.handle_fill(
        _fill(alpaca.order_id, side="BUY", price=100.1, leg="entry"), signal_price=None
    )

    async def _quote(symbol):
        return _fresh_quote(101.9, 102.1)

    async def _close_position(symbol, qty=None):
        # DemoBroker's close order carries the price of the fill it emits.
        await ex.handle_fill(
            _fill(alpaca.order_id, side="SELL", price=101.9, leg=None), signal_price=None
        )
        return SimpleNamespace(id=alpaca.order_id, filled_avg_price=101.9)

    alpaca.get_quote = _quote  # type: ignore[attr-defined]
    alpaca.peek_quote = _quote  # type: ignore[attr-defined]
    alpaca.close_position = _close_position  # type: ignore[method-assign]

    assert await ex.close(res.trade_id, reason="MANUAL") is True
    t = await trades.get(res.trade_id)
    assert t.status == "CLOSED"
    assert t.reason == "CLOSE"  # fill-computed close, not clobbered (P.50.E1)
    assert t.exit_price == pytest.approx(101.9)
    expected_exit = _bps(102.0, 101.9, side="SELL")
    assert t.exit_slippage_bps == pytest.approx(expected_exit, abs=1e-3)
    assert t.realized_slippage_bps_round_trip == pytest.approx(10.0 + expected_exit, abs=1e-3)


# ───────────────────────── Reconciler recovery paths ─────────────────────────


@pytest.mark.asyncio
async def test_reconciler_entry_recovery_writes_row_slippage(db):
    """Intended 333.23, broker fill 333.91 (BUY) → the ROW carries +20.4 bps
    (previously only slippage_log did) — with the log row still written."""
    trades, tid = await _open_pending_trade(db)
    slippage = SlippageRepo(db)
    alpaca = _Alpaca(orders=[_parent("ord-123", price=333.91)])

    out = await Reconciler(
        alpaca=alpaca, trades=trades, audit_logger=_AuditRecorder(), slippage_repo=slippage
    ).run_once()

    assert out["entry_fills"] == 1
    t = await trades.get(tid)
    expected = _bps(333.23, 333.91, side="BUY")
    assert t.entry_price == pytest.approx(333.91)
    assert t.slippage_bps == pytest.approx(expected, abs=1e-3)
    rows = await slippage.recent_for_symbol("AAPL")
    assert len(rows) == 1
    assert rows[0].slippage_bps == pytest.approx(t.slippage_bps, abs=1e-3)


@pytest.mark.asyncio
async def test_reconciler_entry_recovery_writes_row_without_log_repo(db):
    """The row write does not depend on slippage_log being wired."""
    trades, tid = await _open_pending_trade(db)
    alpaca = _Alpaca(orders=[_parent("ord-123", price=333.91)])
    out = await Reconciler(alpaca=alpaca, trades=trades).run_once()
    assert out["entry_fills"] == 1
    t = await trades.get(tid)
    assert t.slippage_bps == pytest.approx(_bps(333.23, 333.91, side="BUY"), abs=1e-3)


@pytest.mark.asyncio
async def test_reconciler_exit_recovery_writes_exit_and_round_trip(db):
    """The July-17 shape: entry 333.91 (intended 333.23) and the STOP leg
    331.77 recovered in ONE pass. Exit measured vs the row's stop_price
    331.00 — the SELL filled ABOVE the stop, so it is favorable (negative);
    round trip = entry + exit even though the entry bps was written in the
    same pass."""
    trades, tid = await _open_pending_trade(db)
    stop_leg = _leg("leg-stop", order_type="stop_limit", price=331.77)
    tp_leg = _leg("leg-tp", order_type="limit", status="canceled")
    alpaca = _Alpaca(orders=[_parent("ord-123", legs=[tp_leg, stop_leg])])

    out = await Reconciler(alpaca=alpaca, trades=trades).run_once()

    assert out["entry_fills"] == 1
    assert out["exits_closed"] == 1
    t = await trades.get(tid)
    assert t.status == "CLOSED"
    assert t.reason == "STOP"
    entry = _bps(333.23, 333.91, side="BUY")
    exit_ = _bps(331.0, 331.77, side="SELL")
    assert exit_ < 0
    assert t.slippage_bps == pytest.approx(entry, abs=1e-3)
    assert t.exit_slippage_bps == pytest.approx(exit_, abs=1e-3)
    assert t.realized_slippage_bps_round_trip == pytest.approx(entry + exit_, abs=1e-3)


@pytest.mark.asyncio
async def test_reconciler_target_leg_measures_vs_target_price(db):
    """TARGET limit leg (target_price 338.00) filled 338.05 → favorable."""
    trades, tid = await _open_pending_trade(db)
    tp_leg = _leg("leg-tp", order_type="limit", price=338.05)
    stop_leg = _leg("leg-stop", order_type="stop_limit", status="canceled")
    alpaca = _Alpaca(orders=[_parent("ord-123", legs=[tp_leg, stop_leg])])

    await Reconciler(alpaca=alpaca, trades=trades).run_once()

    t = await trades.get(tid)
    assert t.reason == "TARGET"
    assert t.exit_slippage_bps == pytest.approx(_bps(338.0, 338.05, side="SELL"), abs=1e-3)
    assert t.exit_slippage_bps < 0


@pytest.mark.asyncio
async def test_reconciler_row_write_failure_never_breaks_the_tick(db):
    """A failing slippage row write is best-effort: entry recovery and the
    exit close in the same pass still complete."""
    trades, tid = await _open_pending_trade(db)
    stop_leg = _leg("leg-stop", order_type="stop_limit", price=331.77)
    alpaca = _Alpaca(orders=[_parent("ord-123", legs=[stop_leg])])

    orig = trades.update_fields

    async def _flaky(trade_id, **fields):
        if set(fields) == {"slippage_bps"}:
            raise RuntimeError("db locked")
        return await orig(trade_id, **fields)

    trades.update_fields = _flaky  # type: ignore[assignment]
    out = await Reconciler(alpaca=alpaca, trades=trades).run_once()
    trades.update_fields = orig  # type: ignore[assignment]

    assert out["entry_fills"] == 1
    assert out["exits_closed"] == 1
    t = await trades.get(tid)
    assert t.status == "CLOSED"
    assert t.entry_price == pytest.approx(333.91)
    assert t.exit_price == pytest.approx(331.77)
    # The row write failed, so the persisted entry bps is NULL...
    assert t.slippage_bps is None
    # ...but the exit leg is still measured, and the round trip still
    # folds in the in-pass entry measurement (it was measured, just not
    # persisted on the entry write).
    assert t.exit_slippage_bps == pytest.approx(_bps(331.0, 331.77, side="SELL"), abs=1e-3)
    assert t.realized_slippage_bps_round_trip == pytest.approx(
        _bps(333.23, 333.91, side="BUY") + _bps(331.0, 331.77, side="SELL"), abs=1e-3
    )


# ───────────────────────── migration 0025 + bootstrap self-heal ─────────────────────────

_NEW_COLS = ("exit_slippage_bps", "realized_slippage_bps_round_trip")


def _cols(db_path: Path, table: str) -> set[str]:
    c = sqlite3.connect(str(db_path))
    try:
        return {r[1] for r in c.execute(f"PRAGMA table_info({table})").fetchall()}
    finally:
        c.close()


def test_migration_0001_to_0025_adds_exit_slippage_columns(tmp_path: Path, monkeypatch):
    """Apply the FULL chain from an empty SQLite file; head must be 0025
    and both new nullable columns must exist on `trades`."""
    from alembic import command

    db_file = tmp_path / "chain.db"
    url = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    # alembic/env.py reads Settings().database_url — pin it to the scratch
    # file (never the operator's real DB).
    monkeypatch.setenv("DATABASE_URL", url)

    command.upgrade(_build_alembic_config(url), "head")

    assert _current_head(url) == "0025_trade_exit_slippage"
    cols = _cols(db_file, "trades")
    for name in _NEW_COLS:
        assert name in cols
    c = sqlite3.connect(str(db_file))
    try:
        nullable = {
            r[1]: r[3] for r in c.execute("PRAGMA table_info(trades)").fetchall()
        }
    finally:
        c.close()
    for name in _NEW_COLS:
        assert nullable[name] == 0  # notnull flag off → NULLABLE
    # The model ESTIMATE column is still there, untouched.
    assert "cost_drag_bps" in cols


def test_migration_0025_is_idempotent_on_a_db_that_already_has_the_columns(
    tmp_path: Path, monkeypatch
):
    """A fresh install (create_all + stamp 0024, columns already present from
    the model) must upgrade to 0025 without a duplicate-column error."""
    from alembic import command

    db_file = tmp_path / "fresh.db"
    sync_url = f"sqlite:///{db_file.as_posix()}"
    url = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    engine = create_engine(sync_url)
    Base.metadata.create_all(engine)
    engine.dispose()
    assert _NEW_COLS[0] in _cols(db_file, "trades")
    monkeypatch.setenv("DATABASE_URL", url)
    cfg = _build_alembic_config(url)
    command.stamp(cfg, "0024_incidents")

    command.upgrade(cfg, "head")

    assert _current_head(url) == "0025_trade_exit_slippage"
    assert set(_NEW_COLS) <= _cols(db_file, "trades")


def test_bootstrap_reconcile_heals_missing_exit_slippage_columns(tmp_path: Path):
    """An existing DB stamped past 0025 without the DDL (the create_all-era
    drift class) is self-healed: both columns are re-added from the model
    without disturbing existing rows."""
    db_file = tmp_path / "heal.db"
    sync_url = f"sqlite:///{db_file.as_posix()}"
    engine = create_engine(sync_url)
    Base.metadata.create_all(engine)
    engine.dispose()

    c = sqlite3.connect(str(db_file))
    c.execute(
        "INSERT INTO trades (symbol, side, entry_time, entry_price, qty, status) "
        "VALUES ('AAPL','BUY','2026-09-09T14:00:00',250.0,10,'OPEN')"
    )
    for name in _NEW_COLS:
        c.execute(f"ALTER TABLE trades DROP COLUMN {name}")
    c.commit()
    c.close()
    assert not (set(_NEW_COLS) & _cols(db_file, "trades"))

    fixed = _reconcile_schema(sync_url)

    for name in _NEW_COLS:
        assert f"trades.{name}" in fixed
    assert set(_NEW_COLS) <= _cols(db_file, "trades")
    c = sqlite3.connect(str(db_file))
    try:
        row = c.execute(
            "SELECT symbol, exit_slippage_bps, realized_slippage_bps_round_trip "
            "FROM trades WHERE symbol='AAPL'"
        ).fetchone()
    finally:
        c.close()
    assert row == ("AAPL", None, None)
