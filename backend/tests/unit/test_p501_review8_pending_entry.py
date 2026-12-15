"""Round-8 review G1 — a never-filled ENTRY is still cancelled while the
stored close guards cannot be read.

- Executor: round 7's refusal in ``_close_claimed`` ran before the
  PENDING_FILL branch, so an EOD / max-hold / manual close of a never-filled
  entry returned False and the GTC entry kept working. That branch cancels
  the entry and sends no sell, so it is no longer refused.
- Kill switch: the per-row loop skipped a PENDING_FILL row on the same
  refusal, before ``_settle_pending_entry``. The entry is now cancelled by its
  own id (no symbol-wide cancel); whatever filled is still not sold.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import app.modules.executor.kill_switch as ks_mod
import app.modules.market_data.alpaca_client as ac
import pytest

from tests.unit.test_p501_review6_kill import _Book, _kill
from tests.unit.test_p501_review6_kill import _row as _krow
from tests.unit.test_p501_review7_kill import _guarded_executor, _GuardStore, _KwLogSpy

_TAG = "abcd1234"
_PREFIX = f"tra-{_TAG}-"


class _EntryBroker:
    """One resting bracket ENTRY 'ent-7' on AAA stamped by this install; an
    optional ENTERED row 8 on AAA whose protective legs carry broker ids."""

    def __init__(self, *, status="new", filled=0, snapshot_fails=False, legs_8=False):
        self.status = status
        self.filled = filled
        self.snapshot_fails = snapshot_fails
        self.legs_8 = legs_8
        self.canceled: list[str] = []
        self.close_calls: list[tuple[str, int]] = []

    def _entry(self):
        return SimpleNamespace(
            id="ent-7", symbol="AAA", client_order_id=f"{_PREFIX}7", side="buy",
            status=self.status, qty=10, filled_qty=self.filled,
            filled_avg_price=(100.0 if self.filled else None), legs=[],
        )

    async def list_orders(self, *, status="all", limit=100, **_kw):
        if status != "open":
            return [self._entry()]
        if self.snapshot_fails:
            raise RuntimeError("list_orders failed")
        out = []
        if self.status in ("new", "accepted", "partially_filled"):
            out.append(self._entry())
        if self.legs_8:
            out += [
                SimpleNamespace(id=f"{k}-8", symbol="AAA", client_order_id=f"broker-{k}-8",
                                side="sell", status="new", qty=10, filled_qty=0,
                                filled_avg_price=None, legs=[])
                for k in ("tp", "sl") if f"{k}-8" not in self.canceled
            ]
        return out

    async def cancel_order(self, oid):
        self.canceled.append(str(oid))
        if str(oid) == "ent-7" and self.status in ("new", "accepted", "partially_filled"):
            self.status = "canceled"

    async def get_order(self, oid, *, nested=False):
        if str(oid) == "ent-7":
            return self._entry()
        if str(oid) == "ent-8" and self.legs_8:
            # Row 8's filled entry: the executor indexes its legs as ours,
            # so a symbol-wide cancel of our orders would take them.
            legs = [SimpleNamespace(id=f"{k}-8", status="new") for k in ("tp", "sl")]
            return SimpleNamespace(id="ent-8", status="filled", filled_qty=10, qty=10,
                                   filled_avg_price=100.0, legs=legs)
        return SimpleNamespace(id=str(oid), status="new", filled_qty=0, qty=10,
                               filled_avg_price=None, legs=[])

    async def close_position(self, symbol, qty=None):
        self.close_calls.append((symbol, int(qty or 0)))
        return SimpleNamespace(id=f"close-{len(self.close_calls)}", filled_avg_price=99.0)

    async def list_positions(self):
        return []


def _pending(**kw):
    return _krow(7, "AAA", sm_state="PENDING_FILL", alpaca_order_id="ent-7", **kw)


def _audits(ex, action="CLOSE_GUARDS_UNREADABLE"):
    return [
        c.kwargs["payload"]
        for c in ex._audit_logger.record.await_args_list
        if c.kwargs.get("action") == action
    ]


async def _close(ex, tid, reason="EOD_FLATTEN"):
    return await asyncio.wait_for(ex.close(tid, reason=reason), 10)


async def _engage(broker, book, ex):
    return await asyncio.wait_for(_kill(broker, book, ex).engage(reason="DAILY_LOSS_5PCT"), 30)


@pytest.fixture(autouse=True)
def _tag(monkeypatch):
    monkeypatch.setattr(ac, "_INSTANCE_TAG", _TAG)


@pytest.fixture
def kill_log(monkeypatch):
    spy = _KwLogSpy()
    monkeypatch.setattr(ks_mod, "log", spy)
    return spy


# ─────────────── the executor's close of a never-filled entry ───────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["EOD_FLATTEN", "MAX_HOLD", "MANUAL"])
async def test_a_close_of_a_never_filled_entry_cancels_it_while_the_guards_cannot_be_read(reason):
    """review 8 G1 — every guard read fails: the entry is cancelled by id and the row stamped CANCELED; nothing sold or audited."""
    es = _GuardStore(None, fails=None)
    book = _Book([_pending()])
    broker = _EntryBroker()
    ex = _guarded_executor(broker, book, es)
    assert await _close(ex, 7, reason) is True
    assert broker.canceled == ["ent-7"]
    assert broker.close_calls == []
    assert (book.rows[7].status, book.rows[7].reason) == ("CANCELED", "NEVER_FILLED")
    assert ex._guards_loaded is False
    assert _audits(ex) == []
    assert ex._closing == set()


@pytest.mark.asyncio
async def test_a_partially_filled_entry_loses_its_remainder_and_nothing_is_sold_while_unread():
    """review 8 G1 — 4 of 10 filled: the working remainder is cancelled, the row stays PENDING_FILL, no close is sent."""
    es = _GuardStore(None, fails=None)
    book = _Book([_pending()])
    broker = _EntryBroker(status="partially_filled", filled=4)
    ex = _guarded_executor(broker, book, es)
    assert await _close(ex, 7, "EOD_FLATTEN") is False
    assert broker.canceled == ["ent-7"]
    assert broker.close_calls == []
    assert (book.rows[7].status, book.rows[7].sm_state) == ("OPEN", "PENDING_FILL")
    assert ex._closing == set()


@pytest.mark.asyncio
async def test_an_entered_row_is_still_refused_after_a_pending_entry_was_cancelled():
    """review 8 G1 (regression guard) — only the entry is exempt: an ENTERED row is refused (no leg cancel, no sell) and audited."""
    es = _GuardStore(None, fails=None)
    book = _Book([_pending(), _krow(8, "BBB")])
    broker = _EntryBroker()
    ex = _guarded_executor(broker, book, es)
    ex._trade_order_ids[8] = {"tp-8", "sl-8"}
    assert await _close(ex, 7, "EOD_FLATTEN") is True
    assert await _close(ex, 8, "EOD_FLATTEN") is False
    assert broker.canceled == ["ent-7"]
    assert broker.close_calls == []
    assert book.rows[8].status == "OPEN"
    assert [a["trade_id"] for a in _audits(ex)] == [8]


# ─────────────── the kill's per-row loop ───────────────


@pytest.mark.asyncio
async def test_a_kill_cancels_a_never_filled_entry_by_id_while_the_guards_cannot_be_read(kill_log):
    """review 8 G1 — the snapshot fails too (no residual sweep): the per-row pass cancels the entry by id and settles the row."""
    es = _GuardStore(None, fails=None)
    book = _Book([_pending()])
    broker = _EntryBroker(snapshot_fails=True)
    ex = _guarded_executor(broker, book, es)
    res = await _engage(broker, book, ex)
    assert broker.canceled == ["ent-7"]
    assert broker.close_calls == []
    assert book.rows[7].status == "CANCELED"
    assert res["pending_entries_settled"] == 1
    assert res["closes_in_flight_not_resent"] == 0
    # P.101 review 9 — the entry is settled, but the stored untracked-order
    # records could not be read, so the kill is not confirmed flat.
    assert res["guards_unread_unverified"] == 1
    # P.101 review 16 — the snapshot (and its re-read before the residual
    # sweep) fails in this harness: the open-order list could not be read,
    # so an entry of no open row may still be working (counted).
    assert res["open_orders_unread"] == 1
    assert res["unverified"] == 2
    assert ex._guards_loaded is False
    assert ex._closing == set()
    (kw,) = [kw for e, kw in kill_log.records if e == "kill.pending_entry_settled_guards_unread"]
    assert (kw["trade_id"], kw["outcome"]) == (7, "done")


@pytest.mark.asyncio
async def test_a_kill_cancels_a_partially_filled_entry_but_sells_nothing_while_unread(kill_log):
    """review 8 G1 — 4 of 10 filled (the residual sweep skips partials): the remainder is cancelled, nothing sold, unverified."""
    es = _GuardStore(None, fails=None)
    book = _Book([_pending()])
    broker = _EntryBroker(status="partially_filled", filled=4)
    ex = _guarded_executor(broker, book, es)
    res = await _engage(broker, book, ex)
    assert broker.canceled == ["ent-7"]
    assert broker.close_calls == []
    # P.101 review 9 — the held-back fill is an unverified pending entry, not
    # a close in flight (no close exists); plus the unread untracked record.
    assert res["closes_in_flight_not_resent"] == 0
    assert res["pending_entries_unverified"] == 1
    assert "kill.close_already_in_flight_not_resent" not in kill_log.events
    assert res["guards_unread_unverified"] == 1
    assert res["unverified"] == 2
    assert "kill.residual_entry_partially_filled_left" not in kill_log.events
    (kw,) = [kw for e, kw in kill_log.records if e == "kill.pending_entry_settled_guards_unread"]
    assert (kw["trade_id"], kw["outcome"], kw["filled_qty"]) == (7, "close", 4)
    assert ex._closing == set()


class _EntryUnreadable(_EntryBroker):
    """The entry 'ent-7' cannot be read (every get_order of it fails)."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.entry_reads = 0

    async def get_order(self, oid, *, nested=False):
        if str(oid) == "ent-7":
            self.entry_reads += 1
            raise RuntimeError("get_order failed")
        return await super().get_order(oid, nested=nested)


