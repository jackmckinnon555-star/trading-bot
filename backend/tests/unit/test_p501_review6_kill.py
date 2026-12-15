"""Round-6 review fixes — the kill switch's flatten vs. closes made elsewhere.

- confirmed #1: the book is read once per press, and exit management keeps
  running while killed. A row the executor closed after that read (its guard
  and claim already gone) got a second close from the per-row loop or from
  the verify-loop retry. The kill now re-reads the row once it holds the
  claim: CLOSED is counted as ``closed_elsewhere`` and nothing is sent; an
  unreadable row sends nothing and is unverified.
- confirmed #3: a row whose bracket legs were still working (the one open-
  order snapshot failed, a leg cancel timed out) was skipped with nothing
  sent. The kill now cancels those legs (or frees the symbol) and counts
  again before the close.
- confirmed #4: the verify-loop retry filter took claims before the try that
  releases them, so a cancel during its guard read leaked the claim for good.
- unverified #4 / #8: residual paths and a legitimate verify retry through
  the real executor were untested.
- control.py: a press during a flatten the breaker or the throttle started
  was told the flatten came from "an earlier press".

P.101 review 19 — the leg-release pins below were updated: no entry is read
before its cancel any more. A booked row whose entry may still be working
(here: the open-order snapshot failed) has that entry cancelled by its own id
in the post-close pass, after every close, and read only after the verify.
Round 18 read the entry first and skipped the cancel when it read filled.
The fakes now keep ``seq``: landed cancels, closes and plain order reads, in
order.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import app.modules.executor.kill_switch as ks_mod
import app.modules.executor.paper as paper_mod
from app.modules.executor.kill_switch import KillSwitch
from app.modules.executor.paper import PaperExecutor
from app.modules.market_data.alpaca_client import BrokerCallTimeout

# ─────────────────────────── fakes ───────────────────────────


def _row(tid: int, symbol: str, qty: int = 10, **kw):
    base = dict(
        id=tid, symbol=symbol, qty=qty, side="BUY", sm_state="ENTERED",
        status="OPEN", entry_price=100.0, alpaca_order_id=None,
        stop_price=98.0, target_price=104.0, slippage_bps=None,
        entry_time=datetime.now(UTC),
    )
    base.update(kw)
    return SimpleNamespace(**base)


class _Book:
    """A stateful trades store shared by the kill switch and the executor.
    Every read hands out a copy, so the kill's book snapshot goes stale the
    way a real DB read does."""

    def __init__(self, rows, *, get_errors=()):
        self.rows = {int(r.id): r for r in rows}
        # One entry per get() call: an Exception raises, None reads normally.
        self.get_errors = list(get_errors)
        self.gets = 0

    async def list_open(self, **kwargs):
        return [SimpleNamespace(**vars(r)) for r in self.rows.values() if r.status == "OPEN"]

    async def get(self, tid):
        self.gets += 1
        err = self.get_errors.pop(0) if self.get_errors else None
        if err is not None:
            raise err
        r = self.rows.get(int(tid))
        return None if r is None else SimpleNamespace(**vars(r))

    async def close_if_open(self, tid, **fields):
        r = self.rows.get(int(tid))
        if r is None or r.status != "OPEN":
            return False
        for k, v in fields.items():
            setattr(r, k, v)
        return True

    async def update_fields(self, tid, **fields):
        r = self.rows[int(tid)]
        for k, v in fields.items():
            setattr(r, k, v)


def _filled(oid, qty=10):
    return SimpleNamespace(id=oid, status="filled", filled_qty=qty, qty=qty, filled_avg_price=101.0)


def _canceled(oid, qty=10):
    return SimpleNamespace(id=oid, status="canceled", filled_qty=0, qty=qty, filled_avg_price=None)


class _Broker:
    """Records every close; a symbol in ``gates`` holds its first close until
    the gate is set. Non-nested order reads answer filled."""

    def __init__(self):
        self.close_calls: list[tuple[str, int]] = []
        self.canceled: list[str] = []
        self.gates: dict[str, asyncio.Event] = {}
        self.reached = asyncio.Event()
        self._n = 0

    async def list_orders(self, *, status="all", limit=100, **_kw):
        return []

    async def cancel_order(self, oid):
        self.canceled.append(str(oid))

    async def close_position(self, symbol, qty=None):
        self.close_calls.append((symbol, int(qty or 0)))
        self._n += 1
        oid = f"close-{self._n}"
        gate = self.gates.pop(symbol, None)
        if gate is not None:
            self.reached.set()
            await gate.wait()
        return SimpleNamespace(id=oid, filled_avg_price=101.0)

    async def get_order(self, oid, *, nested=False):
        return _filled(oid)

    async def list_positions(self):
        return []


def _executor(broker, book):
    return PaperExecutor(
        alpaca=broker, trades=book, slippage=MagicMock(), mode="LIVE",
        audit_logger=SimpleNamespace(record=AsyncMock()),
    )


def _kill(broker, book, executor):
    ks = KillSwitch(alpaca=broker, trades_repo=book, mode="LIVE",  # type: ignore[arg-type]
                    executor=executor)
    ks._verify_delay_s = 0.0
    return ks


class _LogSpy:
    def __init__(self):
        self.events: list[str] = []

    def _rec(self, event, *_a, **_kw):
        self.events.append(event)

    info = warning = error = debug = exception = critical = _rec


@pytest.fixture
def kill_log(monkeypatch):
    spy = _LogSpy()
    monkeypatch.setattr(ks_mod, "log", spy)
    return spy


# ─────────────── confirmed #1 — a row closed elsewhere is not closed again ───────────────


@pytest.mark.asyncio
async def test_a_row_the_executor_closed_while_the_kill_worked_is_not_closed_again(kill_log):
    """review 6 confirmed #1 (a) — per-row loop re-reads the row under its claim."""
    book = _Book([_row(1, "AAA"), _row(2, "BBB")])
    broker = _Broker()
    gate = asyncio.Event()
    broker.gates["AAA"] = gate
    ex = _executor(broker, book)
    ks = _kill(broker, book, ex)
    engaging = asyncio.create_task(ks.engage(reason="DAILY_LOSS_5PCT"))
    await asyncio.wait_for(broker.reached.wait(), 5)
    # The kill is inside close_position(AAA); the executor's max-hold sweep
    # closes BBB in full, drops its guard and releases its claim.
    assert await ex.close(2, reason="MAX_HOLD") is True
    assert book.rows[2].status == "CLOSED"
    assert 2 not in ex._close_unverified and 2 not in ex._closing
    gate.set()
    res = await asyncio.wait_for(engaging, 10)
    assert broker.close_calls == [("AAA", 10), ("BBB", 10)]
    assert res["closed_elsewhere"] == 1
    assert res["unverified"] == 0
    assert "kill.row_closed_elsewhere" in kill_log.events
    assert ex._closing == set()
    # review 6 #1 (strengthened) — the per-row record says so, not "failed"
    # or nothing (a re-press reads this record).
    assert ks._row_outcomes[ks._row_key(book.rows[2])] == ("closed_elsewhere", None)
    assert ks._row_outcomes[ks._row_key(book.rows[1])] == ("submitted", "close-1")


