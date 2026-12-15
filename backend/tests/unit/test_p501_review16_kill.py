"""P.101 review 16 — the kill switch: shares an entry filled beyond the kill's
close, measured after the closes; booked entries (unreadable legs, the lag
read, a stale close row); this install's entry orders of no open trade; an
open-order list that could not be read.

1. KR15-1 — round 15 decided at each read of an entry whether the shares it
   filled past the settled qty were "not closed by the kill", and when the
   row's close had not gone out (it failed) folded them into the row. The
   same press's verify retry then re-sent the close at the pre-fold qty, and
   the shares were lost from the report: the kill read complete with shares
   held. Round 16 records what the entry filled (``_entry_rest_seen``) and
   the qty the kill's latest close for the row covered (``_row_close_base``)
   and derives the shares left out once per press, after the verify
   (``_derive_rest_filled``). A (PENDING_FILL), A2 (booked) and B (across
   presses: the entry filled to 10 before the book caught up).
2. KR15-2 — a close row an earlier press kept for a PENDING_FILL settle (its
   filled qty) is dropped when a later press closes the row as booked; a
   re-press retried the stale smaller qty and read complete with shares held.
3. KR15-4 — a re-press whose verify retry closes the booked row at its new
   qty no longer reports the shares that close covered as not closed.
4. KR15-3 — this install's partly filled entry of no open row is left
   working but counted again (``residual_entries_partially_filled``, in
   ``unverified``; round 14's count, removed in round 15). Not counted: an
   own row's entry, the entry of a row an earlier press tracked (it left the
   book), an order on a symbol with an untracked-order record.
5. KR15-5 — a tracked entry whose row left the book is not counted again by
   the residual sweep when its cancel times out there (``unverified`` 1, not
   2).
6. KR15-6 — a residual cancel refused 404/422 is read: filled with no open
   trade is counted (``residual_entries_filled_unowned``); unreadable or
   still working counts as uncancelled; ended with nothing filled is not
   counted.
7. CLAIM-3 — an open-order list that could not be read is counted
   (``open_orders_unread``) unless the second read before the residual
   sweep (breaker closed, within its grace) succeeds; that sweep then runs.
8. CLAIM-4 — a booked row whose entry is still working and whose legs cannot
   be read has its entry cancelled by its own id and read (round 15 decided
   to track a booked entry only after the close, so this skip left it
   working and unreported).
9. Lag — a booked row's entry is read after the close even when the
   open-order snapshot did not list it: shares past the booked qty are
   reported.
10. control.py — the rest-filled clause's new wording ("beyond what the
    kill's close covered"), the residual clauses, and the entry-only lead.

Tests named as controls in their docstring pass on the pre-round-16 code
too; every other test fails on it for the behaviour described.

P.101 review 17 — updated pins (the text above is kept as the history it
describes):

- Items 1, 9 and 10: the rest-filled shares are measured against what was
  closed for the trade (its own legs, or another path, may have closed it):
  "; N share(s) that an entry order filled beyond what was closed for its
  trade was/were not closed by the kill", "; N share(s) that R entry orders
  filled beyond what was closed for their trades was/were not closed by the
  kill" (share and verb agree with N), and the generic "; an entry order
  filled more shares than were closed for its trade, and the kill did not
  close them" / "; entry orders filled more shares than were closed for
  their trades, and the kill did not close them"; the
  ``kill.entry_rest_filled_after_close`` note reads "the entry filled more
  than was closed for its trade; the kill did not close those shares".
  Round 16: "... beyond what the kill's close(s) covered ...". The clause
  test is renamed
  ``test_the_rest_filled_clause_says_beyond_what_was_closed_for_the_trade``
  (was ``..._says_beyond_what_the_kills_close_covered``). A re-press's
  retry clause is "; this press re-attempted the flatten" alone unless the
  press held back a close that timed out earlier (round 16 always added ",
  and closes that timed out earlier were NOT re-sent (they may have
  landed)").
- Items 6 and 10: the uncancelled clause reads "; an unfilled entry order
  of this install was not confirmed cancelled and may still fill (check the
  open orders at your broker)" (round 16: "... could not be cancelled
  ..."). A residual entry whose read after a 404/422 refusal FAILS is now
  ``residual_entries_unread`` (in ``unverified``, not entries-only: it may
  have filled), with the plain lead, the clause "; an entry order of this
  install with no open trade could not be read after the kill tried to
  cancel it: it may have filled (a position no trade holds) or may still
  fill (check your broker's positions and open orders)" and the log
  ``kill.residual_cancel_refused_unread``; the test is renamed
  ``test_a_residual_entry_refused_as_ended_that_cannot_be_confirmed_is_counted``
  (was ``..._is_uncancelled``).
- Item 7: a residual cancel the broker accepted is now READ (an accepted
  cancel is not an ended order): the second open-order read's sweep cancels
  'orph-9' and then reads it (``("read", "orph-9", False)``), and nothing is
  counted when it reads canceled with nothing filled. The harness now
  answers that read as the broker would (canceled, 0 filled) instead of the
  catch-all "filled" answer meant for the kill's own closes.

Every test updated for round 17 fails on the pre-round-17 code for the
behaviour its docstring describes.

P.101 review 18 — updated pins (the text above is kept as the history it
describes):

- Items 6 and 10: round 18 reads every residual order the sweep counted
  AFTER all the cancels have gone out, including one whose cancel failed,
  timed out or was never sent, so a residual order that could not be read
  is now "; an entry order of this install with no open trade was not
  confirmed cancelled and could not be read: it may have filled (a position
  no trade holds) or may still fill (check your broker's positions and open
  orders)" (round 17: "... could not be read after the kill tried to cancel
  it: ..."). Each such read logs ``kill.residual_entry_read`` (order,
  symbol, how — 'refused' after a 404/422 —, state, verdict, filled_qty);
  round 17's ``kill.residual_cancel_refused_unread`` and
  ``kill.residual_cancel_refused_unconfirmed`` are no longer logged.

Every test updated for round 18 fails on the pre-round-18 code for the
behaviour its docstring describes.

P.101 review 19 — updated pins (the text above is kept as the history it
describes):

- Item 1 (B): the closes go first and no entry is read before its cancel. On
  press 1 the booked row's listed entry is cancelled by its own id in the
  post-close cancel pass (straight after the row's failed close, before the
  verify's retries) and read once, after the verify and its retry closes
  (round 18: read, then cancelled, both before the retries). A re-press no
  longer re-checks the entry an earlier press left working BEFORE its closes:
  its close goes out first, then the cancel by id (refused: the entry had
  ended), the verify's read of that close, and one read of the entry (round
  18: cancel, read, close, read again).
- Items 4 and 10: the partly-filled clause reads "; a partly filled entry
  order of this install with no open trade may still be working: its rest
  may still fill, and what it filled is held by no trade (check your
  broker's positions and open orders)" / "; N partly filled entry orders of
  this install with no open trade may still be working: their rest may
  still fill, and what they filled is held by no trade (...)" (round 18:
  "... was/were left working: ..."; round 18 also counts an order whose
  cancel did not end it, so 'left working' was not always true). "left
  working" appears in no note.

Every test updated for round 19 fails on the pre-round-19 code for the
behaviour its docstring describes.
"""
from __future__ import annotations

import time
from types import SimpleNamespace

import app.modules.executor.kill_switch as ks_mod
import app.modules.market_data.alpaca_client as ac
import pytest
from app.api.control import kill as kill_endpoint
from app.modules.executor.kill_switch import kill_result_incomplete

from tests.unit.test_p501_review6_kill import _Book, _executor, _kill, paper_mod
from tests.unit.test_p501_review7_kill import _KwLogSpy
from tests.unit.test_p501_review8_pending_entry import _pending
from tests.unit.test_p501_review11_kill import _PREFIX, _TAG
from tests.unit.test_p501_review12_kill import _counts, _CountsSwitch, _request
from tests.unit.test_p501_review13_kill import _engage, _operator_press
from tests.unit.test_p501_review14_kill import _READ
from tests.unit.test_p501_review15_kill import (
    _entered,
    _EntryBroker,
    _logged,
    _reads_after_close,
    _residual_entry,
)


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


_PLAIN_LEAD = "the broker did not confirm every position closed"
_ENTRIES_ONLY_LEAD = (
    "not every entry order of this install was confirmed ended (no position "
    "close is unconfirmed)"
)
_UNTRACKED_LEAD = "an order the book cannot see yet may be a live position on "
_GUARDS_LEAD = (
    "the saved record of orders the book cannot see could not be read, so a "
    "live position this kill could not close may exist"
)
_BREAKER_LEAD = (
    "the broker's circuit breaker was refusing orders, so some closes never "
    "went out"
)
_RETRY_CLAUSE = "; this press re-attempted the flatten"
_CHECK_POSITIONS = "check OPEN POSITIONS and your broker"
_BREAKER_ENTRY_CLAUSE = "; an entry order may not have been cancelled"
_REST_CLAUSE = (
    "; part of an entry order may still be working at the broker and could "
    "fill (check the open orders at your broker)"
)
# P.101 review 17 — "not confirmed cancelled" (round 16: "could not be
# cancelled", gone from every note: _UNCANCELLED_R16).
_UNCANCELLED_CLAUSE = (
    "; an unfilled entry order of this install was not confirmed cancelled "
    "and may still fill (check the open orders at your broker)"
)
_UNCANCELLED_R16 = "could not be cancelled"
# P.101 review 17 — a residual entry the kill could not read after trying
# to cancel it (``residual_entries_unread``). P.101 review 18 — "was not
# confirmed cancelled and could not be read" (its cancel may have failed,
# timed out or never gone out); round 17's wording is _RESIDUAL_UNREAD_R17.
_RESIDUAL_UNREAD_CLAUSE = (
    "; an entry order of this install with no open trade was not confirmed "
    "cancelled and could not be read: it may have filled (a position no "
    "trade holds) or may still fill (check your broker's positions and open "
    "orders)"
)
_RESIDUAL_UNREAD_R17 = "could not be read after the kill tried to cancel"
_NOT_CLOSED = "not closed by the kill"
# Round 15's wording of the rest-filled clause.
_SETTLED_R15 = "after the kill settled"
# P.101 review 17 — round 16's wording of it ("beyond what the kill's
# close(s) covered").
_CLOSE_COVERED_R16 = "the kill's close"
_AFTER_CLOSE_NOTE = (
    "the entry filled more than was closed for its trade; the kill did not "
    "close those shares"
)


