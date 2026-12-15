"""P.101 review 15 — the kill switch: a booked entry's working rest, shares
an unclosed row's entry filled, and unfilled entries the sweep could not
cancel.

1. R14K-1 — a booked row (ENTERED) can still have its entry working: a
   partial fill books the row at what filled and the rest keeps working at
   the broker. The kill now reads that entry after the row's close when the
   open-order snapshot listed it (or the snapshot could not be read), with
   the booked qty as what it settled: one still working is reported
   (``pending_entries_rest_working``), so the kill is not complete. Round 14
   read and tracked only PENDING_FILL entries: it closed the booked shares
   and reported the kill complete while the rest could still fill. An
   ENTERED row whose entry already filled in full (not listed) is not read.
2. R14K-1 lag — the entry of a row booked at 4 reads filled 6 (it ended)
   after the close: the 2 shares past the booked qty are reported as filled
   after the kill settled the entry, not sold by the kill.
3. R14K-3 / CLAIM-1 — no close was sent for a row (its legs could not be
   read), and its entry filled more before the read that follows: those
   shares are part of the unclosed row, not shares left out of a close.
   They are folded into the row's settled qty
   (``kill.entry_rest_filled_row_unclosed``) and never reported as "not
   closed by the kill"; the press that later settles the row again closes
   them all. Round 14 reported them as not closed (and a re-press then sold
   them anyway).
4. R14K-3 booked — the same, with the row booked (ENTERED, qty 10) between
   the presses: the re-press's re-check folds the shares (the row's earlier
   outcome was ``unsettled``), the row loop closes the 10, and the kill is
   complete. Round 14 kept reporting 6 shares as not closed by the kill
   after it had closed them.
5. A re-press after a close that went out (``submitted``, or ``timeout``:
   it may have landed) still reports shares the entry filled since as not
   closed by the kill — the counts are as in round 14; the note and the log
   now say "filled" (round 14: "bought"; a short entry sells).
6. CRITIC-2 — an unfilled entry order of this install that belongs to no
   open row and whose residual-sweep cancel did not land (it failed other
   than as an order-state reject, timed out, or was skipped once the sweep
   stopped for the breaker or past the budget grace) can still fill after
   the kill: it is counted (``residual_entries_uncancelled``, in
   ``unverified``) and the note says so. Round 14 left it out and the kill
   read complete; its sweep also stopped at the first skipped entry. A
   404/422 refusal (the order already ended) and an own row's entry (settled
   and reported per row) are not counted.
7. Round 14's ``residual_entries_partially_filled`` count is removed (from
   the result and from the note's rest clause).
8. control.py — ``_rest_filled_clause`` says "filled" (not "bought"), "that
   entry orders filled ... settled them" when more than one entry did, and
   the note has a clause for an unfilled entry order that could not be
   cancelled.

Tests named as controls in their docstring pass on the pre-round-15 code
too; every other test fails on it for the behaviour described.

P.101 review 16 — updated pins (the text above is kept as the history it
describes). Round 16 measures the shares an entry filled past the kill's
close once per press, after the verify, against the close that actually
went out; round 15 decided at each read and folded shares into a row whose
close had not gone out, so the same press's verify retry re-sent the close
at the pre-fold qty and the shares were lost from the report.

- Items 1 and 2: ``_entry_rest_settled`` is gone. The kill keeps, per row,
  the most its entry is known to have filled (``_entry_rest_seen``) and
  the qty its latest close covered (``_row_close_base``); the shares past
  that are ``_entry_rest_filled`` (derived by ``_derive_rest_filled``). The
  ``kill.entry_rest_filled_after_close`` log carries ``filled`` and
  ``close_covered``, and its note reads "the entry filled more than the
  kill's close for the row covered; the kill did not close those shares".
  Every booked row's entry is now read once after its close, listed or not
  (an entry can keep filling after its row was booked), so
  ``test_a_booked_row_whose_entry_filled_in_full_is_not_read`` is renamed
  ``..._is_read_once_after_its_close`` (read, nothing reported, complete).
  An open-order snapshot that cannot be read is counted
  (``open_orders_unread`` 1, in ``unverified``; the harness fails the
  re-read before the residual sweep too).
- A note whose every unconfirmed item is only an entry order that may still
  fill (``unverified_entries_only``) leads with "not every entry order of
  this install was confirmed ended (no position close is unconfirmed)"
  instead of "the broker did not confirm every position closed".
- Items 3 and 4: the fold is removed. A row whose close never went out has
  no rest-filled record and no ``kill.entry_rest_filled_row_unclosed`` log:
  the row is unconfirmed as a whole, and the press that closes it measures
  the entry against that close.
- Items 5 and 8: the rest-filled clause reads "; N share(s) that an entry
  order filled beyond what the kill's close covered was/were not closed by
  the kill", "; N shares that R entry orders filled beyond what the kill's
  closes covered were not closed by the kill" when R > 1, and the generic
  "; an entry order filled more shares than the kill's close covered, and
  the kill did not close them" ("entry orders ... the kill's closes" for
  more than one). Round 15: "... filled after the kill settled it/them".
- Item 6: a 404/422 refusal of the residual cancel is now READ: ended with
  nothing filled is not counted (the refused-as-ended test is no longer a
  control: the read is new); ended with shares filled is
  ``residual_entries_filled_unowned``; unreadable or still working is
  ``residual_entries_uncancelled`` (new test
  ``test_a_residual_cancel_refused_as_ended_is_read_and_counted_when_it_filled_or_may_still_work``;
  ``_EntryBroker`` gains ``residual_reads`` for it).
- Item 7 is REVERSED: ``residual_entries_partially_filled`` is back (in
  ``unverified``), for this install's partly filled entry of no open row
  that is not a row's entry and not on a symbol the untracked-order records
  report; the note has its own clause for it (not the rest clause). Its two
  tests are renamed
  ``test_a_residual_partly_filled_entry_of_no_open_row_is_left_working_and_counted``
  and ``test_the_kill_note_names_a_residual_partly_filled_entry_in_its_own_clause``.

Every test updated for round 16 fails on the pre-round-16 code for the
behaviour its docstring describes, except those still named controls.

P.101 review 17 — updated pins (the text above is kept as the history it
describes; test ids are unchanged).

- Item 1 (``cancel_fails``) and the snapshot-failed read: a closed row's
  entry is read after every row's close has gone out, and a booked row
  tracked because its entry may still be working (listed in the snapshot,
  or the snapshot could not be read) is then cancelled by its own id when
  that read does not show it ended and no cancel of it landed this press.
  A failed symbol cancel is therefore retried by id after the read (a
  second ``("cancel", "ent-7", "failed")`` here: the harness fails every
  cancel past its list; ``kill.entry_cancel_by_id_err``), and with the
  snapshot unreadable the read is followed by that cancel. The counts and
  the note are as round 16 pinned them.
- Items 2, 5 and 8: the rest-filled shares are measured against what was
  closed for the trade (its own legs, or another path, may have closed
  it): "; N share(s) that an entry order filled beyond what was closed for
  its trade was/were not closed by the kill"; with R > 1 entries "; N
  share(s) that R entry orders filled beyond what was closed for their
  trades was/were not closed by the kill" (share and verb agree with N);
  the generic "; an entry order filled more shares than were closed for
  its trade, and the kill did not close them" / "; entry orders filled
  more shares than were closed for their trades, and the kill did not
  close them". The ``kill.entry_rest_filled_after_close`` note reads "the
  entry filled more than was closed for its trade; the kill did not close
  those shares". Round 16: "... beyond what the kill's close(s) covered
  ...", which appears nowhere now. A re-press's retry clause names
  timed-out closes only when the press held one back
  (``skipped_prior_timeouts`` > 0): "; this press re-attempted the flatten,
  and closes that timed out earlier were NOT re-sent (they may have
  landed)"; otherwise it is "; this press re-attempted the flatten" alone
  (round 16 named them on every re-press).
- Item 6: the uncancelled clause says "not confirmed cancelled" and counts:
  "; an unfilled entry order of this install was not confirmed cancelled
  and may still fill (check the open orders at your broker)" and "; N
  unfilled entry orders of this install were not confirmed cancelled and
  may still fill (check the open orders at your broker)" (round 16: "an
  unfilled entry order of this install could not be cancelled ..." for any
  count). A residual cancel refused 404/422 whose read FAILS is now
  ``residual_entries_unread`` (in ``unverified``, not in
  ``unverified_entries_only``: it may have filled), with the plain lead,
  the clause "; an entry order of this install with no open trade could not
  be read after the kill tried to cancel it: it may have filled (a position
  no trade holds) or may still fill (check your broker's positions and open
  orders)" and the log ``kill.residual_cancel_refused_unread``; round 16
  counted it as ``residual_entries_uncancelled`` (entries-only lead).

Every test updated for round 17 fails on the pre-round-17 code for the
behaviour its docstring describes (a parametrized case that did not change
is named as such in its docstring).

P.101 review 18 — updated pins (the text above is kept as the history it
describes; test ids are unchanged).

- Item 6: every order the residual sweep counts is READ after every cancel
  has gone out (the closed rows' entries' cancels, then the sweep's), not
  only one whose cancel was accepted or refused: an order whose cancel
  failed (500), timed out, or was never sent (the breaker open, or past the
  budget grace) may have filled since the snapshot. It is counted by what
  that read shows: still working with nothing filled is
  ``residual_entries_uncancelled`` (the entries-only lead and the
  uncancelled clause, as before); a read refused by the breaker, failed, or
  not made because the grace had run out is ``residual_entries_unread`` (in
  ``unverified``, not entries-only: the plain lead and the residual-unread
  clause). Round 17 counted all of them uncancelled without a read. Every
  read logs ``kill.residual_entry_read`` (order, symbol, how the cancel went
  — ``failed``, ``timed_out``, ``not_sent``, ``accepted`` or ``refused`` —
  state, verdict, filled_qty); round 17's ``kill.residual_cancel_refused_unread``
  and ``kill.residual_cancel_refused_unconfirmed`` are gone, and
  ``kill.residual_entry_filled_unowned`` carries ``how`` too.
  ``_EntryBroker.residual_reads`` gains the step "circuit" (the read is
  refused with AlpacaCircuitOpen): the harness's reads do not consult its
  own breaker, while the real client refuses every call while it is open.
- The residual-unread clause reads "; an entry order of this install with
  no open trade was not confirmed cancelled and could not be read: it may
  have filled (a position no trade holds) or may still fill (check your
  broker's positions and open orders)" ("N entry orders ... were ... they
  ..." for more than one); round 17: "... could not be read after the kill
  tried to cancel it ...", which appears in no note now.

Every test updated for round 18 fails on the pre-round-18 code for the
behaviour its docstring describes.

P.101 review 19 — updated pins (the text above is kept as the history it
describes; test ids are unchanged).

- Items 1, 2 and 4: no entry is read before its cancel. A booked row's entry
  that may still be working (listed in the snapshot, the snapshot
  unreadable, or tracked by an earlier press) and whose symbol cancel did not
  land is cancelled by its own id in the post-close cancel pass, straight
  after the closes, with no read first (a 404/422 answer means it already
  ended: the harness refuses a cancel of an ended entry 422); it is read
  later. Round 18 read it first and cancelled it only when that read did not
  show it ended. So a filled entry is now cancelled (refused) before it is
  read, and a cancel whose read then shows the entry filled goes out too.
- The report-only reads run after the verify loop: every plain read of the
  entry after the close now comes after the verify's read of the kill's
  close ('close-1'); round 18 read it before.
- Item 4: a re-press no longer re-checks the tracked entry before its closes:
  it joins the post-close cancel pass, merged with the booked row's own
  follow-up (one item per key), so the re-press sends one cancel of it (after
  the close) and reads it once (after the verify); round 18 sent a cancel and
  a read before the close and read it again after it.
- The partly-filled residual clause says "may still be working" (round 18:
  "was left working"): the count also takes an entry whose cancel did not
  end it, or whose last read showed it working before a read failed.

Every test updated for round 19 fails on the pre-round-19 code for the
behaviour its docstring describes.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import app.modules.executor.kill_switch as ks_mod
import app.modules.market_data.alpaca_client as ac
import pytest
from app.api.control import kill as kill_endpoint
from app.modules.executor.kill_switch import kill_result_incomplete
from app.modules.market_data.alpaca_client import AlpacaCircuitOpen, BrokerCallTimeout

from tests.unit.test_p501_review6_kill import _Book, _executor, _kill, paper_mod
from tests.unit.test_p501_review6_kill import _row as _krow
from tests.unit.test_p501_review7_kill import _KwLogSpy
from tests.unit.test_p501_review8_pending_entry import _pending
from tests.unit.test_p501_review11_kill import _PREFIX, _TAG, _NotCancelableError
from tests.unit.test_p501_review12_kill import _counts, _CountsSwitch, _request
from tests.unit.test_p501_review13_kill import _engage, _operator_press
from tests.unit.test_p501_review14_kill import _READ, _PendingCancelBroker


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
_RETRY_CLAUSE = "; this press re-attempted the flatten"
# P.101 review 17 — the retry clause when the press held back a close that
# timed out earlier (``skipped_prior_timeouts`` > 0); any other re-press
# says only _RETRY_CLAUSE.
_RETRY_TIMEOUTS_CLAUSE = (
    "; this press re-attempted the flatten, and closes that timed out "
    "earlier were NOT re-sent (they may have landed)"
)
_CHECK_POSITIONS = "check OPEN POSITIONS and your broker"
_REST_CLAUSE = (
    "; part of an entry order may still be working at the broker and could "
    "fill (check the open orders at your broker)"
)
# P.101 review 17 — "not confirmed cancelled", and counted (round 16: "an
# unfilled entry order of this install could not be cancelled ..." for any
# count, gone from every note: _UNCANCELLED_R16).
_UNCANCELLED_CLAUSE = (
    "; an unfilled entry order of this install was not confirmed cancelled "
    "and may still fill (check the open orders at your broker)"
)
_UNCANCELLED_CLAUSE_2 = (
    "; 2 unfilled entry orders of this install were not confirmed cancelled "
    "and may still fill (check the open orders at your broker)"
)
_UNCANCELLED_R16 = "could not be cancelled"
# P.101 review 17 — a residual entry the read after its cancel could not
# read (``residual_entries_unread``).
# P.101 review 18 — "was not confirmed cancelled and could not be read"
# (round 17: "could not be read after the kill tried to cancel it", gone from
# every note: _RESIDUAL_UNREAD_R17): an order whose cancel failed, timed out
# or was never sent is read too.
_RESIDUAL_UNREAD_CLAUSE = (
    "; an entry order of this install with no open trade was not confirmed "
    "cancelled and could not be read: it may have filled (a position no "
    "trade holds) or may still fill (check your broker's positions and open "
    "orders)"
)
_RESIDUAL_UNREAD_CLAUSE_2 = (
    "; 2 entry orders of this install with no open trade were not confirmed "
    "cancelled and could not be read: they may have filled (a position no "
    "trade holds) or may still fill (check your broker's positions and open "
    "orders)"
)
_RESIDUAL_UNREAD_R17 = "after the kill tried to cancel"
# P.101 review 17 — round 16's rest-filled measure ("beyond what the kill's
# close(s) covered"), gone from every note.
_CLOSE_COVERED_R16 = "the kill's close"
_NOT_CLOSED = "not closed by the kill"
_BOUGHT_R14 = "bought"
# P.101 review 16 — round 15's rest-filled wording ("... after the kill
# settled it/them"), gone from every note.
_SETTLED_R15 = "after the kill settled"
# P.101 review 16 — the lead when every unconfirmed item is only an entry
# order that may still fill (``unverified_entries_only``).
_ENTRIES_ONLY_LEAD = (
    "not every entry order of this install was confirmed ended (no position "
    "close is unconfirmed)"
)
# P.101 review 16 — the residual clauses (``_residual_clauses``).
# P.101 review 19 — "may still be working" (round 18: "was left working",
# _PARTIAL_R18, gone from every note): the count also takes an entry whose
# cancel did not end it, or whose last read showed it working before a read
# failed.
_PARTIAL_CLAUSE = (
    "; a partly filled entry order of this install with no open trade may "
    "still be working: its rest may still fill, and what it filled is held by "
    "no trade (check your broker's positions and open orders)"
)
_PARTIAL_CLAUSE_2 = (
    "; 2 partly filled entry orders of this install with no open trade may "
    "still be working: their rest may still fill, and what they filled is "
    "held by no trade (check your broker's positions and open orders)"
)
_PARTIAL_R18 = "left working"
_FILLED_UNOWNED_CLAUSE = (
    "; an entry order of this install filled before the kill could cancel it "
    "and has no open trade, so the kill did not close it (check your broker's "
    "positions)"
)
_OPEN_ORDERS_UNREAD_CLAUSE = (
    "; the open-order list could not be read, so an entry order of this "
    "install may still be working (check the open orders at your broker)"
)
# P.101 review 17 — "than was closed for its trade" (round 16: "than the
# kill's close for the row covered").
_AFTER_CLOSE_NOTE = (
    "the entry filled more than was closed for its trade; the kill did not "
    "close those shares"
)


def _filled_clause(n: int, rows: int = 1) -> str:
    """P.101 review 16 — the rest-filled clause for `n` shares of `rows`
    entries: measured against the kill's close(s), "R entry orders" when
    more than one (round 15: "... filled after the kill settled it/them").

    P.101 review 17 — measured against what was closed for the trade:
    "beyond what was closed for its trade" ("for their trades" when R > 1;
    round 16: "beyond what the kill's close(s) covered"), and "share ...
    was" / "shares ... were" agree with N whatever R (round 16 wrote
    "shares ... were" whenever R > 1)."""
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
    """P.101 review 16 — the rest-filled clause with no usable share count.

    P.101 review 17 — "than were closed for its trade / their trades"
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


