"""P.101 review 18 — the kill switch: every cancel before any report-only read;
a re-press reads the entries an earlier press could not read after its closes;
an entry that may still be working and could not be confirmed ended; a trade
the verify retry finds 'finished'; shares past a trade closed outside the
kill; the entries-only tally; residual entries read after every kind of
cancel attempt; closes held back because they are in flight; DEMO (no order
reads); and the kill note's round-18 wording.

1. KR17-1 / R17-CRIT-2 — round 17 read every closed trade's entry (and each
   residual order right after its cancel) before the residual sweep's next
   cancel, so on a slow broker the reads used up the grace and the sweep
   stopped before cancelling orders that could still fill. Now the entries
   that may still be working are read once and cancelled by id, then the
   sweep cancels, and only then come the report-only reads (entries that
   ended, re-reads after a landed cancel, the sweep's orders), in whatever
   grace is left; a read past the grace counts as unread.
2. KR17-2 — a re-press read the entries an earlier press could not read
   BEFORE its row loop, so a slow broker delayed (or, past the budget,
   blocked) the retry close of a row whose close had failed. They are read
   after the closes now, report-only (never cancelled blind).
3. KR17-3 / R17-CLAIM-1 — the entry of a trade closed outside the kill that
   was listed working, whose read failed and whose cancel failed, was only
   an unread entry ('check positions'); it is now tracked as possibly still
   working (the rest clause; counted once) and a re-press cancels it by id.
4. KR17-4 — the verify retry's 'finished' verdict left a booked row's
   outcome 'failed', so shares its entry filled past the booked qty were
   dropped and the kill read complete.
5. KR17-5 — shares an entry filled past a trade closed OUTSIDE the kill are
   reported as possibly still held (``closed_elsewhere_fills_unconfirmed``),
   never as 'not closed by the kill'.
6. KR17-6 — an entry whose latest read failed is never an entries-only item.
7. R17-CLAIM-2 — a residual order that still works with shares filled after
   its accepted cancel is a partly filled order left working
   (``residual_entries_partially_filled``), not a filled one.
8. R17-CLAIM-3 — a residual order whose cancel timed out, failed or was
   never sent is read too (round 17 counted it as uncancelled unread).
9. R17-CRIT-1 — the legacy re-press's held-back account-wide close counts in
   ``skipped_prior_timeouts``; the new ``closes_in_flight_held_back`` (a close
   really in flight, never a row whose store re-read failed) and its clause.
10. DEMO — a broker with no order read marks no entry unread and tracks
    nothing for an unreadable entry.
11. control.py — the count-aware breaker, rest-working and residual-unread
    clauses, the four closed-elsewhere forms, the held-back clause and the
    full clause order.

Tests named as controls in their docstring pass on the pre-round-18 code
too; every other test fails on it for the behaviour described.

P.101 review 19 — updated pins (the text above is kept as the history it
describes):

- Item 1: no entry is read before its cancel. The entries that may still be
  working are cancelled by their own id straight after the closes (round
  18 read each once first), then the residual sweep cancels, and the
  report-only reads come after the verify and its retry closes (round 18:
  before the verify). So the order is close, close, cancel 'ent-7', cancel
  'orph-9', the verify's reads of the closes, then read 'ent-7', 'ent-8',
  'orph-9'. With the grace used up by the orphan's cancel, 'ent-7' is never
  read at all; it stays tracked as possibly working AND unread, which is now
  counted (``pending_entries_rest_working_unread``) and named in the rest
  clause.
- Item 3: the closed trade's listed entry is cancel, then read (round 18:
  read, then cancel). An entry tracked as possibly working whose latest read
  failed is ``pending_entries_rest_working_unread`` and the rest clause reads
  "; part of an entry order may still be working at the broker and could
  fill, and it could not be read, so shares it filled past what was closed
  are unknown (check your broker's positions and open orders)" (round 18:
  the plain rest clause). A re-press no longer re-checks it before its
  closes: it joins the post-close cancel pass, one item per key, so it is
  cancelled once and read once on both paths (round 18 read the guard
  path's entry twice).
- Item 6: the cancel by id before any read of the entry (round 18: read,
  cancel, read); the rest clause as in item 3.
- Items 7 and 11: the partly-filled clause reads "; a partly filled entry
  order of this install with no open trade may still be working: ..."
  (round 18: "... was left working: ..."); "left working" appears in no
  note.
- Item 9 (CRIT18-3): ``test_a_row_whose_re_read_failed_is_not_named_as_a_close_in_flight``
  now covers two reasons no close is sent: the store's re-read of the row
  failed (unchanged since round 18: a control), and the stored close guards
  could not be read — round 19's ``closes_not_sent_guards_unread`` with its
  own clause, where round 18 counted a close in flight
  (``closes_in_flight_held_back`` 1, "... may still land") that did not
  exist.

Every test updated for round 19 fails on the pre-round-19 code for the
behaviour its docstring describes, except the case its docstring names a
control.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

import app.modules.executor.kill_switch as ks_mod
import app.modules.market_data.alpaca_client as ac
import pytest
from app.api.control import kill as kill_endpoint
from app.modules.executor.kill_switch import KillSwitch
from app.modules.market_data.alpaca_client import BrokerCallTimeout

from tests.unit.test_p501_review6_kill import _Book, _executor, _kill, paper_mod
from tests.unit.test_p501_review6_kill import _row as _krow
from tests.unit.test_p501_review7_kill import _guarded_executor, _GuardStore, _KwLogSpy
from tests.unit.test_p501_review8_pending_entry import _pending
from tests.unit.test_p501_review11_kill import _PREFIX, _TAG
from tests.unit.test_p501_review12_kill import _counts, _CountsSwitch, _request
from tests.unit.test_p501_review13_kill import _engage, _operator_press
from tests.unit.test_p501_review14_kill import _READ
from tests.unit.test_p501_review15_kill import _entered, _logged
from tests.unit.test_p501_review16_kill import _Broker16, _order_events, _orphan, _switch16
from tests.unit.test_p501_review17_kill import _ClosedAtItsTurnBook, _elsewhere, _in_body


@pytest.fixture(autouse=True)
def _tag(monkeypatch):
    monkeypatch.setattr(ac, "_INSTANCE_TAG", _TAG)
    monkeypatch.setattr(paper_mod, "LEG_RELEASE_POLL_S", 0.0)
    monkeypatch.setattr(ks_mod, "KILL_FLATTEN_BUDGET_S", 60.0)
    # The rest confirm-poll reads without waiting.
    monkeypatch.setattr(ks_mod, "KILL_REST_CONFIRM_POLL_S", 0.0)


@pytest.fixture
def kill_log(monkeypatch):
    spy = _KwLogSpy()
    monkeypatch.setattr(ks_mod, "log", spy)
    return spy


_ENGAGED = "The kill is engaged and the engine is paused, but "
_PLAIN_LEAD = "the broker did not confirm every position closed"
_ENTRIES_ONLY_LEAD = (
    "not every entry order of this install was confirmed ended (no position "
    "close is unconfirmed)"
)
_CHECK_POSITIONS = "check OPEN POSITIONS and your broker"
_NOT_CLOSED = "not closed by the kill"
_REST_CLAUSE = (
    "; part of an entry order may still be working at the broker and could "
    "fill (check the open orders at your broker)"
)
_UNCANCELLED_CLAUSE = (
    "; an unfilled entry order of this install was not confirmed cancelled "
    "and may still fill (check the open orders at your broker)"
)
# P.101 review 19 — "may still be working" (round 18: "was left working":
# _PARTIAL_R18, gone from every note).
_PARTIAL_CLAUSE = (
    "; a partly filled entry order of this install with no open trade may "
    "still be working: its rest may still fill, and what it filled is held by "
    "no trade (check your broker's positions and open orders)"
)
_PARTIAL_R18 = "left working"
# P.101 review 19 — the rest clause for one entry tracked as possibly working
# whose latest read failed (pending_entries_rest_working_unread 1).
_REST_UNREAD_CLAUSE = (
    "; part of an entry order may still be working at the broker and could "
    "fill, and it could not be read, so shares it filled past what was closed "
    "are unknown (check your broker's positions and open orders)"
)
# P.101 review 19 — closes_not_sent_guards_unread 1, and the lead of an
# executor whose stored records could not be read.
_GUARDS_UNREAD_CLAUSE = (
    "; no close was sent for a trade because the saved record of closes "
    "already sent could not be read (its position may still be open)"
)
_GUARDS_LEAD = (
    "the saved record of orders the book cannot see could not be read, so a "
    "live position this kill could not close may exist"
)
_UNOWNED_CLAUSE = (
    "; an entry order of this install filled before the kill could cancel it "
    "and has no open trade, so the kill did not close it (check your broker's "
    "positions)"
)
_OPEN_ORDERS_UNREAD_CLAUSE = (
    "; the open-order list could not be read, so an entry order of this "
    "install may still be working (check the open orders at your broker)"
)
_OPEN_TRADE_CLAUSE = (
    "; an unfilled entry order of an open trade was not confirmed cancelled "
    "and may still fill (check the open orders at your broker)"
)
_ENTRY_UNREAD_CLAUSE = (
    "; the entry order of a closed trade could not be read, so shares it "
    "filled past what was closed are unknown (check your broker's positions)"
)
# The round-18 residual-unread wording ("was not confirmed cancelled and
# could not be read"), and round 17's ("could not be read after the kill
# tried to cancel ...").
_RESIDUAL_UNREAD_1 = (
    "; an entry order of this install with no open trade was not confirmed "
    "cancelled and could not be read: it may have filled (a position no trade "
    "holds) or may still fill (check your broker's positions and open orders)"
)
_RESIDUAL_UNREAD_2 = (
    "; 2 entry orders of this install with no open trade were not confirmed "
    "cancelled and could not be read: they may have filled (a position no "
    "trade holds) or may still fill (check your broker's positions and open "
    "orders)"
)
_RESIDUAL_UNREAD_R17 = "could not be read after the kill tried to cancel"
_BREAKER_1 = (
    "; an entry order may not have been cancelled while the broker's circuit "
    "breaker was refusing calls, so it may still fill (check the open orders "
    "at your broker)"
)
_BREAKER_2 = (
    "; 2 entry orders may not have been cancelled while the broker's circuit "
    "breaker was refusing calls, so they may still fill (check the open "
    "orders at your broker)"
)
_REST_WORKING_2 = (
    "; parts of 2 entry orders may still be working at the broker and could "
    "fill (check the open orders at your broker)"
)
_ELSEWHERE_2_SHARES = (
    "; 2 shares that an entry order filled beyond what its trade recorded may "
    "still be held: the trade was closed outside the kill, which did not sell "
    "them (check your broker's positions before selling anything)"
)
_ELSEWHERE_LOG_NOTE = (
    "the trade was closed outside the kill; shares its entry filled beyond the "
    "trade may still be held"
)
_RETRY_CLAUSE = "; this press re-attempted the flatten"
_TIMED_OUT_PART = (
    "closes that timed out earlier were NOT re-sent (they may have landed)"
)
_IN_FLIGHT_1_PART = (
    "a close already in flight for a trade was NOT sent again (it may still "
    "land)"
)
_IN_FLIGHT_2_PART = (
    "closes already in flight for 2 trades were NOT sent again (they may "
    "still land)"
)
_NOT_SENT_AGAIN = "NOT sent again"


def _events(broker, oids: tuple[str, ...]) -> list[tuple]:
    """Close attempts, every cancel, and the plain reads of ``oids``."""
    return [
        e for e in broker.events
        if e[0] in ("close", "close_failed", "cancel")
        or (e[0] == "read" and e[1] in oids and not e[2])
    ]


def _from_first_close(seq: list[tuple]) -> list[tuple]:
    at = next(i for i, e in enumerate(seq) if e[0] in ("close", "close_failed"))
    return seq[at:]


class _Broker18(_Broker16):
    """_Broker16 (row 7's entry 'ent-7' on AAA; ``cancels``, ``reads``,
    ``after_close``, ``extra_open``, ``order_reads``, ``residual``,
    ``fail_closes``, ...) with more knobs.

    ``ent8``: row 8's entry 'ent-8' on BBB (4 ordered) as (status, filled);
    it is never listed as open, and every read of it is an event ("read",
    "ent-8", nested). ``ent8_reads``: a step for each plain read of it —
    "fail" (a 503) or None (answer). ``read_delay``: seconds a plain read of
    an order waits before it answers, by id (a slow broker).
    ``cancel_delay``: seconds a cancel of an order takes before it is sent,
    by id. ``fail_symbols``: close_position on a symbol raises a plain 500
    this many times (event ("close_failed", symbol, qty))."""

    def __init__(
        self,
        *,
        ent8: tuple | None = None,
        ent8_reads: tuple = (),
        read_delay: dict | None = None,
        cancel_delay: dict | None = None,
        fail_symbols: dict | None = None,
        **kw,
    ):
        super().__init__(**kw)
        self.ent8 = ent8
        self.ent8_reads = list(ent8_reads)
        self.read_delay = dict(read_delay or {})
        self.cancel_delay = dict(cancel_delay or {})
        self.fail_symbols = dict(fail_symbols or {})

    async def get_order(self, oid, *, nested=False):
        oid = str(oid)
        if not nested and self.read_delay.get(oid):
            await asyncio.sleep(self.read_delay[oid])
        if oid == "ent-8" and self.ent8 is not None:
            self.events.append(("read", "ent-8", bool(nested)))
            if not nested and self.ent8_reads and self.ent8_reads.pop(0) == "fail":
                raise RuntimeError("503 service unavailable")
            st, fq = self.ent8
            return SimpleNamespace(
                id="ent-8", symbol="BBB", client_order_id=f"{_PREFIX}8", side="buy",
                status=st, qty=4, filled_qty=fq,
                filled_avg_price=(50.0 if fq else None), legs=[],
            )
        return await super().get_order(oid, nested=nested)

    async def cancel_order(self, oid):
        d = self.cancel_delay.get(str(oid))
        if d:
            await asyncio.sleep(d)
        return await super().cancel_order(oid)

    async def close_position(self, symbol, qty=None):
        if self.fail_symbols.get(symbol, 0) > 0:
            self.fail_symbols[symbol] -= 1
            self.events.append(("close_failed", symbol, int(qty or 0)))
            raise RuntimeError("500 internal server error")
        return await super().close_position(symbol, qty)


def _row8():
    """Row 8 on BBB, booked (ENTERED) at 4; its entry is 'ent-8'."""
    return _krow(8, "BBB", qty=4, alpaca_order_id="ent-8")


# ─────────────── (1) KR17-1 / R17-CRIT-2: every cancel before any report-only read ───────────────


def _three_kinds(**broker_kw):
    """Row 7 booked at 4 with its entry 'ent-7' listed partially_filled 4 of
    10 (may still be working): the symbol's cancel of it fails before the
    close, and the cancel by its id after the closes lands. Row 8 booked at 4
    with its entry 'ent-8' filled 4 of 4 (ended, not listed: read only to
    report). 'orph-9' is this install's unfilled entry on CCC with no open
    trade: the residual sweep cancels it (accepted) and reads it (canceled,
    nothing filled)."""
    book = _Book([_entered(4), _row8()])
    broker = _Broker18(
        cancels=("fail", "lands"), ent8=("filled", 4), extra_open=(_orphan(),),
        order_reads={"orph-9": ("canceled", 0)}, **broker_kw,
    )
    ks = _kill(broker, book, _executor(broker, book))
    return book, broker, ks


_OIDS = ("ent-7", "ent-8", "orph-9")


@pytest.mark.asyncio
async def test_every_cancel_goes_out_before_any_report_only_read(kill_log):
    """KR17-1 / R17-CRIT-2 — both closes go out; then 'ent-7' (listed, so it may still be working) is read once and cancelled by its id (lands); then the residual sweep cancels 'orph-9' (accepted); only then come the report-only reads: 'ent-7' again (polled after its landed cancel: canceled with 4 filled), 'ent-8' (ended: filled 4 of 4) and 'orph-9' (after its accepted cancel: canceled, nothing filled). Nothing past the closes, nothing left working: orders_canceled 2, residual_entries_canceled 1, unverified 0, complete, no note. Before: the follow loop read every closed trade's entry (and re-read 'ent-7' after its cancel) before the sweep sent its first cancel, and the sweep read 'orph-9' right after cancelling it — close AAA, close BBB, read ent-7, cancel ent-7, read ent-7, read ent-8, cancel orph-9, read orph-9.

    P.101 review 19 — updated (the order; the counts are as before): no entry is read before its cancel, and the report-only reads come after the verify. After both closes 'ent-7' is cancelled by its own id straight away (lands) — no read first — then the sweep cancels 'orph-9' (accepted); then the verify reads the two closes ('close-1', 'close-2'); only then come the report-only reads: 'ent-7' (polled after its landed cancel: canceled with 4 filled, one read), 'ent-8' and 'orph-9' — close AAA, close BBB, cancel ent-7, cancel orph-9, [read close-1, read close-2], read ent-7, read ent-8, read orph-9. Round 18: close AAA, close BBB, read ent-7, cancel ent-7, cancel orph-9, read ent-7, read ent-8, read orph-9, and the verify's reads of the closes after all of them."""
    _book, broker, ks = _three_kinds()
    body, counts, _a = await _operator_press(ks)
    seq = _events(broker, _OIDS)
    assert seq[0] == ("cancel", "ent-7", "failed")
    assert _from_first_close(seq) == [
        ("close", "AAA", 4), ("close", "BBB", 4),
        ("cancel", "ent-7", "landed"),
        ("cancel", "orph-9", "landed"),
        ("read", "ent-7", False),
        ("read", "ent-8", False),
        ("read", "orph-9", False),
    ]
    # P.101 review 19 — the verify reads both closes before any report-only
    # read.
    ev = broker.events
    first_report = ev.index(("read", "ent-7", False))
    assert ev.index(("cancel", "orph-9", "landed")) < ev.index(("read", "close-1", False))
    assert ev.index(("read", "close-1", False)) < first_report
    assert ev.index(("read", "close-2", False)) < first_report
    assert counts["orders_canceled"] == 2
    assert counts["residual_entries_canceled"] == 1
    assert counts["residual_entries_unread"] == 0
    assert counts["entry_fills_unread"] == 0
    assert counts["pending_entries_rest_working"] == 0
    assert counts["unverified"] == 0
    assert body["complete"] is True
    assert body["note"] is None


