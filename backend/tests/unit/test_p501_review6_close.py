"""Round-6 review fixes — the executor close path under cancellation / refusal.

- confirmed #2: stop() cancelling close() after the bracket legs were
  cancelled (during the cancel loop, the pre-close legs wait, or the recount
  after a refused close) left the position with no stop, no target, no close
  and no guard. Every such wait now sends the readable residual (guarded)
  before honouring the cancel.
- confirmed #10: the retry sent on stop swallowed a BrokerCallTimeout, so a
  close that may have landed left no guard and the next close re-sent it.
- split #0: the wait after a refused close (_await_legs_released) is bounded.
- unverified #3: the retry after a refused close sends the RECOUNTED residual.
- unverified #5: an accepted close is persisted as a guard before the row
  write, and a fresh process honours it.
- unverified #6: the close-fill read-back wants the residual qty, not the
  row's.
- settled_exit_legs(why=) says why it returned None.

Round 7 (strengthened): the timed-out residual on stop is written to the
store directly (not only by a scheduled task that shutdown may never run);
a second stop during the residual handling; the symbol every guard-writing
close path records (the late-close listener matches on it); DEMO records no
guard.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import app.modules.executor.paper as paper_mod
from app.modules.executor.paper import PaperExecutor
from app.modules.market_data.alpaca_client import BrokerCallTimeout
from app.modules.market_data.models import OrderRef, Quote
from tests.unit.test_p50_close_paths import _Broker as _PaperBroker
from tests.unit.test_p50_close_paths import _open

HELD = "insufficient qty available for order"


# ───────────────────────────── harness ─────────────────────────────


class _Log:
    """Stands in for paper.py's structlog logger; records every call."""

    def __init__(self):
        self.events: list[tuple[str, str, dict]] = []

    def __getattr__(self, level):
        def _rec(event=None, *a, **kw):
            self.events.append((level, event, kw))

        return _rec

    def names(self) -> list[str]:
        return [e[1] for e in self.events]


def _leg(lid, status, *, filled=0, px=None, side="SELL", order_type="limit"):
    return OrderRef(
        id=lid, client_order_id="", symbol="SPY", side=side, qty=10,
        status=status, submitted_at=datetime.now(UTC), filled_qty=filled,
        filled_avg_price=px, order_type=order_type,
    )


def _legs(status, *, sold=0, px=104.0):
    return [
        _leg("ent-1-tp", status, filled=sold, px=px if sold else None),
        _leg("ent-1-sl", status, order_type="stop"),
    ]


class _ScriptBroker(_PaperBroker):
    """Nested (leg) reads replay ``leg_reads`` — the last one repeats; an
    exception instance is raised. Non-nested reads of a close order return
    ``close_reads[order_id]`` when given."""

    def __init__(self, leg_reads, *, close_reads=None, **kw):
        super().__init__(**kw)
        self.leg_reads = list(leg_reads)
        self.close_reads = dict(close_reads or {})
        self.nested_reads = 0

    async def get_order(self, order_id, *, nested=False):
        self.events.append(("get_order", order_id, nested))
        if not nested and order_id in self.close_reads:
            return self.close_reads[order_id]
        if nested:
            self.nested_reads += 1
        legs = self.leg_reads.pop(0) if len(self.leg_reads) > 1 else self.leg_reads[0]
        if isinstance(legs, BaseException):
            raise legs
        return OrderRef(
            id=order_id, client_order_id="", symbol="SPY", side="BUY", qty=10,
            status="filled", submitted_at=datetime.now(UTC), filled_qty=10,
            filled_avg_price=100.0, legs=legs,
        )

    def close_qtys(self) -> list:
        return [e[2] for e in self.events if e[0] == "close_position"]


async def _until(pred, *, what: str):
    for _ in range(5000):
        if pred():
            return
        await asyncio.sleep(0.001)
    raise AssertionError(f"timed out waiting for {what}")


async def _stopped(*_a, **_k):
    raise asyncio.CancelledError()


async def _noop(*_a, **_k):
    return None


# ───────── confirmed #2 — a stop during the pre-close legs wait ─────────