@pytest.mark.asyncio
async def test_a_close_the_executor_tries_during_the_kills_re_read_is_refused_by_the_claim(kill_log):
    """review 6 confirmed #1 (a) (strengthened, round 8) — the per-row loop takes the claim BEFORE its re-read."""
    outcome: list[bool] = []

    class _SweepDuringReRead(_Book):
        """The first read of row 1 is the kill's re-read. While it is in
        flight the executor's max-hold sweep tries the row, and the read
        answers the copy it took before the sweep acted."""

        def __init__(self, rows):
            super().__init__(rows)
            self.fired = False
            self.closing_at_read: set | None = None

        async def get(self, tid):
            if int(tid) == 1 and not self.fired:
                self.fired = True
                self.gets += 1
                snap = SimpleNamespace(**vars(self.rows[1]))
                self.closing_at_read = set(ex._closing)
                outcome.append(await ex.close(1, reason="MAX_HOLD"))
                return snap
            return await super().get(tid)

    book = _SweepDuringReRead([_row(1, "AAA")])
    broker = _Broker()
    ex = _executor(broker, book)
    ks = _kill(broker, book, ex)
    res = await asyncio.wait_for(ks.engage(reason="DAILY_LOSS_5PCT"), 10)
    assert book.closing_at_read == {1}  # the kill held the claim during its re-read
    assert outcome == [False]  # so the sweep's close was refused at the claim
    # One close for the row, and it is the kill's.
    assert broker.close_calls == [("AAA", 10)]
    assert ks._row_outcomes[ks._row_key(book.rows[1])] == ("submitted", "close-1")
    assert res["closed_elsewhere"] == 0
    assert res["closes_in_flight_not_resent"] == 0
    assert res["unverified"] == 0
    assert ex._closing == set()


@pytest.mark.asyncio
async def test_a_row_the_executor_closed_during_the_verify_gets_no_retry(kill_log):
    """review 6 confirmed #1 (b) — the verify retry filter re-reads the row too."""
    book = _Book([_row(1, "AAA")])
    outcome: list[bool] = []

    class _ClosedDuringVerify(_Broker):
        def __init__(self):
            super().__init__()
            self.close1_reads = 0

        async def get_order(self, oid, *, nested=False):
            if oid != "close-1":
                return _filled(oid)
            self.close1_reads += 1
            if self.close1_reads == 1:
                # The kill's verify read: meanwhile the executor reads close-1
                # as canceled (guard clear), sends close-2, fills, closes the row.
                outcome.append(await ex.close(1, reason="MAX_HOLD"))
            return _canceled(oid)

    broker = _ClosedDuringVerify()
    ex = _executor(broker, book)
    ks = _kill(broker, book, ex)
    res = await asyncio.wait_for(ks.engage(reason="DAILY_LOSS_5PCT"), 10)
    assert outcome == [True]
    assert book.rows[1].status == "CLOSED"
    # close-1 by the kill, close-2 by the executor, and no third close.
    assert broker.close_calls == [("AAA", 10), ("AAA", 10)]
    assert res["closed_elsewhere"] == 1
    assert res["unverified"] == 0
    assert res["closes_in_flight_not_resent"] == 0
    assert ex._closing == set()
    # review 6 #1 (strengthened) — the retry filter replaces the row's
    # ("submitted", "close-1") record: that close is no longer the story.
    assert ks._row_outcomes[ks._row_key(book.rows[1])] == ("closed_elsewhere", None)


@pytest.mark.asyncio
async def test_an_unreadable_row_sends_nothing_and_is_unverified(kill_log):
    """review 6 confirmed #1 — a failed re-read (None) sends no close."""
    book = _Book([_row(1, "AAA")], get_errors=[RuntimeError("database is locked")])
    broker = _Broker()
    ex = _executor(broker, book)
    res = await _kill(broker, book, ex).engage(reason="DAILY_LOSS_5PCT")
    assert broker.close_calls == []
    assert res["closes_in_flight_not_resent"] == 1
    assert res["unverified"] == 1
    assert res["closed_elsewhere"] == 0
    assert "kill.row_unreadable_not_sent" in kill_log.events
    assert ex._closing == set()