@pytest.mark.asyncio
async def test_the_cancels_use_the_grace_and_the_reads_past_it_count_as_unread(kill_log, monkeypatch):
    """KR17-1 / R17-CRIT-2 (grace) — as above, with a flatten budget of 0.3 s, no residual grace, a slow broker read of 'ent-8' (0.6 s) and a slow cancel of 'orph-9' (0.6 s). The closes, the read and cancel of 'ent-7' and the sweep's cancel of 'orph-9' all go out within the grace (the orphan's cancel is sent); the cancel of 'orph-9' uses the rest of it, so none of the report-only reads is made: 'orph-9' counts as unread (residual_entries_unread 1), the closed trade's 'ent-8' as unread (entry_fills_unread 1), and 'ent-7' — its cancel landed but it was never confirmed ended — as possibly still working (pending_entries_rest_working 1; counted once, not also as unread). unverified 3, NOT complete; the plain lead, the rest clause, the new residual-unread clause and the unread-entry clause. Before: the reads of 'ent-7' (twice) and the slow 'ent-8' used up the grace first, so the sweep stopped before 'orph-9' and never sent its cancel (residual_entries_uncancelled 1) while it could still fill.

    P.101 review 19 — updated: 'ent-7' is no longer read before its cancel, so it is never read at all (the orphan's slow cancel uses up the grace before the report-only reads) — close AAA, close BBB, cancel ent-7, cancel orph-9, and no read of any of the three (round 18: close, close, read ent-7, cancel ent-7, cancel orph-9). The counts are as before, and 'ent-7' is both tracked as possibly still working and unread, which is now counted — pending_entries_rest_working_unread 1 — so the rest clause says it could not be read: "; part of an entry order may still be working at the broker and could fill, and it could not be read, so shares it filled past what was closed are unknown (check your broker's positions and open orders)", once, instead of round 18's plain rest clause (which named only the open orders)."""
    monkeypatch.setattr(ks_mod, "KILL_FLATTEN_BUDGET_S", 0.3)
    monkeypatch.setattr(ks_mod, "KILL_RESIDUAL_GRACE_S", 0.0)
    _book, broker, ks = _three_kinds(
        read_delay={"ent-8": 0.6}, cancel_delay={"orph-9": 0.6},
    )
    body, counts, _a = await _operator_press(ks)
    assert _from_first_close(_events(broker, _OIDS)) == [
        ("close", "AAA", 4), ("close", "BBB", 4),
        ("cancel", "ent-7", "landed"),
        ("cancel", "orph-9", "landed"),
    ]
    assert counts["residual_entries_canceled"] == 1
    assert counts["residual_entries_uncancelled"] == 0
    assert counts["residual_entries_unread"] == 1
    assert counts["entry_fills_unread"] == 1
    assert counts["pending_entries_rest_working"] == 1
    assert counts["pending_entries_rest_working_unread"] == 1
    assert sorted(ks._entry_unread) == ["id:7", "id:8"]
    assert list(ks._entry_rest_working) == ["id:7"]
    assert counts["unverified"] == 3
    assert counts["unverified_entries_only"] == 0
    assert body["complete"] is False
    note = body["note"] or ""
    assert note.startswith(_ENGAGED + _PLAIN_LEAD)
    for clause in (_REST_UNREAD_CLAUSE, _RESIDUAL_UNREAD_1, _ENTRY_UNREAD_CLAUSE):
        _in_body(note, clause)
    assert _REST_CLAUSE not in note
    read = _logged(kill_log, "kill.residual_entry_read")
    assert [(kw["order"], kw["how"], kw["state"], kw["verdict"]) for kw in read] == [
        ("orph-9", "accepted", "unknown", "unread"),
    ]