@pytest.mark.asyncio
async def test_a_stop_during_the_pre_close_leg_wait_sends_the_residual_under_a_guard(
    db, monkeypatch
):
    """review 6 confirmed #2 — legs held on the first read, released after:
    the cancel lands in the poll sleep and the full 10 go out, guarded."""
    monkeypatch.setattr(paper_mod, "LEG_RELEASE_POLL_S", 30.0)
    broker = _ScriptBroker([_legs("pending_cancel"), _legs("canceled")])
    ex, trades, tid = await _open(db, broker, entered=True)

    task = asyncio.create_task(ex.close(tid, reason="EOD_FLATTEN"))
    await _until(lambda: broker.nested_reads >= 1, what="the first leg read")
    await asyncio.sleep(0.01)  # parked in the 30s poll sleep
    assert broker.close_qtys() == []
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert broker.close_qtys() == [10]
    assert broker.nested_reads == 2  # the wait=False re-read on stop
    assert tid in ex._close_unverified
    (entry,) = ex._close_unverified_meta[tid]
    assert (entry["qty"], entry["order_id"], entry["symbol"]) == (10, "close-1", "SPY")
    assert tid not in ex._closing  # the claim is released
    assert (await trades.get(tid)).status == "OPEN"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "on_stop_read",
    [
        _legs("pending_cancel"),                      # still working
        RuntimeError("broker down"),                  # unreadable
        [_leg("ent-1-tp", "filled", filled=10, px=104.0),
         _leg("ent-1-sl", "canceled", order_type="stop")],  # sold the rest
    ],
    ids=["legs-stuck", "legs-unreadable", "legs-sold-all"],
)
async def test_a_stop_during_the_pre_close_wait_sends_nothing_it_cannot_count(
    db, monkeypatch, on_stop_read
):
    """review 6 confirmed #2 (variant) — no readable residual: nothing is
    sent, and the skip is logged instead of passing silently."""
    monkeypatch.setattr(paper_mod, "LEG_RELEASE_POLL_S", 30.0)
    rec = _Log()
    monkeypatch.setattr(paper_mod, "log", rec)
    broker = _ScriptBroker([_legs("pending_cancel"), on_stop_read])
    ex, trades, tid = await _open(db, broker, entered=True)

    task = asyncio.create_task(ex.close(tid, reason="EOD_FLATTEN"))
    await _until(lambda: broker.nested_reads >= 1, what="the first leg read")
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert broker.close_qtys() == []
    assert tid not in ex._close_unverified
    assert "paper.close_retry_skipped_on_stop" in rec.names()
    assert (await trades.get(tid)).status == "OPEN"


@pytest.mark.asyncio
async def test_a_stop_during_the_recount_after_a_refusal_sends_the_recounted_residual(
    db, monkeypatch
):
    """review 6 confirmed #2 (second site) — the recount after a refused
    close is cancelled mid-wait; the legs then read 4 sold, so 6 go out."""
    monkeypatch.setattr(paper_mod, "LEG_RELEASE_POLL_S", 30.0)
    broker = _ScriptBroker(
        [
            _legs("canceled"),                  # pre-close: released, 0 sold
            _legs("pending_cancel"),            # recount: still working -> sleeps
            _legs("canceled", sold=4),          # on-stop re-read
        ],
        close_errors=[RuntimeError(HELD)],
    )
    ex, trades, tid = await _open(db, broker, entered=True)
    monkeypatch.setattr(ex, "_await_legs_released", _noop)

    task = asyncio.create_task(ex.close(tid, reason="MAX_HOLD"))
    await _until(lambda: broker.nested_reads >= 2, what="the recount read")
    await asyncio.sleep(0.01)
    assert broker.close_qtys() == [10]
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert broker.close_qtys() == [10, 6]
    (entry,) = ex._close_unverified_meta[tid]
    assert (entry["qty"], entry["symbol"]) == (6, "SPY")


class _BlockingCancelBroker(_ScriptBroker):
    """The ``block_on``-th cancel never returns (stop() lands there)."""

    def __init__(self, *a, block_on: int, **kw):
        super().__init__(*a, **kw)
        self.block_on = block_on
        self.cancel_calls = 0

    async def cancel_order(self, order_id):
        self.cancel_calls += 1
        self.events.append(("cancel_order", order_id))
        if self.cancel_calls == self.block_on:
            await asyncio.Event().wait()


@pytest.mark.asyncio
async def test_a_stop_during_the_cancel_loop_after_an_accepted_cancel_closes_the_residual(
    db, monkeypatch
):
    """review 6 confirmed #2 (cancel-loop site) — one cancel was accepted
    when stop() arrived: the readable residual is sent and guarded."""
    broker = _BlockingCancelBroker([_legs("canceled")], block_on=2)
    ex, trades, tid = await _open(db, broker, entered=True)

    task = asyncio.create_task(ex.close(tid, reason="EOD_FLATTEN"))
    await _until(lambda: broker.cancel_calls >= 2, what="the second cancel")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert broker.close_qtys() == [10]
    assert tid in ex._close_unverified