def _filled_clause(n: int, rows: int = 1) -> str:
    """The rest-filled clause for ``n`` shares of ``rows`` entries.

    P.101 review 17 — "beyond what was closed for its trade" ("for their
    trades" when R > 1; round 16: "beyond what the kill's close(s)
    covered"), and "share ... was" / "shares ... were" agree with N."""
    share, verb = ("share", "was") if n == 1 else ("shares", "were")
    if rows > 1:
        return (
            f"; {n} {share} that {rows} entry orders filled beyond what was "
            f"closed for their trades {verb} not closed by the kill"
        )
    return (
        f"; {n} {share} that an entry order filled beyond what was closed for "
        f"its trade {verb} not closed by the kill"
    )


def _filled_generic(rows: int = 1) -> str:
    """P.101 review 17 — "than were closed for its trade / their trades"
    (round 16: "than the kill's close(s) covered")."""
    if rows > 1:
        return (
            "; entry orders filled more shares than were closed for their "
            "trades, and the kill did not close them"
        )
    return (
        "; an entry order filled more shares than were closed for its trade, "
        "and the kill did not close them"
    )


def _partial_clause(p: int) -> str:
    """residual_entries_partially_filled.

    P.101 review 19 — "may still be working" (round 18: "was/were left
    working": _PARTIAL_R18)."""
    if p > 1:
        return (
            f"; {p} partly filled entry orders of this install with no open "
            "trade may still be working: their rest may still fill, and what "
            "they filled is held by no trade (check your broker's positions and "
            "open orders)"
        )
    return (
        "; a partly filled entry order of this install with no open trade may "
        "still be working: its rest may still fill, and what it filled is held "
        "by no trade (check your broker's positions and open orders)"
    )


# P.101 review 19 — round 18's wording of the partly-filled clause, gone from
# every note.
_PARTIAL_R18 = "left working"


def _unowned_clause(f: int) -> str:
    if f > 1:
        return (
            f"; {f} entry orders of this install filled before the kill could "
            "cancel them and have no open trade, so the kill did not close them "
            "(check your broker's positions)"
        )
    return (
        "; an entry order of this install filled before the kill could cancel "
        "it and has no open trade, so the kill did not close it (check your "
        "broker's positions)"
    )


_UNREAD_CLAUSE = (
    "; the open-order list could not be read, so an entry order of this "
    "install may still be working (check the open orders at your broker)"
)


class _Broker16(_EntryBroker):
    """_EntryBroker (row 7's entry 'ent-7' on AAA; ``cancels``, ``reads``,
    ``after_close``, ``close_states``, ``extra_open``, ``residual``,
    ``breaker_after_close``, ...) with three more knobs.

    ``fail_closes``: the first N close_position calls raise a plain 500 and
    send nothing (event ("close_failed", symbol, qty)); ``after_close`` is
    applied at the first of them. ``open_list_fails``: the first N
    open-order lists raise a 503 (event ("list", "open", "failed")).
    ``order_reads``: what a plain read of another order answers, by id —
    (status, filled) or "fail" (a 503)."""

    def __init__(
        self,
        *,
        fail_closes: int = 0,
        open_list_fails: int = 0,
        order_reads: dict | None = None,
        **kw,
    ):
        super().__init__(**kw)
        self.fail_closes = fail_closes
        self.open_list_fails = open_list_fails
        self.order_reads = dict(order_reads or {})

    async def list_orders(self, *, status="all", limit=100, **kw):
        if status == "open" and self.open_list_fails > 0:
            self.open_list_fails -= 1
            self.events.append(("list", "open", "failed"))
            raise RuntimeError("503 service unavailable")
        return await super().list_orders(status=status, limit=limit, **kw)

    async def get_order(self, oid, *, nested=False):
        oid = str(oid)
        step = self.order_reads.get(oid)
        if step is not None and not nested:
            self.events.append(("read", oid, False))
            if step == "fail":
                raise RuntimeError("503 service unavailable")
            st, fq = step
            return SimpleNamespace(
                id=oid, status=st, filled_qty=fq, qty=5,
                filled_avg_price=(50.0 if fq else None), legs=[],
            )
        return await super().get_order(oid, nested=nested)

    async def close_position(self, symbol, qty=None):
        if self.after_close is not None:
            self.reads = list(self.after_close)
            self.after_close = None
        if self.fail_closes > 0:
            self.fail_closes -= 1
            self.events.append(("close_failed", symbol, int(qty or 0)))
            raise RuntimeError("500 internal server error")
        return await super().close_position(symbol, qty)

    def close_attempts(self) -> list[tuple]:
        return [e for e in self.events if e[0] in ("close", "close_failed")]

    def filled_closes(self) -> int:
        """Shares the kill's closes sold (closes that read filled)."""
        return sum(
            q for oid, q in self._closes.items()
            if self.close_states.get(oid, self.close_status) == "filled"
        )


def _switch16(row, **broker_kw):
    book = _Book([row])
    broker = _Broker16(**broker_kw)
    ks = _kill(broker, book, _executor(broker, book))
    return book, broker, ks


def _orphan(status: str = "new", filled: int = 0, oid: str = "orph-9"):
    """'orph-9': this install's entry order on CCC (5 ordered), no open row."""
    return _residual_entry(oid, 9, "CCC", status=status, filled=filled)


def _order_events(broker, oid: str) -> list[tuple]:
    return [e for e in broker.events if len(e) > 1 and e[1] == oid]


# ─────────────── (1) KR15-1: shares past a close retried by the verify ───────────────


@pytest.mark.asyncio
async def test_a_pending_rows_shares_past_a_close_the_verify_retried_are_reported(kill_log):
    """KR15-1 A — row 7 PENDING_FILL, its entry 'ent-7' partially_filled 4 of 10. The per-row cancel lands but leaves it pending_cancel, so the settle tracks the rest with 4 filled. close_position(AAA, 4) first raises a plain 500 and freeing the symbol cancels nothing (outcome 'failed'); the read after it shows the entry canceled with 7 filled. The same press's verify retry sends close_position(AAA, 4), which fills. The 3 shares past that close are reported: NOT complete, pending_entries_rest_filled 1, pending_entries_rest_filled_shares 3, unverified 1 (unverified_entries_only 0), and the note says "3 shares that an entry order filled beyond what the kill's close covered were not closed by the kill"; kill.entry_rest_filled_after_close logs filled 7, close_covered 4, filled_since 3. Nothing past the 4 is sold, and a re-press verifies the close, sends nothing and reports the 3 shares again. Before: the 3 shares were folded into the row (its close had failed), the retry closed 4 and the kill read complete with 3 shares held.

    P.101 review 17 — updated: the clause now reads "; 3 shares that an entry order filled beyond what was closed for its trade were not closed by the kill" (round 16: "... beyond what the kill's close covered ...", gone from both notes) and the log's note "the entry filled more than was closed for its trade; the kill did not close those shares". The entry's read after the close now runs once every row's close has gone out (one row here: the same place); its cancel had landed, so the read is polled and no cancel by id follows. The re-press's retry clause is "; this press re-attempted the flatten" alone (no close timed out; round 16 named timed-out closes on every re-press). The calls and counts are as before."""
    _book, broker, ks = _switch16(
        _pending(), fail_closes=1, cancels=("pending",), after_close=(("canceled", 7),),
    )
    body, counts, actions = await _operator_press(ks)
    assert broker.close_attempts() == [("close_failed", "AAA", 4), ("close", "AAA", 4)]
    assert broker.close_calls == [("AAA", 4)]
    assert broker.filled == 7
    assert counts["retries"] == 1
    assert body["complete"] is False
    assert counts["pending_entries_rest_filled"] == 1
    assert counts["pending_entries_rest_filled_shares"] == 3
    assert counts["pending_entries_rest_working"] == 0
    assert counts["unverified"] == 1
    assert counts["unverified_entries_only"] == 0
    note = body["note"] or ""
    clause = _filled_clause(3)
    assert clause == (
        "; 3 shares that an entry order filled beyond what was closed for its "
        "trade were not closed by the kill"
    )
    assert note.count(clause) == 1
    assert note.index(_PLAIN_LEAD) < note.index(clause) < note.index("(1 unconfirmed)")
    assert _SETTLED_R15 not in note
    assert _CLOSE_COVERED_R16 not in note
    assert "KILL_SWITCH_INCOMPLETE" in actions
    logged = _logged(kill_log, "kill.entry_rest_filled_after_close")
    assert [
        (kw["order"], kw["symbol"], kw["filled"], kw["close_covered"], kw["filled_since"])
        for kw in logged
    ] == [("ent-7", "AAA", 7, 4, 3)]
    assert logged[0]["note"] == _AFTER_CLOSE_NOTE
    assert _logged(kill_log, "kill.entry_rest_filled_row_unclosed") == []
    # A re-press verifies the close and reports the shares again, unsold.
    mark = len(broker.events)
    body2, counts2, _a = await _operator_press(ks)
    assert broker.close_calls == [("AAA", 4)]
    assert broker.entry_calls(mark) == []
    assert counts2["pending_entries_rest_filled_shares"] == 3
    assert counts2["unverified"] == 1
    assert counts2["skipped_prior_timeouts"] == 0
    assert body2["complete"] is False
    note2 = body2["note"] or ""
    assert note2.count(clause) == 1
    assert note2.count(clause + _RETRY_CLAUSE + " (1 unconfirmed)") == 1
    assert _CLOSE_COVERED_R16 not in note2