# ─────────────── (2) KR17-2: a re-press reads unread entries after its closes ───────────────


def _unread_and_failed(**broker_kw):
    """Rows 7 (AAA) and 8 (BBB), both booked at 4; their entries 'ent-7' and
    'ent-8' filled 4 of 4 (ended, not listed). Press 1: close AAA fills, but
    the read of 'ent-7' after the closes fails (an unread entry); every close
    of BBB fails (the first and both verify retries)."""
    book = _Book([_entered(4), _row8()])
    broker = _Broker18(
        status="filled", filled=4, ordered=4, after_close=("fail",),
        ent8=("filled", 4), fail_symbols={"BBB": 3}, **broker_kw,
    )
    ks = _kill(broker, book, _executor(broker, book))
    return book, broker, ks


@pytest.mark.asyncio
@pytest.mark.parametrize("broker_speed", ["fast", "slow_reads"])
async def test_a_re_press_sends_the_failed_close_before_reading_an_unread_entry(kill_log, monkeypatch, broker_speed):
    """KR17-2 — press 1 leaves row 8's close failed (3 attempts, nothing sent) and row 7's entry unread (entry_fills_unread 1). The re-press {fast broker; flatten budget 0.2 s and every read of 'ent-7' takes 0.4 s} verifies row 7's close and re-sends row 8's close — close_position(BBB, 4) goes out BEFORE any read of the unread 'ent-7'; the entries are read after it (report-only: 'ent-8', then 'ent-7'), and 'ent-7' (not listed) is read once and never cancelled. It reads filled 4 of 4: nothing past the close, the unread mark clears; complete, no note. Before: the re-press read every unread entry before its row loop — {read ent-7, then close BBB; the slow read used up the budget, so no row was reached (not_attempted 2) and row 8, whose stop and target were already gone, got no close at all}."""
    _book, broker, ks = _unread_and_failed()
    first = await _engage(ks)
    assert [e for e in broker.close_attempts() if e[1] == "BBB"] == [("close_failed", "BBB", 4)] * 3
    assert first["entry_fills_unread"] == 1
    assert list(ks._entry_unread) == ["id:7"]
    if broker_speed == "slow_reads":
        monkeypatch.setattr(ks_mod, "KILL_FLATTEN_BUDGET_S", 0.2)
        broker.read_delay["ent-7"] = 0.4
    mark = len(broker.events)
    body, counts, _a = await _operator_press(ks)
    assert counts["retry"] is True
    assert _events(SimpleNamespace(events=broker.events[mark:]), ("ent-7", "ent-8")) == [
        ("close", "BBB", 4), ("read", "ent-8", False), ("read", "ent-7", False),
    ]
    assert [e for e in broker.events[mark:] if e[0] == "cancel"] == []
    assert counts["not_attempted"] == 0
    assert counts["entry_fills_unread"] == 0
    assert ks._entry_unread == {}
    assert counts["unverified"] == 0
    assert body["complete"] is True
    assert body["note"] is None


# ─────────────── (3) KR17-3 / R17-CLAIM-1: possibly still working, never confirmed ended ───────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["closed_elsewhere", "guard_finished"])
async def test_a_closed_trades_listed_entry_that_cannot_be_read_or_cancelled_is_tracked_as_working(kill_log, path):
    """KR17-3 / R17-CLAIM-1 — row 7 booked at 4; its entry 'ent-7' is listed partially_filled 4 of 10. At its turn the row is {found CLOSED at 4 by another path; 'finished' by the executor's guarded close}, so no close is sent. After the closes 'ent-7' (it may still be working) is read — the read fails (503) — and cancelled by its id — the cancel fails (500). It is tracked as possibly still working: pending_entries_rest_working 1, and, although its read failed, not also counted as an unread entry (entry_fills_unread 0; unverified 1, the entry counted once). Its read failed, so it is not an entries-only item (unverified_entries_only 0): the plain lead, then the rest clause ("part of an entry order may still be working ... (check the open orders at your broker)"), and no unread-entry clause. A re-press then cancels it by its id (the start-of-press recheck) BEFORE reading it: the cancel lands, the polled read shows it canceled with 4 filled (nothing past the 4 the trade recorded), nothing is tracked or unread any more, complete. Before: it was only an unread entry (entry_fills_unread 1, pending_entries_rest_working 0, 'check your broker's positions' but nothing about open orders), and the re-press only read it (no cancel).

    P.101 review 19 — updated: no read before the cancel. After the closes 'ent-7' is cancelled by its id first (fails, 500) and only then read (fails, 503) — cancel, read (round 18: read, cancel). The counts and the lead are as before; the entry is tracked as possibly working AND its latest read failed, which is now counted (pending_entries_rest_working_unread 1) and named: the rest clause is "; part of an entry order may still be working at the broker and could fill, and it could not be read, so shares it filled past what was closed are unknown (check your broker's positions and open orders)", once, not round 18's plain rest clause (which named only the open orders); still no unread-entry clause. The re-press no longer re-checks it BEFORE its closes: the entry an earlier press left working (and unread) joins the post-close cancel pass as one item — on the guard path merged with the row loop's own follow-up of the 'finished' row — so on both paths it is cancelled once (lands) and read once (polled: canceled with 4 filled): cancel, read. Round 18: {closed_elsewhere: cancel, read (the start-of-press recheck); guard_finished: cancel, read, and a second read of the same entry after the closes}."""
    _book, broker, ks = _elsewhere(path, reads=("fail",))
    body, counts, _a = await _operator_press(ks)
    assert broker.close_calls == []
    assert broker.entry_calls() == [("cancel", "ent-7", "failed"), _READ]
    assert counts["pending_entries_rest_working"] == 1
    assert counts["pending_entries_rest_working_unread"] == 1
    assert counts["entry_fills_unread"] == 0
    assert counts["unverified"] == 1
    assert counts["unverified_entries_only"] == 0
    assert body["complete"] is False
    note = body["note"] or ""
    assert note.startswith(_ENGAGED + _PLAIN_LEAD)
    _in_body(note, _REST_UNREAD_CLAUSE)
    assert _REST_CLAUSE not in note
    assert _ENTRY_UNREAD_CLAUSE not in note
    assert "id:7" in ks._entry_rest_working
    assert "id:7" in ks._entry_unread
    # Re-press: the post-close cancel pass cancels it by its id, once, and
    # reads it once (polled after the landed cancel: canceled).
    broker.cancels = ["lands"]
    mark = len(broker.events)
    body2, c2, _a = await _operator_press(ks)
    assert broker.entry_calls(mark) == [("cancel", "ent-7", "landed"), _READ]
    assert broker.status == "canceled"
    assert broker.close_calls == []
    assert c2["pending_entries_rest_working"] == 0
    assert "id:7" not in ks._entry_rest_working
    assert ks._entry_unread == {}
    assert c2["unverified"] == 0
    assert body2["complete"] is True