class _NotFoundError(Exception):
    status_code = 404


class _EntryBroker(_PendingCancelBroker):
    """_PendingCancelBroker (row 7's entry 'ent-7' on AAA, ``filled`` of
    ``ordered`` filled, in ``status``) with two more knobs.

    ``ordered``: the entry's ordered qty (10 by default). ``residual``: how
    a cancel of another order of this install ends, by order id — "fail"
    (500), "fail_trips" (500, and the broker's circuit breaker is open from
    then on), "timeout" (BrokerCallTimeout), "reject" (422 not cancelable)
    or "missing" (404); any other order's cancel lands.
    ``breaker_after_close``: the circuit breaker is open from the first
    close on (the close itself went out).
    ``residual_reads`` (P.101 review 16): how a plain read of another order
    of this install answers, by order id — (status, filled) or "fail" (a
    plain broker error); an order not listed answers as before.
    P.101 review 18 — or "circuit" (AlpacaCircuitOpen: the breaker refused
    the read, as the real client refuses every call while it is open; this
    harness's reads do not consult ``_cb_open_until`` themselves)."""

    def __init__(
        self,
        *,
        ordered: int = 10,
        residual: dict | None = None,
        breaker_after_close: bool = False,
        residual_reads: dict | None = None,
        **kw,
    ):
        super().__init__(**kw)
        self.ordered = ordered
        self.residual = dict(residual or {})
        self.breaker_after_close = breaker_after_close
        self.residual_reads = dict(residual_reads or {})

    def _entry(self):
        e = super()._entry()
        e.qty = self.ordered
        return e

    async def get_order(self, oid, *, nested=False):
        oid = str(oid)
        step = self.residual_reads.get(oid)
        if step is None or nested:
            return await super().get_order(oid, nested=nested)
        self.events.append(("read", oid, False))
        if step == "fail":
            raise RuntimeError("503 service unavailable")
        if step == "circuit":
            raise AlpacaCircuitOpen("Alpaca circuit open; cooling down")
        status, filled = step
        return SimpleNamespace(
            id=oid, status=status, qty=5, filled_qty=filled,
            filled_avg_price=(50.0 if filled else None), legs=[],
        )

    def _trip(self) -> None:
        self._cb_open_until = asyncio.get_running_loop().time() + 600.0

    async def cancel_order(self, oid):
        oid = str(oid)
        step = self.residual.get(oid)
        if step in ("fail", "fail_trips"):
            self.events.append(("cancel", oid, "failed"))
            if step == "fail_trips":
                self._trip()
            raise RuntimeError("500 internal server error")
        if step == "timeout":
            self.events.append(("cancel", oid, "timed_out"))
            raise BrokerCallTimeout("cancel_order timed out")
        if step == "reject":
            self.events.append(("cancel", oid, "refused"))
            raise _NotCancelableError("422 order is not cancelable")
        if step == "missing":
            self.events.append(("cancel", oid, "refused"))
            raise _NotFoundError("404 order not found")
        await super().cancel_order(oid)

    async def close_position(self, symbol, qty=None):
        out = await super().close_position(symbol, qty)
        if self.breaker_after_close:
            self._trip()
        return out


def _entered(qty: int = 4):
    """Row 7 on AAA, booked (ENTERED) at ``qty``; its entry is 'ent-7'."""
    return _krow(7, "AAA", qty=qty, alpaca_order_id="ent-7")


def _switch(row, **broker_kw):
    book = _Book([row])
    broker = _EntryBroker(**broker_kw)
    ks = _kill(broker, book, _executor(broker, book))
    return book, broker, ks


def _reads_after_close(broker) -> list:
    """The plain reads of 'ent-7' after the first close was sent."""
    ev = broker.events
    at = next(i for i, e in enumerate(ev) if e[0] == "close")
    return [e for e in ev[at + 1:] if e == _READ]


def _logged(kill_log, event: str) -> list[dict]:
    return [kw for e, kw in kill_log.records if e == event]


def _after_first_close(broker) -> list:
    """P.101 review 19 — every event from the first close on."""
    ev = broker.events
    at = next(i for i, e in enumerate(ev) if e[0] == "close")
    return ev[at:]


def _residual_entry(oid: str = "ent-9", n: int = 9, symbol: str = "BBB",
                    status: str = "new", filled: int = 0):
    """An entry order of this install on ``symbol`` (no open row): 5 ordered."""
    return SimpleNamespace(
        id=oid, symbol=symbol, client_order_id=f"{_PREFIX}{n}", side="buy",
        status=status, qty=5, filled_qty=filled,
        filled_avg_price=(50.0 if filled else None), legs=[],
    )


# ─────────────── (1) R14K-1: a booked row's entry still working ───────────────