@pytest.mark.asyncio
async def test_a_booked_rows_shares_past_a_close_the_verify_retried_are_reported(kill_log):
    """KR15-1 A2 — row 7 booked (ENTERED) at 4 while its entry 'ent-7' is listed partially_filled 4 of 10: tracked before the row's legs are read, with its booked 4 as what filled. The symbol's cancel of 'ent-7' lands but leaves it pending_cancel; close_position(AAA, 4) first raises a plain 500 (nothing freed); the read after it shows the entry canceled with 7 filled; the verify retry sends close_position(AAA, 4), which fills. NOT complete: pending_entries_rest_filled 1, shares 3, unverified 1, the note has "3 shares that an entry order filled beyond what the kill's close covered were not closed by the kill"; only 4 shares are sold. Before: the 3 shares were folded into the row (its close had failed) and the kill read complete with 3 shares held.

    P.101 review 17 — updated: the clause now reads "; 3 shares that an entry order filled beyond what was closed for its trade were not closed by the kill" (round 16: "... beyond what the kill's close covered ...", gone from the note) and the log's note "the entry filled more than was closed for its trade; the kill did not close those shares". The tracked booked row's entry is read once every row's close has gone out; the symbol's cancel of it landed this press, so the read is polled and no cancel by id follows (the one cancel is still the symbol's). The calls and counts are as before."""
    _book, broker, ks = _switch16(
        _entered(4), fail_closes=1, cancels=("pending",), after_close=(("canceled", 7),),
    )
    body, counts, _a = await _operator_press(ks)
    assert broker.cancels_sent() == [("cancel", "ent-7", "landed")]
    assert broker.close_attempts() == [("close_failed", "AAA", 4), ("close", "AAA", 4)]
    assert broker.filled_closes() == 4
    assert body["complete"] is False
    assert counts["pending_entries_rest_filled"] == 1
    assert counts["pending_entries_rest_filled_shares"] == 3
    assert counts["pending_entries_rest_working"] == 0
    assert counts["unverified"] == 1
    note = body["note"] or ""
    clause = _filled_clause(3)
    assert clause == (
        "; 3 shares that an entry order filled beyond what was closed for its "
        "trade were not closed by the kill"
    )
    assert note.count(clause) == 1
    assert note.index(_PLAIN_LEAD) < note.index(clause) < note.index("(1 unconfirmed)")
    assert _CLOSE_COVERED_R16 not in note
    logged = _logged(kill_log, "kill.entry_rest_filled_after_close")
    assert [(kw["filled"], kw["close_covered"], kw["filled_since"]) for kw in logged] == [(7, 4, 3)]
    assert logged[0]["note"] == _AFTER_CLOSE_NOTE


@pytest.mark.asyncio
async def test_a_booked_rows_entry_that_filled_on_before_the_book_did_is_reported_on_the_re_press(kill_log):
    """KR15-1 B — press 1: row 7 booked at 4, its entry partially_filled 4 of 10 and listed; every cancel of it fails and all three closes fail (the row's, and the verify's two retries): nothing sold, the rest tracked, not complete. Between the presses the entry fills to 10 before the book is updated (still 4). Press 2: the re-check's cancel is refused (ended) and its read shows 10 filled; the row loop closes the booked 4 (close_position(AAA, 4), filled) and reads the entry after it. The 6 shares past that close are reported, not sold: pending_entries_rest_filled 1, shares 6, unverified 1, NOT complete, the note says "6 shares that an entry order filled beyond what the kill's close covered were not closed by the kill". Before: the re-check folded the 6 into the row (its close had failed) and dropped them when the entry ended; the kill read complete with 6 shares held.

    P.101 review 17 — updated: on press 1 the tracked entry (listed, and no cancel of it landed) is read once the row's close has been tried and, still working, cancelled by its own id straight after that read (it fails too: kill.entry_cancel_by_id_err; round 16 only read it); it stays tracked. The re-press's clause now reads "; 6 shares that an entry order filled beyond what was closed for its trade were not closed by the kill" (round 16: "... beyond what the kill's close covered ...", gone from the note), followed by the retry clause "; this press re-attempted the flatten" alone (no close timed out; round 16 named timed-out closes on every re-press), and the log's note is "the entry filled more than was closed for its trade; the kill did not close those shares". The re-press's calls and counts are as before.

    P.101 review 19 — updated (the order of the calls; the counts, the note and the log are as round 18 pinned them): the closes go first and no entry is read before its cancel. Press 1, from the row's first close attempt: close_position(AAA, 4) fails and freeing the symbol's orders sends a cancel of 'ent-7' (fails); the post-close cancel pass then cancels 'ent-7' by its id (fails: one kill.entry_cancel_by_id_err), before the verify's two retry closes (each fails and frees the symbol again); the one plain read of the entry comes last, after the verify and its retry closes — close_failed, cancel, cancel, close_failed, cancel, close_failed, cancel, read. Round 18 read it first and cancelled it after that read, both before the retries (close_failed, cancel, read, cancel, close_failed, cancel, close_failed, cancel). The entry reads working and stays tracked. The re-press no longer re-checks it BEFORE its closes: close_position(AAA, 4) goes out first, then the cancel by its id (refused 422: the entry had filled and ended), the verify's read of that close ('close-1'), and one read of the entry (filled 10) — close, cancel, read close-1, read ent-7. Round 18: the re-check's cancel and read before the close, and a second read of the entry after it (cancel, read, close, read, read close-1)."""
    book, broker, ks = _switch16(_entered(4), fail_closes=3)
    first = await _engage(ks)
    assert broker.close_attempts() == [("close_failed", "AAA", 4)] * 3
    assert broker.close_calls == []
    assert first["pending_entries_rest_working"] == 1
    assert kill_result_incomplete(first) is True
    # P.101 review 19 — from the first close attempt: the cancel by its id
    # (after the freeing cancel) before the verify's retries, and the one
    # plain read of press 1 last, after every retry close.
    at = next(i for i, e in enumerate(broker.events) if e[0] == "close_failed")
    seq1 = [
        e for e in broker.events[at:]
        if e[0] in ("close", "close_failed")
        or (e[1] == "ent-7" and (e[0] == "cancel" or (e[0] == "read" and not e[2])))
    ]
    failed = ("close_failed", "AAA", 4)
    cancel_failed = ("cancel", "ent-7", "failed")
    assert seq1 == [
        failed, cancel_failed, cancel_failed,
        failed, cancel_failed,
        failed, cancel_failed,
        _READ,
    ]
    assert broker.entry_calls().count(_READ) == 1
    assert len(_logged(kill_log, "kill.entry_cancel_by_id_err")) == 1
    assert "id:7" in ks._entry_rest_working
    # The entry filled to 10; the book still says 4.
    broker.status, broker.filled = "filled", 10
    assert book.rows[7].qty == 4
    mark = len(broker.events)
    body, counts, _a = await _operator_press(ks)
    assert broker.close_calls == [("AAA", 4)]
    assert broker.filled_closes() == 4
    assert body["complete"] is False
    assert counts["pending_entries_rest_filled"] == 1
    assert counts["pending_entries_rest_filled_shares"] == 6
    assert counts["pending_entries_rest_working"] == 0
    assert counts["unverified"] == 1
    # P.101 review 19 — the close first, then the cancel by its id (refused:
    # ended), the verify's read of the close, and one read of the entry.
    assert [
        e for e in broker.events[mark:]
        if e[0] in ("close", "close_failed", "cancel") or (e[0] == "read" and not e[2])
    ] == [
        ("close", "AAA", 4), ("cancel", "ent-7", "refused"),
        ("read", "close-1", False), _READ,
    ]
    assert broker.entry_calls(mark) == [("cancel", "ent-7", "refused"), _READ]
    assert _reads_after_close(broker)[-1:] == [_READ]
    note = body["note"] or ""
    clause = _filled_clause(6)
    assert clause == (
        "; 6 shares that an entry order filled beyond what was closed for its "
        "trade were not closed by the kill"
    )
    assert note.count(clause) == 1
    assert note.index(_PLAIN_LEAD) < note.index(clause) < note.index(_RETRY_CLAUSE)
    assert counts["skipped_prior_timeouts"] == 0
    assert note.count(clause + _RETRY_CLAUSE + " (1 unconfirmed)") == 1
    assert _CLOSE_COVERED_R16 not in note
    assert _logged(kill_log, "kill.entry_rest_filled_row_unclosed") == []
    logged = _logged(kill_log, "kill.entry_rest_filled_after_close")
    assert [(kw["filled"], kw["close_covered"], kw["filled_since"]) for kw in logged] == [(10, 4, 6)]
    assert logged[0]["note"] == _AFTER_CLOSE_NOTE