# ─────────────── (4) KR17-4: 'finished' at the verify retry ───────────────


@pytest.mark.asyncio
async def test_a_booked_row_finished_at_the_verify_retry_is_measured_at_its_booked_qty(kill_log):
    """KR17-4 — row 7 booked at 4; its entry 'ent-7' filled 6 of 6 and ended (a missed fill event; not listed). The executor holds a close guard for the row: its verdict is 'clear' at the row's turn, so the kill sends close_position(AAA, 4), which fails (500; freeing the symbol finds nothing: outcome 'failed'). The entry is read after the closes (filled 6). At the verify retry the executor's verdict is 'finished' (its own close filled): nothing is re-sent (closes_recovered 1), and the booked row is measured at its booked 4 like a trade closed outside the kill — the 2 shares its entry filled past the trade may still be held: closed_elsewhere_fills_unconfirmed 1, closed_elsewhere_fills_unconfirmed_shares 2, unverified 1, NOT complete; the note has "; 2 shares that an entry order filled beyond what its trade recorded may still be held: the trade was closed outside the kill, which did not sell them (check your broker's positions before selling anything)" after the plain lead. Before: the row kept its 'failed' outcome, the 6 filled were never measured, and the kill read complete (unverified 0) with 2 shares no trade holds."""
    _book, broker, ks = _switch16(
        _entered(4), fail_closes=1, status="filled", filled=6, ordered=6,
    )
    verdicts = iter(["clear"])

    async def _verdict(_row):
        return next(verdicts, "finished")

    ks.executor._close_unverified[7] = datetime.now(UTC)
    ks.executor.close_guard_verdict = _verdict
    body, counts, _a = await _operator_press(ks)
    assert broker.close_attempts() == [("close_failed", "AAA", 4)]
    assert broker.entry_calls() == [_READ]
    assert counts["closes_recovered"] == 1
    assert counts["retries"] == 0
    assert counts["unverified"] == 1
    assert body["complete"] is False
    note = body["note"] or ""
    assert note.startswith(_ENGAGED + _PLAIN_LEAD)
    _in_body(note, _ELSEWHERE_2_SHARES)
    assert _NOT_CLOSED not in note
    assert counts["closed_elsewhere_fills_unconfirmed"] == 1
    assert counts["closed_elsewhere_fills_unconfirmed_shares"] == 2
    assert counts["pending_entries_rest_filled"] == 0
    assert counts["unverified_entries_only"] == 0
    assert ks._row_outcomes["id:7"] == ("closed_elsewhere", None)


# ─────────────── (5) KR17-5: shares past a trade closed outside the kill ───────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["closed_elsewhere", "guard_finished"])
async def test_shares_past_a_trade_closed_outside_the_kill_may_still_be_held(kill_log, path):
    """KR17-5 — row 7 booked at 4, but its entry 'ent-7' (6 ordered) filled 6 and ended (not listed). The row is {closed by another path at its booked 4; 'finished' by the executor's guarded close}: no close is sent, and the entry's one read after the closes shows 6 filled. The other path's close (a bracket leg covers the whole entry) may have sold the 2 shares past the trade, so they are reported as possibly still held — closed_elsewhere_fills_unconfirmed 1, closed_elsewhere_fills_unconfirmed_shares 2, pending_entries_rest_filled 0, unverified 1, unverified_entries_only 0, NOT complete; the note has exactly "; 2 shares that an entry order filled beyond what its trade recorded may still be held: the trade was closed outside the kill, which did not sell them (check your broker's positions before selling anything)" after the plain lead, and never "not closed by the kill"; kill.entry_fills_past_trade_closed_elsewhere logs filled 6, trade_qty 4, beyond 2 and "the trade was closed outside the kill; shares its entry filled beyond the trade may still be held" (no kill.entry_rest_filled_after_close). A re-press sends nothing and reports the same 2 shares (logged once). Before: "2 shares that an entry order filled beyond what was closed for its trade were not closed by the kill" (pending_entries_rest_filled 1), which sent the operator to sell shares that may not be there."""
    _book, broker, ks = _elsewhere(path, ordered=6, status="filled", filled=6)
    body, counts, _a = await _operator_press(ks)
    assert broker.close_calls == []
    assert broker.entry_calls() == [_READ]
    assert counts["pending_entries_rest_filled"] == 0
    assert counts["pending_entries_rest_filled_shares"] == 0
    assert counts["unverified"] == 1
    assert body["complete"] is False
    note = body["note"] or ""
    assert note.startswith(_ENGAGED + _PLAIN_LEAD)
    assert _NOT_CLOSED not in note
    _in_body(note, _ELSEWHERE_2_SHARES)
    assert counts["closed_elsewhere_fills_unconfirmed"] == 1
    assert counts["closed_elsewhere_fills_unconfirmed_shares"] == 2
    assert counts["pending_entries_rest_working"] == 0
    assert counts["unverified_entries_only"] == 0
    logged = _logged(kill_log, "kill.entry_fills_past_trade_closed_elsewhere")
    assert [
        (kw["order"], kw["symbol"], kw["filled"], kw["trade_qty"], kw["beyond"], kw["note"])
        for kw in logged
    ] == [("ent-7", "AAA", 6, 4, 2, _ELSEWHERE_LOG_NOTE)]
    assert _logged(kill_log, "kill.entry_rest_filled_after_close") == []
    # A re-press: nothing sent, the same shares reported (kept across it).
    body2, c2, _a = await _operator_press(ks)
    assert broker.close_calls == []
    assert c2["closed_elsewhere_fills_unconfirmed_shares"] == 2
    assert c2["pending_entries_rest_filled"] == 0
    assert body2["complete"] is False
    _in_body(body2["note"] or "", _ELSEWHERE_2_SHARES)
    assert len(_logged(kill_log, "kill.entry_fills_past_trade_closed_elsewhere")) == 1


# ─────────────── (6) KR17-6: an entry whose latest read failed is not entries-only ───────────────


# how the booked row's listed entry is set up -> (broker kw, the entry's
# calls, open_orders_unread). P.101 review 19 — the cancel by id before any
# read of the entry (round 18: read, cancel by id, read).
_READ_FAILS_AFTER_CANCEL = {
    "listed": (
        {"cancels": ("fail", "pending"), "after_close": (None, "fail")},
        [("cancel", "ent-7", "failed"), ("cancel", "ent-7", "landed"), _READ, _READ], 0,
    ),
    "snapshot_failed": (
        {"open_list_fails": 5, "cancels": ("pending",), "after_close": (None, "fail")},
        [("cancel", "ent-7", "landed"), _READ, _READ], 1,
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_READ_FAILS_AFTER_CANCEL))
async def test_a_tracked_entry_whose_read_after_its_cancel_fails_is_not_entries_only(kill_log, case):
    """KR17-6 — row 7 booked at 4; its entry 'ent-7' partially_filled 4 of 10 {is listed (the symbol's cancel of it fails before the close); cannot be listed (the open-order list fails, twice)}: tracked with its booked 4. close_position(AAA, 4) fills. After the closes the entry reads working and its cancel by id lands (pending_cancel), and the polled read after that FAILS: it may have filled past the close, so it is not only an entry order that may still fill. It is counted once, as possibly still working (pending_entries_rest_working 1, entry_fills_unread 0), and unverified_entries_only is {0; 1 (the unreadable open-order list only)} of unverified {1; 2}: the plain lead ("the broker did not confirm every position closed"), not the entries-only one, with the rest clause. Before: the failed read kept the first read's 'working' and the entry counted as entries-only (unverified_entries_only == unverified): the note led with "not every entry order of this install was confirmed ended (no position close is unconfirmed)" while shares past the close were unknown.

    P.101 review 19 — updated: no read before the cancel. After the close the entry is cancelled by its id first (lands, pending_cancel) and then read, polled: the first read shows it still working (pending_cancel, 4 filled) and the next one FAILS — {listed: the symbol's cancel (fails, before the close), the cancel by id, read, read; snapshot_failed: the cancel by id, read, read}. Round 18 read it once before the cancel by id (..., read, cancel, read). The counts and the plain lead are as before; the tracked entry whose latest read failed is now counted (pending_entries_rest_working_unread 1) and the rest clause says so — "; part of an entry order may still be working at the broker and could fill, and it could not be read, so shares it filled past what was closed are unknown (check your broker's positions and open orders)", once, instead of round 18's plain rest clause."""
    kw, calls, orders_unread = _READ_FAILS_AFTER_CANCEL[case]
    _book, broker, ks = _switch16(_entered(4), **kw)
    body, counts, _a = await _operator_press(ks)
    assert broker.close_calls == [("AAA", 4)]
    assert broker.entry_calls() == calls
    assert counts["unverified"] == 1 + orders_unread
    assert counts["unverified_entries_only"] == orders_unread
    assert body["complete"] is False
    note = body["note"] or ""
    assert note.startswith(_ENGAGED + _PLAIN_LEAD)
    assert _ENTRIES_ONLY_LEAD not in note
    _in_body(note, _REST_UNREAD_CLAUSE)
    assert _REST_CLAUSE not in note
    assert counts["pending_entries_rest_working_unread"] == 1
    assert counts["pending_entries_rest_working"] == 1
    assert counts["entry_fills_unread"] == 0
    assert counts["open_orders_unread"] == orders_unread
    assert "id:7" in ks._entry_rest_working
    assert "id:7" in ks._entry_unread


