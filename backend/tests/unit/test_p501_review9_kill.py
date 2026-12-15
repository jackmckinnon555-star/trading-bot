"""Round-9 review fixes — the kill switch (group H1).

- H1(a): K3 counted ``executor.untracked_symbols()`` from memory. Those
  records are stored with the executor guards and reach memory only once a
  guard read succeeds, so with the store unreadable and no own row to read
  them for (or only PENDING_FILL rows settled without a read) the kill
  reported flat although a filled position the book cannot see may exist.
  The kill now reads the guards itself; while they cannot be read it is
  unverified (``guards_unread_unverified``) and the operator note says why.
- H1(b): round 8's PENDING_FILL-while-unread branch counted a held-back fill
  ("close", n) or an unreadable entry ("unverified", 0) as a close in flight.
  They are now unverified pending entries (same total).
- H1(c): the symbol-wide free skipped only the kill's own closes, so freeing
  the symbol for one row cancelled another row's guarded close still resting
  at the broker.

P.101 review 19 — the H1(c) leg-release pin was updated: row 8's entry
'ent-9' (may still be working, since the open-order snapshot failed) is now
cancelled by its own id after the close and read after the verify; round 18
read it first, saw it filled, and sent no cancel.
"""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import app.modules.executor.kill_switch as ks_mod
import app.modules.market_data.alpaca_client as ac
import pytest
from app.modules.executor.kill_switch import kill_result_incomplete

from tests.unit.test_p501_review6_kill import (
    _Book,
    _Broker,
    _executor,
    _kill,
    _LegsBroker,
    _Orch,
    _row,
    paper_mod,
)
from tests.unit.test_p501_review7_kill import (
    _control_req,
    _guarded_executor,
    _GuardStore,
    _KwLogSpy,
    _StandIn,
)
from tests.unit.test_p501_review8_pending_entry import _engage, _EntryBroker, _pending

_TAG = "abcd1234"


@pytest.fixture(autouse=True)
def _tag(monkeypatch):
    monkeypatch.setattr(ac, "_INSTANCE_TAG", _TAG)


@pytest.fixture
def kill_log(monkeypatch):
    spy = _KwLogSpy()
    monkeypatch.setattr(ks_mod, "log", spy)
    monkeypatch.setattr(paper_mod, "LEG_RELEASE_POLL_S", 0.0)
    return spy


def _untracked_aapl() -> dict:
    return {"untracked": {"ent-x": {"symbol": "AAPL", "notional": 1000.0, "at": time.time()}}}


class _NoOrders(_EntryBroker):
    async def list_orders(self, *, status="all", limit=100, **_kw):
        return []


async def _press(broker, book, ex):
    return await asyncio.wait_for(_kill(broker, book, ex).engage(reason="DAILY_LOSS_5PCT"), 20)


# ─────────────── H1(a) — the untracked-order records must be read before "flat" ───────────────


@pytest.mark.asyncio
async def test_a_kill_with_no_rows_is_unverified_while_the_stored_untracked_orders_cannot_be_read(kill_log):
    """review 9 H1(a) — every guard read fails, no own rows: unverified 1, incomplete, nothing sent."""
    es = _GuardStore(_untracked_aapl(), fails=None)
    book = _Book([])
    broker = _NoOrders()
    ex = _guarded_executor(broker, book, es)
    res = await _engage(broker, book, ex)
    assert broker.close_calls == []
    assert broker.canceled == []
    assert ex._guards_loaded is False
    assert res["untracked_symbols"] == []
    assert res["guards_unread_unverified"] == 1
    assert res["unverified"] == 1
    assert kill_result_incomplete(res) is True
    assert "kill.untracked_orders_unreadable" in kill_log.events
    assert es.guard_reads == 2  # the rehydrate read and the kill's own


@pytest.mark.asyncio
async def test_the_kill_reads_the_untracked_orders_itself_when_no_row_did(kill_log):
    """review 9 H1(a) — only the rehydrate read fails: the kill's own read loads AAPL and counts it."""
    es = _GuardStore(_untracked_aapl(), fails=1)
    book = _Book([])
    broker = _NoOrders()
    ex = _guarded_executor(broker, book, es)
    res = await _engage(broker, book, ex)
    assert ex._guards_loaded is True
    assert es.guard_reads == 2
    assert res["untracked_symbols"] == ["AAPL"]
    assert res["guards_unread_unverified"] == 0
    assert res["unverified"] == 1
    assert kill_result_incomplete(res) is True
    assert "kill.untracked_orders_unreadable" not in kill_log.events