# ─────────────── (2) KR15-2: a stale close row is not retried ───────────────


@pytest.mark.asyncio
async def test_a_re_press_retries_the_booked_qty_not_a_stale_pending_close_row(kill_log):
    """KR15-2 — press 1: row 7 PENDING_FILL settles 4 filled (its cancel landed but left it pending_cancel) and all three closes of 4 fail; the close row (qty 4) is kept for a re-press. Between the presses the stream books row 7 ENTERED at 7 and the entry ends canceled at 7. Press 2 closes the booked 7 (close_position(AAA, 7) accepted, still working): not complete, nothing reported as filled beyond the close. Between presses 2 and 3 that close is canceled unfilled. Press 3 verifies it and retries close_position(AAA, 7) — the booked qty, not the stale 4 — which fills: complete, unverified 0, the 7 shares sold. Before: press 2 kept the stale close row and press 3 retried close_position(AAA, 4): complete with 3 shares held."""
    book, broker, ks = _switch16(_pending(), fail_closes=3, cancels=("pending",))
    first = await _engage(ks)
    assert broker.close_attempts() == [("close_failed", "AAA", 4)] * 3
    assert kill_result_incomplete(first) is True
    # The stream books the row at 7; the entry ended at 7.
    book.rows[7].sm_state = "ENTERED"
    book.rows[7].qty = 7
    broker.status, broker.filled = "canceled", 7
    broker.close_status = "accepted"
    body2, c2, _a = await _operator_press(ks)
    assert broker.close_calls == [("AAA", 7)]
    assert body2["complete"] is False
    assert c2["pending_entries_rest_filled"] == 0
    assert c2["unverified"] == 1
    # The close of 7 is canceled unfilled.
    for oid in list(broker._closes):
        broker.close_states[oid] = "canceled"
    broker.close_status = "filled"
    body3, c3, _a = await _operator_press(ks)
    assert broker.close_calls == [("AAA", 7), ("AAA", 7)]
    assert broker.filled_closes() == 7
    assert c3["retries"] == 1
    assert c3["pending_entries_rest_filled"] == 0
    assert c3["unverified"] == 0
    assert body3["complete"] is True
    assert body3["note"] is None


# ─────────────── (3) KR15-4: a re-press retry that closed the shares ───────────────


@pytest.mark.asyncio
async def test_a_re_press_retry_at_the_new_booked_qty_clears_the_shares_it_closed(kill_log):
    """KR15-4 — press 1: row 7 booked at 4, its entry listed partially_filled 4 of 10; the symbol's cancel lands but leaves it pending_cancel; close_position(AAA, 4) is accepted and stays working; the read after it shows the entry canceled with 7 filled: pending_entries_rest_filled 1, shares 3 (not complete). Between the presses the stream books row 7 at 7 and the first close ends canceled unfilled. Press 2's verify retries the row's close at the booked 7 (close_position(AAA, 7), filled): the 3 shares are covered by that close, so nothing is reported as not closed — complete, pending_entries_rest_filled 0, unverified 0, no rest-filled clause. Before: the shares recorded on press 1 stayed after the retry closed them: not complete, "3 shares ... were not closed by the kill"."""
    book, broker, ks = _switch16(
        _entered(4), cancels=("pending",), after_close=(("canceled", 7),),
        close_status="accepted",
    )
    first = await _engage(ks)
    assert broker.close_calls == [("AAA", 4)]
    assert first["pending_entries_rest_filled"] == 1
    assert first["pending_entries_rest_filled_shares"] == 3
    assert kill_result_incomplete(first) is True
    book.rows[7].qty = 7
    for oid in list(broker._closes):
        broker.close_states[oid] = "canceled"
    broker.close_status = "filled"
    body, counts, _a = await _operator_press(ks)
    assert broker.close_calls == [("AAA", 4), ("AAA", 7)]
    assert broker.filled_closes() == 7
    assert counts["retries"] == 1
    assert counts["pending_entries_rest_filled"] == 0
    assert counts["pending_entries_rest_filled_shares"] == 0
    assert counts["unverified"] == 0
    assert body["complete"] is True
    assert body["note"] is None


# ─────────────── (4) KR15-3: a partly filled entry of no open row ───────────────


@pytest.mark.asyncio
async def test_a_partly_filled_entry_of_no_open_row_is_left_working_and_counted(kill_log):
    """KR15-3 / R15-PINS-1 — row 7 settles cleanly (its cancel lands, the filled 4 are closed). The open-order snapshot also lists 'orph-9', this install's entry on CCC with no open row, partially_filled 2 of 5. It is left working (no cancel: part of it is a position) but counted: residual_entries_partially_filled 1, unverified 1, NOT complete (unverified_entries_only 0: what it filled is a position no trade holds), and the note says "a partly filled entry order of this install with no open trade was left working: its rest may still fill, and what it filled is held by no trade (check your broker's positions and open orders)" after the plain lead; kill.residual_entry_partially_filled_left says counted. Before: round 15 dropped the count and the kill read complete.

    P.101 review 19 — updated (the wording only; the calls and counts are as before): the clause reads "; a partly filled entry order of this install with no open trade may still be working: its rest may still fill, and what it filled is held by no trade (check your broker's positions and open orders)" (round 18: "... was left working: ..."); "left working" appears nowhere in the note."""
    _book, broker, ks = _switch16(
        _pending(), cancels=("lands",), extra_open=(_orphan("partially_filled", 2),),
    )
    body, counts, actions = await _operator_press(ks)
    assert broker.close_calls == [("AAA", 4)]
    assert _order_events(broker, "orph-9") == []
    assert body["complete"] is False
    assert counts["residual_entries_partially_filled"] == 1
    assert counts["residual_entries_uncancelled"] == 0
    assert counts["unverified"] == 1
    assert counts["unverified_entries_only"] == 0
    note = body["note"] or ""
    assert note.count(_partial_clause(1)) == 1
    assert note.index(_PLAIN_LEAD) < note.index(_partial_clause(1)) < note.index("(1 unconfirmed)")
    assert _PARTIAL_R18 not in note
    assert _REST_CLAUSE not in note
    assert "KILL_SWITCH_INCOMPLETE" in actions
    left = _logged(kill_log, "kill.residual_entry_partially_filled_left")
    assert [(kw["order"], kw["counted"]) for kw in left] == [("orph-9", True)]


def _own_rows_entry(kill_log):
    """Row 7 booked at 4; its own entry 'ent-7' is listed partially_filled
    4 of 10 and every cancel of it fails."""
    return _switch16(_entered(4)), None


def _tracked_row_left_the_book(kill_log):
    """Row 7 PENDING_FILL 4 of 10, every cancel fails: press 1 closes the 4
    and tracks the rest; then the row is CLOSED in the book (it left the
    open rows) while 'ent-7' is still listed partially_filled."""
    book, broker, ks = _switch16(_pending())

    async def _before():
        first = await _engage(ks)
        assert broker.close_calls == [("AAA", 4)]
        assert first["pending_entries_rest_working"] == 1
        book.rows[7].status = "CLOSED"

    return (book, broker, ks), _before


def _untracked_symbol(kill_log):
    """Row 7 settles cleanly; 'orph-9' (CCC, partially_filled 2 of 5) is
    listed, and the executor holds an untracked-order record on CCC."""
    book, broker, ks = _switch16(
        _pending(), cancels=("lands",), extra_open=(_orphan("partially_filled", 2),),
    )
    ks.executor._untracked_orders["unt-1"] = {
        "symbol": "CCC", "notional": 250.0, "at": time.time(),
    }
    return (book, broker, ks), None


_NOT_RESIDUAL = {
    "an_own_rows_entry": (_own_rows_entry, "ent-7", 1),
    "the_entry_of_a_tracked_row_that_left_the_book": (_tracked_row_left_the_book, "ent-7", 1),
    "on_a_symbol_with_an_untracked_order_record": (_untracked_symbol, "orph-9", 1),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_NOT_RESIDUAL))
