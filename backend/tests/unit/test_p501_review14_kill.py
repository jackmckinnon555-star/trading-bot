"""P.101 review 14 — the kill switch: the rest of a partly filled entry ends
only on a read, shares bought after the settle, and the retry qty.

1. R13-KILL-1 — an accepted cancel is not an ended order: Alpaca answers the
   cancel before the order leaves ``pending_cancel``, and such an order can
   still fill. A PENDING_FILL entry filled 4 of 10 whose cancel landed but
   left it ``pending_cancel`` (the settle's re-read still says so) is
   tracked as still working after its filled 4 are closed: the kill is not
   complete. The entry is read again AFTER the close is sent (never
   delaying it), up to KILL_REST_CONFIRM_READS reads and never waiting past
   the flatten deadline; one that reads canceled or expired there ends the
   rest (complete). Round 13 took the
   landed cancel as the end of the rest and reported the kill complete.
2. R13-KILL-2 — a re-press whose cancel of the tracked entry lands keeps it
   tracked while it still reads ``pending_cancel`` (round 13 cleared it on
   the landed cancel without reading it).
3. R13-FC-1 — shares the entry bought after the kill settled it, found by a
   re-press's read of an entry that then ended (canceled or expired), are
   reported (``pending_entries_rest_filled``, ``..._shares``; the note says
   they were not closed by the kill) and never sold by the kill; the row
   counts once in ``unverified``. Round 13 cleared the row on the ended
   status and reported the kill complete.
4. R13-CRIT-1 — a re-press verifies and retries a PENDING_FILL row's close at
   the qty it was sent for (the 4 that had filled), not the book row's
   ordered qty (round 13 retried 10: shares the row never bought).
5. R13-KILL-6 — the guards-unread PENDING_FILL branch tracks a still-working
   rest too (``pending_entries_rest_working``), counts the row once, and a
   re-press re-checks the entry by its id before the row's own settle.
6. R13-KILL-7 / FC-5 / R13-CRIT-2 (b) — a tracked row whose close timed out
   (this press, or a prior press's timeout on a re-press), and a tracked
   row whose re-press settle read fails, count once in ``unverified``
   (round 13: twice).
7. R13-KILL-5 — a re-press re-checks tracked entries only inside the flatten
   budget (past it they stay tracked, ``kill.rest_recheck_budget_expired``);
   a timed-out re-check cancel counts in ``cancel_timeouts``; a breaker
   refusal of the re-check's cancel or read, the rest still tracked, counts
   in ``pending_entries_breaker_refused``.
8. R13-CRIT-2 (a) — a re-press that re-settles a row (its earlier outcome was
   ``unsettled``) replaces the earlier record: an entry that ended with its
   filled shares closed is no longer reported as still working (round 13
   kept the stale record and reported the kill incomplete).
9. KILL-4 — a partly filled entry order of this install that belongs to no
   open row is counted (``residual_entries_partially_filled``, in
   ``unverified``), left alone, and named by the note's rest clause.
10. R13 leg-unreadable skip — its cancel of the entry by id ends the rest
    only on a read, like the close path.
11. control.py — the kill note's entry clauses say "check the open orders at
    your broker" (the app has no OPEN ORDERS panel), the rest clause also
    covers ``residual_entries_partially_filled``, and ``_rest_filled_clause``
    adds the shares an entry bought after the kill settled it (singular,
    plural, or a generic form when only the row count is known).

Tests named as controls in their docstring pass on the pre-round-14 code
too; every other test fails on it for the behaviour described.

P.101 review 15 — updated pins (the text above is kept as the history it
describes; test names keep round 14's "bought" so their ids stay stable):

- Items 3 and 11 above: the rest-filled clause says "filled", not
  "bought" (a short entry sells), and names the entries in the plural when
  more than one did (``pending_entries_rest_filled`` > 1): "; N share(s)
  that an entry order filled after the kill settled it was/were not closed
  by the kill", or
  "... that entry orders filled after the kill settled them ..."; the
  generic form "; an entry order filled more shares after the kill settled
  it, and the kill did not close them" (plural: "entry orders ... them").
  Round 14 said "N shares an entry order bought after the kill settled it"
  and "an entry order bought more shares", always in the singular.
- Item 11: the clause-order test sets every entry clause round 15 can write,
  which now includes the residual sweep's "; an unfilled entry order of
  this install could not be cancelled and may still fill (check the open
  orders at your broker)" (``residual_entries_uncancelled``): after the rest
  clause, before the rest-filled clause; the open-orders pointer appears
  three times.
- Item 9 and the residual part of item 11 are REMOVED, not re-pinned:
  round 15 dropped ``residual_entries_partially_filled`` (and its
  control.py and LIVE DECISIONS references). The round-14 review found the
  count missed such an entry on a symbol with an open row (the close path's
  accepted cancel excluded it), counted a tracked rest whose row had left
  the book and an untracked order twice, and its clause did not say the
  filled part was a held position. The three tests that pinned it
  (``test_a_partly_filled_entry_of_this_install_with_no_open_row_is_reported``,
  ``test_only_a_partly_filled_entry_of_no_open_row_counts_as_residual``,
  ``test_the_kill_note_rest_clause_covers_a_residual_partly_filled_entry``)
  are deleted. What round 15 does with such an entry (left alone, not
  counted, logged ``kill.residual_entry_partially_filled_left``) is not
  pinned here as intended behaviour. ``_ent9`` is kept as a harness.

P.101 review 16 — updated pins (the text above is kept as the history it
describes; test ids are unchanged):

- Items 3 and 11: the rest-filled shares are measured once per press, after
  the verify, against the close the kill sent for the row (round 15 decided
  at each read and folded shares into a row whose close had not gone out,
  and the same press's verify retry then lost them from the report). The
  clause reads "; N share(s) that an entry order filled beyond what the
  kill's close covered was/were not closed by the kill"; with more than one
  entry "; N shares that R entry orders filled beyond what the kill's closes
  covered were not closed by the kill"; with no usable share count "; an
  entry order filled more shares than the kill's close covered, and the
  kill did not close them" ("entry orders ... the kill's closes covered"
  for more than one). Round 15: "... filled after the kill settled it/them".
  The ``kill.entry_rest_filled_after_close`` log carries ``filled`` and
  ``close_covered`` and its note reads "the entry filled more than the
  kill's close for the row covered; the kill did not close those shares".
- Item 1: when every unconfirmed item is only an entry order that may still
  fill (``unverified_entries_only``), the note leads with "not every entry
  order of this install was confirmed ended (no position close is
  unconfirmed)" instead of "the broker did not confirm every position
  closed".
- Item 11: the clause-order test sets every entry clause round 16 can write,
  which adds the three residual clauses (a partly filled entry of no open
  trade left working, an entry that filled before the kill could cancel it,
  an open-order list that could not be read); the open-orders pointer now
  appears four times.
- Item 9: round 16 RESTORES ``residual_entries_partially_filled`` (in
  ``unverified``, with its own note clause), excluding own rows' entries,
  entries of rows the kill settled, tracked or read, and orders on a symbol
  the untracked-order records report — the double counts the round-14
  review found. The restored count is pinned in
  ``test_p501_review15_kill.py``; the deleted round-14 tests stay deleted.

P.101 review 17 — updated pins (the text above is kept as the history it
describes; test ids are unchanged):

- Items 3 and 11: the rest-filled clause says "beyond what was closed for
  its trade" (round 16: "beyond what the kill's close covered"): the
  trade's own legs, or another path, may have closed it. "; N share(s) that
  an entry order filled beyond what was closed for its trade was/were not
  closed by the kill"; with more than one entry "; N share(s) that R entry
  orders filled beyond what was closed for their trades was/were not closed
  by the kill"; with no usable share count "; an entry order filled more
  shares than were closed for its trade, and the kill did not close them"
  ("entry orders ... their trades" for more than one). The
  ``kill.entry_rest_filled_after_close`` note reads "the entry filled more
  than was closed for its trade; the kill did not close those shares".
  Round 16's "the kill's close" appears in no note.
- Item 11: the residual sweep's uncancelled clause says "was not confirmed
  cancelled" (round 16: "could not be cancelled": an accepted cancel that
  left the order working counts too). The clause-order test sets every
  entry clause round 17 can write, which adds the three entry-read clauses
  (an open trade's unfilled entry not confirmed cancelled, an entry of no
  open trade unreadable after the cancel, a closed trade's entry that could
  not be read) after the residual clauses and before the rest-filled
  clause; the open-orders pointer now appears five times.
- The retry clause names timed-out closes only when the press held one
  back (``skipped_prior_timeouts`` > 0); otherwise it is only "; this press
  re-attempted the flatten" (round 16 always added ", and closes that timed
  out earlier were NOT re-sent (they may have landed)").

P.101 review 18 — updated pins (the text above is kept as the history it
describes; test ids are unchanged):

- Item 8: the re-press's start-of-press re-check now records its read of
  the tracked entry (``_note_entry_read``), so its failed read marks the
  entry unread (``kill.entry_fills_unread``). The row's own settle then
  reads the entry expired and closes the filled shares, and the re-press
  reads the entry once more AFTER that close, report-only (no cancel):
  round 18 re-reads every entry an earlier read could not read after the
  press's closes (round 17 read them before the first close, and its
  re-check never marked one). That read shows the entry ended, which clears
  the mark: ``entry_fills_unread`` 0, and the verdict is as round 14
  pinned it (complete, nothing working).
- Item 11: the residual-unread clause now reads "; an entry order of this
  install with no open trade was not confirmed cancelled and could not be
  read: it may have filled (a position no trade holds) or may still fill
  (check your broker's positions and open orders)" (round 17: "... could not
  be read after the kill tried to cancel it ..."): round 18 also reads an
  order whose residual cancel failed, timed out or was never sent. The
  clause-order test sets every entry clause round 18 can write, which adds
  the closed-elsewhere clause (shares an entry filled past a trade closed
  outside the kill, which may still be held) after the rest-filled clause
  and before the retry clause; the open-orders pointer still appears five
  times.

P.101 review 19 — updated pins (the text above is kept as the history it
describes; test ids are unchanged):

- Items 5, 6, 7 and 8: a re-press no longer re-checks a tracked entry
  before its closes (round 14's ``_recheck_rest_working`` is gone): the
  entries an earlier press left working join the post-close cancel pass,
  where each is cancelled by its own id with no read first (those it could
  not read join it too, read only), and each is read after the verify loop
  (report-only). So the re-press's
  calls on 'ent-7' start with the row's own settle (item 5: then the
  post-close cancel and its read), the settle's own read is the first read
  of the press (item 6: a scripted failed read now hits the settle, and the
  test scripts only that), and an entry the row's settle read ended is read
  by that settle alone (item 8: no re-check and no report-only re-read; the
  scripted failed read of round 14's re-check is dropped, since nothing
  reads the entry before the settle any more).
- Item 7: the post-close cancel pass is bounded by the flatten deadline plus
  the residual grace (``kill.entry_cancels_past_grace``), not by the budget
  alone (``kill.rest_recheck_budget_expired`` is gone). Past both, the
  entry is neither cancelled nor read, stays tracked, and is counted as
  unread too (``pending_entries_rest_working_unread``; its own note
  clause); past the budget but within the grace it is cancelled by its id
  and read (a new companion test). A breaker refusal of the post-close
  cancel is counted in ``pending_entries_breaker_refused``; a refusal of the
  later READ no longer is: the entry is reported as possibly working and
  unread instead (``pending_entries_rest_working_unread`` 1, the unread
  rest clause, no breaker clause).
- Item 11: the partly-filled residual clause says "may still be working"
  (round 18: "was left working": round 18 also counts one whose cancel did
  not end it, or last read working before a read failed).
"""
from __future__ import annotations