# how the per-row cancel of 'ent-7' ends -> (broker kw, the cancel's event,
# plain reads of the entry after the close, P.101 review 17: the cancel by
# its id after that read, or None; P.101 review 19: that cancel now goes out
# BEFORE the read, straight after the close)
_BOOKED_WORKING = {
    "cancel_fails": (
        {"cancels": ("fail",)}, ("cancel", "ent-7", "failed"), 1,
        ("cancel", "ent-7", "failed"),
    ),
    "cancel_leaves_pending_cancel": (
        {"cancels": ("pending",)}, ("cancel", "ent-7", "landed"), 3, None,
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_BOOKED_WORKING))
async def test_a_booked_rows_entry_still_working_after_the_close_is_reported(kill_log, case):
    """R14K-1 — row 7 is booked (ENTERED) at 4; its entry 'ent-7' is listed in the open-order snapshot partially_filled 4 of 10. The per-row cancel of it {fails; lands but leaves it pending_cancel}. close_position(AAA, 4) is sent and fills. The entry is read after the close ({once; KILL_REST_CONFIRM_READS times: its cancel landed}) and still works, so the rest is tracked with the booked 4 as settled: NOT complete, pending_entries_rest_working 1, unverified 1, the note says part of an entry order may still be working (check the open orders at your broker). Nothing is reported as filled after the settle and no second close is sent. Before: the entry was never read, and the kill reported complete.

    P.101 review 16 — updated: ``_entry_rest_settled`` is gone. The entry is known to have filled 4 (``_entry_rest_seen``: the booked qty, and the read after the close shows 4) and the close covered 4 (``_row_close_base``), so nothing is past the close (no ``_entry_rest_filled`` record, no kill.entry_rest_filled_after_close). The only unconfirmed item is the entry that may still fill (unverified_entries_only 1), so the note now leads with "not every entry order of this install was confirmed ended (no position close is unconfirmed)" (round 15: "the broker did not confirm every position closed"). The reads, the counts and the rest clause are as round 15 pinned them.

    P.101 review 17 — updated (cancel_fails; for cancel_leaves_pending_cancel only the round-17 result keys are new): the entry is read after every row's close has gone out, and a booked row tracked because its entry was listed is then cancelled by its own id when that read does not show it ended and no cancel of it landed this press. {cancel_fails: the symbol's cancel failed and the read shows it still working, so a second cancel of 'ent-7' goes out, by its id, after the read (it fails too: the harness fails every cancel past its list; kill.entry_cancel_by_id_err, orders_canceled 0, cancel_timeouts 0), and the rest stays tracked; cancel_leaves_pending_cancel: the symbol's cancel landed, so the read is polled and nothing more is sent.} Round 16 read the entry right after the row's close and never cancelled it again. No closed row's entry is left unread (entry_fills_unread 0) and no open trade's unfilled entry is counted (pending_entries_unfilled_uncancelled 0). The counts and the note are as round 16 pinned them.

    P.101 review 19 — updated: no read before a cancel, and the report-only reads after the verify. {cancel_fails: the symbol's cancel failed, so the entry (tracked: listed) is cancelled by its own id in the post-close cancel pass, straight after the close and with no read first (it fails; kill.entry_cancel_by_id_err), then the verify reads the close ('close-1'), then the entry is read once (still working: tracked); round 18 read it first and cancelled it after that read. cancel_leaves_pending_cancel: the symbol's cancel landed, so no cancel by id; the entry's polled reads (3) now come after the verify's read of 'close-1' (round 18: before it).} The events from the close on are pinned exactly. Its latest read answered, so pending_entries_rest_working_unread is 0; the counts and the note are as round 18 pinned them."""
    kw, cancel_event, reads, by_id = _BOOKED_WORKING[case]
    _book, broker, ks = _switch(_entered(4), **kw)
    body, counts, actions = await _operator_press(ks)
    assert broker.close_calls == [("AAA", 4)]
    by_id_calls = [by_id] if by_id is not None else []
    assert broker.cancels_sent() == [cancel_event, *by_id_calls]
    assert ("kill.entry_cancel_by_id_err" in kill_log.events) is (by_id is not None)
    assert counts["orders_canceled"] == (0 if by_id is not None else 1)
    assert counts["cancel_timeouts"] == 0
    assert counts["entry_fills_unread"] == 0
    assert counts["pending_entries_unfilled_uncancelled"] == 0
    assert body["complete"] is False
    assert counts["pending_entries_rest_working"] == 1
    assert counts["unverified"] == 1
    assert counts["unverified_entries_only"] == 1
    assert counts["open_orders_unread"] == 0
    assert counts["positions_closed"] == 1
    assert counts["pending_entries_rest_filled"] == 0
    assert counts["pending_entries_rest_filled_shares"] == 0
    assert counts["pending_entries_unverified"] == 0
    assert counts["residual_entries_uncancelled"] == 0
    assert counts["residual_entries_partially_filled"] == 0
    note = body["note"] or ""
    assert note.count(_REST_CLAUSE) == 1
    assert note.index(_ENTRIES_ONLY_LEAD) < note.index(_REST_CLAUSE) < note.index("(1 unconfirmed)")
    assert _PLAIN_LEAD not in note
    assert _NOT_CLOSED not in note
    assert "KILL_SWITCH_INCOMPLETE" in actions
    # Every plain read of the entry came after the close was sent; P.101
    # review 17 — the cancel by its id follows the read. P.101 review 19 —
    # it precedes the read now (no read before a cancel), straight after the
    # close, and the read comes after the verify's read of the close.
    assert broker.entry_calls() == [cancel_event, *by_id_calls, *([_READ] * reads)]
    assert _reads_after_close(broker) == [_READ] * reads
    assert _after_first_close(broker) == [
        ("close", "AAA", 4), *by_id_calls, ("read", "close-1", False), *([_READ] * reads),
    ]
    assert counts["pending_entries_rest_working_unread"] == 0
    # P.101 review 16 — seen 4 (the booked qty), and the close covered 4.
    assert ks._entry_rest_seen.get("id:7") == 4
    assert ks._row_close_base.get("id:7") == 4
    assert "id:7" not in ks._entry_rest_filled
    assert _logged(kill_log, "kill.entry_rest_filled_after_close") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["partially_filled", "filled"])
async def test_a_booked_rows_entry_is_read_after_the_close_when_the_snapshot_failed(kill_log, entry):
    """R14K-1 — the open-order snapshot fails (list_orders raises), so the kill cannot tell whether row 7's entry is still open: it reads 'ent-7' once after the row's close. When it reads partially_filled 4 of 10 (row booked at 4) the rest is still working: pending_entries_rest_working 1, unverified 1, not complete. When it reads filled 10 of 10 (row booked at 10) it has ended with nothing past the booked qty: complete, nothing tracked (the read, not the verdict, is new there). Before: no read of the entry at all (and complete in both).

    P.101 review 16 — updated: an open-order list that cannot be read is counted (open_orders_unread 1, in unverified): this install's entry orders could not be listed, so the residual sweep could not run. The kill reads the list again before the sweep (the breaker is closed and the budget allows); the harness fails that too, so ("list", "open") is sent twice and the count stays. So unverified is {2: the still-working rest and the unread list; 1: the unread list} and the kill is NOT complete in either case (round 15: {1; 0}, and 'filled' read complete). Both items are only entry orders that may still fill (unverified_entries_only {2; 1}), so the note leads with "not every entry order of this install was confirmed ended (no position close is unconfirmed)" and says "the open-order list could not be read, so an entry order of this install may still be working (check the open orders at your broker)" ({after the rest clause; with no rest clause}). The entry is tracked with its booked qty as seen and is read once after the close (seen {4; 10}, close covered {4; 10}: nothing past the close). Pressed through the endpoint to pin the note.

    P.101 review 17 — updated (partially_filled; for filled only the round-17 result keys are new): with the snapshot unreadable nothing cancels the entry before the close (no symbol cancel), so once every row's close has gone out the kill reads it and, when the read does not show it ended, cancels it by its own id. {partially_filled: the read shows it working, so ("cancel", "ent-7", "failed") follows the read (the harness fails every cancel past its list; kill.entry_cancel_by_id_err, orders_canceled 0) and the rest stays tracked; filled: the read shows it ended, no cancel.} Round 16 only read it, and an entry still working kept buying after the kill. The read succeeded, so no closed row's entry is unread (entry_fills_unread 0). The counts and the note are as round 16 pinned them.

    P.101 review 19 — updated (both cases): no read before a cancel. With the snapshot unreadable the entry may still be working, so it is cancelled by its own id in the post-close cancel pass, straight after the close and with no read first, and read later, after the residual sweep's re-read of the open-order list and after the verify's read of the close ('close-1'). {partially_filled: the cancel fails, the read shows it still working: tracked; filled: the entry has ended, so the cancel is refused 422 (orders_canceled 0; kill.entry_cancel_by_id_err is logged in both cases), and the read shows it filled 10: nothing tracked.} Round 18 read the entry first and cancelled it only when that read did not show it ended (filled: no cancel at all). The events from the close on are pinned exactly. The counts and the note are as round 18 pinned them (the read answered: pending_entries_rest_working_unread 0).

    P.103 (K2) — updated (both cases): the open-order list is read again
    BEFORE the post-close cancel by id (round 20 read it after, before the
    residual sweep). The harness fails that read too, so the entry is still
    cancelled by its id: only the order of the two calls changed."""
    working = entry == "partially_filled"
    qty = 4 if working else 10
    _book, broker, ks = _switch(
        _entered(qty), snapshot="fails", status=entry, filled=qty,
    )
    body, res, actions = await _operator_press(ks)
    # The first snapshot and the re-read (P.103: before the post-close
    # cancels, not before the residual sweep).
    assert broker.events.count(("list", "open")) == 2
    assert broker.close_calls == [("AAA", qty)]
    # Nothing to cancel it by before the close (no snapshot); read after the
    # close, then (P.101 review 17) cancelled by its id unless it ended.
    # P.101 review 19 — cancelled by its id first, whatever its state (a
    # filled entry refuses it 422), then read after the sweep and the verify.
    by_id = [("cancel", "ent-7", "failed" if working else "refused")]
    assert broker.entry_calls() == [*by_id, _READ]
    assert _reads_after_close(broker) == [_READ]
    assert _after_first_close(broker) == [
        ("close", "AAA", qty), ("list", "open"), *by_id, ("read", "close-1", False), _READ,
    ]
    # P.101 review 20 — a refusal because the entry had ended is logged as a
    # refusal; a cancel that failed is still an error.
    assert (
        "kill.entry_cancel_by_id_err" if working else "kill.entry_cancel_by_id_refused"
    ) in kill_log.events
    assert res["orders_canceled"] == 0
    assert res["entry_fills_unread"] == 0
    assert res["pending_entries_rest_working_unread"] == 0
    assert res["open_orders_unread"] == 1
    assert res["pending_entries_rest_working"] == (1 if working else 0)
    assert res["unverified"] == (2 if working else 1)
    assert res["unverified_entries_only"] == (2 if working else 1)
    assert res["pending_entries_rest_filled"] == 0
    assert kill_result_incomplete(res) is True
    assert body["complete"] is False
    assert "KILL_SWITCH_INCOMPLETE" in actions
    assert ("id:7" in ks._entry_rest_working) is working
    assert ks._entry_rest_seen.get("id:7") == qty
    assert ks._row_close_base.get("id:7") == qty
    assert "id:7" not in ks._entry_rest_filled
    note = body["note"] or ""
    assert note.count(_OPEN_ORDERS_UNREAD_CLAUSE) == 1
    assert _PLAIN_LEAD not in note
    unconfirmed = f"({res['unverified']} unconfirmed)"
    if working:
        assert (
            note.index(_ENTRIES_ONLY_LEAD) < note.index(_REST_CLAUSE)
            < note.index(_OPEN_ORDERS_UNREAD_CLAUSE) < note.index(unconfirmed)
        )
    else:
        assert _REST_CLAUSE not in note
        assert (
            note.index(_ENTRIES_ONLY_LEAD) < note.index(_OPEN_ORDERS_UNREAD_CLAUSE)
            < note.index(unconfirmed)
        )


@pytest.mark.asyncio
async def test_a_booked_row_whose_entry_filled_in_full_is_read_once_after_its_close(kill_log):
    """R14K-1 — row 7 booked at 10; its entry 'ent-7' filled 10 of 10 and is not in the open-order snapshot: no cancel of the entry, close_position(AAA, 10), complete, nothing tracked.

    P.101 review 16 — updated and renamed (was test_a_booked_row_whose_entry_filled_in_full_is_not_read, a control): every booked row's entry is now read once after its close, listed or not, because an entry can keep filling after its row was booked (a missed fill event) and end before the snapshot, and round 15 then never read or reported the shares past the booked qty. Here the one plain read (after the close; no confirm-poll, nothing was cancelled) shows it filled 10, what the close covered: seen 10, close covered 10, nothing reported (pending_entries_rest_filled 0, no kill.entry_rest_filled_after_close), unverified 0, complete, and the note is None. Before: no read of the entry at all."""
    _book, broker, ks = _switch(_entered(10), status="filled", filled=10)
    body, res, _a = await _operator_press(ks)
    assert broker.close_calls == [("AAA", 10)]
    assert broker.entry_calls() == [_READ]
    assert _reads_after_close(broker) == [_READ]
    assert ks._entry_rest_seen.get("id:7") == 10
    assert ks._row_close_base.get("id:7") == 10
    assert "id:7" not in ks._entry_rest_filled
    assert "id:7" not in ks._entry_rest_working
    assert res["pending_entries_rest_working"] == 0
    assert res["pending_entries_rest_filled"] == 0
    assert res["pending_entries_rest_filled_shares"] == 0
    assert res["open_orders_unread"] == 0
    assert res["unverified"] == 0
    assert kill_result_incomplete(res) is False
    assert body["complete"] is True
    assert body["note"] is None
    assert _logged(kill_log, "kill.entry_rest_filled_after_close") == []