@pytest.mark.asyncio
async def test_a_stop_before_any_cancel_was_accepted_sends_nothing(db, monkeypatch):
    """review 6 confirmed #2 (cancel-loop site) — nothing was cancelled, so
    the legs still protect the position: no close on stop."""
    broker = _BlockingCancelBroker([_legs("canceled")], block_on=1)
    ex, trades, tid = await _open(db, broker, entered=True)

    task = asyncio.create_task(ex.close(tid, reason="EOD_FLATTEN"))
    await _until(lambda: broker.cancel_calls >= 1, what="the first cancel")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert broker.close_qtys() == []
    assert broker.nested_reads == 0
    assert tid not in ex._close_unverified


# ───────── confirmed #2 — a second stop during the residual handling ─────────


_PARK = object()  # a leg read that never answers


class _GatedBroker(_ScriptBroker):
    """close_position (and any ``_PARK`` leg read) waits on a gate that the
    test opens; entries are counted so the test knows where the task sits."""

    def __init__(self, leg_reads, **kw):
        super().__init__(leg_reads, **kw)
        self.gate = asyncio.Event()
        self.at_broker = 0
        self.parked_reads = 0

    async def get_order(self, order_id, *, nested=False):
        if nested and self.leg_reads and self.leg_reads[0] is _PARK:
            self.leg_reads.pop(0)
            self.nested_reads += 1
            self.parked_reads += 1
            await self.gate.wait()
            raise AssertionError("a parked leg read was not cancelled")
        return await super().get_order(order_id, nested=nested)

    async def close_position(self, symbol, qty=None):
        self.events.append(("close_position", symbol, qty))
        self.at_broker += 1
        await self.gate.wait()
        return SimpleNamespace(id=f"close-{self.at_broker}", filled_avg_price=None,
                               status="accepted")


def _assert_one_guarded_idless_close(ex, broker, tid):
    assert broker.close_qtys() == [10]
    assert tid in ex._close_unverified
    (entry,) = ex._close_unverified_meta[tid]
    assert (entry["qty"], entry["order_id"], entry["symbol"]) == (10, None, "SPY")
    assert tid not in ex._closing
    # The symbol is what lets a late answer find this close.
    ex._on_late_close("SPY", "late-1", "10")
    assert entry["order_id"] == "late-1"


@pytest.mark.asyncio
async def test_a_second_stop_while_the_residual_close_is_at_the_broker_leaves_one_guarded_close(
    db, monkeypatch
):
    """review 6 confirmed #2 (second cancellation) — stop() in the leg wait,
    then again while the residual close is at the broker: one close of 10,
    guarded with its symbol, and the claim is released."""
    monkeypatch.setattr(paper_mod, "LEG_RELEASE_POLL_S", 30.0)
    broker = _GatedBroker([_legs("pending_cancel"), _legs("canceled")])
    ex, trades, tid = await _open(db, broker, entered=True)

    task = asyncio.create_task(ex.close(tid, reason="EOD_FLATTEN"))
    await _until(lambda: broker.nested_reads >= 1, what="the first leg read")
    await asyncio.sleep(0.01)  # parked in the 30s poll sleep
    task.cancel()
    await _until(lambda: broker.at_broker >= 1, what="the residual close at the broker")
    task.cancel()
    broker.gate.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert broker.nested_reads == 2
    _assert_one_guarded_idless_close(ex, broker, tid)
    assert (await trades.get(tid)).status == "OPEN"


@pytest.mark.asyncio
async def test_a_second_stop_during_the_residual_leg_re_read_sends_nothing_and_says_so(
    db, monkeypatch
):
    """review 6 confirmed #2 (second cancellation) — stop() in the leg wait,
    then again during the wait=False re-read: nothing readable, so no close,
    the skip is logged and the claim is released."""
    monkeypatch.setattr(paper_mod, "LEG_RELEASE_POLL_S", 30.0)
    rec = _Log()
    monkeypatch.setattr(paper_mod, "log", rec)
    broker = _GatedBroker([_legs("pending_cancel"), _PARK, _legs("canceled")])
    ex, trades, tid = await _open(db, broker, entered=True)

    task = asyncio.create_task(ex.close(tid, reason="EOD_FLATTEN"))
    await _until(lambda: broker.nested_reads >= 1, what="the first leg read")
    await asyncio.sleep(0.01)
    task.cancel()
    await _until(lambda: broker.parked_reads >= 1, what="the on-stop re-read")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    broker.gate.set()

    assert broker.close_qtys() == []
    assert "paper.close_retry_skipped_on_stop" in rec.names()
    assert tid not in ex._close_unverified
    assert tid not in ex._closing
    assert (await trades.get(tid)).status == "OPEN"


