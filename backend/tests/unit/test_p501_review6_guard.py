"""Round-6 review — the close guard for a close with no known order id.

- confirmed#0: an id-less close matched ANY filled order with the same symbol,
  side and qty from `at - 120s` to now (another row's close, another install's
  close, the operator's own sale) and closed the row while its shares stayed
  at the broker. The match is now bounded to the close's own window and the
  row's entry, skips ids another trade owns, refuses on more than one
  candidate, and a match that is not one of this install's own closes needs
  the position to show the shares gone.
- A late-landing close's order id now reaches the executor (late listener),
  so the guard reads that order instead of matching the list.
- confirmed#11 / #15: a found close for a row another path already closed
  overwrote it and fanned the close out twice.
- confirmed#14: a failed boot read of the stored guards let the next persist
  erase them.
- confirmed#9: the paged order lookup was never exercised past page one.
- unverified#2: the id-known verdict branches and bracket-leg blending.
"""
from __future__ import annotations

import asyncio
import copy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.modules.executor.paper import PaperExecutor
from app.modules.market_data.alpaca_client import AlpacaClient, BrokerCallTimeout

# ─────────────────────────── fakes ───────────────────────────


def _order(oid, *, at, side="SELL", qty=10, status="filled", filled_qty=None,
           fap=505.0, symbol="SPY"):
    if filled_qty is None:
        filled_qty = qty if status == "filled" else 0
    return SimpleNamespace(
        id=oid, symbol=symbol, side=side, qty=qty, status=status,
        filled_qty=filled_qty, filled_avg_price=fap, submitted_at=at,
    )


class _Broker:
    """Symbol-filtered, oldest-first order list (as AlpacaClient.list_orders),
    a position list, and the client's own liquidation-order id set."""

    def __init__(self, *, orders=(), positions=(), own_ids=(), orders_by_id=None,
                 positions_error=None):
        self.orders = list(orders)
        self.positions = list(positions)
        self.positions_error = positions_error
        self.liquidation_order_ids = set(own_ids)
        self.orders_by_id = dict(orders_by_id or {})
        self.close_calls = 0
        self.list_calls = 0
        self.afters: list[datetime | None] = []
        self.get_calls: list[tuple[str, bool]] = []

    def _note_liquidation_order(self, oid):
        self.liquidation_order_ids.add(str(oid))

    async def list_positions(self):
        if self.positions_error is not None:
            raise self.positions_error
        return list(self.positions)

    async def close_position(self, symbol, qty=None):
        self.close_calls += 1
        return SimpleNamespace(id=f"close-{self.close_calls}", filled_avg_price=None,
                               status="accepted")

    async def list_orders(self, *, status="all", limit=100, after=None,
                          symbols=None, direction=None):
        self.list_calls += 1
        self.afters.append(after)
        rows = [o for o in self.orders if after is None or o.submitted_at > after]
        if symbols:
            rows = [o for o in rows if o.symbol in symbols]
        rows.sort(key=lambda o: o.submitted_at, reverse=(direction != "asc"))
        return rows[:limit]

    async def get_order(self, oid, *, nested=False):
        self.get_calls.append((str(oid), nested))
        got = self.orders_by_id.get((str(oid), nested), self.orders_by_id.get(str(oid)))
        if isinstance(got, BaseException):
            raise got
        if callable(got):
            got = await got()
        if got is None:
            raise RuntimeError(f"no order {oid}")
        return got


class _ES:
    """engine_state store; `get_failures` reads raise before reads succeed."""

    def __init__(self, **data):
        self.d = dict(data)
        self.get_failures = 0
        self.always_fail = False
        self.sets = 0

    async def get(self, k):
        if self.always_fail or self.get_failures > 0:
            self.get_failures -= 1
            raise RuntimeError("database is locked")
        return copy.deepcopy(self.d.get(k))

    async def set(self, k, v):
        self.sets += 1
        self.d[k] = copy.deepcopy(v)


def _row(**kw):
    base = dict(id=7, symbol="SPY", side="BUY", qty=10, status="OPEN", sm_state="ENTERED",
                alpaca_order_id="", entry_price=500.0, entry_time=None)
    base.update(kw)
    return SimpleNamespace(**base)


def _executor(broker, *, row=None, repo=None, mode="PAPER"):
    row = row or _row()
    trades = MagicMock()
    trades.get = AsyncMock(return_value=row)
    trades.update_fields = AsyncMock()
    trades.close_if_open = AsyncMock(return_value=True)
    ex = PaperExecutor(
        alpaca=broker, trades=trades, slippage=MagicMock(), mode=mode,
        audit_logger=SimpleNamespace(record=AsyncMock()), engine_state_repo=repo,
    )
    return ex, row