# ─────────────── (7) R17-CLAIM-2: a residual entry still working with fills ───────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["pending_cancel", "partially_filled"])
async def test_a_residual_entry_still_working_with_fills_after_its_cancel_is_partial(kill_log, status):
    """R17-CLAIM-2 — row 7 settles cleanly. The residual sweep's cancel of 'orph-9' (this install's entry on CCC with no open trade) is accepted, and its polled read (KILL_REST_CONFIRM_READS reads) keeps showing it {pending_cancel; partially_filled} with 2 filled: its rest may still fill too, so it is a partly filled entry left working — residual_entries_partially_filled 1, residual_entries_filled_unowned 0, unverified 1 (not entries-only: the plain lead), NOT complete; the note has "; a partly filled entry order of this install with no open trade was left working: its rest may still fill, and what it filled is held by no trade (check your broker's positions and open orders)" and not the filled-with-no-open-trade clause; kill.residual_entry_read logs how 'accepted', state 'working', verdict 'partial', filled 2. Before: it was counted as filled before the cancel (residual_entries_filled_unowned 1), and the note said nothing of an order that could still fill.

    P.101 review 19 — updated (the wording only; the calls and counts are as before): the clause reads "; a partly filled entry order of this install with no open trade may still be working: its rest may still fill, and what it filled is held by no trade (check your broker's positions and open orders)" (round 18: "... was left working: ..." — but the kill's cancel of it was accepted, so it was not left working); "left working" appears nowhere in the note."""
    _book, broker, ks = _switch16(
        _pending(), cancels=("lands",), extra_open=(_orphan(),),
        order_reads={"orph-9": (status, 2)},
    )
    body, counts, _a = await _operator_press(ks)
    assert _order_events(broker, "orph-9") == [
        ("cancel", "orph-9", "landed"), *([("read", "orph-9", False)] * 3),
    ]
    assert counts["residual_entries_canceled"] == 1
    assert counts["residual_entries_partially_filled"] == 1
    assert counts["residual_entries_filled_unowned"] == 0
    assert counts["residual_entries_uncancelled"] == 0
    assert counts["residual_entries_unread"] == 0
    assert counts["unverified"] == 1
    assert counts["unverified_entries_only"] == 0
    assert body["complete"] is False
    note = body["note"] or ""
    assert note.startswith(_ENGAGED + _PLAIN_LEAD)
    _in_body(note, _PARTIAL_CLAUSE)
    assert _PARTIAL_R18 not in note
    assert _UNOWNED_CLAUSE not in note
    read = _logged(kill_log, "kill.residual_entry_read")
    assert [
        (kw["order"], kw["how"], kw["state"], kw["verdict"], kw["filled_qty"]) for kw in read
    ] == [("orph-9", "accepted", "working", "partial", 2)]
    assert _logged(kill_log, "kill.residual_entry_filled_unowned") == []


@pytest.mark.asyncio
async def test_a_residual_entry_canceled_with_fills_after_its_cancel_is_filled_unowned(kill_log):
    """R17-CLAIM-2 control — as above, but the read after the accepted cancel shows 'orph-9' canceled with 2 filled (ended): a position no trade holds — residual_entries_filled_unowned 1, residual_entries_partially_filled 0, unverified 1, NOT complete, the filled-with-no-open-trade clause. (Round 17 counted the same.)"""
    _book, _broker, ks = _switch16(
        _pending(), cancels=("lands",), extra_open=(_orphan(),),
        order_reads={"orph-9": ("canceled", 2)},
    )
    body, counts, _a = await _operator_press(ks)
    assert counts["residual_entries_filled_unowned"] == 1
    assert counts["residual_entries_partially_filled"] == 0
    assert counts["unverified"] == 1
    assert body["complete"] is False
    _in_body(body["note"] or "", _UNOWNED_CLAUSE)


# ─────────────── (8) R17-CLAIM-3: every residual cancel attempt is read ───────────────