from types import SimpleNamespace

import app.modules.executor.kill_switch as ks_mod
import app.modules.market_data.alpaca_client as ac
import pytest
from app.api.control import kill as kill_endpoint
from app.modules.executor.kill_switch import kill_result_incomplete
from app.modules.market_data.alpaca_client import AlpacaCircuitOpen, BrokerCallTimeout

from tests.unit.test_p501_review6_kill import _Book, _executor, _kill, paper_mod
from tests.unit.test_p501_review7_kill import _guarded_executor, _GuardStore, _KwLogSpy
from tests.unit.test_p501_review8_pending_entry import _pending
from tests.unit.test_p501_review11_kill import _PREFIX, _TAG, _NotCancelableError
from tests.unit.test_p501_review12_kill import (
    _GUARDS_UNREAD,
    _counts,
    _CountsSwitch,
    _request,
)
from tests.unit.test_p501_review13_kill import _engage, _operator_press, _RestBroker


@pytest.fixture(autouse=True)
def _tag(monkeypatch):
    monkeypatch.setattr(ac, "_INSTANCE_TAG", _TAG)
    monkeypatch.setattr(paper_mod, "LEG_RELEASE_POLL_S", 0.0)
    monkeypatch.setattr(ks_mod, "KILL_FLATTEN_BUDGET_S", 60.0)
    # The rest confirm-poll reads without waiting. raising=False: the
    # pre-round-14 module has no such constant, and the failing-first proof
    # runs these tests against it.
    monkeypatch.setattr(ks_mod, "KILL_REST_CONFIRM_POLL_S", 0.0, raising=False)


@pytest.fixture
def kill_log(monkeypatch):
    spy = _KwLogSpy()
    monkeypatch.setattr(ks_mod, "log", spy)
    return spy


_REST_CLAUSE = (
    "; part of an entry order may still be working at the broker and could "
    "fill (check the open orders at your broker)"
)
_BREAKER_ENTRY_CLAUSE = (
    "; an entry order may not have been cancelled while the broker's circuit "
    "breaker was refusing calls, so it may still fill (check the open orders "
    "at your broker)"
)
_PLAIN_LEAD = "the broker did not confirm every position closed"
_RETRY_CLAUSE = "; this press re-attempted the flatten"
# P.101 review 17 — added to the retry clause only when the press held back a
# close that timed out earlier (skipped_prior_timeouts > 0).
_RETRY_TIMEOUTS_TAIL = (
    ", and closes that timed out earlier were NOT re-sent (they may have landed)"
)
_CHECK_POSITIONS = "check OPEN POSITIONS and your broker"
_OPEN_ORDERS_AT_BROKER = "(check the open orders at your broker)"
# P.101 review 15 — "filled", not "bought" (a short entry sells), and the
# plural when more than one entry filled.
# P.101 review 16 — measured against the kill's close(s): "than the kill's
# close(s) covered" (round 15: "after the kill settled it/them").
# P.101 review 17 — "than were closed for its trade / their trades" (round
# 16: "than the kill's close(s) covered"): the trade's own legs, or another
# path, may have closed it.
_FILLED_GENERIC = (
    "; an entry order filled more shares than were closed for its trade, and "
    "the kill did not close them"
)
_FILLED_GENERIC_PLURAL = (
    "; entry orders filled more shares than were closed for their trades, and "
    "the kill did not close them"
)
# P.101 review 16 — round 15's rest-filled wording, gone from every note.
_SETTLED_R15 = "after the kill settled"
# P.101 review 17 — round 16's rest-filled wording, gone from every note.
_KILLS_CLOSE_R16 = "the kill's close"
# P.101 review 15 — an unfilled entry of this install that the residual
# sweep could not cancel.
# P.101 review 17 — "was not confirmed cancelled" (round 16: "could not be
# cancelled"): an accepted cancel that left the order working counts too.
_UNCANCELLED_CLAUSE = (
    "; an unfilled entry order of this install was not confirmed cancelled and "
    "may still fill (check the open orders at your broker)"
)
# P.101 review 17 — the entry-read clauses: an open trade's unfilled entry
# that still works and was not confirmed cancelled; an entry of no open trade
# whose state after the cancel could not be read; a closed trade's entry that
# could not be read.
_PENDING_UNFILLED_CLAUSE = (
    "; an unfilled entry order of an open trade was not confirmed cancelled "
    "and may still fill (check the open orders at your broker)"
)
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
_RESIDUAL_UNREAD_R17 = "after the kill tried to cancel"
# P.101 review 18 — shares an entry filled past a trade closed outside the
# kill (``closed_elsewhere_fills_unconfirmed(_shares)``): they may still be
# held, never "not closed by the kill".
_ELSEWHERE_CLAUSE_3 = (
    "; 3 shares that an entry order filled beyond what its trade recorded may "
    "still be held: the trade was closed outside the kill, which did not sell "
    "them (check your broker's positions before selling anything)"
)
_ENTRY_FILLS_UNREAD_CLAUSE = (
    "; the entry order of a closed trade could not be read, so shares it "
    "filled past what was closed are unknown (check your broker's positions)"
)
# P.101 review 16 — the lead when every unconfirmed item is only an entry
# order that may still fill, and the residual clauses.
_ENTRIES_ONLY_LEAD = (
    "not every entry order of this install was confirmed ended (no position "
    "close is unconfirmed)"
)
# P.101 review 19 — "may still be working" (round 18: "was left working":
# the count also takes one whose cancel did not end it, or that last read
# working before a read failed).
_PARTIAL_CLAUSE = (
    "; a partly filled entry order of this install with no open trade may "
    "still be working: its rest may still fill, and what it filled is held by "
    "no trade (check your broker's positions and open orders)"
)
_PARTIAL_R18 = "was left working"
# P.101 review 19 — the rest clause for one entry that may still be working
# and whose latest read failed (``pending_entries_rest_working_unread``).
_REST_UNREAD_CLAUSE = (
    "; part of an entry order may still be working at the broker and could "
    "fill, and it could not be read, so shares it filled past what was closed "
    "are unknown (check your broker's positions and open orders)"
)
_FILLED_UNOWNED_CLAUSE = (
    "; an entry order of this install filled before the kill could cancel it "
    "and has no open trade, so the kill did not close it (check your broker's "
    "positions)"
)
_OPEN_ORDERS_UNREAD_CLAUSE = (
    "; the open-order list could not be read, so an entry order of this "
    "install may still be working (check the open orders at your broker)"
)


def _filled_clause(n: int, rows: int = 1) -> str:
    """P.101 review 15 — the rest-filled clause for `n` shares of `rows`
    entries (round 14: "N shares an entry order bought after ...").

    P.101 review 16 — "beyond what the kill's close covered", and "R entry
    orders ... the kill's closes" for more than one (round 15: "... filled
    after the kill settled it/them").

    P.101 review 17 — "beyond what was closed for its trade" ("R entry orders
    ... for their trades" for more than one; round 16: "beyond what the
    kill's close(s) covered"), and the share count and its verb agree in
    both forms."""
    share = "shares" if n != 1 else "share"
    verb = "were" if n != 1 else "was"
    if rows > 1:
        return (
            f"; {n} {share} that {rows} entry orders filled beyond what was "
            f"closed for their trades {verb} not closed by the kill"
        )
    return (
        f"; {n} {share} that an entry order filled beyond what was closed for "
        f"its trade {verb} not closed by the kill"
    )


_TERMINAL = ("filled", "canceled", "expired", "rejected")
_READ = ("read", "ent-7", False)