def _t0():
    """When the id-less close was recorded: well past the hold-off."""
    return datetime.now(UTC) - timedelta(seconds=PaperExecutor.CLOSE_UNVERIFIED_HOLDOFF_S + 110)


def _guard(ex, at, *, tid=7, qty=10, symbol="SPY", order_id=None):
    ex._close_unverified[tid] = at
    ex._close_unverified_meta[tid] = [
        {"qty": qty, "order_id": order_id, "at": at.isoformat(), "symbol": symbol}
    ]


async def _drain(ex):
    for _ in range(5):
        tasks = list(ex._guard_persist_tasks)
        if not tasks:
            return
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.sleep(0)


def _written(ex):
    """The fields the row was closed with (close_if_open, or a bare
    update_fields on a build that used it)."""
    for m in (ex.trades.close_if_open, ex.trades.update_fields):
        if m.await_args is not None:
            return m.await_args.kwargs
    raise AssertionError("the row was not written")


def _not_closed(ex, tid=7):
    ex.trades.close_if_open.assert_not_awaited()
    ex.trades.update_fields.assert_not_awaited()
    assert tid in ex._close_unverified


# ─────────────────────────── confirmed#0: the id-less match ───────────────────────────


@pytest.mark.asyncio
async def test_a_timed_out_close_records_when_and_on_what_symbol():
    """review 6 #0 (strengthened) — the guard entry keeps `at` (the time it
    was recorded, not some other time) and `symbol`."""
    ex, row = _executor(_Broker())
    before = datetime.now(UTC)
    await ex._mark_close_unverified(row, BrokerCallTimeout("x"))
    after = datetime.now(UTC)
    (entry,) = ex._close_unverified_meta[7]
    assert (entry["qty"], entry["order_id"], entry["symbol"]) == (10, None, "SPY")
    assert before <= datetime.fromisoformat(entry["at"]) <= after


class _SendBroker(_Broker):
    """close_position times out, or blocks until cancelled."""

    def __init__(self, how, **kw):
        super().__init__(**kw)
        self.how = how
        self.entered = asyncio.Event()

    async def close_position(self, symbol, qty=None):
        self.close_calls += 1
        if self.how == "timeout":
            raise BrokerCallTimeout("close_position timed out")
        self.entered.set()
        await asyncio.Event().wait()


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["timed_out_close", "note_close_in_flight", "cancelled_send"])
async def test_the_recorded_close_time_is_the_window_the_lookup_matches_in(path):
    """review 6 #0 (strengthened; review 8/9 test rounds: a re-send, the cancelled send's included, fails fast) — each path stamps when it recorded the close, and the close that landed seconds before is found in that window."""
    broker = _SendBroker("timeout" if path == "timed_out_close" else "block")
    ex, _ = _executor(broker)
    before = datetime.now(UTC)
    if path == "timed_out_close":
        assert await ex.close(7, reason="MAX_HOLD") is False
    elif path == "note_close_in_flight":
        ex.note_close_in_flight(7, qty=10, symbol="SPY")
    else:
        task = asyncio.create_task(ex.close(7, reason="MAX_HOLD"))
        await asyncio.wait_for(broker.entered.wait(), 5)
        # A re-send from the cancellation path (the regression) must fail
        # fast, not block on the never-set event (review 8 test round).
        broker.how = "timeout"
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 5)
    after = datetime.now(UTC)
    (entry,) = ex._close_unverified_meta[7]
    assert (entry["qty"], entry["order_id"], entry["symbol"]) == (10, None, "SPY")
    assert before <= datetime.fromisoformat(entry["at"]) <= after
    sent = broker.close_calls
    # exactly the one send (none for a note): a cancelled send is not re-sent
    assert sent == (0 if path == "note_close_in_flight" else 1)

    # The close did land, seconds before it was recorded (real clock time).
    broker.orders = [_order("mine", at=before - timedelta(seconds=5), fap=505.0)]
    broker.liquidation_order_ids.add("mine")
    ex.CLOSE_UNVERIFIED_HOLDOFF_S = 0
    # A re-send (the regression) must fail this test, not hang it: it now
    # times out at once and close() returns False.
    broker.how = "timeout"
    assert await asyncio.wait_for(ex.close(7, reason="MAX_HOLD"), 10) is True
    assert broker.close_calls == sent  # not re-sent
    fields = _written(ex)
    assert (fields["reason"], fields["exit_price"]) == ("CLOSE_OUTCOME_RECOVERED", 505.0)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "positions, positions_error",
    [
        ([SimpleNamespace(symbol="SPY", qty="10")], None),  # the row's shares are still held
        ([], RuntimeError("positions down")),  # the position cannot be read
    ],
    ids=["still_held", "unreadable"],
)
async def test_a_foreign_fill_is_not_this_close_while_the_shares_are_not_shown_gone(
    positions, positions_error
):
    """review 6 #0 — a filled SELL 10 SPY that is not one of this install's
    closes, while the position does not show the row's shares gone, refuses
    (it may be another holder's sale); nothing is closed or re-sent."""
    t0 = _t0()
    broker = _Broker(
        orders=[_order("other-install-close", at=t0 - timedelta(seconds=5), fap=499.0)],
        positions=positions, positions_error=positions_error,
    )
    ex, row = _executor(broker)
    _guard(ex, t0)
    assert await ex.close_guard_verdict(row) == "refuse"
    _not_closed(ex)
    assert "other-install-close" not in broker.liquidation_order_ids


