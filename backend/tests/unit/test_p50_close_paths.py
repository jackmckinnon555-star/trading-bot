"""P.99 (p50.0) — the Sep 10 2026 close-path incidents, pinned.

INC-3 — a row the reconciler re-opened was never in the executor's order
        index, so close() cancelled none of its bracket legs; the legs kept
        holding the shares and every close_position was refused
        ("insufficient qty available").
INC-2 — a PENDING_FILL close stamped CANCELED/NEVER_FILLED without broker
        proof. The entry had filled (the dead trade stream never said so), and
        the reconciler later re-adopted the live position from the CANCELED
        row (SPY 173).
INC-1 — a close refused only because the shares were still held struck the
        shared Alpaca circuit breaker, and ONE refused sweep raised
        TRADE_CLOSE_FAILED for closes that went through on the next sweep.
"""
from __future__ import annotations

import json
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
from app.modules.executor.reconciler import Reconciler
from app.modules.market_data.models import OrderRef
from app.modules.risk.sizing import OrderPlan
from app.modules.strategies.orchestrator import StrategyOrchestrator

# ───────────────────────────── harness ─────────────────────────────


def _plan(symbol: str = "SPY", qty: int = 10) -> OrderPlan:
    return OrderPlan(
        symbol=symbol, side="BUY", qty=qty, entry_price=100.0,
        stop_price=98.0, target_price=104.0, stop_limit_price=97.9,
        max_hold_seconds=3600, price_tier="MID", atr_stop_mult=1.5,
        atr_target_mult=3.0, hold_mult=1.0, binding_cap="risk",
    )


def _leg(lid: str, status: str = "held") -> OrderRef:
    return OrderRef(
        id=lid, client_order_id="", symbol="SPY", side="SELL", qty=10,
        status=status, submitted_at=datetime.now(UTC),
    )


def _ref(oid: str, status: str, *, filled_qty: int = 0, fap: float | None = None,
         leg_status: str = "held") -> OrderRef:
    return OrderRef(
        id=oid, client_order_id="", symbol="SPY", side="BUY", qty=10,
        status=status, submitted_at=datetime.now(UTC),
        filled_avg_price=fap, filled_qty=filled_qty,
        legs=[_leg(f"{oid}-tp", leg_status), _leg(f"{oid}-sl", leg_status)],
    )


def _api_error(status: int, message: str, code: int = 40310000, **extra):
    from alpaca.common.exceptions import APIError

    return APIError(
        json.dumps({"code": code, "message": message, **extra}),
        http_error=SimpleNamespace(
            response=SimpleNamespace(status_code=status), request=None
        ),
    )


HELD_QTY = dict(
    message="insufficient qty available for order (requested: 173, available: 0)",
    held_for_orders="173", existing_qty="173", available="0", symbol="SPY",
)


class _Broker:
    """PAPER-shaped broker. ``entry_reads`` replays plain get_order answers for
    the ENTRY order (an exception instance is raised); every other read returns
    a filled entry whose legs report ``leg_status``."""

    def __init__(self, *, entry_reads=(), cancel_error=None, close_errors=(),
                 leg_status="held"):
        self.entry_reads = list(entry_reads)
        self.cancel_error = cancel_error
        self.close_errors = list(close_errors)
        self.leg_status = leg_status
        self.events: list[tuple] = []

    async def submit_bracket(self, req):
        return OrderRef(
            id="ent-1", client_order_id="c-ent-1", symbol=req.symbol,
            side=req.side, qty=req.qty, status="new",
            submitted_at=datetime.now(UTC),
            legs=[_leg("ent-1-tp"), _leg("ent-1-sl")],
        )

    async def get_account(self):
        return SimpleNamespace(equity=10_000_000.0)

    async def get_order(self, order_id, *, nested=False):
        self.events.append(("get_order", order_id, nested))
        if order_id == "ent-1" and not nested and self.entry_reads:
            r = self.entry_reads.pop(0)
            if isinstance(r, BaseException):
                raise r
            return r
        return _ref(order_id, "filled", filled_qty=10, fap=100.1,
                    leg_status=self.leg_status)

    async def cancel_order(self, order_id):
        self.events.append(("cancel_order", order_id))
        if self.cancel_error is not None:
            raise self.cancel_error
        # P.101 review 5 (deliberate update) — a cancelled leg stops
        # holding shares, as at the broker. close() now waits for that
        # before it counts what the legs sold and sends the rest.
        if str(order_id).endswith(("-tp", "-sl")):
            self.leg_status = "canceled"

    async def close_position(self, symbol, qty=None):
        self.events.append(("close_position", symbol, qty))
        if self.close_errors:
            raise self.close_errors.pop(0)
        return SimpleNamespace(id="close-1", filled_avg_price=101.0)

    async def get_quote(self, symbol):
        return None

    def cancels(self) -> list[str]:
        return [e[1] for e in self.events if e[0] == "cancel_order"]

    def names(self) -> list[str]:
        return [e[0] for e in self.events]