@pytest.mark.asyncio
async def test_a_row_unreadable_at_the_verify_retry_is_not_resent():
    """review 6 confirmed #1 (b) (strengthened, rounds 7-8) — the retry filter's failed re-read counts unverified once."""

    class _Canceled(_Broker):
        def __init__(self):
            super().__init__()
            self.close1_reads = 0

        async def get_order(self, oid, *, nested=False):
            if oid == "close-1":
                self.close1_reads += 1
            return _canceled(oid)

    class _LockedAfterVerify(_Book):
        """Keyed off broker state, not the read's index: row 1 reads normally
        until the verify has read close-1 as canceled; the next read of row 1
        (the retry filter's) fails once."""

        def __init__(self, rows, broker):
            super().__init__(rows)
            self.broker = broker
            self.failed_reads = 0
            self.at_failure: tuple | None = None

        async def get(self, tid):
            if int(tid) == 1 and self.broker.close1_reads >= 1 and not self.failed_reads:
                self.gets += 1
                self.failed_reads += 1
                self.at_failure = (self.broker.close1_reads, set(ex._closing))
                raise RuntimeError("database is locked")
            return await super().get(tid)

    broker = _Canceled()
    book = _LockedAfterVerify([_row(1, "AAA")], broker)
    ex = _executor(broker, book)
    ks = _kill(broker, book, ex)
    res = await asyncio.wait_for(ks.engage(reason="DAILY_LOSS_5PCT"), 10)
    assert broker.close_calls == [("AAA", 10)]
    # Two reads of row 1: the per-row re-read, then the retry filter's, which
    # failed after close-1 was read once and while the filter held the claim.
    assert book.gets == 2
    assert book.failed_reads == 1
    assert book.at_failure == (1, {1})
    # Nothing past the failed read: no guard read of close-1, no retry.
    assert broker.close1_reads == 1
    assert res["closes_in_flight_not_resent"] == 1
    assert res["unverified"] == 1
    assert res["closed_elsewhere"] == 0
    assert res["retries"] == 0
    assert res["positions_closed"] == 1
    # Unknown is not "closed elsewhere": the record still names the kill's close.
    assert ks._row_outcomes[ks._row_key(book.rows[1])] == ("submitted", "close-1")
    assert ex._closing == set()


@pytest.mark.asyncio
async def test_a_retry_whose_row_the_executor_holds_is_not_sent_and_its_claim_is_kept():
    """review 6 confirmed #4 — retry filter: try_claim_close False sends nothing and releases nothing."""
    book = _Book([_row(1, "AAA")])

    class _SweepClaimsDuringVerify(_Broker):
        def __init__(self):
            super().__init__()
            self.close1_reads = 0
            self.claimed: list[bool] = []

        async def get_order(self, oid, *, nested=False):
            if oid != "close-1":
                return _filled(oid)
            self.close1_reads += 1
            if self.close1_reads == 1:
                # The kill's verify read: meanwhile the executor's sweep
                # claims row 1 and is still working on it.
                self.claimed.append(ex.try_claim_close(1))
            return _canceled(oid)

    broker = _SweepClaimsDuringVerify()
    ex = _executor(broker, book)
    res = await _kill(broker, book, ex).engage(reason="DAILY_LOSS_5PCT")
    assert broker.claimed == [True]
    assert broker.close_calls == [("AAA", 10)]
    # Refused at the claim: no re-read of the row, no guard read of close-1.
    assert book.gets == 1
    assert broker.close1_reads == 1
    assert res["retries"] == 0
    assert res["closes_in_flight_not_resent"] == 1
    assert res["unverified"] == 1
    assert res["closed_elsewhere"] == 0
    # The executor's claim is the executor's to release.
    assert ex._closing == {1}
    ex.release_close(1)


def _ks_with_repo(repo=None, executor=None):
    return KillSwitch(alpaca=SimpleNamespace(), trades_repo=repo, mode="LIVE",  # type: ignore[arg-type]
                      executor=executor)


@pytest.mark.parametrize(
    "answer, expected",
    [
        (SimpleNamespace(id=1, status="OPEN"), True),
        (SimpleNamespace(id=1, status="open"), True),
        (SimpleNamespace(id=1, status="CLOSED"), False),
        (SimpleNamespace(id=1, status="CANCELED"), False),
        # The safe side: the book listed the row moments ago.
        (None, True),  # no such row
        (SimpleNamespace(id=99, status="CLOSED"), True),  # a store answering one row for every id
        (SimpleNamespace(id=1, status=MagicMock()), True),  # a status that is not a string
    ],
)
@pytest.mark.asyncio
async def test_the_re_read_verdict_for_each_answer(answer, expected):
    """review 6 confirmed #1 — _row_still_open: CLOSED is False, odd answers stay open."""
    repo = SimpleNamespace(get=AsyncMock(return_value=answer))
    assert await _ks_with_repo(repo)._row_still_open(SimpleNamespace(id=1, symbol="AAA")) is expected