@pytest.mark.asyncio
async def test_a_foreign_fill_finishes_the_row_once_the_position_shows_the_shares_gone():
    """review 6 #0 (complement) — the unproven match still settles when the
    broker's position no longer holds the row's shares."""
    t0 = _t0()
    broker = _Broker(orders=[_order("c-x", at=t0 - timedelta(seconds=5), fap=499.0)])
    ex, row = _executor(broker)
    _guard(ex, t0)
    assert await ex.close_guard_verdict(row) == "finished"
    assert _written(ex)["exit_price"] == 499.0
    assert 7 not in ex._close_unverified


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["client_set", "reconciler_store"])
async def test_an_own_close_is_taken_over_a_foreign_match_and_needs_no_position_proof(where):
    """review 6 #0 — an id this install recorded as its own close (client
    liquidation ids, or the reconciler's persisted set) wins over an older
    foreign match and finishes even while other shares keep the position."""
    t0 = _t0()
    broker = _Broker(
        orders=[
            _order("foreign", at=t0 - timedelta(seconds=10), fap=499.0),
            _order("mine", at=t0 - timedelta(seconds=3), fap=505.0),
        ],
        positions=[SimpleNamespace(symbol="SPY", qty=30)],  # someone else's shares
        own_ids=["mine"] if where == "client_set" else [],
    )
    repo = _ES(reconciler_liquidation_order_ids=["mine"]) if where == "reconciler_store" else None
    ex, row = _executor(broker, repo=repo)
    _guard(ex, t0)
    assert await ex.close_guard_verdict(row) == "finished"
    fields = _written(ex)
    assert fields["exit_price"] == 505.0 and fields["reason"] == "CLOSE_OUTCOME_RECOVERED"
    assert "foreign" not in broker.liquidation_order_ids


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["before_entry", "after_window"])
async def test_a_match_outside_the_close_window_is_not_this_close(case):
    """review 6 #0 — an order sent before the row existed (entry - skew), or
    after the close's window, is ignored: the guard clears (resend allowed)
    instead of closing the row from it."""
    t0 = _t0()
    if case == "before_entry":
        row = _row(entry_time=(t0 - timedelta(seconds=10)).replace(tzinfo=None))
        sub = t0 - timedelta(seconds=100)  # inside +/-120s, but 90s before the entry
    else:
        row = _row()
        sub = t0 + timedelta(seconds=130)  # GUARD_MATCH_AFTER_S (120) + 10
    broker = _Broker(orders=[_order("prev-row-close", at=sub, fap=499.0)])
    ex, row = _executor(broker, row=row)
    _guard(ex, t0)
    assert await ex.close_guard_verdict(row) == "clear"
    ex.trades.close_if_open.assert_not_awaited()
    ex.trades.update_fields.assert_not_awaited()
    assert 7 not in ex._close_unverified


@pytest.mark.asyncio
@pytest.mark.parametrize("owner", ["settled_close", "guarded_close", "entry_or_leg"])
async def test_an_order_another_trade_owns_is_never_taken_as_this_close(owner):
    """review 6 #0 — an id that is another trade's settled close, its guarded
    close, or its entry/bracket order is skipped by the id-less match."""
    t0 = _t0()
    broker = _Broker(orders=[_order("x", at=t0 - timedelta(seconds=5), fap=499.0)])
    ex, row = _executor(broker)
    if owner == "settled_close":
        ex.note_close_in_flight(9, qty=10, order_id="x")
        ex._forget_trade(9)
    elif owner == "guarded_close":
        ex.note_close_in_flight(9, qty=10, order_id="x")
    else:
        ex._trade_order_ids[9] = {"x"}
    _guard(ex, t0)
    assert await ex.close_guard_verdict(row) == "clear"
    ex.trades.close_if_open.assert_not_awaited()
    ex.trades.update_fields.assert_not_awaited()
    if owner == "settled_close":
        assert ex._settled_close_ids == {"x": 9}
    await _drain(ex)