# ─────────────── (2) R14K-1 lag: a booked row's entry filled past the booked qty ───────────────


# how the entry ended after the close -> (broker kw, the per-row cancel's
# event, plain reads of the entry after the close, P.101 review 19: the
# post-close cancel by its id, sent before any read, or None)
_LAG = {
    "filled_after_a_failed_cancel": (
        {"cancels": ("fail",), "after_close": (("filled", 6),)},
        ("cancel", "ent-7", "failed"),
        1,
        ("cancel", "ent-7", "failed"),
    ),
    "filled_while_pending_cancel": (
        {"cancels": ("pending",), "after_close": (None, ("canceled", 6))},
        ("cancel", "ent-7", "landed"),
        2,
        None,
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_LAG))
async def test_shares_a_booked_rows_entry_filled_past_the_booked_qty_are_reported(kill_log, case):
    """R14K-1 lag — row 7 is booked (ENTERED) at 4 while its entry 'ent-7' (6 ordered) is listed partially_filled 4 of 6. The per-row cancel {fails; lands and leaves it pending_cancel}; close_position(AAA, 4) is sent; after the close the entry reads {filled 6; pending_cancel, then canceled 6}: it ended with 2 shares past what the close covered. pending_entries_rest_filled 1, pending_entries_rest_filled_shares 2, pending_entries_rest_working 0, unverified 1, NOT complete; the note says "2 shares that an entry order filled after the kill settled it were not closed by the kill"; the log's kill.entry_rest_filled_after_close has filled_since 2. The kill never sells them: a re-press (its close verified) reports them again and sends nothing. Before: the entry was never read and the kill reported complete with 2 shares held.

    P.101 review 16 — updated: the shares are measured once, after the verify, against the close that went out (the entry filled 6, ``_entry_rest_seen``; the close covered 4, ``_row_close_base``). The counts, reads and verdict are as round 15 pinned them. The clause now reads "; 2 shares that an entry order filled beyond what the kill's close covered were not closed by the kill" (round 15: "... filled after the kill settled it ..."), and kill.entry_rest_filled_after_close carries filled 6 and close_covered 4 with the note "the entry filled more than the kill's close for the row covered; the kill did not close those shares" (round 15 logged filled_since only, "the entry filled more after the kill settled its filled part; ..."). It is logged once: the re-press derives the same 2 and does not log them again.

    P.101 review 17 — updated: the shares are measured against what was closed for the trade, so the clause now reads "; 2 shares that an entry order filled beyond what was closed for its trade were not closed by the kill" (round 16: "... beyond what the kill's close covered ...", gone from the note) and the log's note "the entry filled more than was closed for its trade; the kill did not close those shares" (round 16: "... than the kill's close for the row covered; ..."). The entry is now read after every row's close has gone out; with one row that is where round 16 read it, and a read that shows it ended sends no cancel by id, so the calls, counts and verdict are as round 16 pinned them.

    P.101 review 19 — updated: no read before a cancel, and the report-only reads after the verify. {filled_after_a_failed_cancel: the symbol's cancel failed, so the listed entry is cancelled by its own id in the post-close cancel pass, straight after the close and before any read (it fails; kill.entry_cancel_by_id_err), and the one read that shows it filled 6 comes after the verify's read of 'close-1'; round 18 read it first, saw it ended and sent no cancel by id. filled_while_pending_cancel: the symbol's cancel landed, so no cancel by id; its two polled reads now come after the verify's read of 'close-1' (round 18: before it).} The events from the close on are pinned exactly. The counts, the note, the log and the re-press are as round 18 pinned them."""
    kw, cancel_event, reads, by_id = _LAG[case]
    _book, broker, ks = _switch(_entered(4), ordered=6, **kw)
    body, counts, actions = await _operator_press(ks)
    by_id_calls = [by_id] if by_id is not None else []
    assert broker.cancels_sent() == [cancel_event, *by_id_calls]
    assert ("kill.entry_cancel_by_id_err" in kill_log.events) is (by_id is not None)
    assert broker.close_calls == [("AAA", 4)]
    assert _reads_after_close(broker) == [_READ] * reads
    # P.101 review 19 — the cancel by id straight after the close, the
    # entry's reads after the verify's read of the close.
    assert _after_first_close(broker) == [
        ("close", "AAA", 4), *by_id_calls, ("read", "close-1", False), *([_READ] * reads),
    ]
    assert broker.filled == 6
    assert body["complete"] is False
    assert counts["pending_entries_rest_filled"] == 1
    assert counts["pending_entries_rest_filled_shares"] == 2
    assert counts["pending_entries_rest_working"] == 0
    assert counts["unverified"] == 1
    # Shares past the close are a position, not only an entry order.
    assert counts["unverified_entries_only"] == 0
    assert ks._entry_rest_seen.get("id:7") == 6
    assert ks._row_close_base.get("id:7") == 4
    assert ks._entry_rest_filled == {"id:7": 2}
    note = body["note"] or ""
    clause = _filled_clause(2)
    assert clause == (
        "; 2 shares that an entry order filled beyond what was closed for its "
        "trade were not closed by the kill"
    )
    assert note.count(clause) == 1
    assert note.index(_PLAIN_LEAD) < note.index(clause) < note.index("(1 unconfirmed)")
    assert _SETTLED_R15 not in note
    assert _CLOSE_COVERED_R16 not in note
    assert _REST_CLAUSE not in note
    assert "KILL_SWITCH_INCOMPLETE" in actions
    logged = _logged(kill_log, "kill.entry_rest_filled_after_close")
    assert [
        (kw_["order"], kw_["symbol"], kw_["filled"], kw_["close_covered"], kw_["filled_since"])
        for kw_ in logged
    ] == [("ent-7", "AAA", 6, 4, 2)]
    assert logged[0]["note"] == _AFTER_CLOSE_NOTE
    assert _logged(kill_log, "kill.entry_rest_filled_row_unclosed") == []
    # A re-press verifies the close and reports the shares again, unsold.
    mark = len(broker.events)
    body2, counts2, _a = await _operator_press(ks)
    assert broker.close_calls == [("AAA", 4)]
    assert broker.entry_calls(mark) == []
    assert counts2["positions_closed"] == 0
    assert counts2["pending_entries_rest_filled_shares"] == 2
    assert counts2["unverified"] == 1
    assert body2["complete"] is False
    assert (body2["note"] or "").count(clause) == 1
    assert len(_logged(kill_log, "kill.entry_rest_filled_after_close")) == 1


# ─────────────── (3) R14K-3 / CLAIM-1: shares of a row no close was sent for ───────────────


# what the leg-unreadable skip's read of 'ent-7' shows (the rest filled
# since the settle saw 4) -> (read step, still working, what the entry is
# known to have filled: P.101 review 16, was the shares filled since)
_UNCLOSED = {
    "filled_to_10": (("filled", 10), False, 10),
    "working_at_7": (("partially_filled", 7), True, 7),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_UNCLOSED))
async def test_shares_filled_for_a_row_no_close_was_sent_for_are_part_of_the_row(kill_log, case):
    """R14K-3 / CLAIM-1 — press 1: row 7 PENDING_FILL, its entry partially_filled 4 of 10; every cancel fails and the nested leg read fails, so the leg-unreadable skip sends no close (outcome 'unsettled'). The rest fills before the skip's read of 'ent-7', which shows it {filled 10; partially_filled 7}. No close went out, so those {6; 3} shares are part of the unclosed row: pending_entries_rest_filled 0 (shares 0), kill.entry_rest_filled_row_unclosed is logged with filled_since {6; 3} (kill.entry_rest_filled_after_close is not), and the note has no "not closed by the kill" clause. The row is unverified once (legs_unsettled 1). {Filled: the entry ended, nothing tracked; working: the row's settled qty is folded to 7 and still tracked.} Before: round 14 recorded them as shares filled after the kill settled the entry (pending_entries_rest_filled 1, "6 shares ... were not closed by the kill").

    P.101 review 16 — updated (same scenario, the round-16 outcome): the fold is REMOVED. Round 15 folded the shares into the row's settled qty and logged kill.entry_rest_filled_row_unclosed; when the same press's verify then retried a failed close for such a row, it re-sent the pre-fold qty and the shares were lost from the report (the kill read complete). Now the kill only records what the entry filled (``_entry_rest_seen`` {10; 7}); no close is out for the row (outcome 'unsettled', no ``_row_close_base``), so ``_derive_rest_filled`` records nothing for it: the row is unconfirmed as a whole (legs_unsettled 1, unverified 1, the plain lead, unverified_entries_only 0) and a later press that closes it measures the entry against that close. Neither kill.entry_rest_filled_row_unclosed nor kill.entry_rest_filled_after_close is logged, and nothing is reported as not closed. {Filled: the entry ended, nothing tracked; working: still tracked.}"""
    step, still_working, seen = _UNCLOSED[case]
    _book, broker, ks = _switch(
        _pending(), cancels=("fail", "fail", "fail"), nested_fails=True,
        reads=(None, None, step),
    )
    body, counts, _a = await _operator_press(ks)
    assert broker.close_calls == []
    assert broker.cancels_sent() == [("cancel", "ent-7", "failed")] * 3
    assert "kill.legs_unreadable_nothing_cancelled" in kill_log.events
    assert ks._row_outcomes["id:7"] == ("unsettled", None)
    assert counts["legs_unsettled"] == 1
    assert counts["pending_entries_rest_filled"] == 0
    assert counts["pending_entries_rest_filled_shares"] == 0
    assert counts["pending_entries_rest_working"] == (1 if still_working else 0)
    assert counts["unverified"] == 1
    assert counts["unverified_entries_only"] == 0
    assert body["complete"] is False
    note = body["note"] or ""
    assert _PLAIN_LEAD in note
    assert _NOT_CLOSED not in note
    assert _BOUGHT_R14 not in note
    assert (_REST_CLAUSE in note) is still_working
    # P.101 review 16 — no fold, and nothing recorded past a close.
    assert _logged(kill_log, "kill.entry_rest_filled_row_unclosed") == []
    assert _logged(kill_log, "kill.entry_rest_filled_after_close") == []
    assert ks._entry_rest_seen.get("id:7") == seen
    assert "id:7" not in ks._row_close_base
    assert "id:7" not in ks._entry_rest_filled
    assert ("id:7" in ks._entry_rest_working) is still_working


@pytest.mark.asyncio
async def test_a_re_press_closes_the_whole_row_once_its_legs_can_be_read(kill_log):
    """R14K-3 / CLAIM-1 — press 1 as above ('filled_to_10': the rest filled to 10 before the skip's read; no close; nothing reported as filled after the settle). The re-press can read the legs; row 7 is still PENDING_FILL and its entry reads filled 10: close_position(AAA, 10) — every share the row holds — and the kill is complete. Before: press 1 reported the 6 shares as "not closed by the kill" (pending_entries_rest_filled 1), and this re-press then sold them with the rest of the row."""
    _book, broker, ks = _switch(
        _pending(), cancels=("fail", "fail", "fail"), nested_fails=True,
        reads=(None, None, ("filled", 10)),
    )
    first = await _engage(ks)
    assert broker.close_calls == []
    assert first["pending_entries_rest_filled"] == 0
    assert first["pending_entries_rest_filled_shares"] == 0
    assert first["legs_unsettled"] == 1
    broker.nested_fails = False
    mark = len(broker.events)
    body, counts, _a = await _operator_press(ks)
    # The row's own settle reads it filled (no cancel of an ended entry).
    assert broker.entry_calls(mark) == [_READ]
    assert broker.close_calls == [("AAA", 10)]
    assert counts["positions_closed"] == 1
    assert counts["pending_entries_rest_filled"] == 0
    assert counts["pending_entries_rest_working"] == 0
    assert counts["unverified"] == 0
    assert body["complete"] is True
    assert body["note"] is None