@pytest.mark.asyncio
async def test_a_kill_whose_only_row_is_a_settled_pending_entry_is_unverified_while_unread(kill_log):
    """review 9 H1(a) — the G1 branch settles the entry 'done'; the unread store still keeps the kill unverified.

    P.101 review 16 — this harness's open-order list always fails
    (snapshot_fails), and the second read before the residual sweep fails
    too: the sweep could not run, so ``open_orders_unread`` is 1 and adds
    to ``unverified`` (2: the unread store and the unread list). Only the
    unread list is an entry-only item (``unverified_entries_only`` 1), so
    the kill is not reported as entries-only."""
    es = _GuardStore(_untracked_aapl(), fails=None)
    book = _Book([_pending()])
    broker = _EntryBroker(snapshot_fails=True)
    ex = _guarded_executor(broker, book, es)
    res = await _engage(broker, book, ex)
    assert broker.canceled == ["ent-7"]
    assert broker.close_calls == []
    assert res["pending_entries_settled"] == 1
    assert res["guards_unread_unverified"] == 1
    assert res["open_orders_unread"] == 1
    assert res["unverified_entries_only"] == 1
    assert res["unverified"] == 2
    assert kill_log.events.count("kill.list_orders_err") == 2  # the snapshot and the re-read
    assert kill_result_incomplete(res) is True


@pytest.mark.asyncio
async def test_a_readable_store_with_nothing_untracked_still_reports_flat(kill_log):
    """review 9 H1(a) (regression guard) — guards read, nothing untracked, no rows: complete."""
    es = _GuardStore(None, fails=0)
    book = _Book([])
    broker = _NoOrders()
    ex = _guarded_executor(broker, book, es)
    res = await _engage(broker, book, ex)
    assert res["guards_unread_unverified"] == 0
    assert res["unverified"] == 0
    assert kill_result_incomplete(res) is False
    assert "kill.untracked_orders_unreadable" not in kill_log.events


@pytest.mark.asyncio
async def test_executors_without_a_guard_key_are_never_counted_unread(kill_log):
    """review 9 H1(a) (regression guard) — no store (no guard key) or a stand-in without _guards_key: complete."""
    book = _Book([])
    broker = _NoOrders()
    res = await _engage(broker, book, _executor(broker, book))
    assert (res["guards_unread_unverified"], res["unverified"]) == (0, 0)
    stand_in = _StandIn(loaded=False)
    res = await _press(broker, book, stand_in)
    assert (res["guards_unread_unverified"], res["unverified"]) == (0, 0)


class _KeyedStandIn:
    """An executor stand-in with a guard key and a scripted guard read."""

    def __init__(self, key, *, loaded=None, hydrate=None):
        self._key = key
        if loaded is not None:
            self._guards_loaded = loaded
        if hydrate is not None:
            self.hydrate_guards = hydrate

    def _guards_key(self):
        if isinstance(self._key, BaseException):
            raise self._key
        return self._key


def _loads(target):
    async def _read():
        target._guards_loaded = True

    return AsyncMock(side_effect=_read)