async def _open(db, broker, *, entered: bool):
    trades = TradesRepo(db)
    ex = PaperExecutor(
        alpaca=broker, trades=trades, slippage=SlippageRepo(db), mode="PAPER"
    )
    res = await ex.submit(_plan(), signal_score=0.7, signal_tags=["t"])
    assert res is not None
    if entered:
        await trades.update_fields(res.trade_id, sm_state="ENTERED")
    broker.events.clear()
    return ex, trades, res.trade_id


# ─────────────── INC-2 — a PENDING_FILL close needs broker proof ───────────────


@pytest.mark.asyncio
async def test_pending_entry_read_failure_leaves_the_row_untouched(db):
    broker = _Broker(entry_reads=[RuntimeError("broker down")])
    ex, trades, tid = await _open(db, broker, entered=False)

    assert await ex.close(tid, reason="EOD_UNFILLED") is False
    row = await trades.get(tid)
    assert (row.status, row.sm_state) == ("OPEN", "PENDING_FILL")
    assert broker.cancels() == []


@pytest.mark.asyncio
async def test_pending_entry_that_already_filled_is_left_for_the_reconciler(db):
    """The Sep 10 shape: the stream missed the entry fill, so the book still
    said PENDING_FILL. Stamping CANCELED put a live position behind a terminal
    row."""
    broker = _Broker(entry_reads=[_ref("ent-1", "filled", filled_qty=10, fap=100.1)])
    ex, trades, tid = await _open(db, broker, entered=False)

    assert await ex.close(tid, reason="MAX_HOLD") is False
    row = await trades.get(tid)
    assert (row.status, row.sm_state) == ("OPEN", "PENDING_FILL")
    assert broker.cancels() == []


@pytest.mark.asyncio
async def test_pending_entry_cancel_refused_for_another_reason_keeps_the_row(db):
    broker = _Broker(
        entry_reads=[_ref("ent-1", "new")], cancel_error=ConnectionError("reset")
    )
    ex, trades, tid = await _open(db, broker, entered=False)

    assert await ex.close(tid, reason="MAX_HOLD") is False
    assert (await trades.get(tid)).status == "OPEN"


@pytest.mark.asyncio
async def test_pending_entry_cancel_not_yet_confirmed_keeps_the_row(db):
    broker = _Broker(entry_reads=[_ref("ent-1", "new"), _ref("ent-1", "pending_cancel")])
    ex, trades, tid = await _open(db, broker, entered=False)

    assert await ex.close(tid, reason="MAX_HOLD") is False
    row = await trades.get(tid)
    assert (row.status, row.sm_state) == ("OPEN", "PENDING_FILL")
    # Only the parent is cancelled — Alpaca cancels a bracket's legs with it.
    assert broker.cancels() == ["ent-1"]


@pytest.mark.asyncio
async def test_confirmed_no_fill_stamps_the_row_then_releases_the_legs(db):
    broker = _Broker(entry_reads=[_ref("ent-1", "new"), _ref("ent-1", "canceled")])
    ex, trades, tid = await _open(db, broker, entered=False)

    assert await ex.close(tid, reason="EOD_UNFILLED") is True
    row = await trades.get(tid)
    assert (row.status, row.reason, row.sm_state) == (
        "CANCELED", "NEVER_FILLED", "CANCELED",
    )
    cancels = broker.cancels()
    assert cancels[0] == "ent-1"
    assert set(cancels[1:]) == {"ent-1-tp", "ent-1-sl"}
    assert tid not in ex._trade_order_ids