@pytest.mark.asyncio
async def test_a_stop_while_the_close_is_at_the_broker_guards_it_with_its_symbol(
    db, monkeypatch
):
    """review 6 confirmed #0/#2 (_send_close CancelledError path) — a close
    cancelled at the broker may have landed: guarded with qty 10 and SPY."""
    broker = _GatedBroker([_legs("canceled")])
    ex, trades, tid = await _open(db, broker, entered=True)

    task = asyncio.create_task(ex.close(tid, reason="MAX_HOLD"))
    await _until(lambda: broker.at_broker >= 1, what="the close at the broker")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    _assert_one_guarded_idless_close(ex, broker, tid)
    assert (await trades.get(tid)).status == "OPEN"


@pytest.mark.asyncio
async def test_a_demo_close_cancelled_at_the_broker_records_no_guard(db, monkeypatch):
    """review 6 confirmed #0/#2 (_send_close DEMO gate, review 8 test round) — DEMO records no guard for a close cancelled at the broker."""
    monkeypatch.setattr(paper_mod, "CLOSE_FILL_POLL_DELAY_S", 0.0)
    broker = _GatedBroker([_legs("canceled")])
    ex, trades, tid = await _open(db, broker, entered=True)
    ex.mode = "DEMO"

    task = asyncio.create_task(ex.close(tid, reason="MAX_HOLD"))
    await _until(lambda: broker.at_broker >= 1, what="the close at the broker")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)

    assert broker.close_qtys() == [10]
    assert tid not in ex._close_unverified
    assert tid not in ex._close_unverified_meta
    assert tid not in ex._closing
    # Nothing holds the next close back.
    broker.gate.set()
    assert await asyncio.wait_for(ex.close(tid, reason="MAX_HOLD"), 10) is True
    assert broker.close_qtys() == [10, 10]
    assert (await trades.get(tid)).status == "CLOSED"


@pytest.mark.asyncio
async def test_an_accepted_close_fills_the_symbol_into_the_id_less_entry_it_answers(
    db, monkeypatch
):
    """review 6 confirmed #0 (id-known record) — a close first noted with no
    symbol and no id is answered with close-1: the one entry gains the id and
    SPY, in memory and in the store."""
    broker = _LiveCloseBroker()
    ex, trades, tid = await _open(db, _ScriptBroker([_legs("canceled")]), entered=True)
    ex.alpaca = broker
    es = _wire_store(ex)

    ex.note_close_in_flight(tid, qty=10)  # an older caller: no symbol
    (entry,) = ex._close_unverified_meta[tid]
    assert (entry["order_id"], entry["symbol"]) == (None, None)

    await ex._send_close(tid, "SPY", 10)

    (entry,) = ex._close_unverified_meta[tid]
    assert (entry["qty"], entry["order_id"], entry["symbol"]) == (10, "close-1", "SPY")
    (stored,) = es.d["executor_guards:PAPER"]["close_unverified_meta"][str(tid)]
    assert (stored["order_id"], stored["symbol"]) == ("close-1", "SPY")

    # A symbol already recorded is not replaced by a later answer.
    ex.note_close_in_flight(tid, qty=4, symbol="SPY")
    ex._record_close_meta(tid, 4, "close-2", symbol="QQQ")
    assert [(e["order_id"], e["symbol"]) for e in ex._close_unverified_meta[tid]] == [
        ("close-1", "SPY"), ("close-2", "SPY"),
    ]
    await asyncio.gather(*list(ex._guard_persist_tasks))


# ───────── confirmed #10 — a timed-out retry on stop is guarded ─────────