# ─────────────── (4) R14K-3 booked: the row booked between the presses ───────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("press1", ["rest_still_working", "rest_filled_before_the_skip_read"])
async def test_a_row_booked_between_the_presses_is_closed_in_full_and_complete(kill_log, press1):
    """R14K-3 booked — press 1: row 7 PENDING_FILL 4 of 10, every cancel fails and the nested leg read fails (no close, outcome 'unsettled'); the skip's read shows the rest {still working at 4 (tracked, settled 4); filled to 10 (ended; folded, not reported)}. Between the presses the entry fills to 10 and the stream books row 7 ENTERED at 10. The re-press {re-checks the tracked entry: its cancel is refused (ended) and its read shows 6 past the settled 4 — with the row's earlier outcome 'unsettled' those are folded (kill.entry_rest_filled_row_unclosed), not recorded as filled after the kill; there is nothing to re-check}. The row loop then closes the booked 10 (close_position(AAA, 10)) and the kill is complete: pending_entries_rest_filled 0, nothing tracked. Before: round 14 recorded 6 shares as filled after the kill settled the entry (at the re-check, or at press 1's skip read) and kept reporting them as not closed after closing all 10 (not complete).

    P.101 review 16 — updated: no fold. Press 1 records what the entry filled ({4; 10}, ``_entry_rest_seen``) and nothing else (no close out). On the re-press {the re-check's read shows it filled 10 (seen 10) and ends the rest, and nothing is logged}; the booked row's close covers 10 (``_row_close_base`` 10), and its entry is then read once after the close, as every booked row's entry now is (the extra plain read: round 15 read a booked row's entry only when the snapshot listed it or it was tracked). Seen 10 against the 10 the close covered: nothing past the close (no kill.entry_rest_filled_after_close, and neither press logs kill.entry_rest_filled_row_unclosed), complete. The verdict and the close are as round 15 pinned them.

    P.101 review 19 — updated: a re-press no longer re-checks the tracked entry before its closes. {rest_still_working: the entry press 1 left tracked joins the post-close cancel pass, merged with the booked row's own follow-up into one item: one cancel of 'ent-7' by its id, straight after close_position(AAA, 10) and with no read first (refused 422: it has filled; kill.entry_cancel_by_id_err), then one read after the verify's read of 'close-1' (filled 10: ended); round 18 cancelled and read it before the close and read it again after the close. rest_filled_before_the_skip_read: nothing tracked, so no cancel; the booked row's one read now comes after the verify's read of 'close-1' (round 18: before it).} The events from the close on are pinned exactly. The verdict, the close and the records are as round 18 pinned them."""
    working = press1 == "rest_still_working"
    book, broker, ks = _switch(
        _pending(), cancels=("fail", "fail", "fail"), nested_fails=True,
        reads=(() if working else (None, None, ("filled", 10))),
    )
    first = await _engage(ks)
    assert broker.close_calls == []
    assert first["pending_entries_rest_working"] == (1 if working else 0)
    assert first["pending_entries_rest_filled"] == 0
    assert ks._entry_rest_seen.get("id:7") == (4 if working else 10)
    assert "id:7" not in ks._row_close_base
    assert _logged(kill_log, "kill.entry_rest_filled_row_unclosed") == []
    # Between the presses: the rest filled and the stream booked the row.
    broker.status, broker.filled = "filled", 10
    broker.nested_fails = False
    book.rows[7].sm_state = "ENTERED"
    book.rows[7].qty = 10
    kill_log.records.clear()
    mark = len(broker.events)
    body, counts, _a = await _operator_press(ks)
    # P.101 review 19 — no re-check before the close: the tracked entry is
    # cancelled once after the close (refused: it filled) and, with the
    # booked row's own follow-up merged into the same item, read once, after
    # the verify's read of the close.
    by_id = [("cancel", "ent-7", "refused")] if working else []
    assert broker.entry_calls(mark) == [*by_id, _READ]
    assert _reads_after_close(broker) == [_READ]
    assert _after_first_close(broker) == [
        ("close", "AAA", 10), *by_id, ("read", "close-1", False), _READ,
    ]
    # P.101 review 20 — the 422 is logged as a refusal, not an error.
    assert ("kill.entry_cancel_by_id_refused" in kill_log.events) is working
    assert "kill.entry_cancel_by_id_err" not in kill_log.events
    assert _logged(kill_log, "kill.entry_rest_filled_row_unclosed") == []
    assert _logged(kill_log, "kill.entry_rest_filled_after_close") == []
    assert ks._entry_rest_seen.get("id:7") == 10
    assert ks._row_close_base.get("id:7") == 10
    assert ks._entry_rest_filled == {}
    assert broker.close_calls == [("AAA", 10)]
    assert counts["positions_closed"] == 1
    assert counts["pending_entries_rest_filled"] == 0
    assert counts["pending_entries_rest_filled_shares"] == 0
    assert counts["pending_entries_rest_working"] == 0
    assert counts["unverified"] == 0
    assert body["complete"] is True
    assert body["note"] is None


# ─────────────── (5) a re-press after a close that went out ───────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("close", ["submitted", "timeout"])
async def test_shares_filled_after_a_sent_close_are_reported_with_the_filled_wording(kill_log, close):
    """review 15 — press 1: row 7 PENDING_FILL 4 of 10, every cancel fails; close_position(AAA, 4) is {sent (outcome 'submitted'); timed out (outcome 'timeout': it may have landed)} and the rest stays tracked. Between the presses 3 more shares fill and the entry is cancelled (7 filled). The re-press's re-check (its cancel refused: ended) reads 3 shares past the settled 4; a close had gone out for the row, so they are shares the kill did not close: pending_entries_rest_filled 1, pending_entries_rest_filled_shares 3, pending_entries_rest_working 0, unverified 1, not complete, and nothing is sold. These counts are as in round 14. What is new is the wording: the note says "3 shares that an entry order filled after the kill settled it were not closed by the kill" and the log (kill.entry_rest_filled_after_close) says "the entry filled more" — round 14 said "bought" (a short entry sells), so this fails on the pre-round-15 code for the wording only.

    P.101 review 16 — updated: the close press 1 sent for the row (or that timed out: it may have landed) covered 4 (``_row_close_base``, recorded for 'submitted' and 'timeout'); the re-check's read shows the entry filled 7 (``_entry_rest_seen``), and the 3 past the close are derived after the verify. The counts and calls are as before. The clause now reads "; 3 shares that an entry order filled beyond what the kill's close covered were not closed by the kill" (round 15: "... filled after the kill settled it ..."), and the log carries filled 7 and close_covered 4 with the note "the entry filled more than the kill's close for the row covered; the kill did not close those shares" (round 15: "the entry filled more after the kill settled its filled part; ...").

    P.101 review 17 — updated: the clause now reads "; 3 shares that an entry order filled beyond what was closed for its trade were not closed by the kill" (round 16: "... beyond what the kill's close covered ...", gone from the note) and the log's note "the entry filled more than was closed for its trade; the kill did not close those shares". The retry clause names timed-out closes only when this press held one back: {submitted: skipped_prior_timeouts 0 and the clause is "; this press re-attempted the flatten" alone, straight before the unconfirmed count (round 16 always added ", and closes that timed out earlier were NOT re-sent (they may have landed)"); timeout: the row's close timed out on press 1 and is not re-sent, skipped_prior_timeouts 1, and the clause names it}. The counts and calls are as before."""
    _book, broker, ks = _switch(
        _pending(), cancels=("fail", "fail", "fail"), close_timeout=(close == "timeout"),
    )
    first = await _engage(ks)
    assert broker.close_calls == [("AAA", 4)]
    assert first["pending_entries_rest_working"] == 1
    assert ks._row_outcomes["id:7"][0] == close
    assert ks._row_close_base.get("id:7") == 4
    broker.status, broker.filled = "canceled", 7
    mark = len(broker.events)
    body, counts, actions = await _operator_press(ks)
    assert broker.entry_calls(mark) == [("cancel", "ent-7", "refused"), _READ]
    assert broker.close_calls == [("AAA", 4)]
    assert counts["positions_closed"] == 0
    assert counts["pending_entries_rest_filled"] == 1
    assert counts["pending_entries_rest_filled_shares"] == 3
    assert counts["pending_entries_rest_working"] == 0
    assert counts["unverified"] == 1
    assert counts["unverified_entries_only"] == 0
    assert ks._entry_rest_seen.get("id:7") == 7
    assert ks._row_close_base.get("id:7") == 4
    assert body["complete"] is False
    note = body["note"] or ""
    clause = _filled_clause(3)
    assert clause == (
        "; 3 shares that an entry order filled beyond what was closed for its "
        "trade were not closed by the kill"
    )
    assert note.count(clause) == 1
    assert _BOUGHT_R14 not in note
    assert _SETTLED_R15 not in note
    assert _CLOSE_COVERED_R16 not in note
    # P.101 review 17 — the timed-out closes are named only after a close
    # that timed out (this press held it back).
    timed_out = close == "timeout"
    assert counts["skipped_prior_timeouts"] == (1 if timed_out else 0)
    retry = _RETRY_TIMEOUTS_CLAUSE if timed_out else _RETRY_CLAUSE
    assert note.count(retry + " (1 unconfirmed)") == 1
    assert ("timed out earlier" in note) is timed_out
    assert note.index(_PLAIN_LEAD) < note.index(clause) < note.index(retry)
    assert "KILL_SWITCH_INCOMPLETE" in actions
    logged = _logged(kill_log, "kill.entry_rest_filled_after_close")
    assert [
        (kw["order"], kw["symbol"], kw["filled"], kw["close_covered"], kw["filled_since"])
        for kw in logged
    ] == [("ent-7", "AAA", 7, 4, 3)]
    assert logged[0]["note"] == _AFTER_CLOSE_NOTE
    assert _logged(kill_log, "kill.entry_rest_filled_row_unclosed") == []


# ─────────────── (6) CRITIC-2: an unfilled entry the residual sweep could not cancel ───────────────