class _PendingCancelBroker(_RestBroker):
    """_RestBroker (row 7's entry 'ent-7' on AAA, 10 ordered, ``filled``
    filled, in ``status``) whose landed cancel can leave the entry
    ``pending_cancel``: Alpaca answers a cancel before the order leaves
    pending_cancel, and such an order can still fill.

    ``cancels`` also takes "pending" (the cancel lands and 'ent-7' is then
    pending_cancel with what had filled), "timeout" (BrokerCallTimeout) and
    "circuit" (AlpacaCircuitOpen: the breaker refused it). A cancel of a
    pending_cancel entry is refused 422, as one of an ended entry is.
    ``reads``: each plain read of 'ent-7' takes the next step — None (answer
    as it is), "fail" (a plain broker error), "circuit" (AlpacaCircuitOpen)
    or (status, filled) (the broker moved the entry, then answers); past
    the list every read answers as it is. ``after_close``: the ``reads``
    steps from the first close on. ``close_states``: a sent close's own
    status by order id (else ``close_status``). ``close_timeout``:
    close_position raises BrokerCallTimeout (the call may have landed).
    ``extra_open``: more orders the open-order snapshot lists."""

    def __init__(
        self,
        *,
        reads: tuple = (),
        after_close: tuple | None = None,
        close_states: dict | None = None,
        close_timeout: bool = False,
        extra_open: tuple = (),
        **kw,
    ):
        super().__init__(**kw)
        self.reads = list(reads)
        self.after_close = None if after_close is None else list(after_close)
        self.close_states = dict(close_states or {})
        self.close_timeout = close_timeout
        self.extra_open = list(extra_open)

    async def list_orders(self, *, status="all", limit=100, **kw):
        out = await super().list_orders(status=status, limit=limit, **kw)
        if status == "open":
            out = [*out, *self.extra_open]
        return out

    async def get_order(self, oid, *, nested=False):
        oid = str(oid)
        if oid == "ent-7" and not nested:
            self.events.append(_READ)
            step = self.reads.pop(0) if self.reads else None
            if step == "fail":
                raise RuntimeError("503 service unavailable")
            if step == "circuit":
                raise AlpacaCircuitOpen("Alpaca circuit open; cooling down")
            if step is not None:
                self.status, self.filled = step
            return self._entry()
        if oid in self._closes:
            self.events.append(("read", oid, bool(nested)))
            q = self._closes[oid]
            st = self.close_states.get(oid, self.close_status)
            done = st == "filled"
            return SimpleNamespace(id=oid, status=st, filled_qty=(q if done else 0), qty=q,
                                   filled_avg_price=(99.0 if done else None), legs=[])
        return await super().get_order(oid, nested=nested)

    async def cancel_order(self, oid):
        oid = str(oid)
        if oid == "ent-7" and self.status not in _TERMINAL:
            if self.status == "pending_cancel":
                self.events.append(("cancel", oid, "refused"))
                raise _NotCancelableError("422 order is pending cancel")
            step = self.cancels[0] if self.cancels else None
            if step in ("pending", "timeout", "circuit"):
                self.cancels.pop(0)
                if step == "pending":
                    self.events.append(("cancel", oid, "landed"))
                    self.status = "pending_cancel"
                    return
                if step == "timeout":
                    self.events.append(("cancel", oid, "timed_out"))
                    raise BrokerCallTimeout("cancel_order timed out")
                self.events.append(("cancel", oid, "breaker"))
                raise AlpacaCircuitOpen("Alpaca circuit open; cooling down")
        await super().cancel_order(oid)

    async def close_position(self, symbol, qty=None):
        if self.after_close is not None:
            self.reads = list(self.after_close)
            self.after_close = None
        if self.close_timeout:
            q = int(qty or 0)
            self.events.append(("close", symbol, q))
            self.close_calls.append((symbol, q))
            raise BrokerCallTimeout("close_position timed out")
        return await super().close_position(symbol, qty)


def _switch(**broker_kw):
    """Row 7 PENDING_FILL; its entry filled 4 of 10 and is listed."""
    book = _Book([_pending()])
    broker = _PendingCancelBroker(**broker_kw)
    ks = _kill(broker, book, _executor(broker, book))
    return book, broker, ks


def _entry_reads_after_close(broker) -> list:
    ev = broker.events
    at = next(i for i, e in enumerate(ev) if e[0] == "close")
    return [e for e in ev[at + 1:] if e == _READ]


def _filled_after(kill_log) -> list[dict]:
    return [kw for e, kw in kill_log.records if e == "kill.entry_rest_filled_after_close"]


# ─────────────── (1) R13-KILL-1: an accepted cancel is not an ended order ───────────────


@pytest.mark.asyncio
async def test_an_entry_left_pending_cancel_by_a_landed_cancel_is_still_working_after_the_close(kill_log):
    """R13-KILL-1 — the snapshot lists the 4/10 entry; the per-row cancel of 'ent-7' lands but the broker leaves it pending_cancel (4 filled), and the settle's re-read still says pending_cancel. close_position(AAA, 4) is sent and fills. The kill is NOT complete: pending_entries_rest_working 1, unverified 1, the note says part of an entry order may still be working (check the open orders at your broker); the entry is read again after the close, KILL_REST_CONFIRM_READS (3) times, still pending_cancel. Before: complete — the landed cancel was taken as the end of the rest, although the settle's own re-read had just shown the entry still working.

    P.101 review 16 — updated: the close of the filled 4 is confirmed, so the one unconfirmed item is only the entry that may still fill (unverified_entries_only 1; open_orders_unread 0, the snapshot was read). The note now leads with "not every entry order of this install was confirmed ended (no position close is unconfirmed)" (round 15: "the broker did not confirm every position closed", which read as if a close were unconfirmed); the rest clause and the count follow as before. Everything else is as round 14 pinned it."""
    _book, broker, ks = _switch(cancels=("pending",))
    body, counts, actions = await _operator_press(ks)
    assert broker.cancels_sent() == [("cancel", "ent-7", "landed")]
    assert broker.status == "pending_cancel"
    assert broker.close_calls == [("AAA", 4)]
    assert "kill.pending_entry_rest_still_working" in kill_log.events
    assert body["complete"] is False
    assert counts["pending_entries_rest_working"] == 1
    assert counts["unverified"] == 1
    assert counts["unverified_entries_only"] == 1
    assert counts["open_orders_unread"] == 0
    assert counts["orders_canceled"] == 1
    assert counts["positions_closed"] == 1
    assert counts["pending_entries_unverified"] == 0
    assert counts["pending_entries_breaker_refused"] == 0
    note = body["note"] or ""
    assert _PLAIN_LEAD not in note
    assert note.count(_ENTRIES_ONLY_LEAD) == 1
    assert note.index(_ENTRIES_ONLY_LEAD) < note.index(_REST_CLAUSE) < note.index("(1 unconfirmed)")
    assert "OPEN ORDERS" not in note
    assert "KILL_SWITCH_INCOMPLETE" in actions
    # The settle read it twice before the close; the rest is read after it.
    assert broker.entry_calls() == [("cancel", "ent-7", "landed"), _READ, _READ, _READ, _READ, _READ]
    assert _entry_reads_after_close(broker) == [_READ] * 3
    assert _filled_after(kill_log) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("ended", ["canceled", "expired"])
async def test_a_pending_cancel_entry_that_reads_ended_on_a_later_poll_ends_the_rest(kill_log, ended):
    """R13-KILL-1 — the same kill, but the entry reads {canceled, expired} (4 filled) on the second read after the close: complete, pending_entries_rest_working 0. The verdict is a control (round 13 also reported complete, on the landed cancel alone); the reads after the close are new: round 13 never read the entry after its close, so the broker's move to the ended state was never seen (this fails on the pre-round-14 code)."""
    _book, broker, ks = _switch(cancels=("pending",), after_close=(None, (ended, 4)))
    res = await _engage(ks)
    assert broker.close_calls == [("AAA", 4)]
    assert res["pending_entries_rest_working"] == 0
    assert res["unverified"] == 0
    assert kill_result_incomplete(res) is False
    # Read after the close was sent: the first still pending_cancel, the
    # second (after one confirm-poll gap) ended.
    assert _entry_reads_after_close(broker) == [_READ, _READ]
    assert broker.status == ended
    assert _filled_after(kill_log) == []


@pytest.mark.asyncio
async def test_the_rest_confirm_poll_never_waits_past_the_flatten_deadline(kill_log, monkeypatch):
    """R13-KILL-1 — the confirm-poll after the close never sleeps past the flatten deadline: with a poll gap (KILL_REST_CONFIRM_POLL_S 1000 s) longer than the budget left (KILL_FLATTEN_BUDGET_S 60 s), the entry left pending_cancel is read once after the close and not re-read, and the kill returns at once (the 20 s wait_for would time out on a 1000 s sleep). The rest stays tracked: pending_entries_rest_working 1, unverified 1, not complete. Before: the entry was never read after the close (and the kill reported complete)."""
    monkeypatch.setattr(ks_mod, "KILL_REST_CONFIRM_POLL_S", 1000.0, raising=False)
    _book, broker, ks = _switch(cancels=("pending",))
    res = await _engage(ks)
    assert broker.close_calls == [("AAA", 4)]
    assert _entry_reads_after_close(broker) == [_READ]
    assert broker.status == "pending_cancel"
    assert res["pending_entries_rest_working"] == 1
    assert res["unverified"] == 1
    assert kill_result_incomplete(res) is True