@pytest.mark.asyncio
async def test_the_re_read_falls_back_to_the_executor_store_and_reports_a_failed_read():
    """review 6 confirmed #1 — getter fallback, sync getter, and None on a read error."""
    closed = SimpleNamespace(id=1, status="CLOSED")
    ex = SimpleNamespace(trades=SimpleNamespace(get=lambda tid: closed))
    assert await _ks_with_repo(SimpleNamespace(), ex)._row_still_open(SimpleNamespace(id=1)) is False
    boom = SimpleNamespace(get=AsyncMock(side_effect=RuntimeError("locked")))
    assert await _ks_with_repo(boom)._row_still_open(SimpleNamespace(id=1)) is None
    # No id or no getter: nothing to re-read, the row stays open.
    assert await _ks_with_repo(boom)._row_still_open(SimpleNamespace(symbol="AAA")) is True
    assert await _ks_with_repo(SimpleNamespace())._row_still_open(SimpleNamespace(id=1)) is True


# ─────────────── confirmed #3 — legs still working are released first ───────────────


class _LegsBroker(_Broker):
    """A bracket entry ``ent-9`` whose legs live here. close_position is
    refused while any leg still holds the shares.

    P.101 review 19 — ``seq`` records, in order, every cancel that landed
    here (``("cancel", id)``), every close (``("close", symbol, qty)``, or
    ``("close_refused", ...)``) and every plain, non-nested order read
    (``("read", id)``), so a pin can say when the entry's own cancel and
    read happen relative to the close and its verify."""

    def __init__(self, legs, *, list_failures=0, cancel_timeouts_once=False, anon_legs=False,
                 entry_echo=False):
        super().__init__()
        # name -> [status, filled_qty, filled_avg_price]
        self.legs = {k: list(v) for k, v in legs.items()}
        self.list_failures = list_failures
        self.cancel_timeouts_once = cancel_timeouts_once
        self.anon_legs = anon_legs
        # The nested read also lists the entry order itself as a working
        # exit-side "leg" while its real legs work. It holds no shares.
        self.entry_echo = entry_echo
        self._timed_out: set[str] = set()
        self.seq: list[tuple] = []

    def _working(self):
        return [k for k, v in self.legs.items() if v[0] not in paper_mod._LEG_RELEASED]

    async def list_orders(self, *, status="all", limit=100, **_kw):
        if self.list_failures > 0:
            self.list_failures -= 1
            raise RuntimeError("list_orders failed")
        if status == "open":
            return [
                SimpleNamespace(id=k, symbol="AAA", client_order_id="", status=self.legs[k][0])
                for k in self._working()
            ]
        return []

    async def cancel_order(self, oid):
        oid = str(oid)
        if self.cancel_timeouts_once and oid in self.legs and oid not in self._timed_out:
            self._timed_out.add(oid)
            raise BrokerCallTimeout(f"cancel {oid} never answered")
        self.canceled.append(oid)
        self.seq.append(("cancel", oid))
        if oid in self.legs and self.legs[oid][0] not in paper_mod._LEG_RELEASED:
            self.legs[oid][0] = "canceled"

    async def close_position(self, symbol, qty=None):
        if self._working():
            self.close_calls.append((symbol, int(qty or 0)))
            self.seq.append(("close_refused", symbol, int(qty or 0)))
            raise RuntimeError("insufficient qty available for order")
        self.seq.append(("close", symbol, int(qty or 0)))
        return await super().close_position(symbol, qty=qty)

    async def get_order(self, oid, *, nested=False):
        if nested:
            legs = [
                SimpleNamespace(
                    id=None if self.anon_legs else k, status=s, filled_qty=fq,
                    filled_avg_price=px, side="SELL", qty=10,
                )
                for k, (s, fq, px) in self.legs.items()
            ]
            if self.entry_echo and self._working():
                legs.insert(0, SimpleNamespace(id=oid, status="new", filled_qty=0,
                                               filled_avg_price=None, side="SELL", qty=10))
            return SimpleNamespace(id=oid, status="filled", filled_qty=10, qty=10,
                                   filled_avg_price=100.0, legs=legs)
        self.seq.append(("read", str(oid)))
        return _filled(oid, qty=10)


def _bracket_row():
    return _row(1, "AAA", alpaca_order_id="ent-9")


@pytest.mark.asyncio
async def test_working_legs_are_cancelled_and_the_rest_closed(monkeypatch, kill_log):
    """review 6 confirmed #3 — snapshot failed, legs new/partially filled: cancel, recount, close.

    P.101 review 19 — the entry 'ent-9' is now cancelled by its own id once,
    AFTER the close (the post-close pass: with the snapshot unreadable the
    booked row's entry may still be working, and no entry is read before its
    cancel), then read after the verify of close-1. Round 18 read it first,
    saw it filled and sent no cancel, so this pin asserted 'ent-9' was never
    cancelled. Still pinned: the leg release never cancels the entry as a leg
    (the echo) — both legs go before the close, the entry only after it.

    P.103 (K2) — updated: the open-order list (unreadable at the start of
    the flatten) is read again before the post-close cancels, and it lists
    only the working legs: the entry 'ent-9' filled, so it is not open and
    gets no cancel by its id (it is still read, report only). Round 20
    cancelled it blind, before the list was read again."""
    monkeypatch.setattr(paper_mod, "LEG_RELEASE_POLL_S", 0.0)
    book = _Book([_bracket_row()])
    # Both open-order reads (rehydrate, snapshot) fail, so no leg was cancelled.
    # The nested read also echoes the entry 'ent-9' as a working exit-side
    # leg, so it reaches the working ids the release is handed.
    broker = _LegsBroker(
        {"l-tp": ["partially_filled", 4, 104.0], "l-sl": ["held", 0, None]},
        list_failures=2, entry_echo=True,
    )
    ex = _executor(broker, book)
    res = await _kill(broker, book, ex).engage(reason="DAILY_LOSS_5PCT")
    # review 6 #3 (strengthened) — the entry order is never cancelled as a
    # leg: the release cancels only l-tp and l-sl, before the close; the
    # entry's one cancel is by its own id after the close (review 19), and
    # its only plain read follows that cancel and the close's verify.
    assert broker.seq == [
        ("cancel", "l-tp"), ("cancel", "l-sl"), ("close", "AAA", 6),
        ("read", "close-1"), ("read", "ent-9"),
    ]
    assert broker.canceled == ["l-tp", "l-sl"]
    assert broker.close_calls == [("AAA", 6)]  # qty less what the leg sold
    # Only the entry's own cancel is counted there (the release counts legs).
    assert res["orders_canceled"] == 0
    # Its read after the cancel shows it ended: not tracked as working.
    assert res["pending_entries_rest_working"] == 0
    assert res["legs_unsettled"] == 0
    assert res["unverified"] == 0
    assert "kill.working_legs_released_before_close" in kill_log.events
    assert ex._closing == set()