# how the residual sweep's attempt at 'ent-9' ends -> (broker kw, module
# patches, the calls on 'ent-9', cancel_timeouts, the log event, P.101
# review 18: the read after every cancel — how the cancel went, the read's
# state, residual_entries_uncancelled, residual_entries_unread)
_UNCANCELLED = {
    # The read shows it still working with nothing filled.
    "cancel_500": (
        {"residual": {"ent-9": "fail"}, "residual_reads": {"ent-9": ("new", 0)}}, {},
        [("cancel", "ent-9", "failed"), ("read", "ent-9", False)], 0,
        "kill.residual_cancel_failed",
        "failed", "working", 1, 0,
    ),
    "cancel_timeout": (
        {"residual": {"ent-9": "timeout"}, "residual_reads": {"ent-9": ("new", 0)}}, {},
        [("cancel", "ent-9", "timed_out"), ("read", "ent-9", False)], 1,
        "kill.residual_cancel_timeout",
        "timed_out", "working", 1, 0,
    ),
    # The breaker, open from row 7's close on, refuses the read too.
    # P.103 round 22 — deferred behind the verify (R1), where the breaker
    # is still waiting, so not sent: kill.late_residual_cancels_stopped
    # (round 21: kill.residual_entry_sweep_stopped). Same calls and counts.
    "breaker_open": (
        {"breaker_after_close": True, "residual_reads": {"ent-9": "circuit"}}, {},
        [("read", "ent-9", False)], 0, "kill.late_residual_cancels_stopped",
        "not_sent", "unknown", 0, 1,
    ),
    # No grace left for the read either: not made.
    "past_the_budget_grace": (
        {}, {"KILL_RESIDUAL_GRACE_S": -1.0e6},
        [], 0, "kill.residual_entry_sweep_stopped",
        "not_sent", "unknown", 0, 1,
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_UNCANCELLED))
async def test_an_unfilled_entry_the_residual_sweep_could_not_cancel_is_counted(kill_log, monkeypatch, case):
    """CRITIC-2 — row 7 settles cleanly (its cancel lands; the filled 4 are closed). The open-order snapshot also lists 'ent-9', an unfilled entry of this install on BBB that belongs to no open row. The residual sweep's cancel of it {fails with a 500; times out; is never sent: the breaker opened after row 7's close; is never sent: the sweep is past the budget grace}. It can still fill after the kill: residual_entries_uncancelled 1, unverified 1, NOT complete, the note says an unfilled entry order of this install could not be cancelled and may still fill (check the open orders at your broker), before the unconfirmed count. Before: it was left out of the report (no such count) and the kill read complete.

    P.101 review 16 — updated: the one unconfirmed item is an entry order that may still fill, and row 7's close is confirmed (unverified_entries_only 1), so the note now leads with "not every entry order of this install was confirmed ended (no position close is unconfirmed)" (round 15: "the broker did not confirm every position closed"). The counts, the calls on 'ent-9' and the uncancelled clause are as round 15 pinned them; nothing else is counted (residual_entries_partially_filled, residual_entries_filled_unowned and open_orders_unread 0).

    P.101 review 17 — updated: the uncancelled clause now reads "; an unfilled entry order of this install was not confirmed cancelled and may still fill (check the open orders at your broker)" (round 16: "... could not be cancelled ...", gone from the note); it is count-aware (the plural is pinned in test_the_kill_note_names_an_unfilled_entry_that_could_not_be_cancelled). No cancel of 'ent-9' was accepted, so the sweep's new read after an accepted cancel does not run (no read of 'ent-9', residual_entries_unread 0). The counts and calls are as before.

    P.101 review 18 — updated: 'ent-9' is now READ after every cancel has gone out, however its cancel went (round 17 counted it uncancelled without a read), and counted by that read. {cancel_500, cancel_timeout: the failed / timed-out cancel is followed by one plain read of 'ent-9', which shows it still working with nothing filled (new, 0): residual_entries_uncancelled 1, unverified_entries_only 1, the entries-only lead and the uncancelled clause, as round 17 pinned them; breaker_open: no cancel is sent, and the read that follows is refused by the breaker (open since row 7's close; the harness scripts the real client's AlpacaCircuitOpen): residual_entries_unread 1, residual_entries_uncancelled 0; past_the_budget_grace: no cancel and, with no grace left, no read either: residual_entries_unread 1.} An order neither confirmed cancelled nor read may have filled, so {breaker_open, past_the_budget_grace} are not entries-only (unverified_entries_only 0): the plain lead and the clause "; an entry order of this install with no open trade was not confirmed cancelled and could not be read: it may have filled (a position no trade holds) or may still fill (check your broker's positions and open orders)". kill.residual_entry_read is logged once for 'ent-9' with how {failed, timed_out, not_sent, not_sent}, the read's state and verdict, and filled_qty (None when nothing was read). unverified 1, not complete, cancel_timeouts and the sweep's own log as before.

    P.103 round 22 — updated: in the breaker_open case the sweep no longer stops with its own log (kill.residual_entry_sweep_stopped): the open breaker defers 'ent-9' behind the verify, where it is still not sent (kill.late_residual_cancels_stopped, not_sent 1). The calls, reads and counts are as before."""
    (kw, patches, calls, cancel_timeouts, event,
     how, state, uncancelled, unread) = _UNCANCELLED[case]
    for k, v in patches.items():
        monkeypatch.setattr(ks_mod, k, v)
    _book, broker, ks = _switch(
        _pending(), cancels=("lands",), extra_open=(_residual_entry(),), **kw,
    )
    body, counts, actions = await _operator_press(ks)
    assert broker.close_calls == [("AAA", 4)]
    assert [e for e in broker.events if e[1] == "ent-9"] == calls
    assert body["complete"] is False
    assert counts["unverified"] == 1
    assert counts["unverified_entries_only"] == uncancelled
    assert counts["residual_entries_uncancelled"] == uncancelled
    assert counts["residual_entries_unread"] == unread
    assert counts["residual_entries_partially_filled"] == 0
    assert counts["residual_entries_filled_unowned"] == 0
    assert counts["open_orders_unread"] == 0
    assert counts["residual_entries_canceled"] == 0
    assert counts["cancel_timeouts"] == cancel_timeouts
    assert counts["pending_entries_rest_working"] == 0
    assert counts["breaker_open"] is False
    note = body["note"] or ""
    lead, clause, other_lead = (
        (_ENTRIES_ONLY_LEAD, _UNCANCELLED_CLAUSE, _PLAIN_LEAD) if uncancelled
        else (_PLAIN_LEAD, _RESIDUAL_UNREAD_CLAUSE, _ENTRIES_ONLY_LEAD)
    )
    assert note.count(clause) == 1
    assert note.index(lead) < note.index(clause) < note.index("(1 unconfirmed)")
    assert [c for c in (_UNCANCELLED_CLAUSE, _RESIDUAL_UNREAD_CLAUSE) if c in note] == [clause]
    assert other_lead not in note
    assert _UNCANCELLED_R16 not in note
    assert _RESIDUAL_UNREAD_R17 not in note
    assert _REST_CLAUSE not in note
    assert "KILL_SWITCH_INCOMPLETE" in actions
    assert event in kill_log.events
    # P.101 review 18 — the read after every cancel, and its verdict.
    assert _logged(kill_log, "kill.residual_entry_read") == [{
        "order": "ent-9", "symbol": "BBB", "how": how, "state": state,
        "verdict": "working" if uncancelled else "unread",
        "filled_qty": 0 if uncancelled else None,
    }]


@pytest.mark.asyncio
async def test_the_residual_sweep_keeps_counting_after_it_stops(kill_log):
    """CRITIC-2 — two unfilled entries of this install with no open row, 'ent-9' (BBB) and 'ent-10' (CCC). The sweep's cancel of 'ent-9' fails with a 500 and the broker's circuit breaker is open from then on, so the sweep stops before 'ent-10' (no cancel sent) but still counts it: residual_entries_uncancelled 2, unverified 2, not complete; kill.residual_entry_sweep_stopped is logged once. Before: the sweep broke off at the stop and neither entry was counted (complete).

    P.101 review 18 — updated: both orders are now READ after the sweep's cancels, 'ent-9' (its cancel failed) then 'ent-10' (never sent a cancel); round 17 counted both uncancelled without a read. The breaker is still open, so both reads are refused (the harness scripts the real client's AlpacaCircuitOpen): neither order is confirmed cancelled or read, and either may have filled, so both are residual_entries_unread (2; residual_entries_uncancelled 0, unverified_entries_only 0). kill.residual_entry_read is logged for each, in that order, with how failed / not_sent and verdict unread. The sweep still counts the order past its stop: unverified 2, not complete, kill.residual_entry_sweep_stopped once. Pressed through the endpoint (round 17: the switch's own press, with the same counts) so the note is pinned too: the plain lead and "; 2 entry orders of this install with no open trade were not confirmed cancelled and could not be read: they may have filled (a position no trade holds) or may still fill (check your broker's positions and open orders)", before "(2 unconfirmed)".

    P.103 round 22 — updated: the sweep no longer stops and logs kill.residual_entry_sweep_stopped. 'ent-9''s failed cancel defers 'ent-10' behind the verify (kill.residual_entry_cancels_deferred once); the breaker is still open there, so 'ent-10' is not sent (kill.late_residual_cancels_stopped, not_sent 1). The calls, reads and counts are as before."""
    _book, broker, ks = _switch(
        _pending(), cancels=("lands",),
        extra_open=(_residual_entry(), _residual_entry("ent-10", 10, "CCC")),
        residual={"ent-9": "fail_trips"},
        residual_reads={"ent-9": "circuit", "ent-10": "circuit"},
    )
    body, res, _actions = await _operator_press(ks)
    assert broker.close_calls == [("AAA", 4)]
    assert [e for e in broker.events if e[1] in ("ent-9", "ent-10")] == [
        ("cancel", "ent-9", "failed"),
        ("read", "ent-9", False), ("read", "ent-10", False),
    ]
    assert kill_result_incomplete(res) is True
    assert res["unverified"] == 2
    assert res["residual_entries_unread"] == 2
    assert res["residual_entries_uncancelled"] == 0
    assert res["unverified_entries_only"] == 0
    # P.103 round 22 — the sweep's first failed cancel now defers the rest
    # behind the verify (R1); the breaker is still open there, so 'ent-10'
    # is not sent (round 21: kill.residual_entry_sweep_stopped). Same calls,
    # reads and counts.
    assert kill_log.events.count("kill.residual_entry_sweep_stopped") == 0
    assert kill_log.events.count("kill.residual_entry_cancels_deferred") == 1
    assert _logged(kill_log, "kill.late_residual_cancels_stopped")[0]["not_sent"] == 1
    assert [
        (kw["order"], kw["how"], kw["state"], kw["verdict"])
        for kw in _logged(kill_log, "kill.residual_entry_read")
    ] == [
        ("ent-9", "failed", "unknown", "unread"),
        ("ent-10", "not_sent", "unknown", "unread"),
    ]
    assert body["complete"] is False
    note = body["note"] or ""
    assert note.count(_RESIDUAL_UNREAD_CLAUSE_2) == 1
    assert note.index(_PLAIN_LEAD) < note.index(_RESIDUAL_UNREAD_CLAUSE_2) < note.index("(2 unconfirmed)")
    assert _UNCANCELLED_CLAUSE_2 not in note


# how the refused cancel's read of 'ent-9' answers (P.101 review 16)
_REFUSED_READ = {"reject": ("canceled", 0), "missing": ("expired", 0)}


@pytest.mark.asyncio
@pytest.mark.parametrize("refusal", ["reject", "missing"])
async def test_an_entry_whose_residual_cancel_is_refused_as_ended_is_not_counted(kill_log, refusal):
    """CRITIC-2 control — the residual sweep's cancel of the unfilled 'ent-9' is refused {422 not cancelable; 404 not found}: the order already ended, so nothing can fill. Not counted (residual_entries_uncancelled 0), unverified 0, complete.

    P.101 review 16 — updated (no longer a control): a 404/422 refusal of the residual cancel is now READ, because the entry may have FILLED before the cancel (shares no row holds). Here the one plain read of 'ent-9' after the refused cancel shows it {canceled; expired} with nothing filled: nothing is counted (residual_entries_uncancelled 0, residual_entries_filled_unowned 0), unverified 0, complete, as before. Before: no read (the refusal alone was taken as the end). The filled and unreadable outcomes of that read are pinned in test_a_residual_cancel_refused_as_ended_is_read_and_counted_when_it_filled_or_may_still_work."""
    _book, broker, ks = _switch(
        _pending(), cancels=("lands",), extra_open=(_residual_entry(),),
        residual={"ent-9": refusal}, residual_reads={"ent-9": _REFUSED_READ[refusal]},
    )
    res = await _engage(ks)
    assert [e for e in broker.events if e[1] == "ent-9"] == [
        ("cancel", "ent-9", "refused"), ("read", "ent-9", False),
    ]
    assert res["residual_entries_uncancelled"] == 0
    assert res["residual_entries_filled_unowned"] == 0
    assert res["residual_entries_canceled"] == 0
    assert res["unverified"] == 0
    assert kill_result_incomplete(res) is False
    assert "kill.residual_entry_filled_unowned" not in kill_log.events
    assert "kill.residual_cancel_refused_unconfirmed" not in kill_log.events