@pytest.mark.asyncio
async def test_a_timed_out_retry_on_stop_is_guarded_and_never_resent(db, monkeypatch):
    """review 6 confirmed #10 — held-qty refusal, stop() in the leg wait, the
    retry times out: the guard holds qty 10 and a later close sends nothing."""
    rec = _Log()
    monkeypatch.setattr(paper_mod, "log", rec)
    broker = _ScriptBroker(
        [_legs("canceled")],
        close_errors=[RuntimeError(HELD), BrokerCallTimeout("close_position outcome unknown")],
    )
    ex, trades, tid = await _open(db, broker, entered=True)
    monkeypatch.setattr(ex, "_await_legs_released", _stopped)

    with pytest.raises(asyncio.CancelledError):
        await ex.close(tid, reason="MAX_HOLD")

    assert broker.close_qtys() == [10, 10]
    assert tid in ex._close_unverified
    (entry,) = ex._close_unverified_meta[tid]
    assert (entry["qty"], entry["order_id"], entry["symbol"]) == (10, None, "SPY")
    assert "paper.close_outcome_unknown_on_stop" in rec.names()

    monkeypatch.setattr(ex, "_await_legs_released", _noop)
    assert await ex.close(tid, reason="MAX_HOLD") is False
    assert broker.close_qtys() == [10, 10]  # no third close
    assert (await trades.get(tid)).status == "OPEN"


class _ES:
    """Dict-backed engine_state repo."""

    def __init__(self):
        self.d: dict = {}

    async def get(self, k):
        return self.d.get(k)

    async def set(self, k, v):
        self.d[k] = v


def _wire_store(ex, *, mode: str = "PAPER") -> _ES:
    """Give an opened executor a store, as at boot: the store is first read
    by the close itself."""
    es = _ES()
    ex.mode = mode
    ex._engine_state_repo = es
    ex._guards_loaded = False
    return es


def _held_then_timeout_broker():
    return _ScriptBroker(
        [_legs("canceled")],
        close_errors=[RuntimeError(HELD), BrokerCallTimeout("close_position outcome unknown")],
    )


@pytest.mark.asyncio
async def test_a_timed_out_retry_on_stop_is_in_the_store_before_the_stop_is_honoured(
    db, monkeypatch
):
    """review 6 confirmed #10 (strengthened; review 8 test round: no brittle precondition) — the guard is in the store before the stop is honoured."""
    broker = _held_then_timeout_broker()
    ex, trades, tid = await _open(db, broker, entered=True)
    es = _wire_store(ex)
    monkeypatch.setattr(ex, "_await_legs_released", _stopped)

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(ex.close(tid, reason="MAX_HOLD"), 10)

    # Shutdown: any guard write that is only scheduled never gets to run.
    # (However the branch writes the guard, it must be in the store by the
    # time the stop is honoured.)
    pending = [t for t in ex._guard_persist_tasks if not t.done()]
    for t in pending:
        t.cancel()
    await asyncio.gather(*pending, return_exceptions=True)

    assert broker.close_qtys() == [10, 10]
    stored = es.d.get("executor_guards:PAPER") or {}
    assert str(tid) in (stored.get("close_unverified") or {}), (
        "the timed-out residual's guard was not in the store when the stop was honoured"
    )
    entries = (stored.get("close_unverified_meta") or {}).get(str(tid)) or []
    assert len(entries) == 1, entries
    (entry,) = entries
    assert (entry["qty"], entry["order_id"], entry["symbol"]) == (10, None, "SPY")
    assert isinstance(entry["at"], str)

    fresh = PaperExecutor(
        alpaca=broker, trades=trades, slippage=MagicMock(), mode="PAPER",
        engine_state_repo=es,
    )
    await fresh.hydrate_guards()
    fresh._on_late_close("SPY", "late-1", "10")
    (restored,) = fresh._close_unverified_meta[tid]
    assert (restored["order_id"], restored["symbol"]) == ("late-1", "SPY")
    await asyncio.gather(*list(fresh._guard_persist_tasks), return_exceptions=True)


@pytest.mark.asyncio
async def test_a_timed_out_retry_on_stop_in_demo_records_no_guard(db, monkeypatch):
    """review 6 confirmed #10 (DEMO gate) — a virtual broker's timed-out
    residual on stop is logged but records no guard and writes nothing."""
    rec = _Log()
    monkeypatch.setattr(paper_mod, "log", rec)
    broker = _held_then_timeout_broker()
    ex, trades, tid = await _open(db, broker, entered=True)
    es = _wire_store(ex, mode="DEMO")
    monkeypatch.setattr(ex, "_await_legs_released", _stopped)

    with pytest.raises(asyncio.CancelledError):
        await ex.close(tid, reason="MAX_HOLD")

    assert broker.close_qtys() == [10, 10]
    assert "paper.close_outcome_unknown_on_stop" in rec.names()
    assert tid not in ex._close_unverified
    assert tid not in ex._close_unverified_meta
    assert not ex._guard_persist_tasks
    assert es.d == {}
    assert tid not in ex._closing