@pytest.mark.asyncio
async def test_the_leg_unreadable_skip_ends_the_rest_only_on_a_read(kill_log):
    """review 14 (the leg-unreadable skip) — 4/10 entry, the per-row and settle cancels fail, the settle still reads it partially_filled, and the nested leg read fails: the skip (no close) cancels 'ent-7' by its id, the cancel lands but leaves it pending_cancel, and the polled reads still say pending_cancel. The rest stays tracked (pending_entries_rest_working 1), the row counts once (unverified 1). Before: the landed cancel alone untracked it (pending_entries_rest_working 0)."""
    _book, broker, ks = _switch(cancels=("fail", "fail", "pending"), nested_fails=True)
    res = await _engage(ks)
    assert broker.cancels_sent() == [
        ("cancel", "ent-7", "failed"), ("cancel", "ent-7", "failed"),
        ("cancel", "ent-7", "landed"),
    ]
    assert broker.status == "pending_cancel"
    assert broker.close_calls == []
    assert res["orders_canceled"] == 1
    assert res["legs_unsettled"] == 1
    assert res["pending_entries_rest_working"] == 1
    assert res["unverified"] == 1
    assert kill_result_incomplete(res) is True
    assert "kill.legs_unreadable_nothing_cancelled" in kill_log.events
    # The skip's landed cancel, then the polled reads of the entry.
    ev = broker.events
    at = ev.index(("cancel", "ent-7", "landed"))
    assert [e for e in ev[at + 1:] if e == _READ] == [_READ] * 3


# ─────────────── (2) R13-KILL-2: a re-press reads the entry after its cancel lands ───────────────


@pytest.mark.asyncio
async def test_a_re_press_whose_cancel_leaves_the_entry_pending_cancel_keeps_it_tracked(kill_log):
    """R13-KILL-2 — the first press closed the filled 4 and every cancel of the entry failed (tracked). The re-press's cancel of 'ent-7' by id lands, but the entry stays pending_cancel with 4 filled on every polled read: still tracked, NOT complete (pending_entries_rest_working 1, unverified 1), orders_canceled 1, no second close. Before: the landed cancel cleared it without a read and the re-press reported complete."""
    _book, broker, ks = _switch(cancels=("fail", "fail", "fail"))
    first = await _engage(ks)
    assert broker.close_calls == [("AAA", 4)]
    assert first["pending_entries_rest_working"] == 1
    assert first["unverified"] == 1
    broker.cancels = ["pending"]
    mark = len(broker.events)
    body, counts, actions = await _operator_press(ks)
    assert broker.status == "pending_cancel"
    assert counts["retry"] is True
    assert counts["orders_canceled"] == 1
    assert body["complete"] is False
    assert counts["pending_entries_rest_working"] == 1
    assert counts["unverified"] == 1
    assert "KILL_SWITCH_INCOMPLETE" in actions
    assert _REST_CLAUSE in (body["note"] or "")
    assert broker.entry_calls(mark) == [("cancel", "ent-7", "landed"), _READ, _READ, _READ]
    assert broker.close_calls == [("AAA", 4)]
    assert counts["positions_closed"] == 0


# ─────────────── (3) R13-FC-1: shares bought after the settle are reported ───────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("ended", ["canceled", "expired"])
async def test_shares_the_entry_bought_after_the_kill_settled_it_are_reported_and_not_sold(kill_log, ended):
    """R13-FC-1 — the first press closed the filled 4 of a 4/10 entry (every cancel failed). Between the presses 3 more shares fill and the entry then ends {canceled, expired} with 7 filled. The re-press's cancel is refused (ended) and its read shows 3 shares past what the kill settled: pending_entries_rest_filled 1, pending_entries_rest_filled_shares 3, pending_entries_rest_working 0, unverified 1, NOT complete, the note says 3 shares an entry order bought after the kill settled it were not closed by the kill (kill.entry_rest_filled_after_close, filled_since 3). No second close is sent, and a further re-press still reports them without selling. Before: the ended status cleared the row and the re-press reported complete, with 3 shares held.

    P.101 review 15 — updated: the clause says "filled", not "bought": "; 3 shares that an entry order filled after the kill settled it were not closed by the kill" (round 14: "3 shares an entry order bought after the kill settled it ..."), on both re-presses, with no "bought" in either note; the log's note says "the entry filled more ...". The first press SENT the row's close (outcome 'submitted'), so the 3 shares were left out of a close: reported (not folded into the row; no kill.entry_rest_filled_row_unclosed). Everything else is as round 14 pinned it.

    P.101 review 16 — updated: the 3 shares are measured after the re-press's verify against the close the first press sent (it covered 4: ``_row_close_base``; the re-check's read shows the entry filled 7: ``_entry_rest_seen``). The clause now reads "; 3 shares that an entry order filled beyond what the kill's close covered were not closed by the kill" on both re-presses (round 15: "... filled after the kill settled it ..."), and the log (once: the further re-press derives the same 3) carries filled 7 and close_covered 4 with the note "the entry filled more than the kill's close for the row covered; the kill did not close those shares" (round 15: "the entry filled more after the kill settled its filled part; ..."). The counts, calls and verdicts are as before.

    P.101 review 17 — updated: the clause now reads "; 3 shares that an entry order filled beyond what was closed for its trade were not closed by the kill" on both re-presses (round 16: "... beyond what the kill's close covered ..."), and the log's note "the entry filled more than was closed for its trade; the kill did not close those shares" (round 16: "... more than the kill's close for the row covered; ..."); round 16's "the kill's close" is in neither note. Neither re-press held back a timed-out close (skipped_prior_timeouts 0), so the retry clause is only "; this press re-attempted the flatten", straight before the unconfirmed count (round 16 always added ", and closes that timed out earlier were NOT re-sent (they may have landed)"). The re-check's read answered: nothing is counted unread (entry_fills_unread 0). The counts, calls and verdicts are as before."""
    _book, broker, ks = _switch(cancels=("fail", "fail", "fail"))
    first = await _engage(ks)
    assert first["pending_entries_rest_working"] == 1
    # P.101 review 15 — the first press sent the row's close.
    assert ks._row_outcomes["id:7"] == ("submitted", "close-1")
    # P.101 review 16 — and that close covered the 4 that had filled.
    assert ks._row_close_base.get("id:7") == 4
    broker.status, broker.filled = ended, 7
    mark = len(broker.events)
    body, counts, actions = await _operator_press(ks)
    assert broker.entry_calls(mark) == [("cancel", "ent-7", "refused"), _READ]
    assert body["complete"] is False
    assert counts["pending_entries_rest_working"] == 0
    assert counts.get("pending_entries_rest_filled") == 1
    assert counts.get("pending_entries_rest_filled_shares") == 3
    assert counts["unverified"] == 1
    assert counts["unverified_entries_only"] == 0
    assert ks._entry_rest_seen.get("id:7") == 7
    note = body["note"] or ""
    clause = _filled_clause(3)
    assert clause == (
        "; 3 shares that an entry order filled beyond what was closed for its "
        "trade were not closed by the kill"
    )
    assert note.count(clause) == 1
    assert "bought" not in note
    assert _SETTLED_R15 not in note
    assert _KILLS_CLOSE_R16 not in note
    assert note.index(_PLAIN_LEAD) < note.index(clause) < note.index(_RETRY_CLAUSE)
    assert note.index(_RETRY_CLAUSE) < note.index("(1 unconfirmed)")
    # P.101 review 17 — the retry clause names no timed-out close.
    assert _RETRY_TIMEOUTS_TAIL not in note
    assert note.count(_RETRY_CLAUSE + " (1 unconfirmed)") == 1
    assert _REST_CLAUSE not in note
    assert "KILL_SWITCH_INCOMPLETE" in actions
    logged = _filled_after(kill_log)
    assert len(logged) == 1
    assert (
        logged[0]["order"], logged[0]["symbol"], logged[0]["filled"],
        logged[0]["close_covered"], logged[0]["filled_since"],
    ) == ("ent-7", "AAA", 7, 4, 3)
    assert logged[0]["note"] == (
        "the entry filled more than was closed for its trade; the kill did not "
        "close those shares"
    )
    # P.101 review 17 — the re-check's read answered; no timed-out close.
    assert counts["entry_fills_unread"] == 0
    assert counts["skipped_prior_timeouts"] == 0
    assert "kill.entry_rest_filled_row_unclosed" not in kill_log.events
    # Never sold by the kill.
    assert broker.close_calls == [("AAA", 4)]
    assert counts["positions_closed"] == 0
    # A further re-press keeps reporting them (the record is kept across
    # presses) and still sends nothing.
    mark = len(broker.events)
    body2, counts2, _a = await _operator_press(ks)
    assert broker.entry_calls(mark) == []
    assert body2["complete"] is False
    assert counts2.get("pending_entries_rest_filled_shares") == 3
    assert counts2["unverified"] == 1
    note2 = body2["note"] or ""
    assert note2.count(clause) == 1
    assert "bought" not in note2
    assert _SETTLED_R15 not in note2
    assert _KILLS_CLOSE_R16 not in note2
    assert _RETRY_TIMEOUTS_TAIL not in note2
    assert counts2["entry_fills_unread"] == 0
    assert broker.close_calls == [("AAA", 4)]
    assert len(_filled_after(kill_log)) == 1
    assert "kill.entry_rest_filled_row_unclosed" not in kill_log.events


# ─────────────── (4) R13-CRIT-1: a re-press retries the close at the qty it was sent for ───────────────


@pytest.mark.asyncio
async def test_a_re_press_retries_a_partly_filled_entrys_close_at_the_qty_it_was_sent_for(kill_log):
    """R13-CRIT-1 — the first press's cancel of the 4/10 entry landed (canceled, 4 filled) and close_position(AAA, 4) stayed accepted (not complete). Between the presses that close ends canceled with nothing filled. The re-press verifies it and retries close_position(AAA, 4) — the 4 that had filled — which fills: complete. Before: the retry was sent for the book row's ordered qty, close_position(AAA, 10), selling 6 shares the row never bought."""
    _book, broker, ks = _switch(cancels=("lands",), close_status="accepted")
    first = await _engage(ks)
    assert broker.close_calls == [("AAA", 4)]
    assert first["unverified"] == 1
    assert first["pending_entries_rest_working"] == 0
    assert kill_result_incomplete(first) is True
    broker.close_states["close-1"] = "canceled"
    broker.close_status = "filled"
    body, counts, _a = await _operator_press(ks)
    assert broker.close_calls == [("AAA", 4), ("AAA", 4)]
    assert counts["retries"] == 1
    assert counts["positions_closed"] == 1
    assert counts["unverified"] == 0
    assert body["complete"] is True
    assert "kill.close_retry" in kill_log.events