@pytest.mark.asyncio
async def test_a_pending_entry_that_cannot_be_read_is_not_settled_while_the_guards_are_unread(kill_log):
    """review 8 G1 (review 9 gap) — guards unread and the entry read fails: not settled, counted unverified, row stays PENDING_FILL."""
    es = _GuardStore(None, fails=None)
    book = _Book([_pending()])
    broker = _EntryUnreadable(snapshot_fails=True)  # the per-row pass only
    ex = _guarded_executor(broker, book, es)
    res = await _engage(broker, book, ex)
    assert broker.entry_reads >= 1  # the settle asked the broker
    assert broker.close_calls == []
    assert (book.rows[7].status, book.rows[7].sm_state) == ("OPEN", "PENDING_FILL")
    assert getattr(book.rows[7], "reason", None) != "NEVER_FILLED"
    assert res["pending_entries_settled"] == 0
    assert res["pending_entries_unverified"] == 1
    assert res["closes_in_flight_not_resent"] == 0
    assert res["guards_unread_unverified"] == 1
    # P.101 review 16 — the snapshot (and its re-read before the residual
    # sweep) fails in this harness: the open-order list could not be read,
    # so an entry of no open row may still be working (counted).
    assert res["open_orders_unread"] == 1
    assert res["unverified"] == 3  # the entry, the unread untracked-order record, the order list
    (kw,) = [kw for e, kw in kill_log.records if e == "kill.pending_entry_settled_guards_unread"]
    assert (kw["trade_id"], kw["outcome"], kw["filled_qty"]) == (7, "unverified", 0)
    assert "kill.pending_entry_read_err" in kill_log.events
    assert ex._guards_loaded is False
    assert ex._closing == set()