@pytest.mark.asyncio
async def test_cancel_refused_because_the_entry_filled_is_not_stamped(db):
    """The fill-vs-cancel race: the broker refuses the cancel (422) because the
    entry filled a moment earlier; the re-read proves it."""
    broker = _Broker(
        entry_reads=[
            _ref("ent-1", "new"),
            _ref("ent-1", "filled", filled_qty=10, fap=100.2),
        ],
        cancel_error=_api_error(422, "order is not cancelable", code=42210000),
    )
    ex, trades, tid = await _open(db, broker, entered=False)

    assert await ex.close(tid, reason="EOD_UNFILLED") is False
    row = await trades.get(tid)
    assert (row.status, row.sm_state) == ("OPEN", "PENDING_FILL")


@pytest.mark.asyncio
async def test_entry_already_terminal_is_stamped_without_cancelling_it(db):
    broker = _Broker(entry_reads=[_ref("ent-1", "expired")])
    ex, trades, tid = await _open(db, broker, entered=False)

    assert await ex.close(tid, reason="EOD_UNFILLED") is True
    assert (await trades.get(tid)).status == "CANCELED"
    assert "ent-1" not in broker.cancels()


def test_terminal_statuses_match_the_reconciler():
    assert paper_mod.TERMINAL_NO_FILL == Reconciler.TERMINAL_NO_FILL


# ─────────── INC-3 — close() learns the legs of a row it never indexed ───────────


@pytest.mark.asyncio
async def test_readopted_row_has_its_legs_cancelled_before_the_close(db):
    broker = _Broker()
    ex, trades, tid = await _open(db, broker, entered=True)
    ex._forget_trade(tid)  # a fresh process: the row was never indexed here
    assert tid not in ex._trade_order_ids

    assert await ex.close(tid, reason="ORPHAN_RECOVERED") is True
    assert ("get_order", "ent-1", True) in broker.events
    first_close = broker.names().index("close_position")
    before = [e[1] for e in broker.events[:first_close] if e[0] == "cancel_order"]
    assert {"ent-1-tp", "ent-1-sl"} <= set(before)


@pytest.mark.asyncio
async def test_leg_fetch_is_bounded_per_trade(db):
    class _OrdersDown(_Broker):
        async def get_order(self, order_id, *, nested=False):
            self.events.append(("get_order", order_id, nested))
            raise RuntimeError("down")

    broker = _OrdersDown(close_errors=[RuntimeError("rejected")] * 40)
    ex, trades, tid = await _open(db, broker, entered=True)
    ex._forget_trade(tid)

    for _ in range(6):
        assert await ex.close(tid, reason="MAX_HOLD") is False
    # P.101 review 5 (deliberate update) — close() also reads the legs
    # before every close, so read events are no longer only index reads.
    # The index budget is still bounded, and with the legs unreadable
    # nothing is sent (it could sell shares a leg already sold).
    assert ex._index_fetch_attempts[tid] == paper_mod.INDEX_FETCH_MAX_ATTEMPTS
    assert "close_position" not in broker.names()
    # The entry order itself is still cancelled on every attempt.
    assert broker.cancels().count("ent-1") == 6


@pytest.mark.asyncio
async def test_a_broker_without_get_order_is_unaffected(db):
    class _NoGetOrder(_Broker):
        get_order = None

    broker = _NoGetOrder()
    ex, trades, tid = await _open(db, broker, entered=True)
    ex._forget_trade(tid)
    assert await ex.close(tid, reason="MAX_HOLD") is True
    assert broker.cancels() == ["ent-1"]


# ────────── INC-1 — a held-qty refusal is not a broker failure ──────────


def _real_client() -> ac.AlpacaClient:
    with patch.object(ac, "_ALPACA_AVAILABLE", True), \
         patch.object(ac, "TradingClient", MagicMock()), \
         patch.object(ac, "StockHistoricalDataClient", MagicMock()):
        return ac.AlpacaClient(api_key="PKx", secret_key="s", data_only=False)