# ─────────────── (5) R13-KILL-6: guards unread ───────────────


@pytest.mark.asyncio
async def test_a_guards_unread_entry_whose_rest_is_still_working_is_tracked_and_counted_once(kill_log):
    """R13-KILL-6 — the stored guards cannot be read; the settle reads the entry 4/10 partially_filled, its cancel fails, and the re-read still says partially_filled (nothing is sold while the guards are unread). pending_entries_rest_working 1 and pending_entries_unverified 1 are the same row: unverified is exactly 2 (the row once, plus guards_unread_unverified 1). A re-press re-checks the entry by its id (cancel, read) before the row's own settle. Before: the rest was not tracked (pending_entries_rest_working 0) and a re-press did not re-check it.

    P.101 review 19 — updated: the re-press no longer re-checks the tracked entry before the row: the row's own settle comes first (read, cancel, re-read; still nothing sold), and the tracked entry then joins the post-close cancel pass: cancelled by its id (no read first) and read after (round 18: the cancel and read by id came first, then the settle). The log follows the same order (the settle's kill.pending_entry_settled_guards_unread before the post-close kill.entry_cancel_by_id_err). The row is a PENDING_FILL row settled as an unverified pending entry, not a row held back because its stored guards could not be read: closes_not_sent_guards_unread 0 and no 'no close was sent' clause. Its latest read answered: pending_entries_rest_working_unread 0. The counts are as round 14 pinned them."""
    book = _Book([_pending()])
    broker = _PendingCancelBroker()
    ex = _guarded_executor(broker, book, _GuardStore(None, fails=None))
    ks = _kill(broker, book, ex)
    first = await _engage(ks)
    assert "kill.pending_entry_settled_guards_unread" in kill_log.events
    assert broker.entry_calls() == [_READ, ("cancel", "ent-7", "failed"), _READ]
    assert broker.close_calls == []
    assert first["pending_entries_unverified"] == 1
    assert first["guards_unread_unverified"] == 1
    assert first["pending_entries_rest_working"] == 1
    assert first["unverified"] == 2
    assert kill_result_incomplete(first) is True
    mark = len(broker.events)
    lmark = len(kill_log.records)
    body, counts, _a = await _operator_press(ks)
    assert broker.entry_calls(mark) == [
        # The row's own settle (still nothing sold).
        _READ, ("cancel", "ent-7", "failed"), _READ,
        # P.101 review 19 — then the post-close cancel pass: the tracked
        # entry, cancelled by its id with no read first, and read after.
        ("cancel", "ent-7", "failed"), _READ,
    ]
    press_log = [e for e, _kw in kill_log.records[lmark:]]
    assert press_log.index("kill.pending_entry_settled_guards_unread") < press_log.index(
        "kill.entry_cancel_by_id_err"
    )
    assert "kill.close_not_sent_guards_unread" not in press_log
    assert counts["closes_not_sent_guards_unread"] == 0
    assert counts["pending_entries_rest_working_unread"] == 0
    assert "no close was sent" not in (body["note"] or "")
    assert counts["pending_entries_rest_working"] == 1
    assert counts["pending_entries_unverified"] == 1
    assert counts["guards_unread_unverified"] == 1
    assert counts["unverified"] == 2
    assert body["complete"] is False
    note = body["note"] or ""
    assert _GUARDS_UNREAD in note
    assert _REST_CLAUSE in note
    assert broker.close_calls == []


# ─────────────── (6) R13-KILL-7 / FC-5 / R13-CRIT-2 (b): counted once ───────────────


@pytest.mark.asyncio
async def test_a_still_working_entry_whose_close_timed_out_is_one_unverified_row(kill_log):
    """R13-KILL-7 / FC-5 — 4/10 entry, every cancel fails (tracked), and close_position(AAA, 4) times out (BrokerCallTimeout: it may have landed). unverified is 1 — the timed-out row and its still-working rest are one row — and a re-press, which never re-sends that close (a prior timeout), counts it once too. Before: 2 on both presses."""
    _book, broker, ks = _switch(cancels=("fail", "fail", "fail"), close_timeout=True)
    res = await _engage(ks)
    assert broker.close_calls == [("AAA", 4)]
    assert "kill.close_timeout" in kill_log.events
    assert res["timeouts"] == 1
    assert res["pending_entries_rest_working"] == 1
    assert res["pending_entries_unverified"] == 0
    assert res["unverified"] == 1
    assert kill_result_incomplete(res) is True
    body, counts, _a = await _operator_press(ks)
    assert broker.close_calls == [("AAA", 4)]
    assert counts["skipped_prior_timeouts"] == 1
    assert counts["timeouts"] == 1
    assert counts["pending_entries_rest_working"] == 1
    assert counts["unverified"] == 1
    assert body["complete"] is False


@pytest.mark.asyncio
async def test_a_re_press_whose_row_settle_read_fails_counts_a_still_working_row_once(kill_log):
    """R13-CRIT-2 (b) — the first press could not read the legs (no close; outcome 'unsettled') and the entry's rest is tracked. On the re-press the re-check keeps it (its cancel fails, its read still says partially_filled), and the row is settled again: its per-row cancel fails and its own read fails (a blind cancel, also failed): pending_entries_unverified 1. unverified is 1 — the row once, not also as a still-working rest. Before: 2.

    P.101 review 19 — updated: there is no re-check before the row any more, so the row's own settle makes the press's first read of 'ent-7'; the script now fails that read (round 14 scripted [answers, fails]: the answer was the re-check's). The calls are the per-row cancel (listed), the settle's failed read and its blind cancel (also failed), then the post-close cancel pass: the tracked entry cancelled by its id (fails) and read after (it answers partially_filled, so it stays tracked and its latest read did not fail: pending_entries_rest_working_unread 0). The log follows that order (kill.pending_entry_read_err, kill.pending_entry_blind_cancel_err, then kill.entry_cancel_by_id_err). Nothing is closed (positions_closed 0), and the row still counts once: unverified 1."""
    _book, broker, ks = _switch(cancels=("fail", "fail", "fail"), nested_fails=True)
    first = await _engage(ks)
    assert broker.close_calls == []
    assert first["legs_unsettled"] == 1
    assert first["pending_entries_rest_working"] == 1
    assert first["unverified"] == 1
    assert ks._row_outcomes["id:7"] == ("unsettled", None)
    broker.nested_fails = False
    # P.101 review 19 — the settle's read is the press's first read.
    broker.reads = ["fail"]
    mark = len(broker.events)
    lmark = len(kill_log.records)
    body, counts, _a = await _operator_press(ks)
    assert broker.entry_calls(mark) == [
        ("cancel", "ent-7", "failed"),  # the per-row cancel (listed)
        _READ, ("cancel", "ent-7", "failed"),  # the settle: read fails, blind cancel
        # P.101 review 19 — the post-close cancel by id, then its read.
        ("cancel", "ent-7", "failed"), _READ,
    ]
    assert "kill.pending_entry_read_err" in kill_log.events
    press_log = [e for e, _kw in kill_log.records[lmark:]]
    assert (
        press_log.index("kill.pending_entry_read_err")
        < press_log.index("kill.pending_entry_blind_cancel_err")
        < press_log.index("kill.entry_cancel_by_id_err")
    )
    assert counts["positions_closed"] == 0
    assert counts["pending_entries_rest_working_unread"] == 0
    assert counts["pending_entries_unverified"] == 1
    assert counts["pending_entries_rest_working"] == 1
    assert counts["legs_unsettled"] == 0
    assert counts["unverified"] == 1
    assert body["complete"] is False
    assert broker.close_calls == []


# ─────────────── (7) R13-KILL-5: the re-check's budget, timeouts and breaker ───────────────