@pytest.mark.asyncio
async def test_this_trades_own_settled_close_id_is_not_owned_elsewhere():
    """review 6 #0 (strengthened) — _ids_owned_elsewhere excludes only other
    trades' settled closes: a settled close id this same trade owns still
    matches its id-less guard (the row finishes, nothing is re-sent)."""
    t0 = _t0()
    broker = _Broker(orders=[_order("x", at=t0 - timedelta(seconds=5), fap=499.0)],
                     own_ids=["x"])
    ex, row = _executor(broker)
    ex._settled_close_ids["x"] = 7
    _guard(ex, t0)
    assert "x" not in ex._ids_owned_elsewhere(7)
    assert "x" in ex._ids_owned_elsewhere(8)
    assert await ex.close_guard_verdict(row) == "finished"
    assert _written(ex)["exit_price"] == 499.0


@pytest.mark.asyncio
async def test_each_id_less_close_is_matched_only_from_its_own_window_start():
    """review 6 #0 (strengthened) — two id-less closes recorded 600s apart:
    the order list is fetched from the earlier one's window, but an order
    sent 500s before the later close is outside the later close's own window
    (e_at - GUARD_MATCH_BEFORE_S) and is not taken as it. Only the earlier
    close's 4 shares are found, which is not the row's 10: refuse."""
    t0 = _t0()
    early = t0 - timedelta(seconds=600)
    broker = _Broker(
        orders=[
            _order("c4", qty=4, at=early + timedelta(seconds=2), fap=504.0),
            _order("c6-early", qty=6, at=t0 - timedelta(seconds=500), fap=506.0),
        ],
        own_ids=["c4", "c6-early"],
    )
    ex, row = _executor(broker)
    ex._close_unverified[7] = early
    ex._close_unverified_meta[7] = [
        {"qty": 4, "order_id": None, "at": early.isoformat(), "symbol": "SPY"},
        {"qty": 6, "order_id": None, "at": t0.isoformat(), "symbol": "SPY"},
    ]
    assert await ex.close_guard_verdict(row) == "refuse"
    _not_closed(ex)
    assert broker.afters[0] <= early - timedelta(seconds=ex.GUARD_MATCH_BEFORE_S)


@pytest.mark.asyncio
@pytest.mark.parametrize("own", [False, True], ids=["two_foreign", "two_own"])
async def test_two_orders_that_could_be_this_close_refuse(own):
    """review 6 #0 — more than one candidate is ambiguous: refuse, never
    'oldest match wins'."""
    t0 = _t0()
    broker = _Broker(
        orders=[
            _order("a", at=t0 - timedelta(seconds=8), fap=499.0),
            _order("b", at=t0 - timedelta(seconds=4), fap=501.0),
        ],
        own_ids=["a", "b"] if own else [],
    )
    ex, row = _executor(broker)
    _guard(ex, t0)
    assert await ex.close_guard_verdict(row) == "refuse"
    _not_closed(ex)


@pytest.mark.asyncio
async def test_settled_close_ids_survive_a_restart():
    """review 6 #0 — the other-row settled close ids persist with the guards."""
    es = _ES()
    first, _ = _executor(_Broker(), repo=es)
    first.note_close_in_flight(9, qty=10, order_id="prev")
    first._forget_trade(9)
    await first._persist_guards()
    await _drain(first)
    second, _ = _executor(_Broker(), repo=es)
    await second.hydrate_guards()
    assert second._settled_close_ids == {"prev": 9}


# ─────────────────────────── the late-close listener ───────────────────────────


def _bare_client():
    client = AlpacaClient.__new__(AlpacaClient)
    client._liquidation_order_ids = []
    client._liquidation_order_id_set = set()
    client._late_close_listener = None
    return client