def test_held_qty_classifier_needs_the_text_not_just_the_code():
    assert ac._is_held_qty_reject(_api_error(403, **HELD_QTY))
    assert not ac._is_held_qty_reject(_api_error(403, "insufficient buying power"))
    assert not ac._is_held_qty_reject(_api_error(422, **HELD_QTY))
    assert not ac._is_held_qty_reject(RuntimeError("insufficient qty available"))
    assert ac._is_held_qty_reject(
        RuntimeError("insufficient qty available"), require_403=False
    )


@pytest.mark.asyncio
async def test_held_qty_refusal_does_not_strike_the_breaker():
    c = _real_client()
    c._trading_client.close_position.side_effect = _api_error(403, **HELD_QTY)
    for _ in range(ac.CB_FAILURE_THRESHOLD + 2):
        with pytest.raises(Exception):
            await c.close_position("SPY", qty=173)
    assert c._cb_failures == 0
    assert c._cb_open_until == 0.0


@pytest.mark.asyncio
async def test_buying_power_403_still_strikes_the_breaker():
    c = _real_client()
    c._trading_client.close_position.side_effect = _api_error(
        403, "insufficient buying power"
    )
    with pytest.raises(Exception):
        await c.close_position("SPY", qty=1)
    assert c._cb_failures == 1


class _SettlingBroker(_Broker):
    """Legs report ``held`` for the first ``settle_after`` nested reads."""

    def __init__(self, *, settle_after: int, first_close_error: Exception,
                 cancel_error=None):
        super().__init__(close_errors=[first_close_error], cancel_error=cancel_error)
        self.settle_after = settle_after
        self.nested_reads = 0

    async def get_order(self, order_id, *, nested=False):
        self.events.append(("get_order", order_id, nested))
        if nested:
            self.nested_reads += 1
        status = "canceled" if self.nested_reads > self.settle_after else "held"
        return _ref(order_id, "filled", filled_qty=10, fap=100.1, leg_status=status)


@pytest.mark.asyncio
async def test_held_qty_refusal_waits_for_the_legs_before_retrying(db, monkeypatch):
    monkeypatch.setattr(paper_mod, "LEG_RELEASE_POLL_S", 0.0)
    broker = _SettlingBroker(
        settle_after=2,
        first_close_error=RuntimeError("insufficient qty available for order"),
    )
    ex, trades, tid = await _open(db, broker, entered=True)

    assert await ex.close(tid, reason="MAX_HOLD") is True
    # P.101 review 5 (deliberate update) — the legs settle BEFORE the first
    # close (held, held, canceled), then the refused close still waits for
    # them and they are counted again before the one retry.
    assert broker.nested_reads == 5
    closes = [i for i, e in enumerate(broker.events) if e[0] == "close_position"]
    reads = [i for i, e in enumerate(broker.events) if e[0] == "get_order" and e[2]]
    assert len(closes) == 2
    assert sum(r < closes[0] for r in reads) == 3
    assert sum(closes[0] < r < closes[1] for r in reads) == 2


@pytest.mark.asyncio
async def test_the_wait_is_bounded(db, monkeypatch):
    monkeypatch.setattr(paper_mod, "LEG_RELEASE_POLL_S", 0.0)
    broker = _SettlingBroker(
        settle_after=999,
        first_close_error=RuntimeError("insufficient qty available for order"),
    )
    ex, trades, tid = await _open(db, broker, entered=True)

    # P.101 review 5 (deliberate update) — legs that never stop holding
    # shares are waited for (bounded) BEFORE anything is sent, and then
    # nothing is sent: a leg still working can sell what the close sells.
    assert await ex.close(tid, reason="MAX_HOLD") is False
    assert broker.nested_reads == 1 + paper_mod.LEG_RELEASE_POLL_ATTEMPTS
    assert "close_position" not in broker.names()


@pytest.mark.asyncio
async def test_no_wait_for_other_refusals(db, monkeypatch):
    monkeypatch.setattr(paper_mod, "LEG_RELEASE_POLL_S", 0.0)
    broker = _SettlingBroker(
        settle_after=0, first_close_error=RuntimeError("insufficient buying power")
    )
    ex, trades, tid = await _open(db, broker, entered=True)
    waited = []

    async def _spy(*a, **k):
        waited.append(a)

    monkeypatch.setattr(ex, "_await_legs_released", _spy)
    # P.101 review 5 (deliberate update) — settled legs are read before the
    # close and before the retry; the held-shares wait itself never runs.
    assert await ex.close(tid, reason="MAX_HOLD") is True
    assert waited == []
    assert broker.names().count("close_position") == 2