@pytest.mark.asyncio
async def test_a_re_press_past_its_budget_leaves_the_rest_tracked_without_re_checking_it(kill_log, monkeypatch):
    """R13-KILL-5 — the first press closed the filled 4 (every cancel failed; tracked). The re-press starts past its flatten budget (KILL_FLATTEN_BUDGET_S 0): the tracked entry is not re-checked (no cancel, no read; kill.rest_recheck_budget_expired), it stays tracked and reported, and the unreached row counts once: unverified 1. Before: the re-check ignored the budget (cancel and read sent) and the row counted twice (unverified 2).

    P.101 review 19 — updated: the tracked entry is no longer re-checked before the closes; it is cancelled in the post-close cancel pass, which is bounded by the flatten deadline PLUS the residual grace (see the companion test: past the budget alone it is still cancelled). So this test also sets KILL_RESIDUAL_GRACE_S 0: past both, the entry gets no cancel and no read, and the pass logs kill.entry_cancels_past_grace once, after kill.flatten_budget_expired (round 18: kill.rest_recheck_budget_expired, before it; that log is gone). The entry stays tracked, and since its report-only read could not be made in time it is also marked unread (kill.entry_fills_unread; _entry_unread holds it): pending_entries_rest_working 1 and pending_entries_rest_working_unread 1, counted once (unverified 1, entry_fills_unread 0), and the note's rest clause is the unread form ("; part of an entry order may still be working at the broker and could fill, and it could not be read, so shares it filled past what was closed are unknown (check your broker's positions and open orders)") instead of the plain one.

    P.101 review 20 — updated: past both the entry is still cancelled by its id (the cancel is deferred to after the verify and its retry closes, not dropped); only its read is skipped. Here that cancel fails (kill.entry_cancel_by_id_err once, orders_canceled 0), so everything else above holds. Round 19 sent no cancel and left the entry working."""
    _book, broker, ks = _switch(cancels=("fail", "fail", "fail"))
    first = await _engage(ks)
    assert first["pending_entries_rest_working"] == 1
    monkeypatch.setattr(ks_mod, "KILL_FLATTEN_BUDGET_S", 0.0)
    # P.101 review 19 — the post-close cancel pass is bounded by the
    # residual grace past the deadline.
    monkeypatch.setattr(ks_mod, "KILL_RESIDUAL_GRACE_S", 0.0)
    mark = len(broker.events)
    lmark = len(kill_log.records)
    body, counts, _a = await _operator_press(ks)
    press_log = [e for e, _kw in kill_log.records[lmark:]]
    assert "kill.rest_recheck_budget_expired" not in kill_log.events
    assert press_log.count("kill.entry_cancels_past_grace") == 1
    assert press_log.index("kill.flatten_budget_expired") < press_log.index(
        "kill.entry_cancels_past_grace"
    )
    # P.101 review 20 — the deferred cancel goes out (and fails here); no read.
    assert press_log.count("kill.entry_cancel_by_id_err") == 1
    assert press_log.index("kill.entry_cancels_past_grace") < press_log.index(
        "kill.entry_cancel_by_id_err"
    )
    assert broker.entry_calls(mark) == [("cancel", "ent-7", "failed")]
    assert counts["budget_expired"] is True
    assert counts["not_attempted"] == 1
    assert counts["orders_canceled"] == 0
    assert counts["pending_entries_rest_working"] == 1
    # P.101 review 19 — not read in time: unread too, counted once.
    assert counts["pending_entries_rest_working_unread"] == 1
    assert list(ks._entry_unread) == ["id:7"]
    assert press_log.count("kill.entry_fills_unread") == 1
    assert counts["entry_fills_unread"] == 0
    assert counts["unverified"] == 1
    assert body["complete"] is False
    note = body["note"] or ""
    assert note.count(_REST_UNREAD_CLAUSE) == 1
    assert _REST_CLAUSE not in note
    assert note.index(_PLAIN_LEAD) < note.index(_REST_UNREAD_CLAUSE) < note.index("(1 unconfirmed)")


@pytest.mark.asyncio
async def test_a_re_press_past_its_budget_still_cancels_the_rest_within_the_residual_grace(kill_log, monkeypatch):
    """P.101 review 19 — companion to the budget test above, at its round-14 setup: the first press closed the filled 4 (every cancel failed; tracked) and the re-press starts past its flatten budget (KILL_FLATTEN_BUDGET_S 0), with the residual grace at its default. The row is not reached (budget_expired, not_attempted 1), but the tracked entry is still cancelled by its id in the post-close cancel pass, which runs within the residual grace past the deadline, and read after it: calls cancel (fails) then a plain read (still partially_filled), logged kill.flatten_budget_expired then kill.entry_cancel_by_id_err, with no kill.entry_cancels_past_grace. It stays tracked, its latest read answered (pending_entries_rest_working 1, pending_entries_rest_working_unread 0), counted once (unverified 1), and the note has the plain rest clause. Before (round 18): the re-check was skipped past the budget (kill.rest_recheck_budget_expired): no cancel and no read of the entry."""
    _book, broker, ks = _switch(cancels=("fail", "fail", "fail"))
    first = await _engage(ks)
    assert first["pending_entries_rest_working"] == 1
    monkeypatch.setattr(ks_mod, "KILL_FLATTEN_BUDGET_S", 0.0)
    mark = len(broker.events)
    lmark = len(kill_log.records)
    body, counts, _a = await _operator_press(ks)
    press_log = [e for e, _kw in kill_log.records[lmark:]]
    assert broker.entry_calls(mark) == [("cancel", "ent-7", "failed"), _READ]
    assert "kill.rest_recheck_budget_expired" not in press_log
    assert "kill.entry_cancels_past_grace" not in press_log
    assert press_log.index("kill.flatten_budget_expired") < press_log.index(
        "kill.entry_cancel_by_id_err"
    )
    assert counts["budget_expired"] is True
    assert counts["not_attempted"] == 1
    assert counts["orders_canceled"] == 0
    assert counts["pending_entries_rest_working"] == 1
    assert counts["pending_entries_rest_working_unread"] == 0
    assert ks._entry_unread == {}
    assert counts["unverified"] == 1
    assert body["complete"] is False
    note = body["note"] or ""
    assert note.count(_REST_CLAUSE) == 1
    assert _REST_UNREAD_CLAUSE not in note
    assert broker.close_calls == [("AAA", 4)]


@pytest.mark.asyncio
async def test_a_re_press_cancel_that_times_out_counts_in_cancel_timeouts(kill_log):
    """R13-KILL-5 — the re-press's cancel of the tracked entry by id times out (BrokerCallTimeout); its read still says partially_filled: cancel_timeouts 1 (kill.entry_cancel_by_id_timeout), still tracked, not complete. Before: the timeout was swallowed as a plain failure (cancel_timeouts 0)."""
    _book, broker, ks = _switch(cancels=("fail", "fail", "fail"))
    first = await _engage(ks)
    assert first["cancel_timeouts"] == 0
    broker.cancels = ["timeout"]
    mark = len(broker.events)
    body, counts, _a = await _operator_press(ks)
    assert broker.entry_calls(mark) == [("cancel", "ent-7", "timed_out"), _READ]
    assert counts["cancel_timeouts"] == 1
    assert "kill.entry_cancel_by_id_timeout" in kill_log.events
    assert counts["pending_entries_rest_working"] == 1
    assert counts["unverified"] == 1
    assert counts["orders_canceled"] == 0
    assert body["complete"] is False