@pytest.mark.asyncio
async def test_working_legs_whose_cancel_fails_free_the_symbol_then_close(monkeypatch, kill_log):
    """review 6 confirmed #3 — leg cancels time out: fall back to freeing the symbol's orders.

    P.101 review 19 — the free still cancels both legs before the close;
    the entry 'ent-9' (may still be working: the snapshot failed) is then
    cancelled by its own id after the close and read after the verify.
    Round 18 read it first (filled) and never cancelled it, so this pin
    listed only the two legs as cancelled.

    P.103 (K2) — updated: the open-order list (unreadable at the start of
    the flatten) is read again before the post-close cancels, and it lists
    only the working legs: the entry 'ent-9' filled, so it is not open and
    gets no cancel by its id (it is still read, report only). Round 20
    cancelled it blind, before the list was read again."""
    monkeypatch.setattr(paper_mod, "LEG_RELEASE_POLL_S", 0.0)
    book = _Book([_bracket_row()])
    broker = _LegsBroker(
        {"l-tp": ["new", 0, None], "l-sl": ["held", 0, None]},
        list_failures=2, cancel_timeouts_once=True,
    )
    ex = _executor(broker, book)
    res = await _kill(broker, book, ex).engage(reason="DAILY_LOSS_5PCT")
    assert "kill.leg_cancel_timeout" in kill_log.events
    assert "kill.freed_symbol_orders" in kill_log.events
    # The free's two cancels land before the close; the entry's after it.
    assert broker.seq == [
        ("cancel", "l-tp"), ("cancel", "l-sl"), ("close", "AAA", 10),
        ("read", "close-1"), ("read", "ent-9"),
    ]
    assert broker.canceled == ["l-tp", "l-sl"]
    assert broker.close_calls == [("AAA", 10)]
    assert res["orders_canceled"] == 0
    assert res["pending_entries_rest_working"] == 0
    assert res["legs_unsettled"] == 0
    assert res["unverified"] == 0


@pytest.mark.asyncio
async def test_working_legs_without_ids_free_the_symbol_then_close(monkeypatch, kill_log):
    """review 6 confirmed #3 — no leg ids known: _free_symbol_orders is the fallback.

    P.101 review 19 — after the free (l-sl) and the close, the entry 'ent-9'
    is cancelled by its own id (the snapshot failed, so it may still be
    working) and read after the verify. Round 18 read it first (filled) and
    sent no cancel, so this pin said only l-sl was cancelled.

    P.103 (K2) — updated: the open-order list (unreadable at the start of
    the flatten) is read again before the post-close cancels, and it lists
    only the working legs: the entry 'ent-9' filled, so it is not open and
    gets no cancel by its id (it is still read, report only). Round 20
    cancelled it blind, before the list was read again."""
    monkeypatch.setattr(paper_mod, "LEG_RELEASE_POLL_S", 0.0)
    book = _Book([_bracket_row()])
    broker = _LegsBroker({"l-sl": ["new", 0, None]}, list_failures=2, anon_legs=True)
    ex = _executor(broker, book)
    res = await _kill(broker, book, ex).engage(reason="DAILY_LOSS_5PCT")
    assert broker.seq == [
        ("cancel", "l-sl"), ("close", "AAA", 10),
        ("read", "close-1"), ("read", "ent-9"),
    ]
    assert broker.canceled == ["l-sl"]
    assert "kill.freed_symbol_orders" in kill_log.events
    assert broker.close_calls == [("AAA", 10)]
    assert res["orders_canceled"] == 0
    assert res["unverified"] == 0