@pytest.mark.asyncio
async def test_no_wait_when_no_cancel_was_accepted(db, monkeypatch):
    monkeypatch.setattr(paper_mod, "LEG_RELEASE_POLL_S", 0.0)
    broker = _SettlingBroker(
        settle_after=0,
        first_close_error=RuntimeError("insufficient qty available for order"),
        cancel_error=_api_error(422, "order is not cancelable", code=42210000),
    )
    ex, trades, tid = await _open(db, broker, entered=True)
    waited = []

    async def _spy(*a, **k):
        waited.append(a)

    monkeypatch.setattr(ex, "_await_legs_released", _spy)
    # P.101 review 5 (deliberate update) — see the case above.
    assert await ex.close(tid, reason="MAX_HOLD") is True
    assert waited == []


# ────────── INC-1 — one refused sweep warns; two in a row alarm ──────────


class _Closer:
    def __init__(self, results):
        self.results = list(results)
        self.calls: list[tuple[int, str]] = []

    async def __call__(self, tid, *, reason):
        self.calls.append((tid, reason))
        return self.results.pop(0) if self.results else False


class _Audit:
    def __init__(self):
        self.rows: list[tuple[str, dict]] = []

    async def record(self, *, action, user="system", payload=None):
        self.rows.append((action, payload or {}))

    def actions(self) -> list[str]:
        return [a for a, _ in self.rows]


def _row(tid, *, sm_state="ENTERED"):
    return SimpleNamespace(
        id=tid, symbol="SPY", status="OPEN", sm_state=sm_state,
        max_hold_seconds=3600, signal_tags=[],
        entry_time=datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=3),
    )


def _sweeper(rows, closer):
    by_id = {r.id: r for r in rows}

    async def _list_open():
        return [r for r in by_id.values() if r.status == "OPEN"]

    async def _get(tid):
        return by_id.get(tid)

    return SimpleNamespace(
        executor=SimpleNamespace(
            trades=SimpleNamespace(list_open=_list_open, get=_get),
            close=closer,
        ),
        audit=_Audit(),
    ), by_id


@pytest.mark.asyncio
async def test_alarm_only_when_the_next_sweep_is_refused_too():
    fake, _ = _sweeper([_row(1)], _Closer([False, False]))

    await StrategyOrchestrator._sweep_max_hold_from_db(fake)
    assert fake.audit.actions() == []
    await StrategyOrchestrator._sweep_max_hold_from_db(fake)
    assert fake.audit.actions() == ["TRADE_CLOSE_FAILED"]


@pytest.mark.asyncio
async def test_a_successful_close_resets_the_count():
    closer = _Closer([False, True, False])
    fake, _ = _sweeper([_row(2)], closer)

    await StrategyOrchestrator._sweep_max_hold_from_db(fake)  # refused (warn)
    await StrategyOrchestrator._sweep_max_hold_from_db(fake)  # ok
    await StrategyOrchestrator._sweep_max_hold_from_db(fake)  # refused: a FIRST again
    assert "TRADE_CLOSE_FAILED" not in fake.audit.actions()


@pytest.mark.asyncio
async def test_a_row_that_leaves_open_is_forgotten():
    fake, by_id = _sweeper([_row(3)], _Closer([False]))
    await StrategyOrchestrator._sweep_max_hold_from_db(fake)
    assert 3 in fake._close_fail_first_seen

    by_id[3].status = "CLOSED"  # a stop fill closed it
    await StrategyOrchestrator._sweep_max_hold_from_db(fake)
    assert 3 not in fake._close_fail_first_seen