# where the breaker refused the re-check -> (broker changes, the re-press's
# calls on 'ent-7', pending_entries_breaker_refused, still working, and — P.101
# review 19 — its latest read failed: pending_entries_rest_working_unread)
_BREAKER = {
    "cancel": (
        {"cancels": ["circuit"]},
        [("cancel", "ent-7", "breaker"), _READ],
        1,
        True,
        False,
    ),
    # P.101 review 19 — the breaker refused the READ (the cancel failed
    # plainly): no longer counted in pending_entries_breaker_refused (round
    # 19 counts a post-close CANCEL the breaker refused); the entry is
    # reported as possibly working with its latest read failed instead.
    "read": (
        {"cancels": ["fail"], "reads": ["circuit"]},
        [("cancel", "ent-7", "failed"), _READ],
        0,
        True,
        True,
    ),
    # Control: the breaker refused the cancel, but the read shows the entry
    # ended (canceled, 4 filled): nothing may still fill, nothing counted.
    # P.101 review 19 — its verdict is still a control, but the event order
    # the test now pins (cancel, the verify's read of the close, then the
    # entry's read) is new, so this case fails on the pre-round-19 code too
    # (the id is kept).
    "cancel_then_ended_control": (
        {"cancels": ["circuit"], "reads": [("canceled", 4)]},
        [("cancel", "ent-7", "breaker"), _READ],
        0,
        False,
        False,
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("place", list(_BREAKER))
async def test_a_breaker_refused_re_check_counts_in_pending_entries_breaker_refused(kill_log, place):
    """R13-KILL-5 — the re-press's re-check of the tracked entry is refused by the circuit breaker (AlpacaCircuitOpen) at its cancel or at its read: the rest stays tracked and pending_entries_breaker_refused is 1, and the note says an entry order may not have been cancelled while the breaker refused calls (check the open orders at your broker). Before: 0, with no such clause. The cancel_then_ended_control case (the read shows the entry ended) is a control: nothing is counted, complete.

    P.101 review 19 — updated: (1) in every case the re-press cancels 'ent-7' in the post-close cancel pass (no read before the cancel) and reads it after the verify loop: after the open-order snapshot come the cancel, the verify's read of the kill's close 'close-1', then the plain read of 'ent-7' (round 18: the cancel and the read came first, the verify's read of the close last). This order is new in all three cases, so none of them is a control any more. (2) cancel: the breaker's refusal of that post-close cancel, for an entry still tracked as possibly working, is what counts pending_entries_breaker_refused 1 (as before). (3) read: the cancel failed plainly and the breaker refused only the later read: pending_entries_breaker_refused is now 0 (round 14 counted a refused re-check read too) and the note has no breaker clause; the entry stays tracked and its latest read failed, so pending_entries_rest_working_unread is 1 and the note carries the unread rest clause ("; part of an entry order may still be working at the broker and could fill, and it could not be read, so shares it filled past what was closed are unknown (check your broker's positions and open orders)") after the plain lead, instead of the plain rest clause. (4) cancel_then_ended_control: nothing counted, complete, as before."""
    changes, calls, refused, still_working, unread = _BREAKER[place]
    _book, broker, ks = _switch(cancels=("fail", "fail", "fail"))
    await _engage(ks)
    for k, v in changes.items():
        setattr(broker, k, v)
    mark = len(broker.events)
    body, counts, _a = await _operator_press(ks)
    assert broker.entry_calls(mark) == calls
    # P.101 review 19 — cancelled after the closes with no read first, and
    # read after the verify's read of the close.
    assert broker.events[mark:] == [
        ("list", "all"), ("read", "ent-7", True), ("list", "open"),
        calls[0], ("read", "close-1", False), calls[1],
    ]
    assert counts["pending_entries_breaker_refused"] == refused
    assert counts["pending_entries_rest_working"] == (1 if still_working else 0)
    assert counts["pending_entries_rest_working_unread"] == (1 if unread else 0)
    assert counts["unverified"] == (1 if still_working else 0)
    assert counts["breaker_open"] is False
    assert body["complete"] is (not still_working)
    note = body["note"] or ""
    if refused:
        assert note.index(_BREAKER_ENTRY_CLAUSE) < note.index(_REST_CLAUSE) < note.index("(1 unconfirmed)")
        assert _REST_UNREAD_CLAUSE not in note
    elif unread:
        assert _BREAKER_ENTRY_CLAUSE not in note
        assert _REST_CLAUSE not in note
        assert note.count(_REST_UNREAD_CLAUSE) == 1
        assert (
            note.index(_PLAIN_LEAD) < note.index(_REST_UNREAD_CLAUSE)
            < note.index(_RETRY_CLAUSE) < note.index("(1 unconfirmed)")
        )
    else:
        assert body["note"] is None
    assert broker.close_calls == [("AAA", 4)]


# ─────────────── (8) R13-CRIT-2 (a): a re-settle replaces the earlier record ───────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("filled", [4, 6])
async def test_a_re_press_that_re_settles_an_unsettled_row_replaces_its_stale_rest_record(kill_log, filled):
    """R13-CRIT-2 (a) — the first press could not read the legs (no close, outcome 'unsettled') and tracked the entry's rest. Between the presses the entry expires with {4, 6} filled. On the re-press the re-check's cancel is refused (ended) and its read fails, so the re-check cannot end it; the row is then settled again (its read: expired, all filled), close_position(AAA, filled) is sent and fills. That settle is the latest word on the entry: pending_entries_rest_working 0, unverified 0, complete. Before: the stale record from the first press was kept (pending_entries_rest_working 1, not complete).

    P.101 review 18 — updated: the re-check now records its failed read (kill.entry_fills_unread, once), so the re-press reads the entry once more AFTER the close of the filled shares, report-only (no cancel): a fourth call on 'ent-7', the only plain read after the close. It shows the entry expired with the closed qty filled, which clears the mark (entry_fills_unread 0, nothing left marked unread). Round 17's re-check did not mark the entry, and nothing read it after the close (three calls). The verdict and the counts are as round 14 pinned them.

    P.101 review 19 — updated: a re-press no longer re-checks the tracked entry before its closes, so the row's own settle is the first thing to read 'ent-7' (round 14 scripted the re-check's read to fail so that it could not end the rest; with no re-check that script would fail the settle's own read instead, so it is dropped). The re-press's only call on 'ent-7' is that settle read (expired, all filled): no cancel of the entry by id before the row (round 18: a refused cancel and a failed read first), and no report-only re-read after the close (round 18 re-read it there because its re-check's failed read had marked it unread; the settle's read ended it, and nothing marks it now). Nothing is marked unread (no kill.entry_fills_unread, no read error). close_position(AAA, filled) is sent and fills; the settle's record replaces the first press's: pending_entries_rest_working 0, unverified 0, complete, as round 14 pinned it."""
    _book, broker, ks = _switch(cancels=("fail", "fail", "fail"), nested_fails=True)
    first = await _engage(ks)
    assert broker.close_calls == []
    assert first["legs_unsettled"] == 1
    assert first["pending_entries_rest_working"] == 1
    assert ks._row_outcomes["id:7"] == ("unsettled", None)
    broker.nested_fails = False
    broker.status, broker.filled = "expired", filled
    mark = len(broker.events)
    cmark = len(broker.cancels_sent())
    lmark = len(kill_log.records)
    body, counts, _a = await _operator_press(ks)
    # P.101 review 19 — only the row's own settle reads the entry (expired):
    # no cancel or read of it before the row, none after the close.
    assert broker.entry_calls(mark) == [_READ]
    assert broker.cancels_sent()[cmark:] == []
    assert _entry_reads_after_close(SimpleNamespace(events=broker.events[mark:])) == []
    assert broker.events[mark:].index(_READ) < broker.events[mark:].index(("close", "AAA", filled))
    press_log = [e for e, _kw in kill_log.records[lmark:]]
    assert "kill.entry_fills_unread" not in press_log
    assert "kill.entry_rest_read_err" not in press_log
    assert "kill.entry_cancel_by_id_err" not in press_log
    assert counts["entry_fills_unread"] == 0
    assert counts["pending_entries_rest_working_unread"] == 0
    assert ks._entry_unread == {}
    assert broker.close_calls == [("AAA", filled)]
    assert counts["positions_closed"] == 1
    assert counts["pending_entries_rest_working"] == 0
    assert counts.get("pending_entries_rest_filled", 0) == 0
    assert counts["unverified"] == 0
    assert body["complete"] is True
    assert body["note"] is None


# ─────────────── (9) KILL-4: a partly filled entry of no open row ───────────────
#
# P.101 review 15 — REMOVED. Round 15 dropped round 14's
# residual_entries_partially_filled count (see the module docstring), so the
# two tests that pinned it here are deleted, not re-pinned. The helper stays
# as a harness for tests of this install's entry orders of no open row.
# P.101 review 16 — the count is back (with exclusions and its own note
# clause); it is pinned in test_p501_review15_kill.py, not here.


def _ent9(status: str = "partially_filled", filled: int = 2):
    """This install's parent order on BBB (no open row): 5 ordered."""
    return SimpleNamespace(
        id="ent-9", symbol="BBB", client_order_id=f"{_PREFIX}9", side="buy",
        status=status, qty=5, filled_qty=filled,
        filled_avg_price=(50.0 if filled else None), legs=[],
    )


# ─────────────── (10) control.py: the kill note's entry clauses ───────────────


# P.101 review 15 — (counts, the one rest-filled clause the note carries).
# "filled", not "bought"; "that an entry order ... it" for one entry, "that
# entry orders ... them" when pending_entries_rest_filled > 1.
# P.101 review 16 — "beyond what the kill's close covered" ("that R entry
# orders ... the kill's closes covered" when R > 1); round 15 said "after the
# kill settled it/them".
# P.101 review 17 — "beyond what was closed for its trade" ("that R entry
# orders ... for their trades" when R > 1); round 16 said "beyond what the
# kill's close(s) covered".
_REST_FILLED_CASES = {
    "plural": (
        {"pending_entries_rest_filled": 1, "pending_entries_rest_filled_shares": 3},
        "; 3 shares that an entry order filled beyond what was closed for its "
        "trade were not closed by the kill",
    ),
    "singular": (
        {"pending_entries_rest_filled": 1, "pending_entries_rest_filled_shares": 1},
        "; 1 share that an entry order filled beyond what was closed for its "
        "trade was not closed by the kill",
    ),
    # No row count: one entry is assumed.
    "shares_only": (
        {"pending_entries_rest_filled_shares": 2},
        "; 2 shares that an entry order filled beyond what was closed for its "
        "trade were not closed by the kill",
    ),
    # P.101 review 15 — new: two entries filled after the kill settled them.
    # P.101 review 16 — the entries are counted: "that 2 entry orders".
    "two_entries": (
        {"pending_entries_rest_filled": 2, "pending_entries_rest_filled_shares": 5},
        "; 5 shares that 2 entry orders filled beyond what was closed for their "
        "trades were not closed by the kill",
    ),
    # P.101 review 15 — two entries, no share count: the plural generic form
    # (round 14: the singular "an entry order bought more shares ... it").
    "rows_only": ({"pending_entries_rest_filled": 2}, _FILLED_GENERIC_PLURAL),
    "zero_shares": (
        {"pending_entries_rest_filled": 1, "pending_entries_rest_filled_shares": 0},
        _FILLED_GENERIC,
    ),
    "unreadable_shares": (
        {"pending_entries_rest_filled": 1, "pending_entries_rest_filled_shares": "n/a"},
        _FILLED_GENERIC,
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_REST_FILLED_CASES))
async def test_the_kill_note_says_shares_an_entry_bought_after_the_kill_were_not_closed(case):
    """control.py (_rest_filled_clause) — shares an entry order bought after the kill settled it: "; N share(s) an entry order bought after the kill settled it were/was not closed by the kill" (1 share ... was; 3 shares ... were), or, when only pending_entries_rest_filled is set (no usable share count), "; an entry order bought more shares after the kill settled it, and the kill did not close them". Exactly once, after the lead and before the unconfirmed count and the check-OPEN-POSITIONS close. Before: no such clause.

    P.101 review 15 — updated: "filled", not "bought" (a short entry sells), with "that": "; N share(s) that an entry order filled after the kill settled it was/were not closed by the kill"; when more than one entry did (pending_entries_rest_filled > 1), "that entry orders filled after the kill settled them" (new case two_entries: 2 entries, 5 shares), and the generic form is "; an entry order filled more shares after the kill settled it, and the kill did not close them", or "; entry orders filled more shares after the kill settled them, ..." for 2 entries (rows_only: round 14 wrote the singular form for 2). With no row count (shares_only) one entry is assumed. Exactly one form, never "bought".

    P.101 review 16 — updated: the shares are measured against the close the kill sent for the trade, so every form says so: "; N share(s) that an entry order filled beyond what the kill's close covered was/were not closed by the kill"; two_entries "; 5 shares that 2 entry orders filled beyond what the kill's closes covered were not closed by the kill" (the entries are counted); the generic forms "; an entry order filled more shares than the kill's close covered, and the kill did not close them" and, for 2 entries (rows_only), "; entry orders filled more shares than the kill's closes covered, and the kill did not close them". Round 15's "after the kill settled it/them" appears nowhere. Exactly one form, never "bought".

    P.101 review 17 — updated: the shares are measured against what was closed for the trade (the trade's own legs, or another path, may have closed it; the kill then sent no close), so every form says so: "; N share(s) that an entry order filled beyond what was closed for its trade was/were not closed by the kill"; two_entries "; 5 shares that 2 entry orders filled beyond what was closed for their trades were not closed by the kill"; the generic forms "; an entry order filled more shares than were closed for its trade, and the kill did not close them" and, for 2 entries (rows_only), "; entry orders filled more shares than were closed for their trades, and the kill did not close them". Round 16's "the kill's close(s) covered" appears nowhere. Exactly one form, never "bought"."""
    extra, clause = _REST_FILLED_CASES[case]
    counts = _counts(pending_entries_breaker_refused=0, pending_entries_unverified=0, **extra)
    body = await kill_endpoint(_request(kill_switch=_CountsSwitch(counts)))
    note = body["note"] or ""
    assert note.count(clause) == 1
    assert note.index(_PLAIN_LEAD) < note.index(clause) < note.index("(1 unconfirmed)")
    assert note.index("(1 unconfirmed)") < note.index(_CHECK_POSITIONS)
    # One form only.
    forms = {c for _e, c in _REST_FILLED_CASES.values()} | {
        _FILLED_GENERIC, _FILLED_GENERIC_PLURAL,
    }
    assert [f for f in forms if f in note] == [clause]
    assert "bought" not in note
    assert _SETTLED_R15 not in note
    assert _KILLS_CLOSE_R16 not in note
    assert "part of an entry order" not in note
    assert "could not be cancelled" not in note
    assert "OPEN ORDERS" not in note
    assert body["complete"] is False


@pytest.mark.asyncio
async def test_the_kill_note_has_no_rest_filled_clause_without_one():
    """control.py control — pending_entries_rest_filled 0 and no share count: no bought-after-the-kill clause. P.101 review 15 — in either wording or number: no "after the kill settled" (it or them), no "filled more", no "bought". P.101 review 16 — updated (still a control): nor round 16's "beyond what the kill's close(s) covered" / "than the kill's close(s) covered" (no "the kill's close"). P.101 review 17 — updated (still a control): nor round 17's "beyond what was closed for its trade / their trades" / "than were closed for its trade / their trades" (no "closed for")."""
    body = await kill_endpoint(_request(kill_switch=_CountsSwitch(_counts(
        pending_entries_breaker_refused=0, pending_entries_rest_filled=0,
        pending_entries_rest_filled_shares=0,
    ))))
    note = body["note"] or ""
    assert _PLAIN_LEAD in note
    assert "after the kill settled" not in note
    assert "the kill's close" not in note
    assert "closed for" not in note
    assert "filled more" not in note
    assert "bought" not in note
    assert body["complete"] is False


@pytest.mark.asyncio
async def test_the_kill_note_names_the_open_orders_at_the_broker_and_keeps_its_clause_order():
    """control.py — every entry clause set on a re-press: the lead, then the breaker clause and the rest clause, both ending "(check the open orders at your broker)" (the app has no OPEN ORDERS panel), then "2 shares ... were not closed by the kill", the retry clause, the unconfirmed count and the check-OPEN-POSITIONS close. "OPEN ORDERS" appears nowhere. Before: both entry clauses said "(check OPEN ORDERS)" and there was no bought-after clause.

    P.101 review 15 — updated: every entry clause round 15 can write, so residual_entries_uncancelled is set too (unverified 4): its clause "; an unfilled entry order of this install could not be cancelled and may still fill (check the open orders at your broker)" comes after the rest clause and before the rest-filled clause, which now reads "; 2 shares that an entry order filled after the kill settled it were not closed by the kill" (round 14: "2 shares an entry order bought ..."). Each clause once; the open-orders pointer three times (round 14: twice, with no uncancelled clause); no "bought".

    P.101 review 16 — updated: every entry clause round 16 can write, so the three residual clauses are set too (residual_entries_partially_filled 1, residual_entries_filled_unowned 1, open_orders_unread 1; unverified 7). They follow the uncancelled clause, before the rest-filled clause: "; a partly filled entry order of this install with no open trade was left working: ... (check your broker's positions and open orders)", "; an entry order of this install filled before the kill could cancel it and has no open trade, so the kill did not close it (check your broker's positions)", "; the open-order list could not be read, so an entry order of this install may still be working (check the open orders at your broker)". The rest-filled clause now reads "; 2 shares that an entry order filled beyond what the kill's close covered were not closed by the kill" (round 15: "... filled after the kill settled it ..."). Each clause once; the open-orders pointer four times (round 15: three, with no unread-list clause); the plain lead (no unverified_entries_only); no "bought".

    P.101 review 17 — updated: every entry clause round 17 can write, so the three entry-read clauses are set too (pending_entries_unfilled_uncancelled 1, residual_entries_unread 1, entry_fills_unread 1; unverified 9). They follow the residual clauses, before the rest-filled clause: "; an unfilled entry order of an open trade was not confirmed cancelled and may still fill (check the open orders at your broker)", "; an entry order of this install with no open trade could not be read after the kill tried to cancel it: it may have filled (a position no trade holds) or may still fill (check your broker's positions and open orders)", "; the entry order of a closed trade could not be read, so shares it filled past what was closed are unknown (check your broker's positions)". The uncancelled clause now says "; an unfilled entry order of this install was not confirmed cancelled and may still fill ..." (round 16: "... could not be cancelled ..."); the rest-filled clause "; 2 shares that an entry order filled beyond what was closed for its trade were not closed by the kill" (round 16: "... beyond what the kill's close covered ..."). The press held back no timed-out close (no skipped_prior_timeouts), so the retry clause is only "; this press re-attempted the flatten", straight before the unconfirmed count (round 16 always added ", and closes that timed out earlier were NOT re-sent (they may have landed)"). Each clause once; the open-orders pointer five times (round 16: four, with no entry-read clauses); the plain lead; no "bought", no "could not be cancelled", no "the kill's close".

    P.101 review 18 — updated: every entry clause round 18 can write, so the closed-elsewhere counts are set too (closed_elsewhere_fills_unconfirmed 1, closed_elsewhere_fills_unconfirmed_shares 3; unverified 10): "; 3 shares that an entry order filled beyond what its trade recorded may still be held: the trade was closed outside the kill, which did not sell them (check your broker's positions before selling anything)" comes after the rest-filled clause and before the retry clause. The residual-unread clause now reads "; an entry order of this install with no open trade was not confirmed cancelled and could not be read: it may have filled (a position no trade holds) or may still fill (check your broker's positions and open orders)" (round 17: "... could not be read after the kill tried to cancel it ...", gone from the note). The breaker and rest clauses keep their singular wording at a count of 1. Each clause once; the open-orders pointer still five times; the retry clause alone (no held-back close) straight after the closed-elsewhere clause and before "(10 unconfirmed)".

    P.101 review 19 — updated: the partly-filled residual clause now reads "; a partly filled entry order of this install with no open trade may still be working: its rest may still fill, and what it filled is held by no trade (check your broker's positions and open orders)" (round 18: "... was left working: ...", gone from the note): the count also takes an entry whose cancel did not end it, or whose last read showed it working before a read failed. Its place is unchanged. Round 19's new counts are not set here (pending_entries_rest_working_unread, closes_not_sent_guards_unread), so the rest clause keeps its plain form and there is no 'no close was sent' clause. Everything else is as round 18 pinned it."""
    counts = _counts(
        pending_entries_breaker_refused=1, pending_entries_rest_working=1,
        residual_entries_uncancelled=1, residual_entries_partially_filled=1,
        residual_entries_filled_unowned=1, open_orders_unread=1,
        pending_entries_unfilled_uncancelled=1, residual_entries_unread=1,
        entry_fills_unread=1,
        pending_entries_rest_filled=1, pending_entries_rest_filled_shares=2,
        closed_elsewhere_fills_unconfirmed=1,
        closed_elsewhere_fills_unconfirmed_shares=3,
        retry=True, unverified=10,
    )
    body = await kill_endpoint(_request(kill_switch=_CountsSwitch(counts)))
    note = body["note"] or ""
    filled = (
        "; 2 shares that an entry order filled beyond what was closed for its "
        "trade were not closed by the kill"
    )
    clauses = [
        _PLAIN_LEAD, _BREAKER_ENTRY_CLAUSE, _REST_CLAUSE, _UNCANCELLED_CLAUSE,
        _PARTIAL_CLAUSE, _FILLED_UNOWNED_CLAUSE, _OPEN_ORDERS_UNREAD_CLAUSE,
        _PENDING_UNFILLED_CLAUSE, _RESIDUAL_UNREAD_CLAUSE, _ENTRY_FILLS_UNREAD_CLAUSE,
        filled, _ELSEWHERE_CLAUSE_3, _RETRY_CLAUSE, "(10 unconfirmed)", _CHECK_POSITIONS,
    ]
    assert [note.count(c) for c in clauses] == [1] * len(clauses)
    order = [note.index(c) for c in clauses]
    assert order == sorted(order)
    assert note.count(_OPEN_ORDERS_AT_BROKER) == 5
    # P.101 review 17 — the retry clause names no timed-out close.
    assert _RETRY_TIMEOUTS_TAIL not in note
    # P.101 review 18 — nor a close held back in flight: the retry clause
    # alone, straight after the closed-elsewhere clause.
    assert note.count(_ELSEWHERE_CLAUSE_3 + _RETRY_CLAUSE + " (10 unconfirmed)") == 1
    assert "may still land" not in note
    # P.101 review 19 — round 18's "was left working" is gone; round 19's
    # new clauses are absent without their counts.
    assert _PARTIAL_R18 not in note
    assert _REST_UNREAD_CLAUSE not in note
    assert "no close was sent" not in note
    assert _RESIDUAL_UNREAD_R17 not in note
    assert "could not be cancelled" not in note
    assert _KILLS_CLOSE_R16 not in note
    assert _ENTRIES_ONLY_LEAD not in note
    assert _SETTLED_R15 not in note
    assert "OPEN ORDERS" not in note
    assert "bought" not in note
    assert body["complete"] is False