class _SharedSymbolBroker(_Broker):
    """20 AAA shares: row 1's 10 plus row 2's 10, which row 2's working stop
    leg (listed without an id in the nested read) holds. A close is refused
    for more than is available after the working leg and resting closes.
    Closes rest 'accepted' and read back filled unless cancelled.

    P.101 review 19 — ``seq`` as on _LegsBroker: cancels, closes and plain
    (non-nested) order reads, in order."""

    def __init__(self):
        super().__init__()
        self.position = 20
        self.leg_status = "new"
        self.resting: dict[str, list] = {}  # oid -> [status, qty]
        self.list_failures = 2  # rehydrate + snapshot
        self.seq: list[tuple] = []

    def _leg_working(self):
        return self.leg_status not in paper_mod._LEG_RELEASED

    async def list_orders(self, *, status="all", limit=100, **_kw):
        if self.list_failures > 0:
            self.list_failures -= 1
            raise RuntimeError("list_orders failed")
        if status != "open":
            return []
        out = [SimpleNamespace(id=oid, symbol="AAA", client_order_id="", status=s)
               for oid, (s, _q) in self.resting.items() if s == "accepted"]
        if self._leg_working():
            out.append(SimpleNamespace(id="l-sl", symbol="AAA", client_order_id="", status="new"))
        return out

    async def cancel_order(self, oid):
        oid = str(oid)
        self.canceled.append(oid)
        self.seq.append(("cancel", oid))
        if oid == "l-sl":
            self.leg_status = "canceled"
        elif oid in self.resting:
            self.resting[oid][0] = "canceled"

    async def close_position(self, symbol, qty=None):
        q = int(qty or 0)
        held = (10 if self._leg_working() else 0) + sum(
            rq for s, rq in self.resting.values() if s == "accepted"
        )
        if q > self.position - held:
            self.close_calls.append((symbol, q))
            self.seq.append(("close_refused", symbol, q))
            raise RuntimeError("insufficient qty available for order")
        self.seq.append(("close", symbol, q))
        ref = await super().close_position(symbol, qty=qty)
        self.resting[ref.id] = ["accepted", q]
        return SimpleNamespace(id=ref.id, filled_avg_price=None)

    async def get_order(self, oid, *, nested=False):
        if not nested:
            self.seq.append(("read", str(oid)))
        if oid == "ent-9":
            leg = SimpleNamespace(id=None, status=self.leg_status, filled_qty=0,
                                  filled_avg_price=None, side="SELL", qty=10)
            return SimpleNamespace(id=oid, status="filled", filled_qty=10, qty=10,
                                   filled_avg_price=100.0, legs=[leg])
        if oid in self.resting and self.resting[oid][0] == "canceled":
            return _canceled(oid)
        return _filled(oid)


@pytest.mark.asyncio
async def test_freeing_the_symbol_for_one_row_keeps_another_rows_resting_close(monkeypatch, kill_log):
    """review 6 confirmed #3 (strengthened) — the _free_symbol_orders fallback skips this flatten's own closes.

    P.101 review 19 — row 2's entry 'ent-9' (may still be working: the
    snapshot failed) is now cancelled by its own id after both closes and
    read after their verify; round 18 read it first (filled) and sent no
    cancel, so this pin said only l-sl was cancelled. Row 1's resting close
    'close-1' is still never cancelled.

    P.103 (K2) — updated: the open-order list (unreadable at the start of
    the flatten) is read again before the post-close cancels, and it lists
    only the working legs: the entry 'ent-9' filled, so it is not open and
    gets no cancel by its id (it is still read, report only). Round 20
    cancelled it blind, before the list was read again."""
    monkeypatch.setattr(paper_mod, "LEG_RELEASE_POLL_S", 0.0)
    book = _Book([_row(1, "AAA"), _row(2, "AAA", alpaca_order_id="ent-9")])
    broker = _SharedSymbolBroker()
    ex = _executor(broker, book)
    res = await _kill(broker, book, ex).engage(reason="DAILY_LOSS_5PCT")
    assert "kill.freed_symbol_orders" in kill_log.events
    # Row 1's close 'close-1' was resting on AAA when row 2 freed the symbol:
    # the free took only row 2's stop leg; row 2's entry is cancelled by its
    # own id after the closes, and read after the verify of both closes.
    assert broker.seq == [
        ("close", "AAA", 10), ("cancel", "l-sl"), ("close", "AAA", 10),
        ("read", "close-1"), ("read", "close-2"), ("read", "ent-9"),
    ]
    assert broker.canceled == ["l-sl"]
    assert broker.resting["close-1"][0] == "accepted"
    # One close per row, and no retry for row 1.
    assert broker.close_calls == [("AAA", 10), ("AAA", 10)]
    assert res["orders_canceled"] == 0
    assert res["retries"] == 0
    assert res["legs_unsettled"] == 0
    assert res["unverified"] == 0
    assert ex._closing == set()


@pytest.mark.asyncio
async def test_legs_that_cannot_be_read_still_send_nothing(monkeypatch, kill_log):
    """review 6 confirmed #3 / unverified #4 — a FAILED leg read is not "working": no cancel, no close."""
    monkeypatch.setattr(paper_mod, "LEG_RELEASE_POLL_S", 0.0)
    book = _Book([_bracket_row()])

    class _Unreadable(_Broker):
        async def get_order(self, oid, *, nested=False):
            if nested:
                raise RuntimeError("broker down")
            return _filled(oid)

    broker = _Unreadable()
    ex = _executor(broker, book)
    res = await _kill(broker, book, ex).engage(reason="DAILY_LOSS_5PCT")
    assert broker.close_calls == []
    assert broker.canceled == []
    assert res["legs_unsettled"] == 1
    assert res["unverified"] >= 1
    assert "kill.working_legs_released_before_close" not in kill_log.events
    assert book.rows[1].status == "OPEN"