@pytest.mark.asyncio
async def test_pending_entry_refusals_alarm_only_after_a_long_wait():
    fake, _ = _sweeper([_row(4, sm_state="PENDING_FILL")], _Closer([]))

    for _ in range(3):
        await StrategyOrchestrator._sweep_max_hold_from_db(fake)
    assert fake.audit.actions() == []

    import app.modules.strategies.orchestrator as orch_mod

    fake._close_fail_first_seen[4] = (
        time.monotonic() - orch_mod.PENDING_ENTRY_CANCEL_ALARM_S - 1
    )
    await StrategyOrchestrator._sweep_max_hold_from_db(fake)
    assert fake.audit.actions() == ["TRADE_CLOSE_FAILED"]
    payload = fake.audit.rows[0][1]
    assert payload["pending_entry"] is True
    assert "cancel" in payload["note"]


# ────────── the re-adopt audit says which door the orphan came through ──────────


class _ReconBroker:
    def __init__(self, own_order, qty):
        self.own_order = own_order
        self.qty = qty

    async def list_orders(self, *, status="all", limit=200, after=None):
        return [self.own_order]

    async def list_positions(self):
        return [SimpleNamespace(symbol="SPY", qty=self.qty)]

    async def get_quote(self, symbol):
        return None


@pytest.mark.asyncio
@pytest.mark.parametrize("prior", ["CANCELED", "CLOSED"])
async def test_readopt_audit_carries_the_prior_status(db, prior):
    broker = _Broker()
    ex, trades, tid = await _open(db, broker, entered=True)
    filled_at = datetime.now(UTC) - timedelta(hours=1)
    await trades.update_fields(
        tid, status=prior, sm_state=prior,
        reason="NEVER_FILLED" if prior == "CANCELED" else "MAX_HOLD",
        entry_time=filled_at.replace(tzinfo=None) - timedelta(minutes=1),
    )
    own = SimpleNamespace(
        id="ent-1", symbol="SPY", side="BUY", qty=10, status="filled",
        order_type="market", filled_avg_price=100.3, filled_at=filled_at,
        submitted_at=filled_at, client_order_id="", legs=[],
    )
    audit = _Audit()

    out = await Reconciler(
        alpaca=_ReconBroker(own, 10), trades=trades, audit_logger=audit
    ).run_once()

    assert out["readopted"] == 1
    payload = dict(audit.rows)["RECONCILED_ORPHAN_READOPTED"]
    assert payload["prior_status"] == prior
    if prior == "CANCELED":
        assert "canceled" in payload["note"]
    else:
        assert "never executed" in payload["note"]


# ═══════════ adversarial review of the Batch 1 diff — the confirmed fixes ═══════════


@pytest.mark.asyncio
async def test_a_partial_entry_fill_cancels_the_unfilled_rest_and_keeps_the_row(db):
    broker = _Broker(
        entry_reads=[_ref("ent-1", "partially_filled", filled_qty=4, fap=100.1)]
    )
    ex, trades, tid = await _open(db, broker, entered=False)

    assert await ex.close(tid, reason="MAX_HOLD") is False
    row = await trades.get(tid)
    assert (row.status, row.sm_state) == ("OPEN", "PENDING_FILL")
    assert broker.cancels() == ["ent-1"]


@pytest.mark.asyncio
async def test_the_reconciler_books_an_entry_that_ended_after_a_partial_fill(db):
    broker = _Broker()
    ex, trades, tid = await _open(db, broker, entered=False)
    own = SimpleNamespace(
        id="ent-1", symbol="SPY", side="BUY", qty=10, status="canceled",
        order_type="limit", filled_avg_price=100.2, filled_qty=4, filled_at=None,
        submitted_at=datetime.now(UTC) - timedelta(minutes=5),
        client_order_id="", legs=[],
    )

    await Reconciler(
        alpaca=_ReconBroker(own, 4), trades=trades, audit_logger=_Audit()
    ).run_once()

    row = await trades.get(tid)
    assert (row.status, row.sm_state, row.qty) == ("OPEN", "ENTERED", 4)
    assert row.entry_price == pytest.approx(100.2)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "no_answer",
    [ac.AlpacaCircuitOpen("circuit open"), ConnectionError("getaddrinfo failed")],
)
async def test_the_leg_fetch_budget_is_not_spent_while_the_broker_cannot_answer(
    db, no_answer
):
    class _Unreachable(_Broker):
        down = True

        async def get_order(self, order_id, *, nested=False):
            self.events.append(("get_order", order_id, nested))
            if self.down:
                raise no_answer
            return await super().get_order(order_id, nested=nested)

    broker = _Unreachable(close_errors=[RuntimeError("rejected")] * 40)
    ex, trades, tid = await _open(db, broker, entered=True)
    ex._forget_trade(tid)

    for _ in range(5):
        assert await ex.close(tid, reason="MAX_HOLD") is False
    assert ex._index_fetch_attempts.get(tid, 0) == 0

    broker.down = False
    await ex.close(tid, reason="MAX_HOLD")
    assert {"ent-1-tp", "ent-1-sl"} <= ex._trade_order_ids.get(tid, set())