@pytest.mark.asyncio
async def test_a_late_close_id_settles_the_guard_by_id_without_the_holdoff():
    """review 6 #0 (late listener) — AlpacaClient._record_late_close hands the
    id to the executor, which attaches it to the id-less guard; the verdict
    then reads that order directly, inside the hold-off, with no list."""
    client = _bare_client()
    ex, row = _executor(client)
    await ex._mark_close_unverified(row, BrokerCallTimeout("x"))

    client._record_late_close(
        SimpleNamespace(id="late-1", symbol="SPY", qty="10"), label="close_position", symbol="SPY"
    )
    assert ex._close_unverified_meta[7][0]["order_id"] == "late-1"
    assert "late-1" in client.liquidation_order_ids

    reads: list[str] = []

    async def _get_order(oid, *, nested=False):
        reads.append(oid)
        return SimpleNamespace(id=oid, status="filled", qty=10, filled_qty=10,
                               filled_avg_price=503.0)

    client.get_order = _get_order
    client.list_orders = AsyncMock(side_effect=AssertionError("no list lookup expected"))
    assert await ex.close_guard_verdict(row) == "finished"
    assert reads == ["late-1"]
    client.list_orders.assert_not_awaited()
    assert _written(ex)["exit_price"] == 503.0


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["two_guards", "other_qty"])
async def test_a_late_close_id_attaches_only_to_the_one_guard_it_can_be(case):
    """review 6 #0 (late listener, complement) — no attach when two id-less
    guards could own it, or when its qty is not the guarded close's."""
    client = _bare_client()
    ex, row = _executor(client)
    await ex._mark_close_unverified(row, BrokerCallTimeout("x"))
    qty = "10"
    if case == "two_guards":
        await ex._mark_close_unverified(_row(id=8), BrokerCallTimeout("x"))
    else:
        qty = "5"
    client._record_late_close(
        SimpleNamespace(id="late-1", symbol="SPY", qty=qty), label="close_position", symbol="SPY"
    )
    assert all(e["order_id"] is None for es in ex._close_unverified_meta.values() for e in es)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["guard_without_qty", "late_close_without_qty", "neither"])
async def test_a_late_close_id_attaches_when_either_side_has_no_qty(case):
    """review 6 #0 (late listener, strengthened) — a guard recorded without a
    qty, or a late close that carries none, still attaches to the one id-less
    guard on that symbol (an unknown qty is not a mismatch)."""
    client = _bare_client()
    ex, row = _executor(client)
    if case == "late_close_without_qty":
        await ex._mark_close_unverified(row, BrokerCallTimeout("x"))
    else:
        ex.note_close_in_flight(7, symbol="SPY")
    assert ex._close_unverified_meta[7][0]["qty"] == (10 if case == "late_close_without_qty" else None)
    late_qty = "10" if case == "guard_without_qty" else None
    client._record_late_close(
        SimpleNamespace(id="late-1", symbol="SPY", qty=late_qty), label="close_position", symbol="SPY"
    )
    assert ex._close_unverified_meta[7][0]["order_id"] == "late-1"


@pytest.mark.asyncio
@pytest.mark.parametrize("qty", [None, 10], ids=["no_qty", "same_qty"])
@pytest.mark.parametrize("late_symbol", ["QQQ", "SPY"])
async def test_a_late_close_id_attaches_only_to_a_guard_on_its_own_symbol(late_symbol, qty):
    """review 6 #0 (late listener, review 8 test round) — a QQQ late close never attaches to the one id-less SPY guard; a SPY one does."""
    client = _bare_client()
    ex, row = _executor(client)
    ex.note_close_in_flight(7, qty=qty, symbol="SPY")
    client._record_late_close(
        SimpleNamespace(id="late-q", symbol=late_symbol, qty=None if qty is None else str(qty)),
        label="close_position", symbol=late_symbol,
    )
    (entry,) = ex._close_unverified_meta[7]
    assert entry["order_id"] == ("late-q" if late_symbol == "SPY" else None)
    assert entry["symbol"] == "SPY"
    await _drain(ex)


@pytest.mark.asyncio
async def test_a_guards_time_symbol_and_late_id_survive_restarts():
    """review 6 #0 (restart, strengthened) — `at` and `symbol` are written
    with the guard and restored as stored (not re-stamped at boot), so a late
    close after a restart still attaches; the attached id is persisted and
    the next process reads that order instead of matching the list."""
    es = _ES()
    client = _bare_client()
    first, row = _executor(client, repo=es, mode="LIVE")
    await first._mark_close_unverified(row, BrokerCallTimeout("x"))
    await _drain(first)
    stored = es.d["executor_guards:LIVE"]["close_unverified_meta"]["7"][0]
    assert (stored["qty"], stored["order_id"], stored["symbol"]) == (10, None, "SPY")
    assert stored["at"] == first._close_unverified_meta[7][0]["at"]
    # Time passes before the restart: the stored stamps are old.
    t0 = _t0()
    es.d["executor_guards:LIVE"]["close_unverified"]["7"] = t0.isoformat()
    es.d["executor_guards:LIVE"]["close_unverified_meta"]["7"][0]["at"] = t0.isoformat()

    second, _ = _executor(client, repo=es, mode="LIVE")
    await second.hydrate_guards()
    assert second._close_unverified[7] == t0
    assert second._close_unverified_meta[7] == [
        {"qty": 10, "order_id": None, "at": t0.isoformat(), "symbol": "SPY"}
    ]
    client._record_late_close(
        SimpleNamespace(id="late-1", symbol="SPY", qty="10"), label="close_position", symbol="SPY"
    )
    assert second._close_unverified_meta[7][0]["order_id"] == "late-1"
    await _drain(second)

    third, _ = _executor(client, repo=es, mode="LIVE")
    await third.hydrate_guards()
    assert third._close_unverified_meta[7] == [
        {"qty": 10, "order_id": "late-1", "at": t0.isoformat(), "symbol": "SPY"}
    ]


