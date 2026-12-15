"""P.101 review 13 — the kill switch: the rest of a partly filled entry.

- A PENDING_FILL entry that filled part of its qty and whose cancel did not
  land: the filled part is closed, and the rest can still fill. Round 12
  counted the row in ``pending_entries_unverified`` for that press only, so
  an operator re-press re-verified the close alone and reported the kill
  complete while the rest was still working. The row is now kept (per row,
  across presses) and a re-press cancels the entry by its own id again and
  reads it: cleared when the cancel lands or the entry reads canceled,
  expired or rejected; kept when it is still working, or when the rest has
  filled since (``kill.entry_rest_filled_after_close``: shares this kill did
  not close). The count is reported as ``pending_entries_rest_working``.
- A cancel of the entry that lands in the close path's symbol cancel ends
  that state: the kill is complete.
- Counted once: a still-working row whose legs could not be read, or whose
  close is unconfirmed, is one unverified row, not two.
- The leg-unreadable skip (nothing of the row cancelled, no close sent)
  still retries a still-working entry's cancel by its own id — never a leg —
  and counts it in ``orders_canceled``.
- ``done_for_day`` is no longer a terminal state for the kill: a GTC entry
  in it resumes the next session, so the kill cancels it like any working
  entry (unfilled: not settled "done" untouched; partly filled: its rest
  counts as still working).
- control.py: the kill note adds that part of an entry order may still be
  working (check OPEN ORDERS), and the breaker clause now says the entry
  order "may not have been cancelled".

Tests named as controls in their docstring pass on the pre-round-13 code
too; every other test fails on it for the behaviour described.

P.101 review 14 — updated pins (the round-13 text above is kept as the
history it describes):

- An accepted cancel no longer ends the rest: a pending_cancel order can
  still fill. The rest is untracked only when a plain read of the entry
  shows it ended (canceled, expired, rejected or filled). The close path
  therefore reads 'ent-7' right after its close is sent; the leg-unreadable
  skip reads it right after its cancel by id; and a re-press ALWAYS reads it
  after its cancel by id, landed or not (round 13: a landed cancel cleared
  the rest with no read). With ``_RestBroker`` a landed cancel ends the
  entry canceled at once, so each of those reads is a single read that
  shows it ended.
- Shares the entry bought after the kill settled it are recorded
  (``pending_entries_rest_filled`` rows and
  ``pending_entries_rest_filled_shares``; the log's
  ``kill.entry_rest_filled_after_close`` carries ``filled_since``) and the
  rest is untracked when the entry reads filled: the re-press reports
  ``pending_entries_rest_working`` 0, not 1, and the note's rest-filled
  clause ("N shares an entry order bought after the kill settled it were not
  closed by the kill") instead of the still-working one.
- control.py: both entry clauses now say "(check the open orders at your
  broker)" (round 13: "(check OPEN ORDERS)" — the app has no OPEN ORDERS
  panel).

P.101 review 15 — updated pins (the text above is kept as the history it
describes):

- The rest-filled clause says "filled", not "bought" (a short entry sells),
  and "that an entry order ... it": "; 6 shares that an entry order filled
  after the kill settled it were not closed by the kill" (round 14: "6 shares
  an entry order bought after the kill settled it ..."). The log's
  ``kill.entry_rest_filled_after_close`` note says "filled more" too.
  ``_REST_FILLED_MARK`` is now the round-15 wording, so the tests that assert
  the clause absent check the clause the code can actually write.
- Those 6 shares are still reported, not folded into the row: the first
  press SENT the row's close (its outcome ``submitted``), so they were left
  out of a close (round 15 folds such shares into the row only when no close
  was sent: ``kill.entry_rest_filled_row_unclosed``).
- Round 14's ``residual_entries_partially_filled`` count was removed in round
  15: the counts no longer carry it, and carry ``residual_entries_uncancelled``
  (0 here: no entry of this install outside the open row) instead.

P.101 review 16 — updated pins (the text above is kept as the history it
describes):

- ``residual_entries_partially_filled`` is back (with exclusions): the
  partly filled 'ent-7' the snapshot lists is the open row's own entry, left
  to the per-row report, so the count is 0 (not absent).
- Shares past the kill's close are measured once per press after the
  verify, against the qty the kill's close for the row covered
  (``_row_close_base``; 4 here), from the most the entry is known to have
  filled (``_entry_rest_seen``): the rest-filled clause now reads "; 6 shares
  that an entry order filled beyond what the kill's close covered were not
  closed by the kill" (round 15: "... filled after the kill settled it ..."),
  and ``kill.entry_rest_filled_after_close`` carries ``filled`` 10 and
  ``close_covered`` 4 with the note "the entry filled more than the kill's
  close for the row covered; the kill did not close those shares".
  ``_REST_FILLED_MARK`` is now "the kill's close", which every round-16
  rest-filled clause contains, so the absence checks check what the code
  can write. Round 15's fold (``kill.entry_rest_filled_row_unclosed``) is
  gone.
- A press whose only unconfirmed items are entry orders that may still fill
  (a rest still working) leads with "not every entry order of this install
  was confirmed ended (no position close is unconfirmed)" instead of "the
  broker did not confirm every position closed" (``unverified_entries_only``
  equals ``unverified``). A press with rest-filled shares keeps the plain
  lead (those are shares no close covered).
- ``_DoneForDayBroker`` and the done_for_day ``_RestBroker`` use a failing
  open-order list (read again before the residual sweep, failing again):
  the sweep could not run, so ``open_orders_unread`` is 1 and adds 1 to
  ``unverified`` (and to ``unverified_entries_only``).

P.101 review 17 — updated pins (the text above is kept as the history it
describes; test ids are unchanged):

- The rest-filled clause says "beyond what was closed for its trade" (round
  16: "beyond what the kill's close covered"): the trade's own legs, or
  another path, may have closed it. "; 6 shares that an entry order filled
  beyond what was closed for its trade were not closed by the kill". The
  log's ``kill.entry_rest_filled_after_close`` note reads "the entry filled
  more than was closed for its trade; the kill did not close those shares".
  ``_REST_FILLED_MARK`` is now "closed for" (in every round-17 rest-filled
  form: "... closed for its trade" / "... closed for their trades"), so the
  absence checks check what the code can write.
- The retry clause names timed-out closes only when the press held one back
  (``skipped_prior_timeouts`` > 0): a re-press with none says only "; this
  press re-attempted the flatten" (round 16 always added ", and closes that
  timed out earlier were NOT re-sent (they may have landed)").
- A closed row's entry is read after every close has gone out (one row
  here, so still right after its close); a read that fails is counted
  (``entry_fills_unread``). None fails here: 0.
- An open trade's unfilled entry that reads still working with nothing
  filled and was not confirmed cancelled (the done_for_day entry whose
  cancel fails) is counted in ``pending_entries_unfilled_uncancelled`` and
  in ``unverified_entries_only``: it is only an entry order that may still
  fill (round 16 counted it as a possible position).

P.101 review 19 — updated pins (the text above is kept as the history it
describes; test ids are unchanged):

- The report-only reads of an entry run after the verify loop (and its retry
  closes): the read of 'ent-7' after close_position(AAA, 4) now comes after
  the verify's read of that close ('close-1'), not right after the close
  (round 18 read the entry first, so a failed close with no stop waited
  behind a read that only reports).
- A re-press no longer re-checks the entry before its closes: 'ent-7' joins
  the post-close cancel pass (cancelled by its own id, never read first) and
  is read after the verify, so the re-press's cancel is followed by the
  verify's read of 'close-1' and then the plain read of 'ent-7' (round 18:
  the read came right after the cancel, before the verify).
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import app.modules.executor.kill_switch as ks_mod
import app.modules.market_data.alpaca_client as ac
import pytest
from app.api.control import kill as kill_endpoint
from app.modules.executor.kill_switch import kill_result_incomplete

from tests.unit.test_p501_review6_kill import _Book, _executor, _kill, paper_mod
from tests.unit.test_p501_review7_kill import _KwLogSpy
from tests.unit.test_p501_review8_pending_entry import _pending
from tests.unit.test_p501_review11_kill import (
    _PREFIX,
    _SL,
    _SL_COID,
    _TAG,
    _TP,
    _TP_COID,
    _indexed_executor,
    _NotCancelableError,
)
from tests.unit.test_p501_review12_kill import (
    _GUARDS_UNREAD,
    _Audit,
    _counts,
    _CountsSwitch,
    _request,
    _ScriptedBroker,
)


@pytest.fixture(autouse=True)
def _tag(monkeypatch):
    monkeypatch.setattr(ac, "_INSTANCE_TAG", _TAG)
    monkeypatch.setattr(paper_mod, "LEG_RELEASE_POLL_S", 0.0)
    monkeypatch.setattr(ks_mod, "KILL_FLATTEN_BUDGET_S", 60.0)


@pytest.fixture
def kill_log(monkeypatch):
    spy = _KwLogSpy()
    monkeypatch.setattr(ks_mod, "log", spy)
    return spy


# P.101 review 14 — both entry clauses end "(check the open orders at your
# broker)" (round 13: "(check OPEN ORDERS)" — the app has no such panel).
_OPEN_ORDERS = "(check the open orders at your broker)"
_REST_CLAUSE = (
    "; part of an entry order may still be working at the broker and could "
    "fill (check the open orders at your broker)"
)
_BREAKER_ENTRY_CLAUSE = (
    "; an entry order may not have been cancelled while the broker's circuit "
    "breaker was refusing calls, so it may still fill (check the open orders "
    "at your broker)"
)
# P.101 review 14 — the rest-filled clause, for the 6 shares the rest of
# 'ent-7' filled after the first press settled its filled 4.
# P.101 review 15 — "that an entry order filled" (round 14: "an entry order
# bought"): a short entry sells, so "bought" was wrong for it.
# P.101 review 16 — "beyond what the kill's close covered" (round 15: "after
# the kill settled it"): the shares are measured against the close the kill
# sent for the row (4), once that close went out.
# P.101 review 17 — "beyond what was closed for its trade" (round 16: "beyond
# what the kill's close covered"): the trade's own legs, or another path, may
# have closed it.
_REST_FILLED_CLAUSE = (
    "; 6 shares that an entry order filled beyond what was closed for its "
    "trade were not closed by the kill"
)
# P.101 review 16 — in every rest-filled clause the code can write now (N
# shares, one or more entries, or no share count).
# P.101 review 17 — "closed for" (round 16: "the kill's close"): every
# round-17 form says "... closed for its trade" or "... closed for their
# trades".
_REST_FILLED_MARK = "closed for"
# P.101 review 17 — round 16's wording, which no note carries any more.
_REST_FILLED_R16 = "the kill's close"
_REST_FILLED_LOG_NOTE = (
    "the entry filled more than was closed for its trade; the kill did not "
    "close those shares"
)
_PLAIN_LEAD = "the broker did not confirm every position closed"
# P.101 review 16 — every unconfirmed item is an entry order that may still
# fill (no position close is unconfirmed).
_ENTRIES_ONLY_LEAD = (
    "not every entry order of this install was confirmed ended (no position "
    "close is unconfirmed)"
)
_BREAKER_LEAD = (
    "the broker's circuit breaker was refusing orders, so some closes never went out"
)
_RETRY_CLAUSE = "; this press re-attempted the flatten"
# P.101 review 17 — added to the retry clause only when the press held back a
# close that timed out earlier (skipped_prior_timeouts > 0).
_RETRY_TIMEOUTS_TAIL = (
    ", and closes that timed out earlier were NOT re-sent (they may have landed)"
)


class _RestBroker:
    """Row 7's entry 'ent-7' on AAA (this install's client id): 10 ordered,
    ``filled`` of them filled, in ``status``. Tests move both between
    presses, as the broker would.

    ``cancels``: the outcome of each cancel of 'ent-7' in turn — "fail" (a
    plain broker error) or "lands" (the entry ends canceled with what had
    filled); past the list every cancel fails. A cancel of an entry that has
    already ended is refused 422. ``snapshot``: "listed" (the open-order read
    lists the entry while it works) or "fails". ``legs_listed``: the snapshot
    also lists the bracket's two exit legs (held, bare-UUID client ids).
    ``nested_fails``: the nested read of 'ent-7' (the read that shows the
    bracket legs) fails. ``close_status``: what a read of a close this kill
    sent answers — "filled", or "accepted" (still working, nothing filled).
    ``events``: every call, in order."""

    def __init__(
        self,
        *,
        status: str = "partially_filled",
        filled: int = 4,
        cancels: tuple = (),
        snapshot: str = "listed",
        legs_listed: bool = False,
        nested_fails: bool = False,
        close_status: str = "filled",
    ):
        self.status = status
        self.filled = filled
        self.cancels = list(cancels)
        self.snapshot = snapshot
        self.legs_listed = legs_listed
        self.nested_fails = nested_fails
        self.close_status = close_status
        self.events: list[tuple] = []
        self.close_calls: list[tuple[str, int]] = []
        self._closes: dict[str, int] = {}

    def _entry(self):
        return SimpleNamespace(
            id="ent-7", symbol="AAA", client_order_id=f"{_PREFIX}7", side="buy",
            status=self.status, qty=10, filled_qty=self.filled,
            filled_avg_price=(100.0 if self.filled else None), legs=[],
        )

    def _legs(self) -> list:
        return [
            SimpleNamespace(id=lid, symbol="AAA", client_order_id=coid, side="sell",
                            status="held", qty=10, filled_qty=0,
                            filled_avg_price=None, legs=[])
            for lid, coid in ((_TP, _TP_COID), (_SL, _SL_COID))
        ]

    async def list_orders(self, *, status="all", limit=100, **_kw):
        self.events.append(("list", status))
        if status != "open":
            return []
        if self.snapshot == "fails":
            raise RuntimeError("503 service unavailable")
        out = []
        if self.status in ("new", "accepted", "partially_filled", "done_for_day"):
            out.append(self._entry())
        if self.legs_listed:
            out.extend(self._legs())
        return out

    async def get_order(self, oid, *, nested=False):
        oid = str(oid)
        self.events.append(("read", oid, bool(nested)))
        if oid == "ent-7":
            if nested and self.nested_fails:
                raise RuntimeError("503 service unavailable")
            return self._entry()
        q = self._closes.get(oid, 0)
        done = self.close_status == "filled"
        return SimpleNamespace(id=oid, status=self.close_status,
                               filled_qty=(q if done else 0), qty=q,
                               filled_avg_price=(99.0 if done else None), legs=[])

    async def cancel_order(self, oid):
        oid = str(oid)
        if oid != "ent-7":
            self.events.append(("cancel", oid, "landed"))
            return
        if self.status in ("filled", "canceled", "expired", "rejected"):
            self.events.append(("cancel", oid, "refused"))
            raise _NotCancelableError("422 order is not cancelable")
        outcome = self.cancels.pop(0) if self.cancels else "fail"
        if outcome == "fail":
            self.events.append(("cancel", oid, "failed"))
            raise RuntimeError("500 internal server error")
        self.events.append(("cancel", oid, "landed"))
        self.status = "canceled"

    async def close_position(self, symbol, qty=None):
        q = int(qty or 0)
        self.events.append(("close", symbol, q))
        self.close_calls.append((symbol, q))
        oid = f"close-{len(self.close_calls)}"
        self._closes[oid] = q
        return SimpleNamespace(id=oid, filled_avg_price=None)

    async def list_positions(self):
        return []

    def entry_calls(self, since: int = 0) -> list[tuple]:
        """The cancels of 'ent-7' and its plain (not nested) reads, from
        event ``since`` on."""
        return [
            e for e in self.events[since:]
            if e[1] == "ent-7" and (e[0] == "cancel" or (e[0] == "read" and not e[2]))
        ]

    def cancels_sent(self) -> list[tuple]:
        return [e for e in self.events if e[0] == "cancel"]


async def _engage(ks):
    """The first press (the daily-loss breaker's)."""
    return await asyncio.wait_for(ks.engage(reason="DAILY_LOSS_5PCT"), 20)


async def _operator_press(ks):
    """A KILL press through the endpoint (on an engaged switch: an operator
    re-press, which re-attempts the flatten). Returns (body, counts)."""
    audit = _Audit()
    req = _request(kill_switch=ks, orchestrator=None, audit_logger=audit)
    body = await asyncio.wait_for(kill_endpoint(req), 20)
    counts = next(p for a, _u, p in audit.rows if a == "KILL_SWITCH_ENGAGED_API")
    return body, counts, [a for a, _u, _p in audit.rows]


def _partial_switch(**broker_kw):
    """Row 7 PENDING_FILL; its entry filled 4 of 10 and is listed."""
    book = _Book([_pending()])
    broker = _RestBroker(**broker_kw)
    ks = _kill(broker, book, _executor(broker, book))
    return book, broker, ks


# ─────────────── (1) a re-press re-checks the rest of the entry ───────────────


# What changed at the broker between the presses, and what the re-press
# then does with 'ent-7': (broker changes, the re-press's calls on it,
# cancels landed, rest still working, shares filled since the first press).
_BETWEEN = {
    # The broker answers again: the re-press cancel lands. P.101 review 14 —
    # then the entry is read (a landed cancel is not an ended order): it
    # reads canceled, so the rest has ended.
    "cancel_lands": (
        {"cancels": ["lands"]},
        [("cancel", "ent-7", "landed"), ("read", "ent-7", False)],
        1,
        False,
        0,
    ),
    # Still failing: the cancel fails and the entry still reads
    # partially_filled.
    "still_failing": (
        {"cancels": ["fail"]},
        [("cancel", "ent-7", "failed"), ("read", "ent-7", False)],
        0,
        True,
        0,
    ),
    # The rest filled after the first press (10 of 10): the cancel is refused
    # and the read shows it filled — 6 shares this kill did not close. P.101
    # review 14 — the entry has ended (filled), so its rest is no longer
    # working; the 6 shares are reported as bought after the kill settled it.
    # P.101 review 15 — reported as FILLED after the kill settled it.
    # P.101 review 16 — reported as filled beyond what the kill's close (4)
    # covered: 10 filled in all, less the 4 the first press's close covered.
    # P.101 review 17 — worded "beyond what was closed for its trade".
    "rest_filled": (
        {"status": "filled", "filled": 10},
        [("cancel", "ent-7", "refused"), ("read", "ent-7", False)],
        0,
        False,
        6,
    ),
    # It expired at the broker, nothing more filled: the cancel is refused
    # and the read shows it ended.
    "expired": (
        {"status": "expired"},
        [("cancel", "ent-7", "refused"), ("read", "ent-7", False)],
        0,
        False,
        0,
    ),
}

# P.101 review 14 — the first press's calls on 'ent-7' when all three
# cancels fail: the per-row cancel; the settle's read, cancel and re-read;
# the close path's symbol cancel; then the read of the entry right after
# close_position(AAA, 4) went out (still partially_filled: the rest stays
# tracked). Round 13 ended the press on the third cancel, with no read.
_FIRST_PRESS_CALLS = [
    ("cancel", "ent-7", "failed"), ("read", "ent-7", False),
    ("cancel", "ent-7", "failed"), ("read", "ent-7", False),
    ("cancel", "ent-7", "failed"), ("read", "ent-7", False),
]


def _read_right_after(events: list, call: tuple) -> bool:
    """P.101 review 14 — the event right after ``call`` is a plain read of
    'ent-7'."""
    i = events.index(call)
    return events[i + 1 : i + 2] == [("read", "ent-7", False)]


def _read_after_the_verify(events: list, call: tuple) -> bool:
    """P.101 review 19 — the events right after ``call`` are the verify's
    read of the kill's close ('close-1') and then a plain read of 'ent-7':
    the report-only read of the entry runs after the verify loop (round 18
    read it right after ``call``, before the verify)."""
    i = events.index(call)
    return events[i + 1 : i + 3] == [("read", "close-1", False), ("read", "ent-7", False)]


@pytest.mark.asyncio
@pytest.mark.parametrize("between", list(_BETWEEN))
async def test_a_re_press_re_checks_the_rest_of_a_partly_filled_entry(kill_log, between):
    """review 13 — the first press closed the filled 4 of a 4/10 entry and every cancel of it failed (not complete). The operator re-press cancels 'ent-7' by its id again and reads it: complete with pending_entries_rest_working 0 when the cancel lands or it reads expired; still NOT complete with pending_entries_rest_working 1 (and the note's check-OPEN-ORDERS clause) while it reads partially_filled, and when the rest has filled since (kill.entry_rest_filled_after_close). No second close is sent. Before: the re-press only re-verified the close and reported the kill complete without touching the entry.

    P.101 review 14 — updated: (1) the first press reads 'ent-7' right after its close went out (the read that keeps the rest tracked; round 13 sent no such read). (2) A landed re-press cancel is followed by a plain read of 'ent-7' (round 13 cleared the rest on the landed cancel alone); it reads canceled, so the kill is complete. In every case the read comes right after the cancel. (3) When the rest filled since the first press, the read shows the entry ended (filled): pending_entries_rest_working is 0 (round 13: 1), pending_entries_rest_filled 1 and pending_entries_rest_filled_shares 6, still one unverified row and NOT complete; the note carries the rest-filled clause ("6 shares an entry order bought after the kill settled it were not closed by the kill"), not the still-working one; the log's kill.entry_rest_filled_after_close has filled_since=6. (4) The still-working clause now says to check the open orders at your broker.

    P.101 review 15 — updated: (1) the rest-filled clause says "filled", not "bought": "; 6 shares that an entry order filled after the kill settled it were not closed by the kill" (round 14: "6 shares an entry order bought after the kill settled it ..."), and no "bought" anywhere in the note; the log's note says "the entry filled more after the kill settled ...". (2) The first press SENT the row's close (outcome 'submitted'), so the 6 shares were left out of a close and are reported, never folded into the row (no kill.entry_rest_filled_row_unclosed). (3) The counts no longer carry residual_entries_partially_filled (round 15 removed that count; round 14 pinned it at 0 here) and carry residual_entries_uncancelled 0. (4) _REST_FILLED_MARK, asserted absent from the still-working note, is the round-15 wording. Every other outcome is as round 14 pinned it: on the round-14 code cancel_lands, still_failing and expired differ only in (3), and rest_filled in (1) and (3).

    P.101 review 16 — updated: (1) residual_entries_partially_filled is back: 0 on both presses (the partly filled 'ent-7' the snapshot lists is the open row's own entry, left to the per-row report), with residual_entries_filled_unowned 0 and open_orders_unread 0. (2) The first press records what its close for the row covered (_row_close_base 4, sized from the settle's filled 4) and the most the entry is known to have filled (_entry_rest_seen 4): nothing past the close, so no rest-filled record. (3) rest_filled: the re-press reads the entry filled 10, and after the verify the 6 shares past the close's 4 are reported: the clause now reads "; 6 shares that an entry order filled beyond what the kill's close covered were not closed by the kill" (round 15: "... filled after the kill settled it ..."), and the one kill.entry_rest_filled_after_close carries filled 10, close_covered 4, filled_since 6 and the note "the entry filled more than the kill's close for the row covered; the kill did not close those shares". It keeps the plain lead (unverified_entries_only 0: those shares are a position no close covered). (4) still_failing: the rest still working is the press's only unconfirmed item and only an entry order that may still fill (unverified_entries_only 1 = unverified), so the note leads with "not every entry order of this install was confirmed ended (no position close is unconfirmed)" instead of "the broker did not confirm every position closed" (which it no longer carries). (5) _REST_FILLED_MARK is "the kill's close" (every round-16 rest-filled clause). Round 15's fold log (kill.entry_rest_filled_row_unclosed) no longer exists.

    P.101 review 17 — updated: (1) rest_filled: the clause now reads "; 6 shares that an entry order filled beyond what was closed for its trade were not closed by the kill" (round 16: "... beyond what the kill's close covered ..."), and kill.entry_rest_filled_after_close's note "the entry filled more than was closed for its trade; the kill did not close those shares"; round 16's "the kill's close" appears nowhere. (2) The re-press held back no timed-out close (skipped_prior_timeouts 0), so the retry clause is only "; this press re-attempted the flatten", straight before the unconfirmed count (round 16 always added ", and closes that timed out earlier were NOT re-sent (they may have landed)"). (3) The first press's read of 'ent-7' after its close is round 17's follow-up read (queued, then run after every close; one row, so still right after it); it answered, so nothing is counted unread (entry_fills_unread 0, _entry_unread empty), and neither press has an unreadable residual entry or an open trade's unfilled entry left working (residual_entries_unread 0, pending_entries_unfilled_uncancelled 0). (4) _REST_FILLED_MARK is "closed for" (every round-17 rest-filled form).

    P.101 review 19 — updated: (1) the first press's read of 'ent-7' after close_position(AAA, 4) is a report-only read, and those now run after the verify loop: the press ends close_position(AAA, 4), the verify's read of 'close-1', then the plain read of 'ent-7' (round 18: the entry read came right after the close, before the verify read the close). (2) The re-press no longer re-checks 'ent-7' before its closes: it cancels it by its own id in the post-close cancel pass (no read before the cancel) and reads it after the verify, so its events after the open-order snapshot are exactly the cancel, the verify's read of 'close-1', then the plain read of 'ent-7' (round 18: the read came right after the cancel, and the verify's read of the close last). Every count, the note and the logs are as round 18 pinned them."""
    changes, calls, landed, still_working, filled_since = _BETWEEN[between]
    book, broker, ks = _partial_switch(cancels=("fail", "fail", "fail"))
    first = await _engage(ks)
    # The first press (as round 12): the filled 4 closed, three cancels
    # failed, not complete.
    assert broker.close_calls == [("AAA", 4)]
    assert broker.cancels_sent() == [("cancel", "ent-7", "failed")] * 3
    assert first["unverified"] == 1
    assert kill_result_incomplete(first) is True
    assert broker.status == "partially_filled"
    # P.101 review 14 — and it read the entry after the close. P.101 review
    # 19 — after the verify's read of that close too (a report-only read):
    # the press ends close, read of the close, read of the entry.
    assert broker.entry_calls() == _FIRST_PRESS_CALLS
    assert _read_after_the_verify(broker.events, ("close", "AAA", 4))
    assert broker.events[-3:] == [
        ("close", "AAA", 4), ("read", "close-1", False), ("read", "ent-7", False),
    ]
    # P.101 review 15 — the first press sent the row's close: shares the
    # entry fills after this are shares left out of a close.
    assert ks._row_outcomes["id:7"] == ("submitted", "close-1")
    # P.101 review 16 — that close covered the settle's filled 4, and the
    # entry is known to have filled 4: nothing past the close yet.
    assert ks._row_close_base["id:7"] == 4
    assert ks._entry_rest_seen["id:7"] == 4
    assert ks._entry_rest_filled == {}
    assert first["pending_entries_rest_filled"] == 0
    # P.101 review 16 — round 14's count is back; 'ent-7' is the open row's
    # own entry (excluded from the residual sweep's counts).
    assert first["residual_entries_partially_filled"] == 0
    assert first["residual_entries_filled_unowned"] == 0
    assert first["residual_entries_uncancelled"] == 0
    assert first["open_orders_unread"] == 0
    # The rest still working is the only unconfirmed item: entry-only.
    assert first["unverified_entries_only"] == 1

    for k, v in changes.items():
        setattr(broker, k, v)
    mark = len(broker.events)
    body, counts, actions = await _operator_press(ks)

    # The re-press re-checked the entry, by its own id.
    assert broker.entry_calls(mark) == calls
    # P.101 review 14 — and read it, whatever the cancel's outcome. P.101
    # review 19 — cancelled in the post-close pass with no read before it,
    # and read after the verify's read of the close: after the snapshot, the
    # cancel, the read of 'close-1', then the read of 'ent-7'.
    assert _read_after_the_verify(broker.events[mark:], calls[0])
    assert broker.events[mark:] == [
        ("list", "all"), ("read", "ent-7", True), ("list", "open"),
        calls[0], ("read", "close-1", False), calls[1],
    ]
    assert counts["retry"] is True
    assert counts["orders_canceled"] == landed
    # Nothing is closed again: the close of the 4 was verified filled.
    assert broker.close_calls == [("AAA", 4)]
    assert counts["positions_closed"] == 0
    assert counts["pending_entries_rest_working"] == (1 if still_working else 0)
    assert counts["pending_entries_rest_filled"] == (1 if filled_since else 0)
    assert counts["pending_entries_rest_filled_shares"] == filled_since
    incomplete = still_working or filled_since > 0
    # One row, counted once however it is reported.
    assert counts["unverified"] == (1 if incomplete else 0)
    assert counts["pending_entries_unverified"] == 0
    # P.101 review 16 — round 14's residual_entries_partially_filled count is
    # back: 0 here ('ent-7', listed while it still works, is the open row's
    # own entry); nothing of this install filled unowned; the list was read.
    assert counts["residual_entries_partially_filled"] == 0
    assert counts["residual_entries_filled_unowned"] == 0
    assert counts["residual_entries_uncancelled"] == 0
    assert counts["open_orders_unread"] == 0
    # A rest still working is only an entry that may still fill; shares past
    # the close are a position the kill did not close.
    assert counts["unverified_entries_only"] == (1 if still_working else 0)
    assert counts["pending_entries_breaker_refused"] == 0
    assert body["complete"] is (not incomplete)
    if incomplete:
        note = body["note"] or ""
        clause = _REST_CLAUSE if still_working else _REST_FILLED_CLAUSE
        assert note.count(clause) == 1
        # P.101 review 15 — "filled", never "bought".
        assert "bought" not in note
        # P.101 review 17 — round 16's rest-filled wording is gone, and no
        # timed-out close was held back, so the retry clause does not name
        # one: it runs straight into the unconfirmed count.
        assert _REST_FILLED_R16 not in note
        assert _RETRY_TIMEOUTS_TAIL not in note
        assert note.count(_RETRY_CLAUSE + " (1 unconfirmed)") == 1
        if still_working:
            assert _REST_FILLED_MARK not in note
            # P.101 review 16 — the entry-only lead, not the plain one.
            lead = _ENTRIES_ONLY_LEAD
            assert _PLAIN_LEAD not in note
        else:
            assert "may still be working" not in note
            assert _OPEN_ORDERS not in note
            assert "could not be cancelled" not in note
            assert "after the kill settled it" not in note
            lead = _PLAIN_LEAD
            assert _ENTRIES_ONLY_LEAD not in note
        assert note.count(lead) == 1
        assert (
            note.index(lead) < note.index(clause)
            < note.index(_RETRY_CLAUSE) < note.index("(1 unconfirmed)")
        )
        assert "OPEN ORDERS" not in note
        assert "KILL_SWITCH_INCOMPLETE" in actions
    else:
        assert body["note"] is None
        assert "KILL_SWITCH_INCOMPLETE" not in actions
    filled_after = [kw for e, kw in kill_log.records if e == "kill.entry_rest_filled_after_close"]
    if between == "rest_filled":
        assert len(filled_after) == 1
        assert filled_after[0]["order"] == "ent-7"
        assert filled_after[0]["symbol"] == "AAA"
        # P.101 review 16 — measured against the close: 10 filled in all, 4
        # covered by the first press's close.
        assert filled_after[0]["filled"] == 10
        assert filled_after[0]["close_covered"] == 4
        assert filled_after[0]["filled_since"] == 6
        assert filled_after[0]["note"] == _REST_FILLED_LOG_NOTE
        assert ks._entry_rest_seen["id:7"] == 10
        assert ks._entry_rest_filled == {"id:7": 6}
    else:
        assert filled_after == []
        assert ks._entry_rest_filled == {}
    # P.101 review 15 — a close was sent for the row, so no shares were
    # folded into it as part of an unclosed row. P.101 review 16 — that fold
    # (and its log) is gone altogether.
    assert "kill.entry_rest_filled_row_unclosed" not in kill_log.events
    # The first press's own report of the row.
    assert first["pending_entries_rest_working"] == 1
    assert first["pending_entries_unverified"] == 0
    assert (book.rows[7].status, book.rows[7].sm_state) == ("OPEN", "PENDING_FILL")
    # P.101 review 17 — on both presses: every read of 'ent-7' answered, so
    # nothing is counted unread; no residual entry, no unfilled entry left
    # working, and no timed-out close held back on the re-press.
    for c in (first, counts):
        assert c["entry_fills_unread"] == 0
        assert c["residual_entries_unread"] == 0
        assert c["pending_entries_unfilled_uncancelled"] == 0
    assert ks._entry_unread == {}
    assert counts["skipped_prior_timeouts"] == 0


@pytest.mark.asyncio
async def test_a_second_re_press_clears_the_rest_once_its_cancel_lands(kill_log):
    """review 13 — three presses: the first closes the filled 4 (cancels fail), the first re-press still cannot cancel the rest (not complete), the second re-press's cancel lands: complete, pending_entries_rest_working 0 (before: every re-press read complete and none touched the entry). P.101 review 14 — updated: the second re-press's landed cancel is followed by a plain read of 'ent-7' (round 13 cleared the rest on the landed cancel, unread); the read shows it canceled, which is what ends the rest; nothing filled since, so no rest-filled shares are reported. P.101 review 19 — updated: each re-press cancels 'ent-7' in the post-close cancel pass (no read before the cancel) and reads it after the verify loop, so the landed cancel is followed by the verify's read of the close ('close-1') and then the plain read of 'ent-7' (round 18: the read right after the cancel, before the verify); the first re-press's failed cancel likewise."""
    _book, broker, ks = _partial_switch(cancels=("fail", "fail", "fail"))
    await _engage(ks)
    broker.cancels = ["fail"]
    mark = len(broker.events)
    body1, counts1, _a = await _operator_press(ks)
    assert broker.entry_calls(mark) == [("cancel", "ent-7", "failed"), ("read", "ent-7", False)]
    # P.101 review 19 — the read after the verify's read of the close.
    assert _read_after_the_verify(broker.events[mark:], ("cancel", "ent-7", "failed"))
    assert body1["complete"] is False
    assert counts1["pending_entries_rest_working"] == 1
    broker.cancels = ["lands"]
    mark = len(broker.events)
    body2, counts2, _a = await _operator_press(ks)
    assert broker.entry_calls(mark) == [("cancel", "ent-7", "landed"), ("read", "ent-7", False)]
    assert _read_after_the_verify(broker.events[mark:], ("cancel", "ent-7", "landed"))
    assert broker.status == "canceled"
    assert body2["complete"] is True
    assert counts2["orders_canceled"] == 1
    assert counts2["pending_entries_rest_working"] == 0
    assert counts2["pending_entries_rest_filled"] == 0
    assert counts2["pending_entries_rest_filled_shares"] == 0
    assert counts2["unverified"] == 0
    assert broker.close_calls == [("AAA", 4)]


@pytest.mark.asyncio
async def test_a_re_press_after_a_clean_partial_press_does_not_touch_the_entry(kill_log):
    """review 13 control — the first press's cancel landed (4 filled, the rest canceled): the kill is complete, and a re-press sends no cancel and no plain read of the entry."""
    _book, broker, ks = _partial_switch(cancels=("lands",))
    first = await _engage(ks)
    assert first["unverified"] == 0
    assert broker.close_calls == [("AAA", 4)]
    mark = len(broker.events)
    body, counts, _a = await _operator_press(ks)
    assert broker.entry_calls(mark) == []
    assert body["complete"] is True
    assert counts["unverified"] == 0
    assert counts["orders_canceled"] == 0
    assert broker.close_calls == [("AAA", 4)]


# ─────────────── (2) a cancel that lands in the close path ───────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["lands_in_close_path", "never_lands"])
async def test_a_cancel_of_the_entry_in_the_close_path_ends_the_rest(kill_log, case):
    """review 13 — the snapshot lists the 4/10 entry; the per-row cancel and the settle's cancel fail and its re-read still says partially_filled. When the close path's symbol cancel of 'ent-7' lands, the rest is ended: complete, no note (before: counted unverified although the cancel landed). When it fails too, the kill is not complete and the note says part of an entry order may still be working (check OPEN ORDERS).

    P.101 review 14 — updated: a landed cancel no longer ends the rest by itself (a pending_cancel order can still fill). In both cases the close path reads 'ent-7' right after close_position(AAA, 4) went out (round 13: no read; it ended the rest because the entry's id was among the landed cancels). When the cancel landed, that read shows the entry canceled and it is the read that ends the rest (still complete, no note); when it never landed, the read shows it partially_filled and the rest stays tracked. The note's clause now says to check the open orders at your broker.

    P.101 review 16 — updated (never_lands): the rest still working is the press's only unconfirmed item, and only an entry order that may still fill (unverified_entries_only 1 = unverified; the close of the filled 4 was verified), so the note leads with "not every entry order of this install was confirmed ended (no position close is unconfirmed)" instead of "the broker did not confirm every position closed". In both cases the partly filled 'ent-7' the snapshot lists is the open row's own entry: residual_entries_partially_filled 0, and the list was read (open_orders_unread 0).

    P.101 review 19 — updated: the read of 'ent-7' after close_position(AAA, 4) is a report-only read, which now runs after the verify loop: the close is followed by the verify's read of 'close-1' and then the plain read of 'ent-7' (round 18: the entry read right after the close). Its answer, and every count, are as before."""
    lands = case == "lands_in_close_path"
    _book, broker, ks = _partial_switch(
        cancels=("fail", "fail", "lands" if lands else "fail")
    )
    body, counts, actions = await _operator_press(ks)
    ev = broker.events
    assert broker.close_calls == [("AAA", 4)]
    # The settle saw the rest still working either way.
    assert "kill.pending_entry_rest_still_working" in kill_log.events
    # P.101 review 14 — the entry is read after the close either way. P.101
    # review 19 — after the verify's read of that close.
    assert broker.entry_calls() == [
        ("cancel", "ent-7", "failed"), ("read", "ent-7", False),
        ("cancel", "ent-7", "failed"), ("read", "ent-7", False),
        ("cancel", "ent-7", "landed" if lands else "failed"), ("read", "ent-7", False),
    ]
    assert _read_after_the_verify(ev, ("close", "AAA", 4))
    assert ev[-3:] == [("close", "AAA", 4), ("read", "close-1", False), ("read", "ent-7", False)]
    assert counts["pending_entries_rest_filled"] == 0
    assert counts["pending_entries_rest_filled_shares"] == 0
    # P.101 review 16 — 'ent-7' is the open row's own entry.
    assert counts["residual_entries_partially_filled"] == 0
    assert counts["open_orders_unread"] == 0
    if lands:
        assert broker.cancels_sent() == [
            ("cancel", "ent-7", "failed"), ("cancel", "ent-7", "failed"),
            ("cancel", "ent-7", "landed"),
        ]
        # The landed cancel is the close path's, right before the close.
        assert ev.index(("cancel", "ent-7", "landed")) < ev.index(("close", "AAA", 4))
        assert body["complete"] is True
        assert body["note"] is None
        assert counts["unverified"] == 0
        assert counts["orders_canceled"] == 1
        assert counts["pending_entries_rest_working"] == 0
        assert "KILL_SWITCH_INCOMPLETE" not in actions
    else:
        assert broker.cancels_sent() == [("cancel", "ent-7", "failed")] * 3
        assert body["complete"] is False
        note = body["note"] or ""
        assert note.count(_REST_CLAUSE) == 1
        # P.101 review 16 — the entry-only lead (was _PLAIN_LEAD).
        assert note.count(_ENTRIES_ONLY_LEAD) == 1
        assert _PLAIN_LEAD not in note
        assert (
            note.index(_ENTRIES_ONLY_LEAD) < note.index(_REST_CLAUSE)
            < note.index("(1 unconfirmed)")
        )
        assert "may not have been cancelled" not in note
        assert _REST_FILLED_MARK not in note
        assert "OPEN ORDERS" not in note
        assert counts["unverified_entries_only"] == 1
        assert counts["unverified"] == 1
        assert counts["orders_canceled"] == 0
        assert counts["pending_entries_rest_working"] == 1
        assert counts["pending_entries_unverified"] == 0
        assert "KILL_SWITCH_INCOMPLETE" in actions
    assert counts["pending_entries_breaker_refused"] == 0
    assert counts["breaker_open"] is False


# ─────────────── (3) a still-working row is counted once ───────────────


@pytest.mark.asyncio
async def test_a_still_working_entry_whose_legs_cannot_be_read_is_one_unverified_row(kill_log):
    """review 13 — 4/10 entry, every cancel fails, and the nested leg read fails (no close sent): unverified is 1 for the one own row — legs_unsettled 1 and pending_entries_rest_working 1 are the same row (before: 2, counted as a pending entry AND as unsettled legs)."""
    _book, broker, ks = _partial_switch(cancels=("fail", "fail", "fail"), nested_fails=True)
    res = await _engage(ks)
    assert res["own_rows"] == 1
    assert res["unverified"] == 1
    assert res["legs_unsettled"] == 1
    assert res["pending_entries_rest_working"] == 1
    assert res["pending_entries_unverified"] == 0
    assert broker.close_calls == []
    assert res["positions_closed"] == 0
    assert kill_result_incomplete(res) is True
    assert "kill.legs_unreadable_nothing_cancelled" in kill_log.events


@pytest.mark.asyncio
async def test_a_still_working_entry_whose_close_is_unconfirmed_is_one_unverified_row(kill_log):
    """review 13 — 4/10 entry, every cancel fails, close_position(AAA, 4) is sent and still reads accepted (nothing filled) after both verify reads: unverified is 1 for the one own row (before: 2, the pending entry and the unconfirmed close)."""
    _book, broker, ks = _partial_switch(cancels=("fail", "fail", "fail"), close_status="accepted")
    res = await _engage(ks)
    assert broker.close_calls == [("AAA", 4)]
    assert res["own_rows"] == 1
    assert res["unverified"] == 1
    assert res["pending_entries_rest_working"] == 1
    assert res["pending_entries_unverified"] == 0
    assert res["legs_unsettled"] == 0
    assert kill_result_incomplete(res) is True
    assert "kill.close_orders_unverified" in kill_log.events


# ─────────────── (4) the leg-unreadable skip retries the entry's cancel ───────────────


@pytest.mark.asyncio
async def test_the_leg_unreadable_skip_retries_the_entrys_cancel_by_its_id(kill_log):
    """review 13 — 4/10 entry with its two legs listed (ours by the order index); the per-row cancel and the settle's cancel fail, the settle still reads it partially_filled, and the nested leg read fails. The skip that cancels nothing of the row and sends no close still cancels 'ent-7' by its own id — never a leg — and that landed cancel counts in orders_canceled (before: the skip dropped the entry's last cancel; orders_canceled 0). P.101 review 14 — updated: the landed cancel is followed at once by a plain read of 'ent-7' (round 13: none; the landed cancel alone ended the rest); that read shows it canceled, and it is the read that ends the rest."""
    book = _Book([_pending()])
    broker = _RestBroker(cancels=("fail", "fail", "lands"), nested_fails=True, legs_listed=True)
    ex = _indexed_executor(broker, book)
    res = await _engage(_kill(broker, book, ex))
    # The snapshot listed both legs: ours, and never cancelled.
    assert ("list", "open") in broker.events
    assert broker.cancels_sent() == [
        ("cancel", "ent-7", "failed"), ("cancel", "ent-7", "failed"),
        ("cancel", "ent-7", "landed"),
    ]
    assert broker.status == "canceled"
    assert broker.close_calls == []
    assert res["orders_canceled"] == 1
    assert res["positions_closed"] == 0
    # The legs are still unread: the row stays unverified, once.
    assert res["legs_unsettled"] == 1
    assert res["unverified"] == 1
    assert kill_result_incomplete(res) is True
    assert "kill.legs_unreadable_nothing_cancelled" in kill_log.events
    ev = broker.events
    assert ev.index(("cancel", "ent-7", "landed")) > ev.index(("read", "ent-7", True), 2)
    # P.101 review 14 — the landed cancel is followed by a plain read of the
    # entry (it reads canceled): that read, not the cancel, ended the rest.
    assert _read_right_after(ev, ("cancel", "ent-7", "landed"))
    assert broker.entry_calls() == [
        ("cancel", "ent-7", "failed"), ("read", "ent-7", False),
        ("cancel", "ent-7", "failed"), ("read", "ent-7", False),
        ("cancel", "ent-7", "landed"), ("read", "ent-7", False),
    ]
    assert res["pending_entries_rest_working"] == 0
    assert res["pending_entries_rest_filled"] == 0
    assert (book.rows[7].status, book.rows[7].sm_state) == ("OPEN", "PENDING_FILL")


# ─────────────── (5) done_for_day is not terminal ───────────────


class _DoneForDayBroker(_ScriptedBroker):
    """_ScriptedBroker (snapshot failed) whose unfilled entry the broker
    reports done_for_day: a GTC order in that state resumes the next
    session."""

    def __init__(self, script: dict | None = None):
        super().__init__(script, snapshot="fails")
        self.status = "done_for_day"


@pytest.mark.asyncio
async def test_an_unfilled_done_for_day_entry_is_cancelled_by_the_kill(kill_log):
    """review 13 — the settle reads 'ent-7' done_for_day (0 filled): the kill cancels it and re-reads it canceled, then the row is stamped CANCELED; orders_canceled 1 (before: the settle took done_for_day as terminal, settled the row 'done' without a cancel, and left the cancel to the executor's stamp, uncounted).

    P.101 review 16 — updated: this harness's open-order list always fails, and its second read before the residual sweep fails too, so the sweep could not run: open_orders_unread 1 is the press's only unconfirmed item (unverified 1, was 0; unverified_entries_only 1) and the kill is no longer complete. The row itself settles exactly as before."""
    book = _Book([_pending()])
    broker = _DoneForDayBroker()
    res = await _engage(_kill(broker, book, _executor(broker, book)))
    assert broker.seq() == [
        ("read#1", "done_for_day"), ("cancel#1", "landed"), ("read#2", "canceled"),
        ("read#3", "canceled"),
    ]
    assert broker.status == "canceled"
    assert res["orders_canceled"] == 1
    assert res["pending_entries_settled"] == 1
    assert res["pending_entries_unverified"] == 0
    assert kill_log.events.count("kill.list_orders_err") == 2
    assert res["open_orders_unread"] == 1
    assert res["unverified_entries_only"] == 1
    assert res["unverified"] == 1
    assert kill_result_incomplete(res) is True
    assert broker.close_calls == []
    assert book.rows[7].status == "CANCELED"


@pytest.mark.asyncio
async def test_an_unfilled_done_for_day_entry_whose_cancel_fails_is_not_settled(kill_log):
    """review 13 — the settle reads 'ent-7' done_for_day and every cancel fails: the entry is still live (it resumes the next session), so the row is an unverified pending entry and the kill is NOT complete (before: settled 'done' and complete, although the executor's cancel failed too and the GTC entry stayed live).

    P.101 review 16 — updated: the open-order list (read twice) could not be read, so open_orders_unread 1 adds to the row: unverified 2 (was 1). Only the unread list counts as entry-only (unverified_entries_only 1): the unverified pending entry may have filled.

    P.101 review 17 — updated: the settle's re-read succeeded and shows the entry still working (done_for_day) with nothing filled, and its cancel did not end it: that is only an entry order that may still fill, not a possible position. The row is still counted in pending_entries_unverified (1) and unverified is still 2, but it is now also counted in pending_entries_unfilled_uncancelled (1) and in unverified_entries_only, which is 2 (was 1): the row plus the unread list, all of unverified."""
    book = _Book([_pending()])
    broker = _DoneForDayBroker({"cancel#1": "fail", "cancel#2": "fail", "cancel#3": "fail"})
    res = await _engage(_kill(broker, book, _executor(broker, book)))
    assert kill_result_incomplete(res) is True
    assert res["pending_entries_settled"] == 0
    assert res["pending_entries_unverified"] == 1
    assert res["open_orders_unread"] == 1
    # P.101 review 17 — the unfilled entry that reads still working is an
    # entry-only item too.
    assert res["unverified_entries_only"] == 2
    assert res["pending_entries_unfilled_uncancelled"] == 1
    assert res["unverified"] == 2
    assert broker.seq() == [
        ("read#1", "done_for_day"), ("cancel#1", "failed"), ("read#2", "done_for_day"),
    ]
    assert broker.status == "done_for_day"
    assert res["orders_canceled"] == 0
    assert broker.close_calls == []
    assert (book.rows[7].status, book.rows[7].sm_state) == ("OPEN", "PENDING_FILL")


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", ["lands", "fails"])
async def test_a_partly_filled_done_for_day_entry_counts_as_still_working(kill_log, cancel):
    """review 13 — 'ent-7' reads done_for_day with 4 of 10 filled (snapshot failed). The settle cancels it: when that lands the filled 4 are closed and the kill is complete; when it fails the filled 4 are closed and the rest is still working (pending_entries_rest_working 1, not complete). Before: done_for_day was terminal — no cancel was sent, the 4 were closed and the kill read complete while the GTC rest could fill the next session.

    P.101 review 16 — updated: the snapshot fails here (and its second read before the residual sweep fails too), so open_orders_unread is 1 and adds 1 to unverified: 1 when the cancel lands (was 0: the kill is no longer complete), 2 when it fails (was 1: the rest still working plus the unread list). Both are entry-only items, so unverified_entries_only equals unverified (1; 2)."""
    lands = cancel == "lands"
    book, broker, ks = _partial_switch(
        status="done_for_day", snapshot="fails", cancels=("lands",) if lands else ()
    )
    res = await _engage(ks)
    assert broker.entry_calls()[:2] == [
        ("read", "ent-7", False),
        ("cancel", "ent-7", "landed" if lands else "failed"),
    ]
    assert broker.close_calls == [("AAA", 4)]
    assert res["positions_closed"] == 1
    assert broker.events.count(("list", "open")) == 2  # the snapshot and the re-read
    assert res["open_orders_unread"] == 1
    assert kill_result_incomplete(res) is True
    if lands:
        assert broker.status == "canceled"
        assert res["orders_canceled"] == 1
        assert res["pending_entries_rest_working"] == 0
        assert res["unverified"] == 1
        assert res["unverified_entries_only"] == 1
    else:
        assert broker.status == "done_for_day"
        assert res["orders_canceled"] == 0
        assert res["pending_entries_rest_working"] == 1
        assert res["unverified"] == 2
        assert res["unverified_entries_only"] == 2
        assert "kill.pending_entry_rest_still_working" in kill_log.events
    assert res["pending_entries_unverified"] == 0
    # The kill does not book the row; the reconciler does.
    assert (book.rows[7].status, book.rows[7].sm_state) == ("OPEN", "PENDING_FILL")


# ─────────────── (6) the kill note's entry clauses ───────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("extra", "lead", "absent"),
    [
        ({"guards_unread_unverified": 1, "unverified": 3}, _GUARDS_UNREAD, _BREAKER_LEAD),
        (
            {"breaker_open": True, "guards_unread_unverified": 1, "unverified": 3, "retry": True},
            _BREAKER_LEAD,
            _GUARDS_UNREAD,
        ),
    ],
    ids=["guards_unread", "breaker_open_retry"],
)
async def test_the_kill_note_carries_both_entry_clauses(extra, lead, absent):
    """review 13 — pending_entries_breaker_refused and pending_entries_rest_working both set, with guards_unread_unverified (and, in the second case, breaker_open and a re-press): the note keeps its lead sentence (the breaker's wins over the guards-unread one), then says an entry order may not have been cancelled while the breaker refused calls, then that part of an entry order may still be working (both: check OPEN ORDERS), before the retry clause, the unconfirmed count and the check-OPEN-POSITIONS close (before: no rest clause, and the breaker clause said the entry "could not be cancelled"). P.101 review 14 — updated: both clauses now end "(check the open orders at your broker)" (round 13: "(check OPEN ORDERS)", a panel the app does not have): that pointer appears exactly twice and "OPEN ORDERS" not at all; with no rest-filled count set, no rest-filled clause. P.101 review 17 — updated: the re-press (breaker_open_retry) held back no timed-out close (no skipped_prior_timeouts), so its retry clause no longer names timed-out closes (round 16 always added ", and closes that timed out earlier were NOT re-sent (they may have landed)"); the rest-filled absence check uses round 17's wording ("closed for")."""
    counts = _counts(pending_entries_rest_working=1, **extra)
    body = await kill_endpoint(_request(kill_switch=_CountsSwitch(counts)))
    note = body["note"] or ""
    assert _REST_CLAUSE in note
    assert _BREAKER_ENTRY_CLAUSE in note
    assert "could not be cancelled" not in note
    assert lead in note
    assert absent not in note
    order = [
        note.index(lead),
        note.index(_BREAKER_ENTRY_CLAUSE),
        note.index(_REST_CLAUSE),
        note.index("(3 unconfirmed)"),
        note.index("check OPEN POSITIONS and your broker"),
    ]
    assert order == sorted(order)
    if extra.get("retry"):
        assert note.index(_REST_CLAUSE) < note.index(_RETRY_CLAUSE) < note.index("(3 unconfirmed)")
        # P.101 review 17 — no skipped_prior_timeouts: the retry clause does
        # not name timed-out closes.
        assert _RETRY_TIMEOUTS_TAIL not in note
    else:
        assert _RETRY_CLAUSE not in note
    assert note.count(_OPEN_ORDERS) == 2
    assert "OPEN ORDERS" not in note
    assert _REST_FILLED_MARK not in note
    assert body["complete"] is False


@pytest.mark.asyncio
async def test_the_kill_note_has_no_rest_clause_without_a_still_working_entry():
    """review 13 control — pending_entries_rest_working 0 and pending_entries_breaker_refused 0: the note has neither entry clause and no OPEN ORDERS. P.101 review 14 — no open-orders pointer in either spelling ("OPEN ORDERS" or "the open orders at your broker") and no rest-filled clause."""
    body = await kill_endpoint(_request(kill_switch=_CountsSwitch(
        _counts(pending_entries_rest_working=0, pending_entries_breaker_refused=0)
    )))
    note = body["note"] or ""
    assert _PLAIN_LEAD in note
    assert "part of an entry order" not in note
    assert "may still fill" not in note
    assert "open orders" not in note.lower()
    assert _REST_FILLED_MARK not in note
    assert body["complete"] is False