# how the residual sweep's attempt at 'orph-9' went -> (broker kw, its cancel
# event or None, cancel_timeouts)
_ATTEMPTS = {
    "timed_out": ({"residual": {"orph-9": "timeout"}}, ("cancel", "orph-9", "timed_out"), 1),
    "failed": ({"residual": {"orph-9": "fail"}}, ("cancel", "orph-9", "failed"), 0),
    "not_sent": ({"breaker_after_close": True}, None, 0),
}
# what the one read of 'orph-9' after that shows -> (read step, uncancelled,
# filled_unowned, unread, the lead or None when complete, the clause, the
# logged (state, verdict) or None)
_AFTER_ATTEMPT = {
    "canceled_nothing_filled": (("canceled", 0), 0, 0, 0, None, None, None),
    "working_nothing_filled": (
        ("new", 0), 1, 0, 0, _ENTRIES_ONLY_LEAD, _UNCANCELLED_CLAUSE, ("working", "working"),
    ),
    "canceled_with_2_filled": (
        ("canceled", 2), 0, 1, 0, _PLAIN_LEAD, _UNOWNED_CLAUSE, ("ended", "filled"),
    ),
    "unreadable": ("fail", 0, 0, 1, _PLAIN_LEAD, _RESIDUAL_UNREAD_1, ("unknown", "unread")),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("read", list(_AFTER_ATTEMPT))
@pytest.mark.parametrize("attempt", list(_ATTEMPTS))
async def test_a_residual_entry_whose_cancel_did_not_land_is_read_and_counted_by_what_it_shows(kill_log, attempt, read):
    """R17-CLAIM-3 — row 7 settles cleanly. The residual sweep's cancel of the unfilled 'orph-9' (no open trade) {times out; fails with a 500; is never sent: the broker's breaker opened with row 7's close}. It may have filled since the snapshot, so once every cancel has gone out it is read (one plain read; the harness's read does not consult the breaker) and counted by what the read shows: {canceled with nothing filled: nothing to report — unverified 0, complete, no note; still working with nothing filled: residual_entries_uncancelled 1 (entries-only lead, "; an unfilled entry order of this install was not confirmed cancelled ..."); canceled with 2 filled: a position no trade holds — residual_entries_filled_unowned 1 (plain lead, the filled-with-no-open-trade clause; kill.residual_entry_filled_unowned logs how); the read fails: residual_entries_unread 1 (plain lead, "; an entry order of this install with no open trade was not confirmed cancelled and could not be read: it may have filled (a position no trade holds) or may still fill (check your broker's positions and open orders)")}; kill.residual_entry_read logs how, state and verdict. Before: it was never read and always counted as an unfilled entry that could not be cancelled (residual_entries_uncancelled 1, the entries-only lead) — an order that had ended read as incomplete, and one that had filled, or could not be read, as entries-only."""
    kw, cancel_event, cancel_timeouts = _ATTEMPTS[attempt]
    step, uncancelled, filled, unread, lead, clause, logged = _AFTER_ATTEMPT[read]
    _book, broker, ks = _switch16(
        _pending(), cancels=("lands",), extra_open=(_orphan(),),
        order_reads={"orph-9": step}, **kw,
    )
    body, counts, _a = await _operator_press(ks)
    assert broker.close_calls == [("AAA", 4)]
    sent = [cancel_event] if cancel_event is not None else []
    assert _order_events(broker, "orph-9") == [*sent, ("read", "orph-9", False)]
    assert counts["cancel_timeouts"] == cancel_timeouts
    assert counts["residual_entries_canceled"] == 0
    assert counts["residual_entries_uncancelled"] == uncancelled
    assert counts["residual_entries_filled_unowned"] == filled
    assert counts["residual_entries_unread"] == unread
    assert counts["residual_entries_partially_filled"] == 0
    assert counts["unverified"] == uncancelled + filled + unread
    assert counts["unverified_entries_only"] == uncancelled
    note = body["note"] or ""
    if lead is None:
        assert body["complete"] is True
        assert body["note"] is None
    else:
        assert body["complete"] is False
        assert note.startswith(_ENGAGED + lead)
        _in_body(note, clause)
    assert _RESIDUAL_UNREAD_R17 not in note
    read_log = _logged(kill_log, "kill.residual_entry_read")
    if logged is None:
        assert read_log == []
    else:
        assert [(kw["order"], kw["how"], kw["state"], kw["verdict"]) for kw in read_log] == [
            ("orph-9", attempt, *logged),
        ]
    unowned = _logged(kill_log, "kill.residual_entry_filled_unowned")
    assert [(kw["order"], kw["how"]) for kw in unowned] == (
        [("orph-9", attempt)] if filled else []
    )


# ─────────────── (9) R17-CRIT-1 and closes held back in flight ───────────────


class _AccountWideBroker:
    """A broker for the legacy account-wide path (no trades store): the
    account-wide close times out; one position stays listed."""

    def __init__(self):
        self.close_all_calls = 0

    async def cancel_all_orders(self) -> int:
        return 0

    async def close_all_positions(self, cancel_orders: bool = True):
        self.close_all_calls += 1
        raise BrokerCallTimeout("close_all_positions timed out")

    async def list_positions(self):
        return [SimpleNamespace(symbol="AAA", qty=4)]


@pytest.mark.asyncio
async def test_a_legacy_re_press_counts_the_held_back_account_wide_close(kill_log):
    """R17-CRIT-1 — the legacy account-wide path (no trades store). Press 1: close_all_positions times out (it may have landed); a position is still listed: unverified 1. The operator re-presses: the timed-out account-wide close is held back, never re-sent (close_all_positions called once in all), and now counted like a row's timed-out close — skipped_prior_timeouts 1 — so the note says "; this press re-attempted the flatten, and closes that timed out earlier were NOT re-sent (they may have landed)" right before " (1 unconfirmed)". Before: skipped_prior_timeouts stayed 0 and the note said only "; this press re-attempted the flatten", hiding that a close that may have landed was held back."""
    broker = _AccountWideBroker()
    ks = KillSwitch(alpaca=broker, trades_repo=None, mode="LIVE", executor=None)  # type: ignore[arg-type]
    ks._verify_delay_s = 0.0
    body1, c1, _a = await _operator_press(ks)
    assert c1["retry"] is False
    assert c1["timeouts"] == 1
    assert body1["complete"] is False
    body, counts, _a = await _operator_press(ks)
    assert broker.close_all_calls == 1
    assert counts["retry"] is True
    assert counts["skipped_prior_timeouts"] == 1
    assert counts["timeouts"] == 1
    assert counts["unverified"] == 1
    assert "kill.close_all_not_resent_after_timeout" in kill_log.events
    note = body["note"] or ""
    assert note.startswith(_ENGAGED + _PLAIN_LEAD)
    _in_body(note, _RETRY_CLAUSE + ", and " + _TIMED_OUT_PART)
    assert note.count(_RETRY_CLAUSE + ", and " + _TIMED_OUT_PART + " (1 unconfirmed)") == 1


def _held(rows, *, claimed=(), get_errors=(), **broker_kw):
    """``rows`` booked; their entries filled in full and ended (not listed).
    The executor is closing the rows in ``claimed`` right now (their claim is
    taken); ``get_errors``: the store's re-reads that fail, in turn."""
    book = _Book(rows, get_errors=get_errors)
    broker = _Broker18(status="filled", filled=4, ordered=4, ent8=("filled", 4), **broker_kw)
    ex = _executor(broker, book)
    ex._closing.update(claimed)
    ks = _kill(broker, book, ex)
    return book, broker, ks


# which rows the executor is closing, and which re-reads fail -> (rows,
# claimed, get_errors, closes_in_flight_not_resent, closes_in_flight_held_back,
# the in-flight clause part)
_HELD_BACK = {
    "one_claimed_elsewhere": (("7",), (7,), (), 1, 1, _IN_FLIGHT_1_PART),
    "two_claimed_elsewhere": (("7", "8"), (7, 8), (), 2, 2, _IN_FLIGHT_2_PART),
    "one_claimed_one_unreadable": (
        ("7", "8"), (7,), (RuntimeError("database is locked"),), 2, 1, _IN_FLIGHT_1_PART,
    ),
}


def _rows(which) -> list:
    return [_entered(4) if w == "7" else _row8() for w in which]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_HELD_BACK))
async def test_a_first_press_names_closes_held_back_because_they_are_in_flight(kill_log, case):
    """closes_in_flight_held_back — a first press (not a retry). The executor is closing {row 7; rows 7 and 8; row 7, and the store's re-read of row 8 fails} right now, so the kill sends no close for {it; them; either}. Each held-back row is counted in closes_in_flight_not_resent {1; 2; 2}; only a close really in flight counts in the new closes_in_flight_held_back {1; 2; 1} (row 8's failed re-read means no close is in flight for it at all). NOT complete; the note says {"; a close already in flight for a trade was NOT sent again (it may still land)"; "; closes already in flight for 2 trades were NOT sent again (they may still land)"; the singular clause, not the 2-trade one}, once, right before the unconfirmed count. Before: no closes_in_flight_held_back count, and the note never said that a close was still in flight (a first press had no such clause)."""
    which, claimed, errors, not_resent, held_back, part = _HELD_BACK[case]
    _book, broker, ks = _held(_rows(which), claimed=claimed, get_errors=errors)
    body, counts, _a = await _operator_press(ks)
    assert broker.close_attempts() == []
    assert counts["retry"] is False
    assert counts["closes_in_flight_not_resent"] == not_resent
    assert counts["unverified"] == not_resent
    assert body["complete"] is False
    note = body["note"] or ""
    assert note.startswith(_ENGAGED + _PLAIN_LEAD)
    assert note.count("; " + part + f" ({not_resent} unconfirmed)") == 1
    assert note.count(_NOT_SENT_AGAIN) == 1
    assert _RETRY_CLAUSE not in note
    assert counts["closes_in_flight_held_back"] == held_back
    assert ("kill.row_unreadable_not_sent" in kill_log.events) is bool(errors)


def _guards_unreadable():
    """P.101 review 19 — row 7 booked at 4 (its entry filled 4 of 4 and
    ended); the executor keeps its close guards in the store and every read
    of them fails, so the kill cannot tell whether a close is already out."""
    book = _Book([_entered(4)])
    broker = _Broker18(status="filled", filled=4, ordered=4)
    ex = _guarded_executor(broker, book, _GuardStore(None, fails=None))
    return book, broker, _kill(broker, book, ex)