UUID_ID = "0b0f3c52-6f0a-4c2f-9d51-1c2d3e4f5a6b"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("order_id", "error"),
    [
        (UUID_ID, _api_error(404, "order not found", code=40410000)),
        ("demo-1a2b3c4d5e6f7a8b", ValueError("badly formed hexadecimal UUID string")),
    ],
)
async def test_an_order_this_account_does_not_have_does_not_strike_the_breaker(
    order_id, error
):
    c = _real_client()
    c._trading_client.get_order_by_id.side_effect = error
    for _ in range(ac.CB_FAILURE_THRESHOLD + 2):
        with pytest.raises(Exception):
            await c.get_order(order_id)
    assert c._cb_failures == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [RuntimeError("500 internal"), ValueError("bad json")])
async def test_a_failing_order_read_still_strikes_the_breaker(error):
    c = _real_client()
    c._trading_client.get_order_by_id.side_effect = error
    with pytest.raises(type(error)):
        await c.get_order(UUID_ID)
    assert c._cb_failures == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("entered", [False, True])
async def test_a_demo_row_left_open_in_paper_is_finished_without_touching_the_broker(
    db, entered
):
    broker = _Broker()
    ex, trades, tid = await _open(db, broker, entered=entered)
    await trades.update_fields(tid, alpaca_order_id="demo-1a2b3c4d5e6f7a8b")

    assert await ex.close(tid, reason="MAX_HOLD") is True
    row = await trades.get(tid)
    assert (row.status, row.reason) == ("CANCELED", "ORDER_NOT_AT_BROKER")
    assert broker.events == []


class _DemoLikeBroker:
    """DEMO-shaped: the entry fills inside submit, and there are no order reads."""

    def __init__(self, *, close_error=None):
        self.close_error = close_error
        self.closes: list[tuple] = []

    async def submit_bracket(self, req):
        now = datetime.now(UTC)
        return OrderRef(
            id="demo-1a2b3c4d5e6f7a8b", client_order_id="c-demo", symbol=req.symbol,
            side=req.side, qty=req.qty, status="filled", submitted_at=now,
            filled_at=now, filled_avg_price=100.05,
        )

    async def get_account(self):
        return SimpleNamespace(equity=10_000_000.0)

    async def close_position(self, symbol, qty=None):
        self.closes.append((symbol, qty))
        if self.close_error is not None:
            raise self.close_error
        return SimpleNamespace(id="close-1", filled_avg_price=101.0)

    async def get_quote(self, symbol):
        return None


async def _demo_open(db, broker):
    trades = TradesRepo(db)
    ex = PaperExecutor(
        alpaca=broker, trades=trades, slippage=SlippageRepo(db), mode="DEMO"
    )
    res = await ex.submit(_plan(), signal_score=0.7, signal_tags=["t"])
    assert res is not None
    return ex, trades, res.trade_id


@pytest.mark.asyncio
async def test_demo_submit_books_the_entry_fill_the_broker_reported(db):
    ex, trades, tid = await _demo_open(db, _DemoLikeBroker())
    row = await trades.get(tid)
    assert (row.status, row.sm_state) == ("OPEN", "ENTERED")
    assert row.entry_price == pytest.approx(100.05)


@pytest.mark.asyncio
async def test_a_demo_close_whose_virtual_position_died_with_a_restart_finishes(db):
    broker = _DemoLikeBroker(close_error=ValueError("no open virtual position for SPY"))
    ex, trades, tid = await _demo_open(db, broker)

    assert await ex.close(tid, reason="MAX_HOLD") is True
    row = await trades.get(tid)
    assert (row.status, row.reason) == ("CANCELED", "ORPHANED_AT_RESTART_DEMO")
    assert broker.closes == [("SPY", 10)]