async def test_a_partly_filled_entry_counted_elsewhere_is_not_a_residual_one(kill_log, case):
    """KR15-3 control — a partly filled entry order of this install that the residual sweep sees but that is reported another way is not counted as residual_entries_partially_filled: {an own row's entry (row 7 booked at 4, its cancel failing: reported per row as a working rest); the entry of row 7 that an earlier press tracked and that has since left the book (reported per row as a working rest); 'orph-9' on CCC, where the executor holds an untracked-order record (counted by symbol)}. It is left working (never cancelled by the sweep) and unverified is 1, the one item that reports it. (Round 15 counted none of these either.)

    P.101 review 19 — still a control: no partly-filled clause in either wording (round 19's "may still be working", round 18's "was left working")."""
    setup, oid, unverified = _NOT_RESIDUAL[case]
    (_book, broker, ks), before = setup(kill_log)
    if before is not None:
        await before()
    kill_log.records.clear()
    body, counts, _a = await _operator_press(ks)
    assert counts.get("residual_entries_partially_filled", 0) == 0
    assert counts.get("residual_entries_uncancelled", 0) == 0
    assert counts["unverified"] == unverified
    assert body["complete"] is False
    assert _partial_clause(1) not in (body["note"] or "")
    assert _PARTIAL_R18 not in (body["note"] or "")
    # The sweep reached it and left it working.
    left = [kw for kw in _logged(kill_log, "kill.residual_entry_partially_filled_left")
            if kw["order"] == oid]
    assert len(left) == 1
    if oid == "orph-9":
        assert _order_events(broker, "orph-9") == []


# ─────────────── (5) KR15-5: a tracked entry the sweep also sees ───────────────


@pytest.mark.asyncio
async def test_a_tracked_entry_whose_row_left_the_book_is_counted_once(kill_log):
    """KR15-5 — press 1: row 7 PENDING_FILL 4 of 10; its cancel lands but leaves it pending_cancel; the 4 are closed and the rest is tracked. Between the presses the row is CLOSED in the book and every later cancel of 'ent-7' times out; the open-order snapshot lists it (pending_cancel). Press 2: the re-check's cancel times out and its read still shows pending_cancel (still tracked); the residual sweep's cancel of 'ent-7' times out too, but the entry is reported per row, so it is not counted again: unverified 1 (not 2), residual_entries_uncancelled 0, pending_entries_rest_working 1, cancel_timeouts 2, unverified_entries_only 1 (the note leads with "not every entry order of this install was confirmed ended (no position close is unconfirmed)"), and the note has the rest clause but not the unfilled-entry clause. Before: the sweep counted it as an unfilled entry it could not cancel (unverified 2, "an unfilled entry order of this install could not be cancelled")."""
    book, broker, ks = _switch16(_pending(), cancels=("pending",))
    first = await _engage(ks)
    assert broker.close_calls == [("AAA", 4)]
    assert first["pending_entries_rest_working"] == 1
    book.rows[7].status = "CLOSED"
    broker.residual["ent-7"] = "timeout"
    broker.extra_open = [SimpleNamespace(
        id="ent-7", symbol="AAA", client_order_id=f"{_PREFIX}7", side="buy",
        status="pending_cancel", qty=10, filled_qty=4, filled_avg_price=100.0, legs=[],
    )]
    mark = len(broker.events)
    body, counts, _a = await _operator_press(ks)
    assert [e for e in broker.events[mark:] if e[0] == "cancel"] == [
        ("cancel", "ent-7", "timed_out"), ("cancel", "ent-7", "timed_out"),
    ]
    assert broker.close_calls == [("AAA", 4)]
    assert counts["unverified"] == 1
    assert counts["residual_entries_uncancelled"] == 0
    assert counts["pending_entries_rest_working"] == 1
    assert counts["cancel_timeouts"] == 2
    assert counts["unverified_entries_only"] == 1
    assert body["complete"] is False
    note = body["note"] or ""
    assert note.startswith(
        "The kill is engaged and the engine is paused, but " + _ENTRIES_ONLY_LEAD
    )
    assert note.count(_REST_CLAUSE) == 1
    assert _UNCANCELLED_CLAUSE not in note
    assert "(1 unconfirmed)" in note


# ─────────────── (6) KR15-6: a residual cancel refused as ended is read ───────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("refusal", ["reject", "missing"])
async def test_a_residual_entry_that_filled_before_its_cancel_is_counted(kill_log, refusal):
    """KR15-6 — row 7 settles cleanly. The snapshot lists 'orph-9', this install's unfilled ('new') entry on CCC with no open row; it fills 5 before the sweep's cancel, which is refused {422 not cancelable; 404 not found}. The kill reads it (filled 5): a position no trade holds, which the kill did not close — residual_entries_filled_unowned 1, unverified 1, NOT complete (unverified_entries_only 0), kill.residual_entry_filled_unowned (order orph-9, CCC, filled_qty 5), and the note says "an entry order of this install filled before the kill could cancel it and has no open trade, so the kill did not close it (check your broker's positions)" after the plain lead. Nothing is sold for it. Before: a 404/422 was taken as an order that ended with nothing to report, and the kill read complete with 5 shares held."""
    _book, broker, ks = _switch16(
        _pending(), cancels=("lands",), extra_open=(_orphan(),),
        residual={"orph-9": refusal}, order_reads={"orph-9": ("filled", 5)},
    )
    body, counts, actions = await _operator_press(ks)
    assert body["complete"] is False
    assert _order_events(broker, "orph-9") == [
        ("cancel", "orph-9", "refused"), ("read", "orph-9", False),
    ]
    assert broker.close_calls == [("AAA", 4)]
    assert counts["residual_entries_filled_unowned"] == 1
    assert counts["residual_entries_uncancelled"] == 0
    assert counts["unverified"] == 1
    assert counts["unverified_entries_only"] == 0
    note = body["note"] or ""
    assert note.count(_unowned_clause(1)) == 1
    assert note.index(_PLAIN_LEAD) < note.index(_unowned_clause(1)) < note.index("(1 unconfirmed)")
    assert "KILL_SWITCH_INCOMPLETE" in actions
    logged = _logged(kill_log, "kill.residual_entry_filled_unowned")
    assert [(kw["order"], kw["symbol"], kw["filled_qty"]) for kw in logged] == [("orph-9", "CCC", 5)]


# P.101 review 17 — what the read of 'orph-9' after its 422 refusal answers
# -> (read step, residual_entries_uncancelled, residual_entries_unread,
# unverified_entries_only, the lead, the clause, and — P.101 review 18 —
# the (state, verdict, filled_qty) kill.residual_entry_read logs for it)
_REFUSED_UNCONFIRMED = {
    "unreadable": (
        "fail", 0, 1, 0, _PLAIN_LEAD, _RESIDUAL_UNREAD_CLAUSE,
        ("unknown", "unread", None),
    ),
    "still_working": (
        ("new", 0), 1, 0, 1, _ENTRIES_ONLY_LEAD, _UNCANCELLED_CLAUSE,
        ("working", "working", 0),
    ),
}
# Round 17's events for such a read (with the refusal's error), gone in
# round 18.
_REFUSED_EVENTS_R17 = (
    "kill.residual_cancel_refused_unread",
    "kill.residual_cancel_refused_unconfirmed",
)


@pytest.mark.asyncio
@pytest.mark.parametrize("read", list(_REFUSED_UNCONFIRMED))
async def test_a_residual_entry_refused_as_ended_that_cannot_be_confirmed_is_counted(kill_log, read):
    """KR15-6 — as above, but after the 422 refusal the read of 'orph-9' {fails (503); shows it still working ('new', 0 filled)}: it may still fill, so it counts as an entry the sweep could not cancel — residual_entries_uncancelled 1, residual_entries_filled_unowned 0, unverified 1, unverified_entries_only 1, NOT complete; kill.residual_cancel_refused_unconfirmed is logged; the note leads with "not every entry order of this install was confirmed ended (no position close is unconfirmed)" and has the unfilled-entry clause. Before: the 422 was taken as ended and the kill read complete.

    P.101 review 17 — updated and renamed (was test_a_residual_entry_refused_as_ended_that_cannot_be_confirmed_is_uncancelled): {unreadable: an order that cannot be read may have FILLED (a position no trade holds) as well as still work, so it is now residual_entries_unread 1 (residual_entries_uncancelled 0), in unverified but not in unverified_entries_only (0): the note keeps the plain lead "the broker did not confirm every position closed" and says "; an entry order of this install with no open trade could not be read after the kill tried to cancel it: it may have filled (a position no trade holds) or may still fill (check your broker's positions and open orders)", and kill.residual_cancel_refused_unread is logged with the refusal's error (not kill.residual_cancel_refused_unconfirmed); still_working: as round 16 pinned it, but the unfilled-entry clause reads "; an unfilled entry order of this install was not confirmed cancelled and may still fill (check the open orders at your broker)" (round 16: "... could not be cancelled ...")}. Only the one clause is in the note; unverified 1, NOT complete in both.

    P.101 review 18 — updated: the residual orders are read after every cancel has gone out, and each read logs kill.residual_entry_read (order orph-9, symbol CCC, how 'refused', state {'unknown'; 'working'}, verdict {'unread'; 'working'}, filled_qty {None; 0}) — once; kill.residual_cancel_refused_unread / kill.residual_cancel_refused_unconfirmed (with the refusal's error) are no longer logged, nor is kill.residual_entry_filled_unowned. {unreadable: the clause now reads "; an entry order of this install with no open trade was not confirmed cancelled and could not be read: it may have filled (a position no trade holds) or may still fill (check your broker's positions and open orders)" (round 17: "... could not be read after the kill tried to cancel it: ..."), since round 18 also reads orders whose cancel failed, timed out or never went out; still_working: the counts, lead and clause are as round 17 pinned them}. The broker events for 'orph-9' are unchanged (the refused cancel, then one plain read)."""
    step, uncancelled, unread, entries_only, lead, clause, read_as = (
        _REFUSED_UNCONFIRMED[read]
    )
    _book, broker, ks = _switch16(
        _pending(), cancels=("lands",), extra_open=(_orphan(),),
        residual={"orph-9": "reject"}, order_reads={"orph-9": step},
    )
    body, counts, _a = await _operator_press(ks)
    assert body["complete"] is False
    assert _order_events(broker, "orph-9") == [
        ("cancel", "orph-9", "refused"), ("read", "orph-9", False),
    ]
    assert counts["residual_entries_uncancelled"] == uncancelled
    assert counts["residual_entries_filled_unowned"] == 0
    assert counts["unverified"] == 1
    assert counts["unverified_entries_only"] == entries_only
    note = body["note"] or ""
    assert note.startswith("The kill is engaged and the engine is paused, but " + lead)
    assert note.count(clause) == 1
    assert note.index(clause) < note.index("(1 unconfirmed)")
    assert [c for c in (_UNCANCELLED_CLAUSE, _RESIDUAL_UNREAD_CLAUSE, _unowned_clause(1))
            if c in note] == [clause]
    assert _UNCANCELLED_R16 not in note
    assert _RESIDUAL_UNREAD_R17 not in note
    logged = _logged(kill_log, "kill.residual_entry_read")
    assert [
        (kw["order"], kw["symbol"], kw["how"], kw["state"], kw["verdict"], kw["filled_qty"])
        for kw in logged
    ] == [("orph-9", "CCC", "refused", *read_as)]
    for event in _REFUSED_EVENTS_R17:
        assert event not in kill_log.events
    assert "kill.residual_entry_filled_unowned" not in kill_log.events
    assert counts["residual_entries_unread"] == unread