@pytest.mark.asyncio
async def test_a_refused_close_recounts_the_legs_before_the_retry(monkeypatch):
    """review 6 unverified #4 — after freeing the symbol, the retry sends only what the legs left."""
    monkeypatch.setattr(paper_mod, "LEG_RELEASE_POLL_S", 0.0)
    book = _Book([_bracket_row()])

    class _Refused(_Broker):
        def __init__(self):
            super().__init__()
            self.manual_order = True  # an unattributed resting order holds the shares
            self.leg_filled = 0

        async def list_orders(self, *, status="all", limit=100, **_kw):
            if status == "open" and self.manual_order:
                return [SimpleNamespace(id="manual-1", symbol="AAA", client_order_id="", status="new")]
            return []

        async def cancel_order(self, oid):
            self.canceled.append(str(oid))
            if oid == "manual-1" and self.manual_order:
                self.manual_order = False
                self.leg_filled = 4  # the stop leg sold 4 meanwhile

        async def close_position(self, symbol, qty=None):
            if self.manual_order:
                self.close_calls.append((symbol, int(qty or 0)))
                raise RuntimeError("insufficient qty available for order")
            return await super().close_position(symbol, qty=qty)

        async def get_order(self, oid, *, nested=False):
            if nested:
                leg = SimpleNamespace(id="l-sl", status="canceled", filled_qty=self.leg_filled,
                                      filled_avg_price=98.0 if self.leg_filled else None,
                                      side="SELL", qty=10)
                return SimpleNamespace(id=oid, status="filled", filled_qty=10, qty=10,
                                       filled_avg_price=100.0, legs=[leg])
            return _filled(oid, qty=6)

    broker = _Refused()
    ex = _executor(broker, book)
    res = await _kill(broker, book, ex).engage(reason="DAILY_LOSS_5PCT")
    assert "manual-1" in broker.canceled
    assert broker.close_calls == [("AAA", 10), ("AAA", 6)]
    assert res["unverified"] == 0


@pytest.mark.asyncio
async def test_a_partly_filled_pending_entry_closes_what_its_legs_left(monkeypatch):
    """review 6 unverified #4 — the PENDING_FILL substitute row carries alpaca_order_id to the leg count."""
    monkeypatch.setattr(paper_mod, "LEG_RELEASE_POLL_S", 0.0)
    book = _Book([_row(1, "AAA", sm_state="PENDING_FILL", alpaca_order_id="ent-9")])

    class _Pending(_Broker):
        def __init__(self):
            super().__init__()
            self.entry_status = "partially_filled"

        async def cancel_order(self, oid):
            self.canceled.append(str(oid))
            if oid == "ent-9":
                self.entry_status = "canceled"

        async def get_order(self, oid, *, nested=False):
            if oid == "ent-9" and nested:
                leg = SimpleNamespace(id="l-tp", status="canceled", filled_qty=2,
                                      filled_avg_price=104.0, side="SELL", qty=6)
                return SimpleNamespace(id=oid, status=self.entry_status, filled_qty=6, qty=10,
                                       filled_avg_price=100.0, legs=[leg])
            if oid == "ent-9":
                return SimpleNamespace(id=oid, status=self.entry_status, filled_qty=6, qty=10,
                                       filled_avg_price=100.0)
            return _filled(oid, qty=4)

    broker = _Pending()
    ex = _executor(broker, book)
    res = await _kill(broker, book, ex).engage(reason="DAILY_LOSS_5PCT")
    assert broker.close_calls == [("AAA", 4)]  # 6 filled, 2 sold by the leg
    assert res["unverified"] == 0


# ─────────────── confirmed #4 — a cancel during the retry filter releases its claim ───────────────


@pytest.mark.asyncio
async def test_a_cancel_during_the_retry_guard_read_releases_the_claim():
    """review 6 confirmed #4 — claims taken by the retry filter are released on cancel."""
    book = _Book([_row(1, "AAA")])

    class _GuardReadHangs(_Broker):
        def __init__(self):
            super().__init__()
            self.close1_reads = 0
            self.in_guard_read = asyncio.Event()
            self.never = asyncio.Event()

        async def get_order(self, oid, *, nested=False):
            if oid != "close-1":
                return _filled(oid)
            self.close1_reads += 1
            if self.close1_reads >= 2:  # the guard's read of the kill's own close
                self.in_guard_read.set()
                await self.never.wait()
            return _canceled(oid)

    broker = _GuardReadHangs()
    ex = _executor(broker, book)
    engaging = asyncio.create_task(_kill(broker, book, ex).engage(reason="DAILY_LOSS_5PCT"))
    await asyncio.wait_for(broker.in_guard_read.wait(), 5)
    assert ex._closing == {1}  # the retry filter holds the claim during the read
    engaging.cancel()
    with pytest.raises(asyncio.CancelledError):
        await engaging
    assert ex._closing == set()
    assert ex.try_claim_close(1) is True
    ex.release_close(1)
    assert broker.close_calls == [("AAA", 10)]


# ─────────────── unverified #8 — a legitimate verify retry still goes out ───────────────


@pytest.mark.asyncio
async def test_a_canceled_kill_close_is_retried_through_the_real_guard():
    """review 6 unverified #8 — real executor guard reads close-1 canceled, clears, retry sends."""
    book = _Book([_row(1, "AAA")])

    class _FirstCanceled(_Broker):
        async def get_order(self, oid, *, nested=False):
            return _canceled(oid) if oid == "close-1" else _filled(oid)

    broker = _FirstCanceled()
    ex = _executor(broker, book)
    res = await _kill(broker, book, ex).engage(reason="DAILY_LOSS_5PCT")
    assert broker.close_calls == [("AAA", 10), ("AAA", 10)]
    assert res["retries"] == 1
    assert res["closes_in_flight_not_resent"] == 0
    assert res["closed_elsewhere"] == 0
    assert res["unverified"] == 0
    assert ex._closing == set()
    # The retry's own close is what the guard now protects.
    assert [e["order_id"] for e in ex._close_unverified_meta[1]] == ["close-2"]
    # review 6 _note — recorded with the row's symbol.
    assert [e["symbol"] for e in ex._close_unverified_meta[1]] == ["AAA"]