@pytest.mark.asyncio
async def test_a_refused_retry_on_stop_is_logged_and_leaves_no_guard(db, monkeypatch):
    """review 6 confirmed #10 — a retry the broker refused (nothing landed)
    is logged, not swallowed, and records no guard."""
    rec = _Log()
    monkeypatch.setattr(paper_mod, "log", rec)
    broker = _ScriptBroker(
        [_legs("canceled")],
        close_errors=[RuntimeError(HELD), RuntimeError("insufficient buying power")],
    )
    ex, trades, tid = await _open(db, broker, entered=True)
    monkeypatch.setattr(ex, "_await_legs_released", _stopped)

    with pytest.raises(asyncio.CancelledError):
        await ex.close(tid, reason="MAX_HOLD")

    assert broker.close_qtys() == [10, 10]
    assert tid not in ex._close_unverified
    assert "paper.close_retry_on_stop_failed" in rec.names()


# ───────── split #0 — the post-refusal wait is bounded ─────────


class _RegressingBroker(_PaperBroker):
    """Legs read released for the first ``released_for`` nested reads, then
    working again for good."""

    def __init__(self, *, released_for, first_close_error):
        super().__init__(close_errors=[first_close_error])
        self.released_for = released_for
        self.nested_reads = 0

    async def get_order(self, order_id, *, nested=False):
        self.events.append(("get_order", order_id, nested))
        if nested:
            self.nested_reads += 1
        status = "canceled" if self.nested_reads <= self.released_for else "held"
        return OrderRef(
            id=order_id, client_order_id="", symbol="SPY", side="BUY", qty=10,
            status="filled", submitted_at=datetime.now(UTC), filled_qty=10,
            filled_avg_price=100.1, legs=_legs(status),
        )


@pytest.mark.asyncio
async def test_the_post_refusal_leg_wait_is_bounded(db, monkeypatch):
    """review 6 split #0 — _await_legs_released stops after
    LEG_RELEASE_POLL_ATTEMPTS reads, and no retry goes out while legs work."""
    monkeypatch.setattr(paper_mod, "LEG_RELEASE_POLL_S", 0.0)
    broker = _RegressingBroker(released_for=1, first_close_error=RuntimeError(HELD))
    ex, trades, tid = await _open(db, broker, entered=True)
    released_waits = []
    real_wait = ex._await_legs_released

    async def _counted(*a, **k):
        released_waits.append(broker.nested_reads)
        await real_wait(*a, **k)
        released_waits.append(broker.nested_reads)

    monkeypatch.setattr(ex, "_await_legs_released", _counted)

    assert await ex.close(tid, reason="MAX_HOLD") is False
    n = paper_mod.LEG_RELEASE_POLL_ATTEMPTS
    closes = [i for i, e in enumerate(broker.events) if e[0] == "close_position"]
    reads = [i for i, e in enumerate(broker.events) if e[0] == "get_order" and e[2]]
    assert len(closes) == 1
    assert sum(r < closes[0] for r in reads) == 1
    assert released_waits[1] - released_waits[0] == n  # the held-shares wait cap
    assert sum(r > closes[0] for r in reads) == n + (1 + n)  # + the bounded recount


# ───────── unverified #3 — the retry sends the recounted residual ─────────


@pytest.mark.asyncio
async def test_the_retry_after_a_refusal_sends_the_recounted_residual(db, monkeypatch):
    """review 6 unverified #3 — legs sold 4 before the close, 6 by the
    recount: close(6) refused, then close(4), booked at the blended price."""
    monkeypatch.setattr(paper_mod, "LEG_RELEASE_POLL_S", 0.0)
    broker = _ScriptBroker(
        [_legs("canceled", sold=4), _legs("canceled", sold=6)],
        close_errors=[RuntimeError(HELD)],
    )
    ex, trades, tid = await _open(db, broker, entered=True)

    assert await ex.close(tid, reason="MAX_HOLD") is True
    assert broker.close_qtys() == [6, 4]
    row = await trades.get(tid)
    assert row.status == "CLOSED"
    assert row.exit_price == pytest.approx((6 * 104.0 + 4 * 101.0) / 10)


@pytest.mark.asyncio
async def test_legs_that_sold_more_than_the_row_during_a_refusal_send_no_retry(
    db, monkeypatch
):
    """review 6 unverified #3 — the recount shows the legs sold more than the
    row: nothing more is sent and the row stays OPEN."""
    monkeypatch.setattr(paper_mod, "LEG_RELEASE_POLL_S", 0.0)
    broker = _ScriptBroker(
        [
            _legs("canceled", sold=4),
            [_leg("ent-1-tp", "filled", filled=10, px=104.0),
             _leg("ent-1-sl", "filled", filled=4, px=98.0, order_type="stop")],
        ],
        close_errors=[RuntimeError(HELD)],
    )
    ex, trades, tid = await _open(db, broker, entered=True)

    assert await ex.close(tid, reason="MAX_HOLD") is False
    assert broker.close_qtys() == [6]
    assert (await trades.get(tid)).status == "OPEN"