@pytest.mark.asyncio
async def test_a_residual_entry_refused_as_ended_with_nothing_filled_is_not_counted(kill_log):
    """KR15-6 control — the sweep's cancel of the unfilled 'orph-9' is refused 422 and the order reads canceled with 0 filled: nothing can fill and nothing is held, so it is not counted (no filled-unowned or uncancelled count), unverified 0, complete, no note."""
    _book, broker, ks = _switch16(
        _pending(), cancels=("lands",), extra_open=(_orphan(),),
        residual={"orph-9": "reject"}, order_reads={"orph-9": ("canceled", 0)},
    )
    body, counts, _a = await _operator_press(ks)
    assert _order_events(broker, "orph-9")[0] == ("cancel", "orph-9", "refused")
    assert counts.get("residual_entries_filled_unowned", 0) == 0
    assert counts.get("residual_entries_uncancelled", 0) == 0
    assert counts["unverified"] == 0
    assert body["complete"] is True
    assert body["note"] is None


# ─────────────── (7) CLAIM-3: the open-order list could not be read ───────────────


@pytest.mark.asyncio
async def test_an_open_order_list_that_stays_unreadable_is_counted(kill_log):
    """CLAIM-3 — row 7 booked at 10 (its entry filled 10 of 10). The open-order list fails at the start of the flatten and again at the second read before the residual sweep (the breaker is closed and the sweep is within its grace), so the sweep cannot run: an entry order of this install may still be working. The position itself is closed (close_position(AAA, 10), filled). open_orders_unread 1, unverified 1, unverified_entries_only 1, NOT complete; the note leads with "not every entry order of this install was confirmed ended (no position close is unconfirmed)" and says "the open-order list could not be read, so an entry order of this install may still be working (check the open orders at your broker)". Before: the kill read complete."""
    _book, broker, ks = _switch16(
        _entered(10), status="filled", filled=10, open_list_fails=5,
    )
    body, counts, actions = await _operator_press(ks)
    assert body["complete"] is False
    assert [e for e in broker.events if e[0] == "list" and e[1] == "open"] == [
        ("list", "open", "failed"), ("list", "open", "failed"),
    ]
    assert broker.close_calls == [("AAA", 10)]
    assert counts["open_orders_unread"] == 1
    assert counts["unverified"] == 1
    assert counts["unverified_entries_only"] == 1
    assert counts["pending_entries_rest_working"] == 0
    note = body["note"] or ""
    assert note.startswith(
        "The kill is engaged and the engine is paused, but " + _ENTRIES_ONLY_LEAD
    )
    assert note.count(_UNREAD_CLAUSE) == 1
    assert note.index(_UNREAD_CLAUSE) < note.index("(1 unconfirmed)") < note.index(_CHECK_POSITIONS)
    assert "KILL_SWITCH_INCOMPLETE" in actions


@pytest.mark.asyncio
async def test_a_second_read_of_the_open_orders_runs_the_residual_sweep(kill_log):
    """CLAIM-3 — the open-order list fails once, at the start of the flatten (row 7 booked at 10, entry filled). With the breaker closed, the list is read again before the residual sweep and succeeds: it lists 'orph-9', this install's unfilled entry on CCC with no open row, and the sweep cancels it (residual_entries_canceled 1). open_orders_unread 0, unverified 0, complete, no note. Before: the sweep never ran (no second read), so 'orph-9' was left working.

    P.101 review 17 — updated: an accepted cancel is not an ended order (it can sit in pending_cancel and fill, or have filled before the cancel), so the sweep now reads 'orph-9' after its cancel lands: ("read", "orph-9", False) follows ("cancel", "orph-9", "landed"). The harness answers that read as the broker would, canceled with nothing filled (round 16 left it to the catch-all answer meant for the kill's own closes, "filled"), so nothing is counted (residual_entries_filled_unowned, residual_entries_uncancelled and residual_entries_unread 0; no kill.residual_entry_after_cancel) and the verdict is as round 16 pinned it. Round 16 took the landed cancel as the end of the order and did not read it."""
    _book, broker, ks = _switch16(
        _entered(10), status="filled", filled=10, open_list_fails=1,
        extra_open=(_orphan(),), order_reads={"orph-9": ("canceled", 0)},
    )
    body, counts, _a = await _operator_press(ks)
    opens = [e for e in broker.events if e[0] == "list" and e[1] == "open"]
    assert opens == [("list", "open", "failed"), ("list", "open")]
    assert _order_events(broker, "orph-9") == [
        ("cancel", "orph-9", "landed"), ("read", "orph-9", False),
    ]
    assert broker.close_calls == [("AAA", 10)]
    assert counts["residual_entries_canceled"] == 1
    assert counts["residual_entries_filled_unowned"] == 0
    assert counts["residual_entries_uncancelled"] == 0
    assert counts["residual_entries_unread"] == 0
    assert "kill.residual_entry_after_cancel" not in kill_log.events
    assert counts["open_orders_unread"] == 0
    assert counts["unverified"] == 0
    assert body["complete"] is True
    assert body["note"] is None


@pytest.mark.asyncio
async def test_no_second_read_of_the_open_orders_while_the_breaker_is_open(kill_log):
    """CLAIM-3 — the open-order list fails at the start, and the broker's circuit breaker opens after row 7's close (the close went out and fills): the list is not read again while the breaker is open, so 'orph-9' (which it would have listed) is not cancelled and the flatten is not confirmed: open_orders_unread 1, unverified 1, NOT complete, the note has the open-order clause. Before: the kill read complete."""
    _book, broker, ks = _switch16(
        _entered(10), status="filled", filled=10, open_list_fails=1,
        extra_open=(_orphan(),), breaker_after_close=True,
    )
    body, counts, _a = await _operator_press(ks)
    assert body["complete"] is False
    assert [e for e in broker.events if e[0] == "list" and e[1] == "open"] == [
        ("list", "open", "failed"),
    ]
    assert _order_events(broker, "orph-9") == []
    assert broker.close_calls == [("AAA", 10)]
    assert counts["open_orders_unread"] == 1
    assert counts["unverified"] == 1
    assert counts["breaker_open"] is False
    assert (body["note"] or "").count(_UNREAD_CLAUSE) == 1


# ─────────────── (8) CLAIM-4: a booked row whose legs cannot be read ───────────────


# how the cancel of 'ent-7' by its id ends -> (broker kw, cancel event,
# plain reads after it, still working)
_LEGS_UNREAD = {
    "cancel_fails": ({"cancels": ("fail",)}, ("cancel", "ent-7", "failed"), 1, True),
    "cancel_leaves_pending_cancel": (
        {"cancels": ("pending",)}, ("cancel", "ent-7", "landed"), 3, True,
    ),
    "cancel_lands": ({"cancels": ("lands",)}, ("cancel", "ent-7", "landed"), 1, False),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_LEGS_UNREAD))
async def test_a_booked_rows_working_entry_is_cancelled_by_its_id_when_its_legs_cannot_be_read(kill_log, case):
    """CLAIM-4 — row 7 booked (ENTERED) at 4; its entry 'ent-7' is listed partially_filled 4 of 10, and the read of the row's legs fails. No close is sent and no leg is cancelled (legs_unsettled 1), but the entry is cancelled by its own id and read: the cancel {fails, and one read shows it still working; lands but leaves it pending_cancel, and KILL_REST_CONFIRM_READS reads show it still working; lands and the read shows it canceled}. {Working: tracked, pending_entries_rest_working 1, and the note has the rest clause; ended: nothing tracked.} The row is unverified once: unverified 1. Before: the booked entry was decided on only after the close, so this skip never cancelled or read it (no cancel of 'ent-7', pending_entries_rest_working 0) and it was left working."""
    kw, cancel_event, reads, working = _LEGS_UNREAD[case]
    _book, broker, ks = _switch16(_entered(4), nested_fails=True, **kw)
    body, counts, _a = await _operator_press(ks)
    assert "kill.legs_unreadable_nothing_cancelled" in kill_log.events
    assert broker.close_calls == []
    assert broker.close_attempts() == []
    assert broker.entry_calls() == [cancel_event, *([_READ] * reads)]
    assert counts["legs_unsettled"] == 1
    assert counts["pending_entries_rest_working"] == (1 if working else 0)
    assert counts["pending_entries_rest_filled"] == 0
    assert counts["residual_entries_partially_filled"] == 0
    assert counts["unverified"] == 1
    assert body["complete"] is False
    note = body["note"] or ""
    assert (note.count(_REST_CLAUSE) == 1) is working
    assert _NOT_CLOSED not in note
    assert ("id:7" in ks._entry_rest_working) is working