@pytest.mark.asyncio
async def test_the_entry_cancel_strips_no_leg_of_a_refused_row_on_the_same_symbol(kill_log):
    """review 8 G1 — PENDING_FILL 7 and ENTERED 8 on AAA, guards unread: only ent-7 is cancelled, row 8 keeps its legs."""
    es = _GuardStore(None, fails=None)
    book = _Book([_pending(), _krow(8, "AAA", alpaca_order_id="ent-8")])
    broker = _EntryBroker(legs_8=True)
    ex = _guarded_executor(broker, book, es)
    res = await _engage(broker, book, ex)
    assert {"tp-8", "sl-8"} <= set(ex._trade_order_ids.get(8, ()))  # indexed as ours
    assert broker.canceled == ["ent-7"]
    assert broker.close_calls == []
    assert res["pending_entries_settled"] == 1
    assert res["closes_in_flight_not_resent"] == 1
    # P.101 review 9 — row 8, plus the unread untracked-order record.
    assert res["unverified"] == 2


@pytest.mark.asyncio
async def test_a_readable_store_still_settles_the_entry_through_the_normal_path(kill_log):
    """review 8 G1 (control) — guards readable: the normal PENDING_FILL path runs and the new branch is not taken."""
    es = _GuardStore(None, fails=0)
    book = _Book([_pending()])
    broker = _EntryBroker(snapshot_fails=True)
    ex = _guarded_executor(broker, book, es)
    res = await _engage(broker, book, ex)
    assert broker.canceled == ["ent-7"]
    assert broker.close_calls == []
    assert res["pending_entries_settled"] == 1
    # P.101 review 16 — the snapshot (and its re-read before the residual
    # sweep) fails in this harness: the open-order list could not be read,
    # so an entry of no open row may still be working (counted).
    assert res["open_orders_unread"] == 1
    assert res["unverified"] == 1
    assert "kill.pending_entry_settled_guards_unread" not in kill_log.events