@pytest.mark.asyncio
async def test_the_unread_check_reads_once_and_judges_only_keyed_executors(kill_log):
    """review 9 H1(a) — _executor_guards_unread: key None / no key is never unread; a failed or unloaded read is."""

    async def unread(ex):
        return await asyncio.wait_for(_kill(_Broker(), _Book([]), ex)._executor_guards_unread(), 5)

    # No guard key at all, or a key that says "no store": never unread.
    assert await unread(None) is False
    assert await unread(_StandIn(loaded=False)) is False
    assert await unread(_KeyedStandIn(None, loaded=False)) is False
    # A read that loads the guards: not unread, and it was attempted exactly once.
    ok = _KeyedStandIn("executor_guards:LIVE", loaded=False)
    ok.hydrate_guards = _loads(ok)
    assert await unread(ok) is False
    assert ok.hydrate_guards.await_count == 1
    # A read that leaves the guards unloaded, or raises: unread.
    stays = AsyncMock()
    assert await unread(_KeyedStandIn("executor_guards:LIVE", loaded=False, hydrate=stays)) is True
    assert stays.await_count == 1
    boom = AsyncMock(side_effect=RuntimeError("database is locked"))
    assert await unread(_KeyedStandIn("executor_guards:LIVE", loaded=True, hydrate=boom)) is True
    assert "kill.untracked_guard_read_err" in kill_log.events
    # A key that cannot be computed is judged by the read.
    assert await unread(_KeyedStandIn(RuntimeError("bad mode"), loaded=False)) is True
    assert await unread(_KeyedStandIn(RuntimeError("bad mode"), loaded=True)) is False
    # A cancel during the read is not swallowed.
    cancelled = AsyncMock(side_effect=asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await unread(_KeyedStandIn("executor_guards:LIVE", loaded=False, hydrate=cancelled))


@pytest.mark.asyncio
async def test_the_kill_api_says_the_untracked_record_could_not_be_read(kill_log):
    """review 9 H1(a) (control.py) — operator press, no rows, store unreadable: not complete, and the note says why."""
    from app.api.control import kill

    es = _GuardStore(_untracked_aapl(), fails=None)
    book = _Book([])
    broker = _NoOrders()
    ks = _kill(broker, book, _guarded_executor(broker, book, es))
    body = await asyncio.wait_for(kill(_control_req(ks, _Orch())), 20)
    assert body["complete"] is False
    assert body["unverified"] == 1
    assert "saved record of orders the book cannot see could not be read" in body["note"]
    assert "the broker did not confirm every position closed" not in body["note"]


# ─────────────── H1(b) — a held-back fill is not a close in flight ───────────────


class _EntryReadFails(_EntryBroker):
    async def get_order(self, oid, *, nested=False):
        if str(oid) == "ent-7":
            raise RuntimeError("read failed")
        return await super().get_order(oid, nested=nested)


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["close", "unverified"])
async def test_an_unsold_or_unreadable_pending_entry_is_not_reported_as_a_close_in_flight(kill_log, outcome):
    """review 9 H1(b) — guards unread: 4 of 10 filled (held back) or the entry unreadable; counted as a pending entry."""
    es = _GuardStore(None, fails=None)
    book = _Book([_pending()])
    broker = (_EntryBroker(status="partially_filled", filled=4) if outcome == "close"
              else _EntryReadFails())
    ex = _guarded_executor(broker, book, es)
    res = await _engage(broker, book, ex)
    assert broker.close_calls == []
    assert res["closes_in_flight_not_resent"] == 0
    assert res["pending_entries_unverified"] == 1
    assert res["pending_entries_settled"] == 0
    assert res["partial_fills_unverified"] == 0
    assert res["unverified"] == 2  # the row, plus the unread untracked record
    assert "kill.close_already_in_flight_not_resent" not in kill_log.events
    (kw,) = [kw for e, kw in kill_log.records if e == "kill.pending_entry_unverified_guards_unread"]
    assert (kw["trade_id"], kw["outcome"], kw["filled_qty"]) == (
        (7, "close", 4) if outcome == "close" else (7, "unverified", 0)
    )
    assert (book.rows[7].status, book.rows[7].sm_state) == ("OPEN", "PENDING_FILL")
    assert ex._closing == set()


# ─────────────── H1(c) — a free never cancels another row's guarded close ───────────────


class _TwoRows(_LegsBroker):
    """Row 8's legs (l-tp/l-sl) time out once on cancel. 'x-7' is the
    executor's earlier close for row 7, resting 'accepted' (pre-market)."""

    def __init__(self, legs, **kw):
        super().__init__(legs, **kw)
        self.x7 = "accepted"

    async def list_orders(self, *, status="all", limit=100, **kw):
        out = await super().list_orders(status=status, limit=limit, **kw)
        if status == "open" and self.x7 == "accepted":
            out = [*out, SimpleNamespace(id="x-7", symbol="AAA", client_order_id="", status="accepted")]
        return out

    async def cancel_order(self, oid):
        if str(oid) == "x-7":
            self.canceled.append("x-7")
            self.x7 = "canceled"
            return
        await super().cancel_order(oid)

    async def get_order(self, oid, *, nested=False):
        if oid == "x-7":
            return SimpleNamespace(id="x-7", status=self.x7, filled_qty=0, qty=10,
                                   filled_avg_price=None, symbol="AAA", side="SELL")
        return await super().get_order(oid, nested=nested)