# ─────────────── (9) lag: a booked entry not in the snapshot ───────────────


@pytest.mark.asyncio
async def test_a_booked_rows_entry_not_in_the_snapshot_is_read_after_the_close(kill_log):
    """Lag — row 7 booked at 4, but its entry 'ent-7' (6 ordered) went on filling after the row was booked (a missed fill event) and had ended filled 6 before the kill, so the open-order snapshot does not list it. close_position(AAA, 4) is sent and fills; the entry is read once after it (no cancel) and shows 6 filled: the 2 shares past the close are reported, not sold — pending_entries_rest_filled 1, shares 2, unverified 1, NOT complete, the note says "2 shares that an entry order filled beyond what the kill's close covered were not closed by the kill"; kill.entry_rest_filled_after_close logs filled 6, close_covered 4. Before: an entry not listed in the snapshot was never read and the kill read complete with 2 shares held.

    P.101 review 17 — updated: the clause now reads "; 2 shares that an entry order filled beyond what was closed for its trade were not closed by the kill" (round 16: "... beyond what the kill's close covered ...", gone from the note) and the log's note "the entry filled more than was closed for its trade; the kill did not close those shares". The entry is read once every row's close has gone out (one row: the same place); it was not listed (not tracked), so no cancel by id follows, and the read succeeded (entry_fills_unread 0). The calls and counts are as before."""
    _book, broker, ks = _switch16(_entered(4), status="filled", filled=6, ordered=6)
    body, counts, _a = await _operator_press(ks)
    assert broker.close_calls == [("AAA", 4)]
    assert body["complete"] is False
    assert broker.entry_calls() == [_READ]
    assert _reads_after_close(broker) == [_READ]
    assert counts["pending_entries_rest_filled"] == 1
    assert counts["pending_entries_rest_filled_shares"] == 2
    assert counts["pending_entries_rest_working"] == 0
    assert counts["unverified"] == 1
    note = body["note"] or ""
    clause = _filled_clause(2)
    assert clause == (
        "; 2 shares that an entry order filled beyond what was closed for its "
        "trade were not closed by the kill"
    )
    assert note.count(clause) == 1
    assert note.index(_PLAIN_LEAD) < note.index(clause) < note.index("(1 unconfirmed)")
    assert _CLOSE_COVERED_R16 not in note
    logged = _logged(kill_log, "kill.entry_rest_filled_after_close")
    assert [(kw["order"], kw["filled"], kw["close_covered"], kw["filled_since"]) for kw in logged] == [
        ("ent-7", 6, 4, 2),
    ]
    assert logged[0]["note"] == _AFTER_CLOSE_NOTE
    assert counts["entry_fills_unread"] == 0


@pytest.mark.asyncio
async def test_a_booked_rows_entry_that_filled_the_booked_qty_is_complete(kill_log):
    """Lag control — row 7 booked at 4; its entry filled 4 of 4 (not listed). close_position(AAA, 4) fills; nothing filled past the close: complete, pending_entries_rest_filled 0, unverified 0, no note."""
    _book, broker, ks = _switch16(_entered(4), status="filled", filled=4, ordered=4)
    body, counts, _a = await _operator_press(ks)
    assert broker.close_calls == [("AAA", 4)]
    assert broker.cancels_sent() == []
    assert counts["pending_entries_rest_filled"] == 0
    assert counts["unverified"] == 0
    assert body["complete"] is True
    assert body["note"] is None


# ─────────────── (10) control.py: the kill note ───────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("extra", "clause"),
    [
        ({"pending_entries_rest_filled": 1, "pending_entries_rest_filled_shares": 3}, _filled_clause(3)),
        ({"pending_entries_rest_filled": 1, "pending_entries_rest_filled_shares": 1}, _filled_clause(1)),
        ({"pending_entries_rest_filled": 2, "pending_entries_rest_filled_shares": 5}, _filled_clause(5, rows=2)),
        ({"pending_entries_rest_filled_shares": 2}, _filled_clause(2)),
        ({"pending_entries_rest_filled": 1}, _filled_generic()),
        ({"pending_entries_rest_filled": 2, "pending_entries_rest_filled_shares": 0}, _filled_generic(rows=2)),
        ({"pending_entries_rest_filled": 2, "pending_entries_rest_filled_shares": "n/a"}, _filled_generic(rows=2)),
    ],
    ids=[
        "one_entry_plural", "one_entry_singular", "two_entries",
        "shares_only", "one_entry_no_shares", "two_entries_no_shares",
        "two_entries_unreadable_shares",
    ],
)
async def test_the_rest_filled_clause_says_beyond_what_was_closed_for_the_trade(extra, clause):
    """control.py (_rest_filled_clause) — "; N share(s) that an entry order filled beyond what the kill's close covered was/were not closed by the kill"; with more than one entry (pending_entries_rest_filled R > 1) "; N shares that R entry orders filled beyond what the kill's closes covered were not closed by the kill"; with no usable share count "; an entry order filled more shares than the kill's close covered, and the kill did not close them" ("entry orders ... the kill's closes" for more than one). Exactly once, after the lead and before the unconfirmed count; round 15's "after the kill settled" appears nowhere. Before: "... filled after the kill settled it/them ...".

    P.101 review 17 — updated and renamed (was test_the_rest_filled_clause_says_beyond_what_the_kills_close_covered): the shares are measured against what was closed for the trade (its own legs, or another path, may have closed it, and then the kill sent no close). The clause reads "; N share(s) that an entry order filled beyond what was closed for its trade was/were not closed by the kill"; with R > 1 entries "; N share(s) that R entry orders filled beyond what was closed for their trades was/were not closed by the kill" (share and verb agree with N; round 16 wrote "shares ... were" whenever R > 1); with no usable share count "; an entry order filled more shares than were closed for its trade, and the kill did not close them" / "; entry orders filled more shares than were closed for their trades, and the kill did not close them". Round 16's "the kill's close(s) covered" appears nowhere. The cases are unchanged; the forms are spelled out below."""
    counts = _counts(pending_entries_breaker_refused=0, pending_entries_unverified=0, **extra)
    body = await kill_endpoint(_request(kill_switch=_CountsSwitch(counts)))
    note = body["note"] or ""
    assert note.count(clause) == 1
    assert note.index(_PLAIN_LEAD) < note.index(clause) < note.index("(1 unconfirmed)")
    assert note.index("(1 unconfirmed)") < note.index(_CHECK_POSITIONS)
    assert _SETTLED_R15 not in note
    assert _CLOSE_COVERED_R16 not in note
    forms = [
        _filled_generic(1), _filled_generic(2),
        *(_filled_clause(n, 1) for n in (1, 2, 3, 5)),
        *(_filled_clause(n, r) for n in (1, 2, 3, 5) for r in (2, 3)),
    ]
    assert [f for f in forms if f in note] == [clause]
    assert body["complete"] is False
    # P.101 review 17 — the forms, spelled out.
    assert _filled_clause(3) == (
        "; 3 shares that an entry order filled beyond what was closed for its "
        "trade were not closed by the kill"
    )
    assert _filled_clause(1) == (
        "; 1 share that an entry order filled beyond what was closed for its "
        "trade was not closed by the kill"
    )
    assert _filled_clause(5, rows=2) == (
        "; 5 shares that 2 entry orders filled beyond what was closed for "
        "their trades were not closed by the kill"
    )
    assert _filled_generic() == (
        "; an entry order filled more shares than were closed for its trade, "
        "and the kill did not close them"
    )
    assert _filled_generic(2) == (
        "; entry orders filled more shares than were closed for their trades, "
        "and the kill did not close them"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("extra", "clause"),
    [
        ({"residual_entries_partially_filled": 1}, _partial_clause(1)),
        ({"residual_entries_partially_filled": 2}, _partial_clause(2)),
        ({"residual_entries_filled_unowned": 1}, _unowned_clause(1)),
        ({"residual_entries_filled_unowned": 3}, _unowned_clause(3)),
        ({"open_orders_unread": 1}, _UNREAD_CLAUSE),
    ],
    ids=["partly_filled_one", "partly_filled_two", "filled_unowned_one",
         "filled_unowned_three", "open_orders_unread"],
)
async def test_the_kill_note_names_entries_of_no_open_trade(extra, clause):
    """control.py (_residual_clauses) — {residual_entries_partially_filled 1: "; a partly filled entry order of this install with no open trade was left working: its rest may still fill, and what it filled is held by no trade (check your broker's positions and open orders)"; 2: "; 2 partly filled entry orders ... were left working: their rest may still fill, and what they filled ..."; residual_entries_filled_unowned 1: "; an entry order of this install filled before the kill could cancel it and has no open trade, so the kill did not close it (check your broker's positions)"; 3: "; 3 entry orders ... filled before the kill could cancel them and have no open trade, so the kill did not close them ..."; open_orders_unread: "; the open-order list could not be read, so an entry order of this install may still be working (check the open orders at your broker)"} — exactly once, after the lead and before the unconfirmed count, and no other of these clauses. Before: no such clause.

    P.101 review 19 — updated (partly_filled_one, partly_filled_two; the other three cases are unchanged and pass on the pre-round-19 code too): residual_entries_partially_filled {1: "; a partly filled entry order of this install with no open trade may still be working: its rest may still fill, and what it filled is held by no trade (check your broker's positions and open orders)"; 2: "; 2 partly filled entry orders of this install with no open trade may still be working: their rest may still fill, and what they filled is held by no trade (...)"} (round 18: "... was/were left working: ..."); "left working" appears in no note."""
    counts = _counts(pending_entries_breaker_refused=0, pending_entries_unverified=0, **extra)
    body = await kill_endpoint(_request(kill_switch=_CountsSwitch(counts)))
    note = body["note"] or ""
    assert note.count(clause) == 1
    assert note.index(_PLAIN_LEAD) < note.index(clause) < note.index("(1 unconfirmed)")
    forms = [_partial_clause(1), _partial_clause(2), _unowned_clause(1),
             _unowned_clause(3), _UNREAD_CLAUSE]
    assert [f for f in forms if f in note] == [clause]
    assert _PARTIAL_R18 not in note
    assert _UNCANCELLED_CLAUSE not in note
    assert _REST_CLAUSE not in note
    assert body["complete"] is False