@pytest.mark.asyncio
async def test_legs_that_sold_the_rest_during_a_refusal_finish_the_row_from_their_fills(
    db, monkeypatch
):
    """review 6 unverified #3 — the recount shows the legs sold all 10: the
    row closes from the leg fills with no retry."""
    monkeypatch.setattr(paper_mod, "LEG_RELEASE_POLL_S", 0.0)
    broker = _ScriptBroker(
        [
            _legs("canceled", sold=4),
            [_leg("ent-1-tp", "filled", filled=10, px=104.0),
             _leg("ent-1-sl", "canceled", order_type="stop")],
        ],
        close_errors=[RuntimeError(HELD)],
    )
    ex, trades, tid = await _open(db, broker, entered=True)

    assert await ex.close(tid, reason="MAX_HOLD") is True
    assert broker.close_qtys() == [6]
    row = await trades.get(tid)
    assert (row.status, row.exit_price) == ("CLOSED", 104.0)


@pytest.mark.asyncio
async def test_a_stop_in_the_held_qty_wait_with_unreadable_legs_sends_no_retry(
    db, monkeypatch
):
    """review 6 unverified #3 — stop() in the held-qty wait while the legs
    cannot be read: only the refused first close went out; the skip is logged."""
    rec = _Log()
    monkeypatch.setattr(paper_mod, "log", rec)
    broker = _ScriptBroker(
        [_legs("canceled"), RuntimeError("broker down")],
        close_errors=[RuntimeError(HELD)],
    )
    ex, trades, tid = await _open(db, broker, entered=True)
    monkeypatch.setattr(ex, "_await_legs_released", _stopped)

    with pytest.raises(asyncio.CancelledError):
        await ex.close(tid, reason="MAX_HOLD")
    assert broker.close_qtys() == [10]
    assert tid not in ex._close_unverified
    assert "paper.close_retry_skipped_on_stop" in rec.names()


# ───────── unverified #5 — the guard is durable before the row write ─────────


class _LiveCloseBroker:
    def __init__(self):
        self.close_calls = 0

    async def close_position(self, symbol, qty=None):
        self.close_calls += 1
        return SimpleNamespace(id=f"close-{self.close_calls}", filled_avg_price=None,
                               status="accepted")

    async def list_orders(self, **_kw):
        return []

    async def list_positions(self):
        return []


def _live_executor(broker, es):
    row = SimpleNamespace(
        id=7, symbol="SPY", side="BUY", qty=10, status="OPEN", sm_state="ENTERED",
        alpaca_order_id="", entry_price=500.0,
    )
    trades = MagicMock()
    trades.get = AsyncMock(return_value=row)
    trades.update_fields = AsyncMock()
    trades.close_if_open = AsyncMock(return_value=True)
    trades.list_open = AsyncMock(return_value=[row])
    return PaperExecutor(
        alpaca=broker, trades=trades, slippage=MagicMock(), mode="LIVE",
        audit_logger=SimpleNamespace(record=AsyncMock()), engine_state_repo=es,
    )


async def _accepted_close_then_failed_row_write(monkeypatch):
    es = _ES()
    seen_at_row_write: list = []

    async def _dies(*_a, **_k):
        seen_at_row_write.append(dict(es.d.get("executor_guards:LIVE") or {}))
        raise RuntimeError("process died before the row write")

    monkeypatch.setattr(paper_mod, "close_trade_if_open", _dies)
    broker = _LiveCloseBroker()
    first = _live_executor(broker, es)
    assert await first.close(7, reason="MAX_HOLD") is False
    assert broker.close_calls == 1
    return es, broker, seen_at_row_write


@pytest.mark.asyncio
async def test_an_accepted_close_is_stored_before_the_row_write(monkeypatch):
    """review 6 unverified #5 — the guard (qty, order id, symbol) is already
    in engine_state when the row write runs."""
    _es, _broker, seen_at_row_write = await _accepted_close_then_failed_row_write(monkeypatch)
    (stored,) = seen_at_row_write
    assert "7" in stored["close_unverified"]
    (entry,) = stored["close_unverified_meta"]["7"]
    assert (entry["qty"], entry["order_id"]) == (10, "close-1")
    assert entry["symbol"] == "SPY"