# ─────────────────────────── confirmed#11 / #15: row already closed ───────────────────────────


@pytest.mark.asyncio
async def test_a_found_close_for_a_row_closed_elsewhere_announces_nothing():
    """review 6 #11/#15 — close_if_open returns False: verdict 'finished',
    no update_fields, no audit, no broadcast, no on_close, guard dropped."""
    broker = _Broker(orders_by_id={"c-1": SimpleNamespace(
        id="c-1", status="filled", qty=10, filled_qty=10, filled_avg_price=505.0)})
    ex, row = _executor(broker)
    ex.trades.close_if_open = AsyncMock(return_value=False)
    ex.on_close = AsyncMock()
    ex.broadcaster = MagicMock()
    ex.note_close_in_flight(7, qty=10, order_id="c-1")
    assert await ex.close_guard_verdict(row) == "finished"
    ex.trades.close_if_open.assert_awaited_once()
    ex.trades.update_fields.assert_not_awaited()
    ex._audit_logger.record.assert_not_awaited()
    ex.broadcaster.publish.assert_not_called()
    ex.on_close.assert_not_awaited()
    assert 7 not in ex._close_unverified and 7 not in ex._close_unverified_meta


class _Trades:
    """In-memory repo with close_if_open's write-only-while-OPEN semantics."""

    def __init__(self, row):
        self.row = row
        self.writes: list[tuple[str, str | None]] = []

    async def get(self, tid):
        return SimpleNamespace(**vars(self.row))

    async def close_if_open(self, tid, **fields):
        self.writes.append(("close_if_open", fields.get("reason")))
        if self.row.status != "OPEN":
            return False
        for k, v in fields.items():
            setattr(self.row, k, v)
        return True

    async def update_fields(self, tid, **fields):
        self.writes.append(("update_fields", fields.get("reason")))
        for k, v in fields.items():
            setattr(self.row, k, v)


@pytest.mark.asyncio
async def test_the_reconciler_closing_the_row_mid_verdict_is_not_overwritten():
    """review 6 #15 — while the verdict awaits get_order the reconciler closes
    the row and fans it out; the recovered close keeps its exit and fires
    on_close exactly once."""
    from app.db.repos.trades_repo import close_trade_if_open

    row = _row()
    trades = _Trades(row)
    holder: dict = {}

    async def _reconciler_closes_then_filled():
        await close_trade_if_open(trades, 7, reason="RECONCILED_EXTERNAL", exit_price=101.02,
                                  status="CLOSED", sm_state="CLOSED")
        await holder["ex"]._notify_close(7)
        return SimpleNamespace(id="c-1", status="filled", qty=10, filled_qty=10,
                               filled_avg_price=102.0)

    broker = _Broker(orders_by_id={"c-1": _reconciler_closes_then_filled})
    ex = PaperExecutor(alpaca=broker, trades=trades, slippage=MagicMock(), mode="PAPER",
                       audit_logger=SimpleNamespace(record=AsyncMock()))
    holder["ex"] = ex
    ex.on_close = AsyncMock()
    ex.note_close_in_flight(7, qty=10, order_id="c-1")
    assert await ex.close(7, reason="MAX_HOLD") is True
    assert broker.close_calls == 0
    assert trades.writes == [
        ("close_if_open", "RECONCILED_EXTERNAL"),
        ("close_if_open", "CLOSE_OUTCOME_RECOVERED"),
    ]
    assert (row.reason, row.exit_price) == ("RECONCILED_EXTERNAL", 101.02)
    assert ex.on_close.await_count == 1
    ex._audit_logger.record.assert_not_awaited()
    assert 7 not in ex._close_unverified


# ─────────────────────────── confirmed#14: unread stored guards ───────────────────────────


def _live_ex(es, broker=None, row=None):
    ex, _ = _executor(broker or _Broker(), row=row, repo=es, mode="LIVE")
    return ex


async def _process_one(es, *tids):
    first = _live_ex(es)
    for tid in tids:
        first.note_close_in_flight(tid, qty=40)
    await first._persist_guards()
    await _drain(first)
    return set(es.d["executor_guards:LIVE"]["close_unverified"])