# what the read of 'ent-9' after its refused residual cancel shows ->
# (read step, residual_entries_filled_unowned, residual_entries_uncancelled,
# residual_entries_unread (P.101 review 17), unverified_entries_only, the
# lead, the note's clause, the log event, P.101 review 18: the read's state,
# verdict and filled_qty in kill.residual_entry_read)
_REFUSED_THEN = {
    "filled_before_the_cancel": (
        ("filled", 5), 1, 0, 0, 0, _PLAIN_LEAD, _FILLED_UNOWNED_CLAUSE,
        "kill.residual_entry_filled_unowned", "ended", "filled", 5,
    ),
    "canceled_after_a_partial_fill": (
        ("canceled", 2), 1, 0, 0, 0, _PLAIN_LEAD, _FILLED_UNOWNED_CLAUSE,
        "kill.residual_entry_filled_unowned", "ended", "filled", 2,
    ),
    # P.101 review 17 — unread, not uncancelled: it may have filled.
    # P.101 review 18 — logged as kill.residual_entry_read (round 17:
    # kill.residual_cancel_refused_unread).
    "read_fails": (
        "fail", 0, 0, 1, 0, _PLAIN_LEAD, _RESIDUAL_UNREAD_CLAUSE,
        "kill.residual_entry_read", "unknown", "unread", None,
    ),
    # P.101 review 18 — logged as kill.residual_entry_read (round 17:
    # kill.residual_cancel_refused_unconfirmed).
    "still_pending_cancel": (
        ("pending_cancel", 0), 0, 1, 0, 1, _ENTRIES_ONLY_LEAD, _UNCANCELLED_CLAUSE,
        "kill.residual_entry_read", "working", "working", 0,
    ),
}
_REFUSED_CLAUSES = (_FILLED_UNOWNED_CLAUSE, _UNCANCELLED_CLAUSE, _RESIDUAL_UNREAD_CLAUSE)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_REFUSED_THEN))
async def test_a_residual_cancel_refused_as_ended_is_read_and_counted_when_it_filled_or_may_still_work(kill_log, case):
    """P.101 review 16 (the 422 read) — row 7 settles cleanly; the residual sweep's cancel of 'ent-9' (this install's entry on BBB, no open row, listed unfilled) is refused 422 (not cancelable), and the read that follows shows it {filled 5; canceled with 2 filled; the read fails; pending_cancel with nothing filled}. {Filled shares are a position no row holds: residual_entries_filled_unowned 1 (kill.residual_entry_filled_unowned, with its filled_qty), in unverified, the plain lead (a position is unconfirmed, unverified_entries_only 0), and the note says "; an entry order of this install filled before the kill could cancel it and has no open trade, so the kill did not close it (check your broker's positions)". An order that cannot be read, or still works, may still fill: residual_entries_uncancelled 1 (kill.residual_cancel_refused_unconfirmed), the entries-only lead and the uncancelled clause.} unverified 1, NOT complete, the kill sells nothing for BBB. Before: the refusal was taken as the end of the order (no read) and the kill read complete.

    P.101 review 17 — updated (read_fails, and the uncancelled wording for still_pending_cancel; the two filled cases only gain the new residual_entries_unread key, 0): {read_fails: an order that cannot be read may have FILLED (a position no trade holds) as well as still work, so it is now residual_entries_unread 1 (in unverified; residual_entries_uncancelled 0, unverified_entries_only 0), the note keeps the plain lead and says "; an entry order of this install with no open trade could not be read after the kill tried to cancel it: it may have filled (a position no trade holds) or may still fill (check your broker's positions and open orders)", and kill.residual_cancel_refused_unread is logged with the refusal's error (round 16: residual_entries_uncancelled, the entries-only lead and kill.residual_cancel_refused_unconfirmed); still_pending_cancel: the uncancelled clause now reads "; an unfilled entry order of this install was not confirmed cancelled and may still fill (check the open orders at your broker)" (round 16: "... could not be cancelled ...")}. Only the one clause of the three is in the note.

    P.101 review 18 — updated (the logs of every case, and the unread wording for read_fails; the counts, calls, leads and the other clauses are as round 17 pinned them): the read of every order the sweep counts now logs kill.residual_entry_read (order, symbol, how "refused", the read's state, its verdict, filled_qty), once for 'ent-9': {filled_before_the_cancel: ended / filled / 5; canceled_after_a_partial_fill: ended / filled / 2; read_fails: unknown / unread / None; still_pending_cancel: working / working / 0}. kill.residual_entry_filled_unowned also carries how "refused". Round 17's kill.residual_cancel_refused_unread (read_fails, with the refusal's error) and kill.residual_cancel_refused_unconfirmed (still_pending_cancel) are gone: read_fails and still_pending_cancel log only kill.residual_entry_read. read_fails: the clause now reads "; an entry order of this install with no open trade was not confirmed cancelled and could not be read: it may have filled (a position no trade holds) or may still fill (check your broker's positions and open orders)" (round 17: "... could not be read after the kill tried to cancel it ...", gone from the note)."""
    (step, filled_unowned, uncancelled, unread, entries_only, lead, clause, event,
     state, verdict, filled_qty) = _REFUSED_THEN[case]
    _book, broker, ks = _switch(
        _pending(), cancels=("lands",), extra_open=(_residual_entry(),),
        residual={"ent-9": "reject"}, residual_reads={"ent-9": step},
    )
    body, counts, actions = await _operator_press(ks)
    assert broker.close_calls == [("AAA", 4)]
    assert [e for e in broker.events if e[1] == "ent-9"] == [
        ("cancel", "ent-9", "refused"), ("read", "ent-9", False),
    ]
    assert counts["residual_entries_filled_unowned"] == filled_unowned
    assert counts["residual_entries_uncancelled"] == uncancelled
    assert counts["residual_entries_partially_filled"] == 0
    assert counts["residual_entries_canceled"] == 0
    assert counts["unverified"] == 1
    assert counts["unverified_entries_only"] == entries_only
    assert body["complete"] is False
    assert "KILL_SWITCH_INCOMPLETE" in actions
    note = body["note"] or ""
    assert note.count(clause) == 1
    assert note.index(lead) < note.index(clause) < note.index("(1 unconfirmed)")
    assert [c for c in _REFUSED_CLAUSES if c in note] == [clause]
    assert _UNCANCELLED_R16 not in note
    assert _RESIDUAL_UNREAD_R17 not in note
    logged = _logged(kill_log, event)
    assert [kw["order"] for kw in logged] == ["ent-9"]
    if filled_unowned:
        assert logged[0]["filled_qty"] == step[1]
        assert logged[0]["symbol"] == "BBB"
        # P.101 review 18 — with how the cancel went.
        assert logged[0].get("how") == "refused"
    # P.101 review 18 — every read of a counted residual order is logged,
    # whatever it shows; round 17's refusal-specific events are gone.
    assert _logged(kill_log, "kill.residual_entry_read") == [{
        "order": "ent-9", "symbol": "BBB", "how": "refused", "state": state,
        "verdict": verdict, "filled_qty": filled_qty,
    }]
    assert "kill.residual_cancel_refused_unread" not in kill_log.events
    assert "kill.residual_cancel_refused_unconfirmed" not in kill_log.events
    assert counts["residual_entries_unread"] == unread


@pytest.mark.asyncio
async def test_an_own_rows_entry_whose_residual_cancel_fails_is_not_counted_there(kill_log):
    """CRITIC-2 control — row 7's own entry 'ent-7' is unfilled (new) and every cancel of it fails: the per-row cancel, the settle's cancel and the residual sweep's. The row is reported per row (pending_entries_unverified 1) and is not counted again by the sweep: residual_entries_uncancelled 0, unverified 1."""
    _book, broker, ks = _switch(_pending(), status="new", filled=0)
    res = await _engage(ks)
    assert broker.close_calls == []
    assert broker.cancels_sent() == [("cancel", "ent-7", "failed")] * 3
    assert res["pending_entries_unverified"] == 1
    assert res.get("residual_entries_uncancelled", 0) == 0
    assert res["unverified"] == 1
    assert kill_result_incomplete(res) is True


# ─────────────── (7) the residual partly-filled count (removed in round 15, back in round 16) ───────────────


@pytest.mark.asyncio
async def test_a_residual_partly_filled_entry_of_no_open_row_is_left_working_and_counted(kill_log):
    """review 15 — row 7 settles cleanly and the snapshot also lists 'ent-9', this install's entry on BBB (no open row) partially_filled 2 of 5. It is still left alone (never cancelled: part of it is a position; kill.residual_entry_partially_filled_left), and the result no longer carries round 14's residual_entries_partially_filled key; it is not an unfilled entry, so residual_entries_uncancelled is 0. Before: the key was there (1).

    P.101 review 16 — updated and renamed (was test_the_residual_partly_filled_count_is_gone_from_the_result): round 16 RESTORES the count. Such an entry is still left working (no cancel or read of 'ent-9'), but its rest can fill after the kill and what it filled is held by no row, so it is counted: residual_entries_partially_filled 1, in unverified (1), NOT complete (round 15 dropped the count and the kill read complete). Its log says counted True. It is not an unfilled entry (residual_entries_uncancelled 0), and a position no row holds is unconfirmed, so the note keeps the plain lead (unverified_entries_only 0) and says "; a partly filled entry order of this install with no open trade was left working: its rest may still fill, and what it filled is held by no trade (check your broker's positions and open orders)" before the unconfirmed count; it is not the rest clause of a row's entry.

    P.101 review 19 — updated: the clause now reads "; a partly filled entry order of this install with no open trade may still be working: its rest may still fill, and what it filled is held by no trade (check your broker's positions and open orders)" (round 18: "... was left working: ...", gone from the note): the count also takes an entry whose cancel did not end it, or whose last read showed it working before a read failed. The entry, the count, the log and the clause's place are as round 18 pinned them."""
    _book, broker, ks = _switch(
        _pending(), cancels=("lands",),
        extra_open=(_residual_entry(status="partially_filled", filled=2),),
    )
    body, res, actions = await _operator_press(ks)
    assert [e for e in broker.events if e[1] == "ent-9"] == []
    assert broker.close_calls == [("AAA", 4)]
    assert res["residual_entries_partially_filled"] == 1
    assert res["residual_entries_uncancelled"] == 0
    assert res["residual_entries_filled_unowned"] == 0
    assert res["unverified"] == 1
    assert res["unverified_entries_only"] == 0
    assert kill_result_incomplete(res) is True
    assert body["complete"] is False
    assert "KILL_SWITCH_INCOMPLETE" in actions
    logged = _logged(kill_log, "kill.residual_entry_partially_filled_left")
    assert [(kw["order"], kw["symbol"], kw["counted"]) for kw in logged] == [("ent-9", "BBB", True)]
    note = body["note"] or ""
    assert note.count(_PARTIAL_CLAUSE) == 1
    assert note.index(_PLAIN_LEAD) < note.index(_PARTIAL_CLAUSE) < note.index("(1 unconfirmed)")
    # P.101 review 19 — round 18's wording is gone.
    assert _PARTIAL_R18 not in note
    assert _REST_CLAUSE not in note
    assert _UNCANCELLED_CLAUSE not in note


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("n", "clause"), [(1, _PARTIAL_CLAUSE), (2, _PARTIAL_CLAUSE_2)], ids=["one", "two"],
)
async def test_the_kill_note_names_a_residual_partly_filled_entry_in_its_own_clause(n, clause):
    """control.py — a counts dict carrying residual_entries_partially_filled (and no pending_entries_rest_working) gets no rest clause. Before: that key alone added "part of an entry order may still be working".

    P.101 review 16 — updated and renamed (was test_the_kill_note_rest_clause_no_longer_reads_the_removed_count): the count is back, with its own clause (``_residual_clauses``), still not the rest clause of a row's entry. residual_entries_partially_filled {1; 2}: the note says, once, {"; a partly filled entry order of this install with no open trade was left working: its rest may still fill, and what it filled is held by no trade (check your broker's positions and open orders)"; "; 2 partly filled entry orders of this install with no open trade were left working: their rest may still fill, and what they filled is held by no trade (check your broker's positions and open orders)"}, after the plain lead and before the unconfirmed count. Neither the rest clause ("part of an entry order") nor the uncancelled clause, and no "(check the open orders at your broker)". Before (round 15): the key was ignored (no clause at all).

    P.101 review 19 — updated: {1; 2} now read {"; a partly filled entry order of this install with no open trade may still be working: its rest may still fill, and what it filled is held by no trade (check your broker's positions and open orders)"; "; 2 partly filled entry orders of this install with no open trade may still be working: their rest may still fill, and what they filled is held by no trade (check your broker's positions and open orders)"} (round 18: "... was left working ..." / "... were left working ...", gone from the note): the count also takes an entry whose cancel did not end it, or whose last read showed it working before a read failed. The place and everything else are as round 16 pinned them."""
    counts = _counts(
        pending_entries_breaker_refused=0, pending_entries_unverified=0,
        residual_entries_partially_filled=n, unverified=n,
    )
    body = await kill_endpoint(_request(kill_switch=_CountsSwitch(counts)))
    note = body["note"] or ""
    assert note.count(clause) == 1
    assert note.index(_PLAIN_LEAD) < note.index(clause) < note.index(f"({n} unconfirmed)")
    assert [c for c in (_PARTIAL_CLAUSE, _PARTIAL_CLAUSE_2) if c in note] == [clause]
    assert _PARTIAL_R18 not in note
    assert "part of an entry order" not in note
    assert _UNCANCELLED_CLAUSE not in note
    assert "open orders at your broker" not in note
    assert body["complete"] is False