# why no close is sent for row 7 -> (setup, the log naming it,
# closes_not_sent_guards_unread, guards_unread_unverified, unverified, lead)
_NOT_SENT = {
    "store_re_read_failed": (
        lambda: _held([_entered(4)], get_errors=(RuntimeError("database is locked"),)),
        "kill.row_unreadable_not_sent", 0, 0, 1, _PLAIN_LEAD,
    ),
    "stored_guards_unreadable": (
        _guards_unreadable, "kill.close_not_sent_guards_unread", 1, 1, 2, _GUARDS_LEAD,
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("why", list(_NOT_SENT))
async def test_a_row_whose_re_read_failed_is_not_named_as_a_close_in_flight(kill_log, why):
    """closes_in_flight_held_back — a first press; row 7's store re-read fails, so no close is sent for it (kill.row_unreadable_not_sent) and none is in flight: closes_in_flight_not_resent 1, closes_in_flight_held_back 0, unverified 1, NOT complete, and the note has no held-back clause ("NOT sent again" appears nowhere: 'it may still land' would reassure about a close that does not exist). Before: the switch reported no closes_in_flight_held_back count at all, so a note could not tell this row from a close in flight.

    P.101 review 19 — re-pinned (CRIT18-3), with two reasons no close is sent for row 7. {store_re_read_failed: the case above; a CONTROL — it behaves the same on the pre-round-19 code, and on the pre-round-18 code too, where it failed only on the missing closes_in_flight_held_back key (the round-18 docstring's 'Before' named no behavioural difference); round 19 adds closes_not_sent_guards_unread 0 and no guards-unread clause; stored_guards_unreadable: every read of the executor's stored close guards fails, so the kill refuses to send the close (kill.guards_unreadable_not_sent) because a close may already be out — but no close is known to exist, so it is not named as one: closes_in_flight_held_back 0, the new closes_not_sent_guards_unread 1 (kill.close_not_sent_guards_unread logs trade 7 on AAA), and the note says "; no close was sent for a trade because the saved record of closes already sent could not be read (its position may still be open)", once, right before " (2 unconfirmed)", after the guards-unread lead (the executor's unread records count once more: guards_unread_unverified 1, unverified 2). This case fails on the pre-round-19 code for a behavioural reason: round 18 counted the row as a close in flight (closes_in_flight_held_back 1, kill.close_already_in_flight_not_resent) and the note said "; a close already in flight for a trade was NOT sent again (it may still land)" about a close that did not exist}. In both: no close sent, closes_in_flight_not_resent 1, NOT complete, and neither "NOT sent again" nor "may still land" anywhere in the note."""
    setup, event, guards_unread, records_unread, unverified, lead = _NOT_SENT[why]
    _book, broker, ks = setup()
    body, counts, _a = await _operator_press(ks)
    assert broker.close_attempts() == []
    note = body["note"] or ""
    # Not named as a close in flight (round 18 named the guards-unread row so).
    assert "kill.close_already_in_flight_not_resent" not in kill_log.events
    assert counts["closes_in_flight_held_back"] == 0
    assert _NOT_SENT_AGAIN not in note
    assert "may still land" not in note
    assert event in kill_log.events
    assert counts["closes_in_flight_not_resent"] == 1
    # .get: the store_re_read_failed control also runs on the pre-round-19
    # code, which has no such key (the stored_guards_unread case needs it).
    assert counts.get("closes_not_sent_guards_unread", 0) == guards_unread
    assert counts["guards_unread_unverified"] == records_unread
    assert counts["unverified"] == unverified
    assert body["complete"] is False
    assert note.startswith(_ENGAGED + lead)
    if guards_unread:
        assert note.count(_GUARDS_UNREAD_CLAUSE + f" ({unverified} unconfirmed)") == 1
        logged = _logged(kill_log, "kill.close_not_sent_guards_unread")
        assert [(kw["trade_id"], kw["symbol"]) for kw in logged] == [(7, "AAA")]
    else:
        assert "saved record of closes already sent" not in note


@pytest.mark.asyncio
async def test_a_re_press_names_a_close_it_held_back_because_it_is_in_flight(kill_log):
    """closes_in_flight_held_back (retry) — press 1: every close of row 7 fails (the first and both verify retries): nothing sent, unverified 1. Before the re-press the executor starts closing the row itself (its claim is taken), so the re-press sends nothing either: closes_in_flight_held_back 1, skipped_prior_timeouts 0, unverified 1, NOT complete, and the note says "; this press re-attempted the flatten, and a close already in flight for a trade was NOT sent again (it may still land)" right before " (1 unconfirmed)". Before: "; this press re-attempted the flatten (1 unconfirmed)" — nothing said a close was still in flight."""
    _book, broker, ks = _held([_entered(4)], fail_symbols={"AAA": 3})
    first = await _engage(ks)
    assert broker.close_attempts() == [("close_failed", "AAA", 4)] * 3
    assert first["unverified"] == 1
    ks.executor._closing.add(7)
    mark = len(broker.events)
    body, counts, _a = await _operator_press(ks)
    assert [e for e in broker.events[mark:] if e[0] in ("close", "close_failed")] == []
    assert counts["retry"] is True
    assert counts["skipped_prior_timeouts"] == 0
    assert counts["unverified"] == 1
    assert body["complete"] is False
    note = body["note"] or ""
    assert note.startswith(_ENGAGED + _PLAIN_LEAD)
    assert note.count(_RETRY_CLAUSE + ", and " + _IN_FLIGHT_1_PART + " (1 unconfirmed)") == 1
    assert "timed out" not in note
    assert counts["closes_in_flight_held_back"] == 1


# ─────────────── (10) DEMO: no order read at all ───────────────


class _NoReadBroker(_Broker16):
    """A broker with no order read and no order cancel (the DEMO broker has
    neither): ``get_order`` and ``cancel_order`` are absent."""

    get_order = None  # type: ignore[assignment]
    cancel_order = None  # type: ignore[assignment]


# how row 7 ends -> (book class, broker kw)
_DEMO = {
    "closed_elsewhere_entry_listed": (_ClosedAtItsTurnBook, {}),
    "closed_by_the_kill_entry_ended": (_Book, {"status": "filled", "filled": 4, "ordered": 4}),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_DEMO))
async def test_a_broker_with_no_order_read_marks_no_entry_unread(kill_log, case):
    """DEMO — the broker offers no order read (and no cancel). Row 7 booked at 4 {is found CLOSED by another path while its entry 'ent-7' is listed working: it may still be working; is closed by the kill while its entry has ended}. There is no read to make, so the entry is neither marked unread nor tracked as possibly working: `_entry_unread` and `_entry_rest_working` stay empty, kill.entry_fills_unread is never logged, entry_fills_unread 0 and pending_entries_rest_working 0. Before: the 'unknown' answer of the missing read marked the entry unread (and logged kill.entry_fills_unread), so a re-press kept 're-reading' an entry the broker cannot read."""
    book_cls, kw = _DEMO[case]
    book = book_cls([_entered(4)])
    broker = _NoReadBroker(**kw)
    ks = _kill(broker, book, None)
    res = await _engage(ks)
    if book_cls is _ClosedAtItsTurnBook:
        assert res["closed_elsewhere"] == 1
        assert broker.close_calls == []
    else:
        assert broker.close_calls == [("AAA", 4)]
    assert "kill.entry_fills_unread" not in kill_log.events
    assert ks._entry_unread == {}
    assert ks._entry_rest_working == {}
    assert res["entry_fills_unread"] == 0
    assert res["pending_entries_rest_working"] == 0


# ─────────────── (11) control.py: the kill note ───────────────


async def _note18(**extra) -> str:
    counts = _counts(**{
        "pending_entries_breaker_refused": 0, "pending_entries_unverified": 0, **extra,
    })
    body = await kill_endpoint(_request(kill_switch=_CountsSwitch(counts)))
    assert body["complete"] is False
    return body["note"] or ""


# key -> {count: clause}
_COUNTED_FORMS = {
    "pending_entries_breaker_refused": {1: _BREAKER_1, 2: _BREAKER_2},
    "pending_entries_rest_working": {1: _REST_CLAUSE, 2: _REST_WORKING_2},
    "residual_entries_unread": {1: _RESIDUAL_UNREAD_1, 2: _RESIDUAL_UNREAD_2},
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("key", "n"),
    [
        ("pending_entries_breaker_refused", 2),
        ("pending_entries_rest_working", 2),
        ("residual_entries_unread", 1),
        ("residual_entries_unread", 2),
    ],
)
async def test_the_kill_note_counts_breaker_refused_rest_working_and_residual_unread_entries(key, n):
    """control.py — {pending_entries_breaker_refused 2: "; 2 entry orders may not have been cancelled while the broker's circuit breaker was refusing calls, so they may still fill (check the open orders at your broker)"; pending_entries_rest_working 2: "; parts of 2 entry orders may still be working at the broker and could fill (check the open orders at your broker)"; residual_entries_unread 1: "; an entry order of this install with no open trade was not confirmed cancelled and could not be read: it may have filled (a position no trade holds) or may still fill (check your broker's positions and open orders)"; residual_entries_unread 2: "; 2 entry orders ... were not confirmed cancelled and could not be read: they may have filled ..."} — exactly once, after the lead and before the unconfirmed count, and no other form of it. Before: the breaker and rest clauses were one fixed singular sentence whatever the count, and the residual-unread clause said "could not be read after the kill tried to cancel it/them" (a cancel that failed, timed out or was never sent is read too now)."""
    clause = _COUNTED_FORMS[key][n]
    note = await _note18(**{key: n, "unverified": n})
    _in_body(note, clause)
    assert [c for c in _COUNTED_FORMS[key].values() if c in note] == [clause]
    assert _RESIDUAL_UNREAD_R17 not in note


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["pending_entries_breaker_refused", "pending_entries_rest_working"])
async def test_the_breaker_and_rest_clauses_keep_their_singular_form(key):
    """control.py control — {pending_entries_breaker_refused; pending_entries_rest_working} 1 keeps its singular sentence ({"; an entry order may not have been cancelled while the broker's circuit breaker was refusing calls, so it may still fill (check the open orders at your broker)"; "; part of an entry order may still be working at the broker and could fill (check the open orders at your broker)"}), once. (Round 17 wrote the same.)"""
    clause = _COUNTED_FORMS[key][1]
    note = await _note18(**{key: 1, "unverified": 1})
    _in_body(note, clause)