@pytest.mark.asyncio
async def test_a_failed_boot_read_is_merged_not_overwritten_by_the_next_persist():
    """review 6 #14 — the boot read fails; the next persist reads (merges)
    first, so the store keeps the previous process's guard 7 and the new 9."""
    es = _ES()
    assert await _process_one(es, 7) == {"7"}
    second = _live_ex(es)
    es.get_failures = 1
    await second.hydrate_guards()
    assert second._guards_loaded is False
    second.note_close_in_flight(9, qty=10, order_id="o9")
    await second._persist_guards()
    await _drain(second)
    stored = es.d["executor_guards:LIVE"]
    assert set(stored["close_unverified"]) == {"7", "9"}
    assert stored["close_unverified_meta"]["7"][0]["qty"] == 40
    assert {7, 9} <= set(second._close_unverified)


@pytest.mark.asyncio
async def test_a_persist_while_the_stored_guards_stay_unreadable_writes_nothing():
    """review 6 #14 — reads keep failing: the persist is skipped, the stored
    guard is not erased."""
    es = _ES()
    await _process_one(es, 7)
    sets_before = es.sets
    second = _live_ex(es)
    es.always_fail = True
    second.note_close_in_flight(9, qty=10, order_id="o9")
    await second._persist_guards()
    await _drain(second)
    assert es.sets == sets_before
    assert set(es.d["executor_guards:LIVE"]["close_unverified"]) == {"7"}


@pytest.mark.asyncio
async def test_a_guard_dropped_before_the_late_read_is_not_resurrected():
    """review 6 #14 — a guard settled in this process before the stored
    guards could be read stays gone; the other stored guard is kept."""
    es = _ES()
    assert await _process_one(es, 7, 8) == {"7", "8"}
    second = _live_ex(es)
    es.get_failures = 1
    await second.hydrate_guards()
    second._forget_trade(7)  # settled here while the store was unreadable
    await second._persist_guards()
    await _drain(second)
    assert set(es.d["executor_guards:LIVE"]["close_unverified"]) == {"8"}
    assert 7 not in second._close_unverified and 8 in second._close_unverified


@pytest.mark.asyncio
async def test_a_close_after_a_failed_boot_read_still_sees_the_stored_guard():
    """review 6 #14 — close() re-reads the stored guards before sending, so
    the previous process's unknown-outcome close is not re-sent."""
    es = _ES()
    await _process_one(es, 7)
    broker = _Broker()
    second = _live_ex(es, broker=broker, row=_row())
    es.get_failures = 1
    await second.hydrate_guards()
    assert second._guards_loaded is False
    assert await second.close(7, reason="MAX_HOLD") is False
    assert broker.close_calls == 0
    assert 7 in second._close_unverified


# ─────────────────────────── confirmed#9: the paged lookup ───────────────────────────


@pytest.mark.asyncio
async def test_a_close_only_a_later_page_holds_is_found():
    """review 6 #9 — page size 5, seven older SPY orders, then the close: it
    is found only by advancing the cursor to a second page."""
    t0 = _t0()
    older = [_order(f"b-{i}", side="BUY", qty=1, at=t0 - timedelta(seconds=60)
                    + timedelta(milliseconds=10 * i)) for i in range(7)]
    broker = _Broker(orders=[*older, _order("the-close", at=t0 - timedelta(seconds=2))],
                     own_ids=["the-close"])
    ex, row = _executor(broker)
    ex.GUARD_LOOKUP_PAGE = 5
    _guard(ex, t0)
    assert await ex.close_guard_verdict(row) == "finished"
    assert broker.list_calls >= 2
    assert broker.afters[1] > broker.afters[0]
    fields = _written(ex)
    assert fields["reason"] == "CLOSE_OUTCOME_RECOVERED" and fields["exit_price"] == 505.0


@pytest.mark.asyncio
async def test_a_stalled_cursor_is_not_proof_that_no_close_landed():
    """review 6 #9 — every full page shares one submitted_at, so the cursor
    cannot advance: refuse, keep the guard."""
    t0 = _t0()
    same = t0 - timedelta(seconds=60)
    older = [_order(f"b-{i}", side="BUY", qty=1, at=same) for i in range(12)]
    broker = _Broker(orders=[*older, _order("the-close", at=t0 - timedelta(seconds=2))],
                     own_ids=["the-close"])
    ex, row = _executor(broker)
    ex.GUARD_LOOKUP_PAGE = 5
    _guard(ex, t0)
    assert await ex.close_guard_verdict(row) == "refuse"
    _not_closed(ex)
    assert broker.list_calls == 2