@pytest.mark.asyncio
async def test_a_timed_out_kill_close_is_guarded_on_its_symbol_so_a_late_id_attaches():
    """review 6 _note — note_close_in_flight gets symbol=, so the late-close listener can attach the id."""
    book = _Book([_row(1, "AAA")])

    class _TimesOut(_Broker):
        async def close_position(self, symbol, qty=None):
            self.close_calls.append((symbol, int(qty or 0)))
            raise BrokerCallTimeout("close never answered")

    broker = _TimesOut()
    ex = _executor(broker, book)
    res = await _kill(broker, book, ex).engage(reason="DAILY_LOSS_5PCT")
    assert broker.close_calls == [("AAA", 10)]
    assert res["timeouts"] == 1
    assert len(ex._close_unverified_meta[1]) == 1
    entry = ex._close_unverified_meta[1][0]
    assert (entry["qty"], entry["order_id"], entry["symbol"]) == (10, None, "AAA")
    ex._on_late_close("AAA", "late-1", 10)
    assert ex._close_unverified_meta[1][0]["order_id"] == "late-1"


@pytest.mark.parametrize("flavour", ["no_symbol_kwarg", "id_only"])
@pytest.mark.asyncio
async def test_the_note_falls_back_for_an_executor_without_the_newer_kwargs(flavour):
    """review 6 _note — two-level TypeError fallback reaches a legacy note_close_in_flight."""
    calls: list[tuple] = []

    if flavour == "no_symbol_kwarg":
        def note(tid, qty=None, order_id=None):
            calls.append((tid, qty, order_id))
    else:
        def note(tid):
            calls.append((tid,))

    broker = _Broker()
    ks = KillSwitch(alpaca=broker, trades_repo=_Book([]), mode="LIVE",  # type: ignore[arg-type]
                    executor=SimpleNamespace(note_close_in_flight=note))
    closed, submitted, timeouts = await ks._close_own_positions([_row(1, "AAA")])
    assert (closed, timeouts) == (1, 0)
    assert [oid for _r, oid in submitted] == ["close-1"]
    assert calls == ([(1, 10, "close-1")] if flavour == "no_symbol_kwarg" else [(1,)])


# ─────────────── control.py — who started the running flatten ───────────────


@pytest.mark.parametrize(
    "reason, phrase",
    [
        ("operator_kill_via_ui", "an earlier KILL press"),
        ("MANUAL", "an earlier KILL press"),
        ("drawdown_kill: 0.123", "the drawdown throttle"),
        ("DAILY_LOSS_5PCT", "the daily-loss breaker"),
        ("DAILY_LOSS_10PCT_7D", "the daily-loss breaker"),
        ("SOMETHING_ELSE", "an automated safety check"),
        ("", "an earlier KILL press or a safety check"),
        (None, "an earlier KILL press or a safety check"),
    ],
)
def test_the_flatten_starter_names_who_started_it(reason, phrase):
    """review 6 control note — reason -> starter phrase."""
    from app.api.control import _flatten_starter

    assert _flatten_starter(reason) == phrase


class _Orch:
    def __init__(self):
        self.calls: list[str] = []

    async def pause(self):
        self.calls.append("pause")


@pytest.mark.asyncio
async def test_a_press_during_the_breakers_flatten_names_the_breaker():
    """review 6 control note — in_progress carries engaged_by and the note names the breaker."""
    from app.api.control import kill

    book = _Book([_row(1, "AAA")])
    broker = _Broker()
    gate = asyncio.Event()
    broker.gates["AAA"] = gate
    ks = _kill(broker, book, _executor(broker, book))
    engaging = asyncio.create_task(ks.engage(reason="DAILY_LOSS_5PCT"))
    try:
        await asyncio.wait_for(broker.reached.wait(), 5)
        direct = await ks.engage(reason="operator_kill_via_ui", retry_incomplete=True)
        assert direct["in_progress"] is True
        assert direct["engaged_by"] == "DAILY_LOSS_5PCT"

        orch = _Orch()
        req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
            kill_switch=ks, orchestrator=orch, audit_logger=None, engine_state_repo=None,
        )))
        body = await kill(req)
        assert body["in_progress"] is True and body["complete"] is False
        assert "a flatten started by the daily-loss breaker is still running" in body["note"]
        assert "earlier KILL press" not in body["note"]
        assert orch.calls == ["pause"]
    finally:
        gate.set()
        res = await asyncio.wait_for(engaging, 10)
    assert broker.close_calls == [("AAA", 10)]
    assert res["unverified"] == 0


@pytest.mark.asyncio
async def test_a_press_during_an_operator_flatten_still_says_earlier_press():
    """review 6 control note — an operator-started running flatten keeps the press wording."""
    from app.api.control import kill

    class _Running:
        killed = True

        async def engage(self, *, reason="MANUAL", retry_incomplete=False):
            return {"already_engaged": True, "in_progress": True,
                    "engaged_by": "operator_kill_via_ui", "orders_canceled": 0,
                    "positions_closed": 0, "retries": 0, "own_rows": 0}

    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        kill_switch=_Running(), orchestrator=None, audit_logger=None,
    )))
    body = await kill(req)
    assert "a flatten started by an earlier KILL press is still running" in body["note"]