# ─────────────── (8) control.py: the kill note's clauses ───────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("extra", "clause"),
    [
        ({"pending_entries_rest_filled": 1, "pending_entries_rest_filled_shares": 3}, _filled_clause(3)),
        ({"pending_entries_rest_filled": 1, "pending_entries_rest_filled_shares": 1}, _filled_clause(1)),
        ({"pending_entries_rest_filled": 2, "pending_entries_rest_filled_shares": 5}, _filled_clause(5, rows=2)),
        ({"pending_entries_rest_filled": 3, "pending_entries_rest_filled_shares": 4}, _filled_clause(4, rows=3)),
        ({"pending_entries_rest_filled_shares": 2}, _filled_clause(2)),
        ({"pending_entries_rest_filled": 1}, _filled_generic()),
        ({"pending_entries_rest_filled": 2, "pending_entries_rest_filled_shares": 0}, _filled_generic(rows=2)),
        ({"pending_entries_rest_filled": 2, "pending_entries_rest_filled_shares": "n/a"}, _filled_generic(rows=2)),
    ],
    ids=[
        "one_entry_plural", "one_entry_singular", "two_entries_plural",
        "three_entries_four_shares", "shares_only", "one_entry_no_shares",
        "two_entries_no_shares", "two_entries_unreadable_shares",
    ],
)
async def test_the_rest_filled_clause_says_filled_and_names_every_entry(extra, clause):
    """control.py (_rest_filled_clause) — "; N share(s) that an entry order filled after the kill settled it was/were not closed by the kill"; with more than one entry (pending_entries_rest_filled > 1) "that entry orders filled after the kill settled them"; with no usable share count "; an entry order filled more shares after the kill settled it, and the kill did not close them" ("entry orders ... them" for more than one). Exactly once, after the lead and before the unconfirmed count; "bought" appears nowhere. Before: "an entry order bought ..." for any number of entries.

    P.101 review 16 — updated: the shares are measured against the close the kill sent for the trade, so the clause reads "; N share(s) that an entry order filled beyond what the kill's close covered was/were not closed by the kill"; with more than one entry, "; N shares that R entry orders filled beyond what the kill's closes covered were not closed by the kill" (the count of entries is named); with no usable share count "; an entry order filled more shares than the kill's close covered, and the kill did not close them" ("entry orders ... the kill's closes covered" for more than one). Round 15 said "... after the kill settled it/them"; that wording appears nowhere now. The case three_entries_one_share (3 entries, 1 share) is replaced by three_entries_four_shares: the kill records an entry only with at least one share past its close, so its share count is never below its entry count (and round 16 writes "shares ... were" whenever R > 1).

    P.101 review 17 — updated: the shares are measured against what was closed for the trade (its own legs, or another path, may have closed it, and then the kill sent no close), so the clause reads "; N share(s) that an entry order filled beyond what was closed for its trade was/were not closed by the kill"; with R > 1 entries "; N shares that R entry orders filled beyond what was closed for their trades were not closed by the kill"; with no usable share count "; an entry order filled more shares than were closed for its trade, and the kill did not close them" / "; entry orders filled more shares than were closed for their trades, and the kill did not close them". Round 16's "the kill's close(s) covered" appears nowhere. The cases and their order are unchanged."""
    counts = _counts(pending_entries_breaker_refused=0, pending_entries_unverified=0, **extra)
    body = await kill_endpoint(_request(kill_switch=_CountsSwitch(counts)))
    note = body["note"] or ""
    assert note.count(clause) == 1
    assert note.index(_PLAIN_LEAD) < note.index(clause) < note.index("(1 unconfirmed)")
    assert note.index("(1 unconfirmed)") < note.index(_CHECK_POSITIONS)
    assert _BOUGHT_R14 not in note
    assert _SETTLED_R15 not in note
    assert _CLOSE_COVERED_R16 not in note
    forms = [
        _filled_generic(1), _filled_generic(2),
        *(_filled_clause(n, r) for n in (1, 2, 3, 4, 5) for r in (1, 2, 3)),
    ]
    assert [f for f in forms if f in note] == [clause]
    assert _UNCANCELLED_CLAUSE not in note
    assert body["complete"] is False
    # P.101 review 17 — the helper's forms, spelled out.
    assert _filled_clause(1) == (
        "; 1 share that an entry order filled beyond what was closed for its "
        "trade was not closed by the kill"
    )
    assert _filled_clause(4, rows=3) == (
        "; 4 shares that 3 entry orders filled beyond what was closed for "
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
    ("n", "clause"), [(1, _UNCANCELLED_CLAUSE), (2, _UNCANCELLED_CLAUSE_2)], ids=["1", "2"],
)
async def test_the_kill_note_names_an_unfilled_entry_that_could_not_be_cancelled(n, clause):
    """control.py — residual_entries_uncancelled {1, 2}: the note says, once, "an unfilled entry order of this install could not be cancelled and may still fill (check the open orders at your broker)", after the lead and before the unconfirmed count and the check-OPEN-POSITIONS close; it is not the partly-filled rest clause. Before: no such clause (the lead and the count only).

    P.101 review 17 — updated: the clause says "not confirmed cancelled" (a cancel the broker accepted that left the order working is counted too) and counts: {1: "; an unfilled entry order of this install was not confirmed cancelled and may still fill (check the open orders at your broker)"; 2: "; 2 unfilled entry orders of this install were not confirmed cancelled and may still fill (check the open orders at your broker)"}, once, and not the other form. Round 16 wrote "; an unfilled entry order of this install could not be cancelled ..." for any count; "could not be cancelled" appears nowhere now. The position in the note is as before."""
    counts = _counts(
        pending_entries_breaker_refused=0, pending_entries_unverified=0,
        residual_entries_uncancelled=n, unverified=n,
    )
    body = await kill_endpoint(_request(kill_switch=_CountsSwitch(counts)))
    note = body["note"] or ""
    assert note.count(clause) == 1
    assert (
        note.index(_PLAIN_LEAD) < note.index(clause)
        < note.index(f"({n} unconfirmed)") < note.index(_CHECK_POSITIONS)
    )
    assert [c for c in (_UNCANCELLED_CLAUSE, _UNCANCELLED_CLAUSE_2) if c in note] == [clause]
    assert _UNCANCELLED_R16 not in note
    assert "part of an entry order" not in note
    assert "OPEN ORDERS" not in note
    assert body["complete"] is False


@pytest.mark.asyncio
async def test_the_kill_note_keeps_its_clause_order_with_every_entry_clause():
    """control.py — every entry clause set on a re-press: the lead, the breaker-refused entry clause, the partly-filled rest clause, the unfilled-entry clause, "4 shares that entry orders filled after the kill settled them were not closed by the kill", the retry clause, the unconfirmed count and the check-OPEN-POSITIONS close, in that order; "(check the open orders at your broker)" three times. Before: no unfilled-entry clause, and the rest-filled clause said "an entry order bought".

    P.101 review 16 — updated: every entry clause round 16 can write, so the three residual clauses are set too (residual_entries_partially_filled 1, residual_entries_filled_unowned 1, open_orders_unread 1; unverified 8). They come after the unfilled-entry clause and before the rest-filled clause, in the order: the partly filled entry of no open trade left working, the entry that filled before the kill could cancel it, the unread open-order list. The rest-filled clause now reads "; 4 shares that 2 entry orders filled beyond what the kill's closes covered were not closed by the kill" (round 15: "4 shares that entry orders filled after the kill settled them ..."). Each clause once; "(check the open orders at your broker)" four times (the breaker, rest, unfilled-entry and unread-list clauses); the lead stays "the broker did not confirm every position closed" (no unverified_entries_only).

    P.101 review 17 — updated: the same counts; the unfilled-entry clause now reads "; an unfilled entry order of this install was not confirmed cancelled and may still fill (check the open orders at your broker)" (round 16: "... could not be cancelled ..."), the rest-filled clause "; 4 shares that 2 entry orders filled beyond what was closed for their trades were not closed by the kill" (round 16: "... beyond what the kill's closes covered ..."), and, with no skipped_prior_timeouts, the retry clause is "; this press re-attempted the flatten" alone, straight before the unconfirmed count (round 16 added ", and closes that timed out earlier were NOT re-sent (they may have landed)" on every re-press). The order and the four open-order pointers are as before; none of round 17's entry-read clauses is in the note (their counts are absent).

    P.101 review 19 — updated: the partly-filled residual clause now reads "; a partly filled entry order of this install with no open trade may still be working: its rest may still fill, and what it filled is held by no trade (check your broker's positions and open orders)" (round 18: "... was left working: ...", gone from the note). Its place, the order and the four open-order pointers are as before. Round 19's new counts are absent here (pending_entries_rest_working_unread, closes_not_sent_guards_unread), so the rest clause keeps its plain form and there is no 'no close was sent' clause."""
    counts = _counts(
        pending_entries_breaker_refused=1, pending_entries_rest_working=1,
        residual_entries_uncancelled=1, residual_entries_partially_filled=1,
        residual_entries_filled_unowned=1, open_orders_unread=1,
        pending_entries_rest_filled=2, pending_entries_rest_filled_shares=4,
        retry=True, unverified=8,
    )
    body = await kill_endpoint(_request(kill_switch=_CountsSwitch(counts)))
    note = body["note"] or ""
    filled = (
        "; 4 shares that 2 entry orders filled beyond what was closed for "
        "their trades were not closed by the kill"
    )
    assert _filled_clause(4, rows=2) == filled
    clauses = [
        _PLAIN_LEAD,
        "; an entry order may not have been cancelled",
        _REST_CLAUSE,
        _UNCANCELLED_CLAUSE,
        _PARTIAL_CLAUSE,
        _FILLED_UNOWNED_CLAUSE,
        _OPEN_ORDERS_UNREAD_CLAUSE,
        filled,
        _RETRY_CLAUSE + " (8 unconfirmed)",
        _CHECK_POSITIONS,
    ]
    assert [note.count(c) for c in clauses] == [1] * len(clauses)
    order = [note.index(c) for c in clauses]
    assert order == sorted(order)
    assert note.count("(check the open orders at your broker)") == 4
    # P.101 review 19 — round 18's wording is gone; round 19's new clauses
    # are absent without their counts.
    assert _PARTIAL_R18 not in note
    assert "and it could not be read" not in note
    assert "no close was sent" not in note
    assert "timed out earlier" not in note
    assert _RESIDUAL_UNREAD_CLAUSE not in note
    assert "could not be read, so shares" not in note
    assert "of an open trade" not in note
    assert _ENTRIES_ONLY_LEAD not in note
    assert _SETTLED_R15 not in note
    assert _CLOSE_COVERED_R16 not in note
    assert _UNCANCELLED_R16 not in note
    assert "OPEN ORDERS" not in note
    assert body["complete"] is False


@pytest.mark.asyncio
async def test_the_kill_note_has_neither_new_clause_without_its_count():
    """control.py control — pending_entries_rest_filled 0, no share count and residual_entries_uncancelled 0: no filled-after-the-kill clause and no unfilled-entry clause.

    P.101 review 16 — updated (still a control): in either round's wording, so no "the kill's close" (round 16) either; and with the round-16 residual counts at 0 (residual_entries_partially_filled, residual_entries_filled_unowned, open_orders_unread), none of their clauses.

    P.101 review 17 — still a control, extended to round 17's wording of both clauses ("beyond what was closed" / "than were closed", "not confirmed cancelled"), so it keeps checking them."""
    body = await kill_endpoint(_request(kill_switch=_CountsSwitch(_counts(
        pending_entries_breaker_refused=0, pending_entries_rest_filled=0,
        pending_entries_rest_filled_shares=0, residual_entries_uncancelled=0,
        residual_entries_partially_filled=0, residual_entries_filled_unowned=0,
        open_orders_unread=0,
    ))))
    note = body["note"] or ""
    assert _PLAIN_LEAD in note
    assert "after the kill settled" not in note
    assert "the kill's close" not in note
    assert "could not be cancelled" not in note
    assert "beyond what was closed" not in note
    assert "than were closed" not in note
    assert "not confirmed cancelled" not in note
    assert "partly filled entry order" not in note
    assert "filled before the kill could cancel" not in note
    assert "open-order list" not in note
    assert body["complete"] is False