_ELSEWHERE_FORMS = {
    "two_shares_two_entries": (
        {"closed_elsewhere_fills_unconfirmed": 2, "closed_elsewhere_fills_unconfirmed_shares": 2},
        "; 2 shares that 2 entry orders filled beyond what their trades recorded "
        "may still be held: those trades were closed outside the kill, which did "
        "not sell them (check your broker's positions before selling anything)",
    ),
    "one_share_two_entries": (
        {"closed_elsewhere_fills_unconfirmed": 2, "closed_elsewhere_fills_unconfirmed_shares": 1},
        "; 1 share that 2 entry orders filled beyond what their trades recorded "
        "may still be held: those trades were closed outside the kill, which did "
        "not sell them (check your broker's positions before selling anything)",
    ),
    "two_shares_one_entry": (
        {"closed_elsewhere_fills_unconfirmed": 1, "closed_elsewhere_fills_unconfirmed_shares": 2},
        _ELSEWHERE_2_SHARES,
    ),
    "one_share_one_entry": (
        {"closed_elsewhere_fills_unconfirmed": 1, "closed_elsewhere_fills_unconfirmed_shares": 1},
        "; 1 share that an entry order filled beyond what its trade recorded may "
        "still be held: the trade was closed outside the kill, which did not sell "
        "it (check your broker's positions before selling anything)",
    ),
    "generic_two_entries": (
        {"closed_elsewhere_fills_unconfirmed": 2, "closed_elsewhere_fills_unconfirmed_shares": 0},
        "; entry orders filled more shares than their trades recorded, and those "
        "trades were closed outside the kill: the shares may still be held (check "
        "your broker's positions before selling anything)",
    ),
    "generic_one_entry": (
        {"closed_elsewhere_fills_unconfirmed": 1},
        "; an entry order filled more shares than its trade recorded, and the "
        "trade was closed outside the kill: the shares may still be held (check "
        "your broker's positions before selling anything)",
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_ELSEWHERE_FORMS))
async def test_the_kill_note_says_shares_past_a_trade_closed_elsewhere_may_still_be_held(case):
    """control.py (_elsewhere_clause) — closed_elsewhere_fills_unconfirmed(_shares) {2 shares, 2 entries: "; 2 shares that 2 entry orders filled beyond what their trades recorded may still be held: those trades were closed outside the kill, which did not sell them (check your broker's positions before selling anything)"; 1 share, 2 entries: "; 1 share that 2 entry orders ..."; 2 shares, 1 entry: "; 2 shares that an entry order filled beyond what its trade recorded may still be held: the trade was closed outside the kill, which did not sell them (...)"; 1 share, 1 entry: "... which did not sell it (...)"; no share count, 2 entries: "; entry orders filled more shares than their trades recorded, and those trades were closed outside the kill: the shares may still be held (...)"; no share count, 1 entry: "; an entry order filled more shares than its trade recorded, and the trade was closed outside the kill: ..."} — exactly once, after the lead and before the unconfirmed count, no other form, and never "not closed by the kill". Before: no such clause (the shares were reported as not closed by the kill)."""
    extra, clause = _ELSEWHERE_FORMS[case]
    note = await _note18(**extra)
    _in_body(note, clause)
    assert note.index(_PLAIN_LEAD) < note.index(clause)
    assert [c for _k, (_e, c) in _ELSEWHERE_FORMS.items() if c in note] == [clause]
    assert _NOT_CLOSED not in note


# the held-back counts -> the whole clause (it ends right before the
# unconfirmed count)
_HELD_BACK_FORMS = {
    "first_press_in_flight_1": (
        {"closes_in_flight_held_back": 1}, "; " + _IN_FLIGHT_1_PART,
    ),
    "first_press_in_flight_2": (
        {"closes_in_flight_held_back": 2}, "; " + _IN_FLIGHT_2_PART,
    ),
    "first_press_timed_out": (
        {"skipped_prior_timeouts": 1}, "; " + _TIMED_OUT_PART,
    ),
    "first_press_timed_out_and_in_flight": (
        {"skipped_prior_timeouts": 1, "closes_in_flight_held_back": 1},
        "; " + _TIMED_OUT_PART + "; " + _IN_FLIGHT_1_PART,
    ),
    "retry_in_flight_1": (
        {"retry": True, "closes_in_flight_held_back": 1},
        _RETRY_CLAUSE + ", and " + _IN_FLIGHT_1_PART,
    ),
    "retry_timed_out_and_in_flight_2": (
        {"retry": True, "skipped_prior_timeouts": 1, "closes_in_flight_held_back": 2},
        _RETRY_CLAUSE + ", and " + _TIMED_OUT_PART + ", and " + _IN_FLIGHT_2_PART,
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_HELD_BACK_FORMS))
async def test_the_kill_note_names_every_close_a_press_held_back(case):
    """control.py (_held_back_clause) — {closes_in_flight_held_back 1: "; a close already in flight for a trade was NOT sent again (it may still land)"; 2: "; closes already in flight for 2 trades were NOT sent again (they may still land)"; a first press that held back a timed-out close: "; closes that timed out earlier were NOT re-sent (they may have landed)"; both: that, then "; a close already in flight ..."; a re-press with one in flight: "; this press re-attempted the flatten, and a close already in flight for a trade was NOT sent again (it may still land)"; a re-press with a timed-out close and 2 in flight: "; this press re-attempted the flatten, and closes that timed out earlier were NOT re-sent (they may have landed), and closes already in flight for 2 trades were NOT sent again (they may still land)"} — once, right before the unconfirmed count. Before: only a re-press had a clause ("; this press re-attempted the flatten", with ", and closes that timed out earlier ..." when one was held back); a close in flight was never named, nor a timed-out close held back on a first press."""
    extra, clause = _HELD_BACK_FORMS[case]
    note = await _note18(**extra)
    assert note.count(clause + " (1 unconfirmed)") == 1
    assert note.count(_NOT_SENT_AGAIN) == (1 if "in_flight" in case else 0)
    assert note.count("NOT re-sent") == (1 if "timed_out" in case else 0)
    assert note.count(_RETRY_CLAUSE) == (1 if extra.get("retry") else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("retry", [False, True], ids=["first_press", "re_press"])
async def test_a_row_not_sent_for_another_reason_adds_no_held_back_clause(retry):
    """control.py control — closes_in_flight_not_resent 2 (rows whose store re-read failed) with closes_in_flight_held_back 0 and no timed-out close held back: {a first press has no held-back clause at all; a re-press says only "; this press re-attempted the flatten"}, and nothing says a close may still land or may have landed. (Round 17 wrote the same.)"""
    note = await _note18(closes_in_flight_not_resent=2, unverified=2, retry=retry)
    assert "may still land" not in note
    assert "may have landed" not in note
    if retry:
        assert note.count(_RETRY_CLAUSE + " (2 unconfirmed)") == 1
    else:
        assert _RETRY_CLAUSE not in note
        assert note.count(_PLAIN_LEAD + " (2 unconfirmed)") == 1


@pytest.mark.asyncio
async def test_the_kill_note_orders_every_clause_of_round_18():
    """control.py — every clause set, on a re-press that held back a timed-out close and a close in flight: the lead, the breaker-refused clause (2), the rest-working clause (2), the unfilled-entry clause (2), the residual clauses (partly filled, filled with no open trade, open-order list), the entry-read clauses (open trade's unfilled entry, the residual entries that could not be read (2, new wording), the closed trade's unread entry), the rest-filled clause, the new closed-elsewhere clause ("3 shares that 2 entry orders filled beyond what their trades recorded may still be held ..."), the held-back clause ("; this press re-attempted the flatten, and closes that timed out earlier were NOT re-sent (they may have landed), and a close already in flight for a trade was NOT sent again (it may still land)"), the unconfirmed count and the check-OPEN-POSITIONS close, in that order, each once. Before: the counted breaker/rest/residual-unread forms, the closed-elsewhere clause and the in-flight part did not exist.

    P.101 review 19 — updated: the same counts and order; the partly-filled clause now reads "; a partly filled entry order of this install with no open trade may still be working: its rest may still fill, and what it filled is held by no trade (check your broker's positions and open orders)" (round 18: "... was left working: ..."), and "left working" appears nowhere. With no pending_entries_rest_working_unread count the rest-working clause says nothing of a failed read ("of them could not be read" appears nowhere), and with no closes_not_sent_guards_unread count there is no guards-unread clause."""
    note = await _note18(
        pending_entries_breaker_refused=2, pending_entries_rest_working=2,
        residual_entries_uncancelled=2, residual_entries_partially_filled=1,
        residual_entries_filled_unowned=1, open_orders_unread=1,
        pending_entries_unfilled_uncancelled=1, residual_entries_unread=2,
        entry_fills_unread=1,
        pending_entries_rest_filled=2, pending_entries_rest_filled_shares=4,
        closed_elsewhere_fills_unconfirmed=2, closed_elsewhere_fills_unconfirmed_shares=3,
        retry=True, skipped_prior_timeouts=1, closes_in_flight_held_back=1,
        unverified=20, unverified_entries_only=5,
    )
    parts = [
        _PLAIN_LEAD, _BREAKER_2, _REST_WORKING_2,
        "; 2 unfilled entry orders of this install were not confirmed cancelled "
        "and may still fill (check the open orders at your broker)",
        _PARTIAL_CLAUSE, _UNOWNED_CLAUSE, _OPEN_ORDERS_UNREAD_CLAUSE,
        _OPEN_TRADE_CLAUSE, _RESIDUAL_UNREAD_2, _ENTRY_UNREAD_CLAUSE,
        "; 4 shares that 2 entry orders filled beyond what was closed for their "
        "trades were not closed by the kill",
        "; 3 shares that 2 entry orders filled beyond what their trades recorded "
        "may still be held: those trades were closed outside the kill, which did "
        "not sell them (check your broker's positions before selling anything)",
        _RETRY_CLAUSE + ", and " + _TIMED_OUT_PART + ", and " + _IN_FLIGHT_1_PART,
        "(20 unconfirmed)", _CHECK_POSITIONS,
    ]
    for p in parts:
        assert note.count(p) == 1, p
    order = [note.index(p) for p in parts]
    assert order == sorted(order)
    assert _ENTRIES_ONLY_LEAD not in note
    assert _PARTIAL_R18 not in note
    assert "of them could not be read" not in note
    assert "saved record of closes already sent" not in note
    assert note.startswith(_ENGAGED + _PLAIN_LEAD + _BREAKER_2)