@pytest.mark.asyncio
async def test_a_cancel_during_the_leg_wait_still_sends_the_retry(db, monkeypatch):
    import asyncio

    # P.101 review 5 (deliberate update) — the legs settle before the first
    # close (they never did with settle_after=999, and nothing would be sent).
    broker = _SettlingBroker(
        settle_after=0,
        first_close_error=RuntimeError("insufficient qty available for order"),
    )
    ex, trades, tid = await _open(db, broker, entered=True)

    async def _stopped(*_a, **_k):
        raise asyncio.CancelledError()

    monkeypatch.setattr(ex, "_await_legs_released", _stopped)
    with pytest.raises(asyncio.CancelledError):
        await ex.close(tid, reason="MAX_HOLD")
    assert broker.names().count("close_position") == 2


@pytest.mark.asyncio
async def test_the_strategys_own_refusal_in_the_same_tick_does_not_alarm():
    fake, by_id = _sweeper([_row(5)], _Closer([False, False, False]))
    slot = SimpleNamespace(strategy=SimpleNamespace(id="S"), open_trade_ids={5})

    await StrategyOrchestrator._sweep_max_hold_from_db(fake)            # tick 1
    await StrategyOrchestrator._enforce_max_hold(fake, slot, by_id[5])  # same tick
    assert fake.audit.actions() == []
    await StrategyOrchestrator._sweep_max_hold_from_db(fake)            # tick 2
    assert fake.audit.actions() == ["TRADE_CLOSE_FAILED"]


@pytest.mark.asyncio
async def test_a_refused_close_after_the_entry_is_booked_counts_as_a_first_refusal():
    fake, by_id = _sweeper([_row(6, sm_state="PENDING_FILL")], _Closer([]))
    await StrategyOrchestrator._sweep_max_hold_from_db(fake)
    await StrategyOrchestrator._sweep_max_hold_from_db(fake)

    by_id[6].sm_state = "ENTERED"  # the reconciler booked the entry fill
    await StrategyOrchestrator._sweep_max_hold_from_db(fake)
    assert fake.audit.actions() == []
    await StrategyOrchestrator._sweep_max_hold_from_db(fake)
    assert fake.audit.actions() == ["TRADE_CLOSE_FAILED"]
    assert fake.audit.rows[0][1]["pending_entry"] is False


@pytest.mark.asyncio
async def test_an_entry_cancel_still_unconfirmed_in_the_last_minutes_alarms_once():
    from datetime import date
    from zoneinfo import ZoneInfo

    et = ZoneInfo("America/New_York")
    fake, _ = _sweeper([_row(9, sm_state="PENDING_FILL")], _Closer([]))
    fake.executor.mode = "PAPER"
    fake.slots = {}

    await StrategyOrchestrator._eod_flatten_pass(
        fake, now_et=datetime(2026, 9, 11, 15, 51, tzinfo=et)
    )
    assert fake.audit.actions() == []
    fake._eod_cancel_first_refused[(9, date(2026, 9, 11))] -= 200  # began minutes ago

    for minute in (56, 57):
        await StrategyOrchestrator._eod_flatten_pass(
            fake, now_et=datetime(2026, 9, 11, 15, minute, tzinfo=et)
        )
    assert fake.audit.actions() == ["TRADE_CLOSE_FAILED"]
    payload = fake.audit.rows[0][1]
    assert (payload["reason"], payload["pending_entry"]) == ("EOD_UNFILLED", True)


@pytest.mark.asyncio
async def test_the_sweep_leaves_another_modes_rows_alone():
    closer = _Closer([True, True])
    demo_row, paper_row = _row(7), _row(8)
    demo_row.source, paper_row.source = "DEMO", "PAPER"
    fake, _ = _sweeper([demo_row, paper_row], closer)
    fake.executor.mode = "PAPER"

    await StrategyOrchestrator._sweep_max_hold_from_db(fake)
    assert [tid for tid, _ in closer.calls] == [8]