@pytest.mark.asyncio
async def test_a_new_process_honours_the_stored_guard_without_a_boot_hydrate(monkeypatch):
    """review 6 unverified #5 — a fresh executor on the same store (its boot
    read never ran) reads the guard before sending, and refuses a resend."""
    es, broker, _seen = await _accepted_close_then_failed_row_write(monkeypatch)
    fresh = _live_executor(broker, es)
    assert fresh._close_unverified == {}
    assert await fresh.close(7, reason="MAX_HOLD") is False
    assert broker.close_calls == 1
    assert 7 in fresh._close_unverified


# ───────── unverified #6 — the fill read-back wants the residual qty ─────────


class _VenueBroker(_ScriptBroker):
    venue = "paper"

    async def peek_quote(self, symbol):
        return Quote(symbol=symbol, ts=datetime.now(UTC), bid=101.9, ask=102.1)

    async def close_position(self, symbol, qty=None):
        self.events.append(("close_position", symbol, qty))
        return SimpleNamespace(id="close-1", filled_avg_price=None, status="accepted")


@pytest.mark.asyncio
async def test_a_residual_close_filled_in_full_is_read_back_and_measured(db, monkeypatch):
    """review 6 unverified #6 — the legs sold 4; the close of 6 reads back
    filled 6 @ 101.5, which is the residual's full fill (not a partial of 10)."""
    monkeypatch.setattr(paper_mod, "CLOSE_FILL_POLL_DELAY_S", 0.0)
    close_ref = OrderRef(
        id="close-1", client_order_id="", symbol="SPY", side="SELL", qty=6,
        status="filled", submitted_at=datetime.now(UTC), filled_qty=6,
        filled_avg_price=101.5,
    )
    broker = _VenueBroker(
        [_legs("canceled", sold=4)], close_reads={"close-1": close_ref}
    )
    ex, trades, tid = await _open(db, broker, entered=True)

    assert await ex.close(tid, reason="MAX_HOLD") is True
    assert broker.close_qtys() == [6]
    row = await trades.get(tid)
    assert row.reason == "MAX_HOLD"
    assert row.exit_price == pytest.approx((4 * 104.0 + 6 * 101.5) / 10)
    assert row.exit_slippage_bps is not None


# ───────── settled_exit_legs(why=) ─────────


def _why_executor(broker):
    trades = MagicMock()
    return PaperExecutor(alpaca=broker, trades=trades, slippage=MagicMock(), mode="PAPER")


def _why_trade():
    return SimpleNamespace(id=7, symbol="SPY", side="BUY", qty=10, alpaca_order_id="ent-1")


@pytest.mark.asyncio
@pytest.mark.parametrize("wait", [False, True])
async def test_settled_exit_legs_says_which_legs_are_still_working(monkeypatch, wait):
    """review 6 — why["reason"] is "working" with the exit legs that can still
    fill (a released leg and an entry-side leg are not listed)."""
    monkeypatch.setattr(paper_mod, "LEG_RELEASE_POLL_S", 0.0)
    broker = _ScriptBroker([[
        _leg("ent-1-tp", "pending_cancel"),
        _leg("ent-1-sl", "canceled", order_type="stop"),
        _leg("other-buy", "new", side="BUY"),
    ]])
    ex = _why_executor(broker)
    why: dict = {}
    assert await ex.settled_exit_legs(_why_trade(), wait=wait, why=why) is None
    assert why == {"reason": "working", "working_ids": ["ent-1-tp"]}
    assert broker.nested_reads == (1 + paper_mod.LEG_RELEASE_POLL_ATTEMPTS if wait else 1)


@pytest.mark.asyncio
async def test_settled_exit_legs_says_the_legs_could_not_be_read():
    """review 6 — why["reason"] is "read_error" when the broker read raises."""
    ex = _why_executor(_ScriptBroker([RuntimeError("broker down")]))
    why: dict = {}
    assert await ex.settled_exit_legs(_why_trade(), wait=False, why=why) is None
    assert why == {"reason": "read_error"}


@pytest.mark.asyncio
async def test_settled_exit_legs_leaves_why_empty_when_the_legs_are_settled():
    """review 6 — a settled read returns the count and does not fill why."""
    ex = _why_executor(_ScriptBroker([_legs("canceled", sold=4)]))
    why: dict = {}
    assert await ex.settled_exit_legs(_why_trade(), wait=False, why=why) == (4, 104.0)
    assert why == {}