@pytest.mark.asyncio
async def test_the_kill_note_keeps_its_clause_order_with_every_entry_clause_of_round_16():
    """control.py — every entry clause set on a re-press: the lead, the breaker-refused entry clause, the rest clause, the unfilled-entry clause, then (new) the partly-filled-no-open-trade, filled-with-no-open-trade and open-order-list clauses, then the rest-filled clause ("4 shares that 2 entry orders filled beyond what the kill's closes covered were not closed by the kill"), the retry clause, the unconfirmed count and the check-OPEN-POSITIONS close, in that order. Before: none of the round-16 clauses.

    P.101 review 17 — updated: the same counts; the unfilled-entry clause now reads "; an unfilled entry order of this install was not confirmed cancelled and may still fill (check the open orders at your broker)" (round 16: "... could not be cancelled ..."), the rest-filled clause "; 4 shares that 2 entry orders filled beyond what was closed for their trades were not closed by the kill" (round 16: "... beyond what the kill's closes covered ..."), and with no skipped_prior_timeouts the retry clause is "; this press re-attempted the flatten" alone, straight before the unconfirmed count (round 16 always added ", and closes that timed out earlier were NOT re-sent (they may have landed)"). Each clause once, in the order above; none of round 17's entry-read clauses (their counts are absent).

    P.101 review 19 — updated: the same counts and order; the partly-filled clause now reads "; a partly filled entry order of this install with no open trade may still be working: its rest may still fill, and what it filled is held by no trade (check your broker's positions and open orders)" (round 18: "... was left working: ..."), and "left working" appears nowhere. With no pending_entries_rest_working_unread and no closes_not_sent_guards_unread count, the rest clause is the plain one and no guards-unread clause is added."""
    counts = _counts(
        pending_entries_breaker_refused=1, pending_entries_rest_working=1,
        residual_entries_uncancelled=1, residual_entries_partially_filled=1,
        residual_entries_filled_unowned=1, open_orders_unread=1,
        pending_entries_rest_filled=2, pending_entries_rest_filled_shares=4,
        retry=True, unverified=8, unverified_entries_only=3,
    )
    body = await kill_endpoint(_request(kill_switch=_CountsSwitch(counts)))
    note = body["note"] or ""
    filled = (
        "; 4 shares that 2 entry orders filled beyond what was closed for "
        "their trades were not closed by the kill"
    )
    assert _filled_clause(4, rows=2) == filled
    retry = _RETRY_CLAUSE + " (8 unconfirmed)"
    for clause in (_UNCANCELLED_CLAUSE, _partial_clause(1), _unowned_clause(1),
                   _UNREAD_CLAUSE, filled, retry):
        assert note.count(clause) == 1
    order = [
        note.index(_PLAIN_LEAD),
        note.index(_BREAKER_ENTRY_CLAUSE),
        note.index(_REST_CLAUSE),
        note.index(_UNCANCELLED_CLAUSE),
        note.index(_partial_clause(1)),
        note.index(_unowned_clause(1)),
        note.index(_UNREAD_CLAUSE),
        note.index(filled),
        note.index(retry),
        note.index(_CHECK_POSITIONS),
    ]
    assert order == sorted(order)
    assert _PARTIAL_R18 not in note
    assert "could fill, and it could not be read" not in note
    assert "saved record of closes already sent" not in note
    assert "timed out earlier" not in note
    assert _RESIDUAL_UNREAD_CLAUSE not in note
    assert "could not be read, so shares" not in note
    assert "of an open trade" not in note
    assert _UNCANCELLED_R16 not in note
    assert _CLOSE_COVERED_R16 not in note
    assert _ENTRIES_ONLY_LEAD not in note
    assert body["complete"] is False


@pytest.mark.asyncio
async def test_the_kill_note_has_no_residual_clause_without_its_count():
    """control.py control — residual_entries_partially_filled, residual_entries_filled_unowned and open_orders_unread all 0 (or absent): none of the three clauses."""
    for extra in ({}, {"residual_entries_partially_filled": 0,
                       "residual_entries_filled_unowned": 0, "open_orders_unread": 0}):
        counts = _counts(pending_entries_breaker_refused=0, **extra)
        body = await kill_endpoint(_request(kill_switch=_CountsSwitch(counts)))
        note = body["note"] or ""
        assert _PLAIN_LEAD in note
        assert "no open trade" not in note
        assert "open-order list" not in note
        assert body["complete"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "extra",
    [
        {"unverified": 1, "unverified_entries_only": 1, "residual_entries_uncancelled": 1},
        {"unverified": 2, "unverified_entries_only": 2, "pending_entries_rest_working": 1,
         "open_orders_unread": 1},
        {"unverified": 1, "unverified_entries_only": 2, "open_orders_unread": 1},
    ],
    ids=["one_uncancelled_entry", "a_working_rest_and_the_order_list", "entries_only_above_unverified"],
)
async def test_the_kill_note_leads_with_entries_when_no_position_is_unconfirmed(extra):
    """control.py (the entry-only lead) — every unconfirmed item is only an entry order that may still fill (0 < unverified <= unverified_entries_only): the note leads with "not every entry order of this install was confirmed ended (no position close is unconfirmed)" instead of "the broker did not confirm every position closed", and keeps its clauses and the unconfirmed count. Before: the plain lead."""
    counts = _counts(pending_entries_breaker_refused=0, pending_entries_unverified=0, **extra)
    body = await kill_endpoint(_request(kill_switch=_CountsSwitch(counts)))
    note = body["note"] or ""
    assert note.startswith(
        "The kill is engaged and the engine is paused, but " + _ENTRIES_ONLY_LEAD
    )
    assert _PLAIN_LEAD not in note
    assert f"({extra['unverified']} unconfirmed)" in note
    assert body["complete"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("extra", "lead"),
    [
        ({"unverified": 2, "unverified_entries_only": 1, "residual_entries_uncancelled": 1},
         _PLAIN_LEAD),
        ({"unverified": 1, "unverified_entries_only": 0, "residual_entries_partially_filled": 1},
         _PLAIN_LEAD),
        ({"unverified": 1, "residual_entries_uncancelled": 1}, _PLAIN_LEAD),
        ({"unverified": 2, "unverified_entries_only": 2, "untracked_symbols": ["CCC"]},
         _UNTRACKED_LEAD + "CCC"),
        ({"unverified": 2, "unverified_entries_only": 2, "guards_unread_unverified": 1},
         _GUARDS_LEAD),
        ({"unverified": 1, "unverified_entries_only": 1, "breaker_open": True},
         _BREAKER_LEAD),
    ],
    ids=["a_position_item_also_open", "a_held_partial_entry", "no_entries_only_count",
         "untracked_lead_first", "guards_lead_first", "breaker_lead_first"],
)
async def test_the_entry_only_lead_is_not_used_when_something_else_leads(extra, lead):
    """control.py control — the entry-only lead is not used {when a position item is also unconfirmed (unverified 2, unverified_entries_only 1); for a partly filled entry of no open trade (a position no trade holds: unverified_entries_only 0); with no unverified_entries_only count (a round-15 result); over the untracked-orders lead; over the guards-unread lead; over the closes-refused-by-the-breaker lead}: the note keeps that lead. (Round 15 had no entry-only lead, so it passes there too.)"""
    counts = _counts(pending_entries_breaker_refused=0, pending_entries_unverified=0, **extra)
    body = await kill_endpoint(_request(kill_switch=_CountsSwitch(counts)))
    note = body["note"] or ""
    assert note.startswith("The kill is engaged and the engine is paused, but " + lead)
    assert _ENTRIES_ONLY_LEAD not in note
    assert body["complete"] is False