@pytest.mark.asyncio
async def test_releasing_one_rows_legs_keeps_another_rows_guarded_close(kill_log):
    """review 9 H1(c) — row 7's close x-7 rests; row 8's leg cancels time out and the symbol is freed around x-7.

    P.101 review 19 — after row 8's close, its entry 'ent-9' (may still be
    working: the snapshot failed) is cancelled by its own id and read after
    the verify; round 18 read it first (filled) and sent no cancel, so this
    pin listed only the two legs as cancelled. x-7 is still never cancelled.

    P.103 (K2) — updated: the open-order list (unreadable at the start of
    the flatten) is read again before the post-close cancels, and it lists
    only the working legs: the entry 'ent-9' filled, so it is not open and
    gets no cancel by its id (it is still read, report only). Round 20
    cancelled it blind, before the list was read again."""
    book = _Book([_row(7, "AAA"), _row(8, "AAA", alpaca_order_id="ent-9")])
    broker = _TwoRows({"l-tp": ["new", 0, None], "l-sl": ["held", 0, None]},
                      list_failures=2, cancel_timeouts_once=True)
    ex = _executor(broker, book)
    ex.note_close_in_flight(7, qty=10, order_id="x-7", symbol="AAA")
    res = await _press(broker, book, ex)
    assert "kill.freed_symbol_orders" in kill_log.events
    # The free takes row 8's legs (not x-7) before the close; row 8's entry is
    # cancelled by its own id only after it.
    assert broker.seq == [
        ("cancel", "l-tp"), ("cancel", "l-sl"), ("close", "AAA", 10),
        ("read", "close-1"), ("read", "ent-9"),
    ]
    assert broker.canceled == ["l-tp", "l-sl"]
    assert broker.x7 == "accepted"  # row 7's close still working
    assert broker.close_calls == [("AAA", 10)]  # row 8 only
    assert res["orders_canceled"] == 0
    assert res["closes_in_flight_not_resent"] == 1
    assert res["unverified"] == 1
    (kw,) = [kw for e, kw in kill_log.records if e == "kill.close_already_in_flight_not_resent"]
    assert kw["trade_id"] == 7
    assert book.rows[7].status == "OPEN"
    assert ex._closing == set()


class _RefusedOnce(_Broker):
    """Row 8's first close is refused; 'x-7' (row 7's guarded close) and an
    unattributed manual 'm-1' rest on AAA."""

    def __init__(self):
        super().__init__()
        self.x7 = "accepted"
        self.refused = False

    async def list_orders(self, *, status="all", limit=100, **_kw):
        if status != "open":
            return []
        out = []
        if self.x7 == "accepted":
            out.append(SimpleNamespace(id="x-7", symbol="AAA", client_order_id="", status="accepted"))
        if "m-1" not in self.canceled:
            out.append(SimpleNamespace(id="m-1", symbol="AAA", client_order_id="", status="new"))
        return out

    async def cancel_order(self, oid):
        self.canceled.append(str(oid))
        if str(oid) == "x-7":
            self.x7 = "canceled"

    async def close_position(self, symbol, qty=None):
        if not self.refused:
            self.refused = True
            self.close_calls.append((symbol, int(qty or 0)))
            raise RuntimeError("403 insufficient qty available")
        return await super().close_position(symbol, qty=qty)

    async def get_order(self, oid, *, nested=False):
        if oid == "x-7":
            return SimpleNamespace(id="x-7", status=self.x7, filled_qty=0, qty=10,
                                   filled_avg_price=None, symbol="AAA", side="SELL")
        return await super().get_order(oid, nested=nested)


@pytest.mark.asyncio
async def test_the_refused_close_free_keeps_another_rows_guarded_close(kill_log):
    """review 9 H1(c) — row 8's close is refused; the free cancels m-1 but not row 7's x-7, and the retry goes out."""
    book = _Book([_row(7, "AAA"), _row(8, "AAA")])
    broker = _RefusedOnce()
    ex = _executor(broker, book)
    ex.note_close_in_flight(7, qty=10, order_id="x-7", symbol="AAA")
    res = await _press(broker, book, ex)
    assert broker.canceled == ["m-1"]
    assert broker.x7 == "accepted"
    assert broker.close_calls == [("AAA", 10), ("AAA", 10)]  # refused, then the retry
    assert res["closes_in_flight_not_resent"] == 1
    assert res["unverified"] == 1
    assert book.rows[7].status == "OPEN"
    assert ex._closing == set()


def test_the_keep_set_holds_own_closes_and_every_guarded_close_id():
    """review 9 H1(c) — own submitted closes, the per-row record, and guarded ids; junk meta is ignored."""
    ex = SimpleNamespace(_close_unverified_meta={
        7: [{"order_id": "x-7", "qty": 10}, {"order_id": None, "qty": 5}],
        9: "junk",
        11: [None, "x-junk", {"order_id": "x-11"}],
    })
    ks = _kill(_Broker(), _Book([]), ex)
    ks._row_outcomes = {"id:1": ("submitted", "c-1"), "id:2": ("timeout", None),
                        "id:3": ("failed", None), "id:6": ("closed_elsewhere", "c-6")}
    keep = ks._closes_to_keep([(SimpleNamespace(id=4), "c-4"), (SimpleNamespace(id=5), None)])
    assert keep == {"c-1", "c-4", "x-7", "x-11"}
    assert _kill(_Broker(), _Book([]), None)._closes_to_keep([]) == set()
    no_meta = _kill(_Broker(), _Book([]), SimpleNamespace(_close_unverified_meta="junk"))
    assert no_meta._closes_to_keep([(SimpleNamespace(id=4), "c-4")]) == {"c-4"}