@pytest.mark.asyncio
async def test_the_page_cap_is_not_proof_that_no_close_landed():
    """review 6 #9 — the walk hits GUARD_LOOKUP_MAX_PAGES before the end:
    refuse after exactly that many pages, keep the guard."""
    t0 = _t0()
    older = [_order(f"b-{i}", side="BUY", qty=1, at=t0 - timedelta(seconds=100)
                    + timedelta(milliseconds=10 * i)) for i in range(200)]
    broker = _Broker(orders=[*older, _order("the-close", at=t0 - timedelta(seconds=2))],
                     own_ids=["the-close"])
    ex, row = _executor(broker)
    ex.GUARD_LOOKUP_PAGE = 5
    ex.GUARD_LOOKUP_MAX_PAGES = 3
    _guard(ex, t0)
    assert await ex.close_guard_verdict(row) == "refuse"
    _not_closed(ex)
    assert broker.list_calls == 3


# ─────────────────────────── unverified#2: id-known branches ───────────────────────────


def _entry_with_legs(*legs):
    return SimpleNamespace(id="ent-1", status="filled", qty=10, filled_qty=10,
                           filled_avg_price=100.0, legs=list(legs))


def _leg(lid, status, *, filled=0, px=None):
    return SimpleNamespace(id=lid, side="SELL", qty=10, status=status,
                           filled_qty=filled, filled_avg_price=px)


@pytest.mark.asyncio
async def test_a_found_close_plus_leg_fills_finishes_at_the_blended_price():
    """review 6 unverified#2 (a) — a filled close of the residual 6 plus a
    leg that sold 4 closes the row at the blended exit."""
    broker = _Broker(orders_by_id={
        "c-1": SimpleNamespace(id="c-1", status="filled", qty=6, filled_qty=6,
                               filled_avg_price=101.0),
        ("ent-1", True): _entry_with_legs(_leg("tp", "canceled", filled=4, px=104.0),
                                          _leg("sl", "canceled")),
    })
    ex, row = _executor(broker, row=_row(alpaca_order_id="ent-1"))
    ex.note_close_in_flight(7, qty=6, order_id="c-1")
    assert await ex.close_guard_verdict(row) == "finished"
    fields = _written(ex)
    assert fields["exit_price"] == pytest.approx((4 * 104.0 + 6 * 101.0) / 10)
    assert broker.list_calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "close_read, legs_read, expected",
    [
        # (b) legs unreadable: a full-qty close still refuses (legs may have sold too)
        (dict(qty=10, status="filled", filled_qty=10, filled_avg_price=101.0),
         RuntimeError("legs down"), "refuse"),
        # (c) a leg fill with no price
        (dict(qty=6, status="filled", filled_qty=6, filled_avg_price=101.0),
         _entry_with_legs(_leg("tp", "canceled", filled=4, px=None)), "refuse"),
        # (d) the close is still working
        (dict(qty=6, status="new", filled_qty=0, filled_avg_price=None), None, "refuse"),
        # (d) the close filled part and then ended
        (dict(qty=6, status="canceled", filled_qty=4, filled_avg_price=101.0), None, "refuse"),
        # (d) the close cannot be read
        (RuntimeError("get_order down"), None, "refuse"),
        # (d) the close ended with no fill: nothing landed
        (dict(qty=6, status="canceled", filled_qty=0, filled_avg_price=None), None, "clear"),
    ],
    ids=["legs_unreadable", "leg_fill_unpriced", "working", "partial_ended",
         "read_error", "canceled_unfilled"],
)
async def test_an_id_known_close_settles_only_on_a_provable_fill(close_read, legs_read, expected):
    """review 6 unverified#2 (b)-(d) (strengthened) — the id-known verdict
    branches, past the hold-off with an empty order list: a read error or a
    working / part-filled close must refuse on its own, not fall back to the
    id-less lookup (which would find nothing and say 'clear')."""
    close = close_read if isinstance(close_read, BaseException) else SimpleNamespace(
        id="c-1", **close_read)
    sent_qty = getattr(close, "qty", 6)
    by_id = {"c-1": close}
    row = _row()
    if legs_read is not None:
        by_id[("ent-1", True)] = legs_read
        row = _row(alpaca_order_id="ent-1")
    broker = _Broker(orders_by_id=by_id)
    ex, row = _executor(broker, row=row)
    ex.note_close_in_flight(7, qty=sent_qty, order_id="c-1")
    t0 = _t0()
    ex._close_unverified[7] = t0
    ex._close_unverified_meta[7][0]["at"] = t0.isoformat()
    assert await ex.close_guard_verdict(row) == expected
    ex.trades.close_if_open.assert_not_awaited()
    ex.trades.update_fields.assert_not_awaited()
    assert (7 in ex._close_unverified) is (expected == "refuse")
    assert broker.list_calls == 0
