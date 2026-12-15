"""P.101 review 17 — the kill switch: a closed row's entry is read after every
close has gone out; rows closed by another path; a booked entry the kill can
only cancel by its id; residual entries read after their cancel; entry reads
that fail; an open trade's unfilled entry; the stale close row of a booked
trade; and the kill note's round-17 wording.

1. KR16-1 — a row another path closed at its turn (``_row_still_open``
   False) or whose guarded close is 'finished' took a ``continue`` before
   any cancel or read of its entry, and the residual sweep then passed the
   entry over as an own row's: the kill read complete while the entry could
   still fill, or while shares it had filled past what was closed were held.
   Its entry is now queued for the follow-up read: cancelled by its id when
   it was listed (or the snapshot failed) and the read does not show it
   ended, then read again.
2. KR16-2 — with the open-order snapshot unreadable a booked row's working
   entry was tracked after its close but never cancelled (nothing else
   cancels it then). It is cancelled by its id after every close has gone
   out, and read again.
3. KR16-3 — a PENDING_FILL row closed by another path before the verify
   retry was measured against the start-of-press book row (the entry's
   ORDERED qty), and shares the entry filled past what the other path closed
   were dropped. It is measured against the re-read row now: a CLOSED booked
   row's qty, nothing for a row stamped any other way.
4. KR16-4 — a residual entry (this install's, no open trade) whose cancel
   the broker accepted is read afterwards: filled shares are a position no
   trade holds (``residual_entries_filled_unowned``), still working with
   nothing filled is ``residual_entries_uncancelled``, an unreadable order is
   the new ``residual_entries_unread``. The 404/422 read uses the same
   verdict (a pending_cancel order with fills is a position, not an unfilled
   entry; an unreadable one is unread, not entries-only).
5. R16NK-3 — the closed rows' entry reads run after every row's close, not
   one read between closes.
6. CR16-1 — a closed row's entry read that fails, or that the residual
   grace no longer leaves time for, is counted (``entry_fills_unread``, in
   ``unverified``) and re-read by a re-press (``_entry_unread``); a fresh
   kill and ``reset()`` drop the record. A tracked working entry whose read
   fails is counted through the rest instead (control).
7. R16-CLAIM-1 — an open trade's unfilled entry that reads working with
   nothing filled and was not confirmed cancelled is counted
   (``pending_entries_unfilled_uncancelled``) as an entries-only item.
8. R16-CLAIM-6 — a re-press whose earlier close of a PENDING_FILL settle was
   accepted and later ended unfilled retries the booked qty once the trade
   is booked, not the stale close row's.
9. control.py — the rest-filled clause's round-17 wording ("beyond what was
   closed for its trade", share/verb agreeing with the count), the
   count-aware "not confirmed cancelled" clause, the three new clauses and
   their order, and the retry clause naming timed-out closes only when this
   press held one back.

Tests named as controls in their docstring pass on the pre-round-17 code
too; every other test fails on it for the behaviour described.

P.101 review 18 — updated pins (the text above is kept as the history it
describes):

- Items 1 and 3: shares a row's entry filled past what its trade recorded,
  when the trade was closed OUTSIDE the kill (another path closed it at its
  turn, the executor's guarded close is 'finished', or another path closed
  it before the verify retry), may have been sold by that close: they are
  ``closed_elsewhere_fills_unconfirmed`` (rows) /
  ``closed_elsewhere_fills_unconfirmed_shares`` (``_elsewhere_extra``, in
  ``unverified``, never entries-only), not ``pending_entries_rest_filled``;
  the note says "; N share(s) that an entry order filled beyond what its
  trade recorded may still be held: the trade was closed outside the kill,
  which did not sell it/them (check your broker's positions before selling
  anything)" after the plain lead, and
  ``kill.entry_fills_past_trade_closed_elsewhere`` is logged (order,
  symbol, filled, trade_qty, beyond, note) instead of
  ``kill.entry_rest_filled_after_close``.
- Item 2: every cancel goes out before the report-only reads, so the
  re-read after a landed cancel of a booked entry comes after the residual
  sweep's (second) open-order read; an entry whose re-read FAILS is both
  tracked as working and marked unread (``_entry_unread``): counted once
  (``pending_entries_rest_working``, not ``entry_fills_unread``), but never
  entries-only (it may have filled past the close) — unverified 2,
  unverified_entries_only 1 (the open-order list), the plain lead, the rest
  clause once.
- Item 4: every residual order the sweep counted is read after all the
  cancels, and each read logs ``kill.residual_entry_read`` (order, symbol,
  how, state, verdict, filled_qty); round 17's
  ``kill.residual_entry_after_cancel``, ``kill.residual_cancel_refused_unread``
  and ``kill.residual_cancel_refused_unconfirmed`` are gone. A residual
  order that still works with shares filled is ``partial``
  (``residual_entries_partially_filled``, with the partly-filled clause),
  not ``residual_entries_filled_unowned``.
- Item 9: the residual-unread clause reads "; an entry order of this
  install with no open trade was not confirmed cancelled and could not be
  read: it may have filled ..." / "; N entry orders of this install with no
  open trade were not confirmed cancelled and could not be read: they may
  have filled ..." (round 17: "... could not be read after the kill tried
  to cancel it/them: ...").

Every test updated for round 18 fails on the pre-round-18 code for the
behaviour its docstring describes.

P.101 review 19 — updated pins (the text above is kept as the history it
describes):

- Items 1 and 2: no entry is read before its cancel. An entry that may
  still be working (listed, or the open-order list unreadable) is cancelled
  by its own id in the post-close cancel pass — always safe: an order that
  already ended answers 404/422 — and read later, after the verify (round
  18 read it once first and cancelled it only when that read did not show
  it ended). So a closed-elsewhere / 'finished' trade's listed entry is
  cancel, read (round 18: read, cancel, read); with the snapshot unreadable
  the booked entry is cancel, then its read(s) after the sweep's second
  open-order read and the verify's read of the close; an entry that had
  already filled is still sent the cancel (refused 422: it ended) and read
  once — the control ``..._is_not_cancelled_when_the_snapshot_failed`` is
  renamed ``test_a_booked_rows_entry_that_had_ended_is_cancelled_by_its_id_and_not_tracked_when_the_snapshot_failed``.
  An entry tracked as possibly working whose latest read failed is counted
  in ``pending_entries_rest_working_unread``, and the note's rest clause says
  "; part of an entry order may still be working at the broker and could
  fill, and it could not be read, so shares it filled past what was closed
  are unknown (check your broker's positions and open orders)".
- Items 4 and 9: the partly-filled clause reads "; a partly filled entry
  order of this install with no open trade may still be working: ..."
  (round 18: "... was left working: ..."). A residual cancel refused 404/422
  logs ``kill.residual_cancel_refused`` with the order and the broker's
  refusal text.

Every test updated for round 19 fails on the pre-round-19 code for the
behaviour its docstring describes.
"""
from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import app.modules.executor.kill_switch as ks_mod
import app.modules.market_data.alpaca_client as ac
import pytest
from app.api.control import kill as kill_endpoint
from app.modules.executor.kill_switch import kill_result_incomplete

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
_GUARDS_LEAD = (
    "the saved record of orders the book cannot see could not be read, so a "
    "live position this kill could not close may exist"
)
_CHECK_POSITIONS = "check OPEN POSITIONS and your broker"
_BREAKER_ENTRY_CLAUSE = (
    "; an entry order may not have been cancelled while the broker's circuit "
    "breaker was refusing calls, so it may still fill (check the open orders "
    "at your broker)"
)
_REST_CLAUSE = (
    "; part of an entry order may still be working at the broker and could "
    "fill (check the open orders at your broker)"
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
# whose latest read failed (pending_entries_rest_working_unread).
_REST_UNREAD_CLAUSE = (
    "; part of an entry order may still be working at the broker and could "
    "fill, and it could not be read, so shares it filled past what was closed "
    "are unknown (check your broker's positions and open orders)"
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
# Round 16's unfilled-entry clause ("could not be cancelled"), and the long
# retry clause it added to every re-press.
_UNCANCELLED_R16 = "could not be cancelled and may still fill"
_RETRY_CLAUSE = "; this press re-attempted the flatten"
_RETRY_TIMEOUTS_CLAUSE = (
    "; this press re-attempted the flatten, and closes that timed out earlier "
    "were NOT re-sent (they may have landed)"
)
# Round 16's rest-filled wording ("beyond what the kill's close(s) covered").
_KILLS_CLOSE_R16 = "the kill's close"


def _filled_clause(n: int, rows: int = 1) -> str:
    """The round-17 rest-filled clause for ``n`` shares of ``rows`` entries."""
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


def _uncancelled_clause(u: int) -> str:
    """residual_entries_uncancelled (round 17: counted, 'not confirmed')."""
    if u > 1:
        return (
            f"; {u} unfilled entry orders of this install were not confirmed "
            "cancelled and may still fill (check the open orders at your broker)"
        )
    return (
        "; an unfilled entry order of this install was not confirmed cancelled "
        "and may still fill (check the open orders at your broker)"
    )


def _open_trade_clause(w: int) -> str:
    """pending_entries_unfilled_uncancelled."""
    if w > 1:
        return (
            f"; {w} unfilled entry orders of open trades were not confirmed "
            "cancelled and may still fill (check the open orders at your broker)"
        )
    return (
        "; an unfilled entry order of an open trade was not confirmed "
        "cancelled and may still fill (check the open orders at your broker)"
    )


def _residual_unread_clause(r: int) -> str:
    """residual_entries_unread.

    P.101 review 18 — "was/were not confirmed cancelled and could not be
    read" (the cancel may have failed, timed out or never gone out; round
    17: "could not be read after the kill tried to cancel it/them":
    _RESIDUAL_UNREAD_R17)."""
    if r > 1:
        return (
            f"; {r} entry orders of this install with no open trade were not "
            "confirmed cancelled and could not be read: they may have filled "
            "(a position no trade holds) or may still fill (check your broker's "
            "positions and open orders)"
        )
    return (
        "; an entry order of this install with no open trade was not "
        "confirmed cancelled and could not be read: it may have filled (a "
        "position no trade holds) or may still fill (check your broker's "
        "positions and open orders)"
    )


_RESIDUAL_UNREAD_R17 = "could not be read after the kill tried to cancel"


def _elsewhere_clause(n: int) -> str:
    """P.101 review 18 — closed_elsewhere_fills_unconfirmed(_shares) for one
    entry: ``n`` shares past what a trade closed outside the kill recorded."""
    share, pron = ("share", "it") if n == 1 else ("shares", "them")
    return (
        f"; {n} {share} that an entry order filled beyond what its trade "
        "recorded may still be held: the trade was closed outside the kill, "
        f"which did not sell {pron} (check your broker's positions before "
        "selling anything)"
    )


_ELSEWHERE_NOTE = (
    "the trade was closed outside the kill; shares its entry filled beyond "
    "the trade may still be held"
)


def _entry_unread_clause(e: int) -> str:
    """entry_fills_unread."""
    if e > 1:
        return (
            f"; the entry orders of {e} closed trades could not be read, so "
            "shares they filled past what was closed are unknown (check your "
            "broker's positions)"
        )
    return (
        "; the entry order of a closed trade could not be read, so shares it "
        "filled past what was closed are unknown (check your broker's "
        "positions)"
    )


def _in_body(note: str, clause: str) -> None:
    """``clause`` appears once, after the lead and before the "(N
    unconfirmed)" count (the entries-only lead says "unconfirmed" too)."""
    assert note.count(clause) == 1
    count = re.search(r" \(\d+ unconfirmed\)", note)
    assert count is not None
    assert note.index(_ENGAGED) < note.index(clause) < count.start()
    assert count.start() < note.index(_CHECK_POSITIONS)


# ─────────────── (1) KR16-1: a row closed elsewhere, or 'finished' ───────────────


class _ClosedAtItsTurnBook(_Book):
    """The kill's book read lists row 7 OPEN; another path (the executor's
    max-hold or EOD close, a manual sell) closes it before the kill's turn,
    so the store's re-read shows it as ``closed_as`` (CLOSED, booked qty
    unchanged, by default)."""

    def __init__(self, rows, *, closed_as: dict | None = None, **kw):
        super().__init__(rows, **kw)
        self.closed_as = dict(closed_as or {"status": "CLOSED"})

    async def list_open(self, **kw):
        out = await super().list_open(**kw)
        if self.closed_as and 7 in self.rows:
            for k, v in self.closed_as.items():
                setattr(self.rows[7], k, v)
            self.closed_as = {}
        return out


def _elsewhere(path: str, **broker_kw):
    """Row 7 booked (ENTERED) at 4 with its entry 'ent-7'. ``path``:
    "closed_elsewhere" — another path closed it before its turn (the re-read
    shows it CLOSED at 4); "guard_finished" — the executor holds a guard for
    it and close_guard_verdict answers 'finished' (its earlier close filled)."""
    book = (
        _ClosedAtItsTurnBook([_entered(4)])
        if path == "closed_elsewhere"
        else _Book([_entered(4)])
    )
    broker = _Broker16(**broker_kw)
    ex = _executor(broker, book)
    ks = _kill(broker, book, ex)
    if path == "guard_finished":
        ex._close_unverified[7] = datetime.now(UTC)
        ex.close_guard_verdict = AsyncMock(return_value="finished")
    return book, broker, ks


def _assert_path(counts: dict, path: str) -> None:
    if path == "closed_elsewhere":
        assert counts["closed_elsewhere"] == 1
        assert counts["closes_recovered"] == 0
    else:
        assert counts["closes_recovered"] == 1
        assert counts["closed_elsewhere"] == 0


_PATHS = ["closed_elsewhere", "guard_finished"]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", _PATHS)
async def test_a_row_closed_elsewhere_has_its_listed_entry_cancelled_by_its_id(kill_log, path):
    """KR16-1 — row 7 booked at 4; its entry 'ent-7' is listed partially_filled 4 of 10 (the other path's cancel of it did not land). At its turn the row is {found CLOSED at 4 by the store re-read (closed by another path); guarded, and the executor's verdict is 'finished'}. No close is sent. After the row loop the entry is read (working), cancelled by its id (the cancel lands) and read again: canceled with 4 filled, nothing past the 4 that were closed — orders_canceled 1, nothing tracked or reported, complete, no note. Before: the row's `continue` skipped its entry and the residual sweep passed it over as an own row's entry, so it was never cancelled or read (no ('cancel', 'ent-7', ...) event) and kept working after the kill.

    P.101 review 19 — updated (the calls; the counts are as before): no read before the cancel. After the row loop the listed entry is cancelled by its own id straight away (the cancel lands), and only then read — polled after the landed cancel, and the first read shows it canceled with 4 filled — so the entry's calls are cancel, read. Round 18: read (working), cancel, read."""
    _book, broker, ks = _elsewhere(path, cancels=("lands",))
    body, counts, _a = await _operator_press(ks)
    _assert_path(counts, path)
    assert broker.close_calls == []
    assert broker.entry_calls() == [("cancel", "ent-7", "landed"), _READ]
    assert broker.status == "canceled"
    assert counts["orders_canceled"] == 1
    assert counts["residual_entries_canceled"] == 0
    assert counts["pending_entries_rest_working"] == 0
    assert counts["pending_entries_rest_filled"] == 0
    assert counts["entry_fills_unread"] == 0
    assert counts["unverified"] == 0
    assert body["complete"] is True
    assert body["note"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("path", _PATHS)
async def test_a_row_closed_elsewhere_whose_entry_cancel_fails_reports_the_working_entry(kill_log, path):
    """KR16-1 — as above, but the cancel of 'ent-7' by its id fails (500) and the entry still works (4 of 10): it is tracked and reported — pending_entries_rest_working 1, unverified 1, unverified_entries_only 1 (no position close is unconfirmed: the 4 filled were closed), NOT complete; the note leads with "not every entry order of this install was confirmed ended (no position close is unconfirmed)" and has the rest clause. The residual sweep still leaves it alone (an own row's entry, not counted there). Before: never cancelled or read, not counted, and the kill read complete while 6 more shares could fill into a closed trade.

    P.101 review 19 — updated (the calls; the counts and the note are as before): the cancel of 'ent-7' by its id goes out first (it fails), and the entry is read after it (one plain read: still working, 4 filled) — cancel, read. Round 18: read, then cancel (the cancel's failure was the entry's last word). The read succeeded, so the tracked entry is not also unread (pending_entries_rest_working_unread 0) and the rest clause is the plain one."""
    _book, broker, ks = _elsewhere(path)
    body, counts, actions = await _operator_press(ks)
    _assert_path(counts, path)
    assert broker.close_calls == []
    assert broker.entry_calls() == [("cancel", "ent-7", "failed"), _READ]
    assert "id:7" in ks._entry_rest_working
    assert "id:7" not in ks._entry_unread
    assert counts["pending_entries_rest_working_unread"] == 0
    assert counts["pending_entries_rest_working"] == 1
    assert counts["pending_entries_rest_filled"] == 0
    assert counts["residual_entries_partially_filled"] == 0
    assert counts["unverified"] == 1
    assert counts["unverified_entries_only"] == 1
    assert body["complete"] is False
    note = body["note"] or ""
    assert note.startswith(_ENGAGED + _ENTRIES_ONLY_LEAD)
    _in_body(note, _REST_CLAUSE)
    assert "KILL_SWITCH_INCOMPLETE" in actions
    left = _logged(kill_log, "kill.residual_entry_partially_filled_left")
    assert [(kw["order"], kw["counted"]) for kw in left] == [("ent-7", False)]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", _PATHS)
async def test_shares_the_entry_of_a_row_closed_elsewhere_filled_past_its_booked_qty_are_reported(kill_log, path):
    """KR16-1 lag — row 7 booked at 4, but its entry 'ent-7' (6 ordered) had filled 6 and ended (a missed fill event), so the snapshot does not list it. The row is {closed by another path at its booked 4; 'finished' by the executor's guarded close}. The entry is read once after the row loop (no cancel: it was not listed, and it reads ended) and shows 6 filled: the 2 shares past the 4 that were closed are reported, not sold — pending_entries_rest_filled 1, shares 2, unverified 1, NOT complete; the note says "2 shares that an entry order filled beyond what was closed for its trade were not closed by the kill" after the plain lead; kill.entry_rest_filled_after_close logs filled 6, close_covered 4, filled_since 2. Before: the entry was never read and the kill read complete with 2 shares held by no trade.

    P.101 review 18 — updated: the trade was closed OUTSIDE the kill, and that close (a bracket leg covers the whole entry) may have sold the 2 shares, so they are reported as possibly still held, not as not closed by the kill (which sent the operator to sell shares that may not be there): closed_elsewhere_fills_unconfirmed 1, closed_elsewhere_fills_unconfirmed_shares 2 (`_elsewhere_extra` {'id:7': 2}), pending_entries_rest_filled 0 and shares 0 (`_entry_rest_filled` empty); still unverified 1, unverified_entries_only 0, NOT complete, the plain lead; the note says "; 2 shares that an entry order filled beyond what its trade recorded may still be held: the trade was closed outside the kill, which did not sell them (check your broker's positions before selling anything)", once, and no "not closed by the kill" clause; kill.entry_fills_past_trade_closed_elsewhere logs order ent-7, symbol AAA, filled 6, trade_qty 4, beyond 2 with the note "the trade was closed outside the kill; shares its entry filled beyond the trade may still be held", and kill.entry_rest_filled_after_close is not logged. Round 17: pending_entries_rest_filled 1 (2 shares) and "... were not closed by the kill"."""
    _book, broker, ks = _elsewhere(path, ordered=6, status="filled", filled=6)
    body, counts, _a = await _operator_press(ks)
    _assert_path(counts, path)
    assert broker.close_calls == []
    assert broker.entry_calls() == [_READ]
    assert counts["pending_entries_rest_filled"] == 0
    assert counts["pending_entries_rest_filled_shares"] == 0
    assert ks._entry_rest_filled == {}
    assert counts["closed_elsewhere_fills_unconfirmed"] == 1
    assert counts["closed_elsewhere_fills_unconfirmed_shares"] == 2
    assert ks._elsewhere_extra == {"id:7": 2}
    assert counts["pending_entries_rest_working"] == 0
    assert counts["unverified"] == 1
    assert counts["unverified_entries_only"] == 0
    assert body["complete"] is False
    note = body["note"] or ""
    assert note.startswith(_ENGAGED + _PLAIN_LEAD)
    clause = _elsewhere_clause(2)
    assert clause == (
        "; 2 shares that an entry order filled beyond what its trade recorded "
        "may still be held: the trade was closed outside the kill, which did "
        "not sell them (check your broker's positions before selling anything)"
    )
    _in_body(note, clause)
    assert "not closed by the kill" not in note
    logged = _logged(kill_log, "kill.entry_fills_past_trade_closed_elsewhere")
    assert [
        (kw["order"], kw["symbol"], kw["filled"], kw["trade_qty"], kw["beyond"], kw["note"])
        for kw in logged
    ] == [("ent-7", "AAA", 6, 4, 2, _ELSEWHERE_NOTE)]
    assert "kill.entry_rest_filled_after_close" not in kill_log.events


# ─────────────── (2) KR16-2: the snapshot failed; the booked entry is cancelled ───────────────


# how the cancel of 'ent-7' by its id ends -> (broker kw, the entry's calls,
# still working, and — P.101 review 18 — marked unread by a failed re-read).
# P.101 review 19 — the cancel first, every read after it (round 18 read the
# entry once before its cancel).
_SNAPSHOT_FAILED = {
    "cancel_lands": (
        {"cancels": ("lands",)}, [("cancel", "ent-7", "landed"), _READ], False,
        False,
    ),
    "cancel_leaves_pending_cancel": (
        {"cancels": ("pending",)},
        [("cancel", "ent-7", "landed"), _READ, _READ, _READ], True, False,
    ),
    "cancel_fails": ({}, [("cancel", "ent-7", "failed"), _READ], True, False),
    # The cancel lands (pending_cancel), the first re-read shows it still
    # working and the next one fails: tracked as working (it may still be)
    # AND marked unread (it may have filled past the close). Round 17 kept
    # the first read's 'working' and did not mark it.
    "cancel_lands_then_the_re_read_fails": (
        {"cancels": ("pending",), "after_close": (None, "fail")},
        [("cancel", "ent-7", "landed"), _READ, _READ], True, True,
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_SNAPSHOT_FAILED))
async def test_a_booked_rows_working_entry_is_cancelled_by_its_id_when_the_snapshot_failed(kill_log, case):
    """KR16-2 — row 7 booked at 4; its entry 'ent-7' is partially_filled 4 of 10 and still working, and the open-order list cannot be read (at the start of the flatten, and again before the residual sweep). close_position(AAA, 4) is sent and fills. After the closes the entry is read (working) and cancelled by its own id; the cancel {lands and the re-read shows it canceled with 4 filled: no longer tracked; lands but leaves it pending_cancel through KILL_REST_CONFIRM_READS re-reads: still tracked; fails: still tracked; lands and the re-read fails: the first read's 'working' is kept, still tracked (not counted as an unread entry too)}. Nothing past the 4 is reported (the entry filled 4). open_orders_unread 1 is counted in each case; a tracked entry counts once more (unverified 2), and both are entries-only (the note leads with them). Before: with the snapshot unreadable nothing cancelled the entry — the kill only read it after the close (one read, no ('cancel', 'ent-7', ...) event), tracked it and left it working.

    P.101 review 18 — updated: every cancel goes out before the report-only reads, so a re-read after a landed cancel now comes after the residual sweep's second (failed) open-order read (round 17 re-read the entry right after its cancel, before that read); the cancel itself still comes before it. {cancel_lands, cancel_leaves_pending_cancel: that order is new, and the counts, lead and clauses are as round 17 pinned them; cancel_fails: no re-read, so nothing changed (this case passes on round 17 too); cancel_lands_then_the_re_read_fails: the entry's latest read failed, so it may still be working (tracked: pending_entries_rest_working 1, the rest clause once) AND may have filled past the close: it is marked unread too (`_entry_unread` holds 'id:7', kill.entry_fills_unread logged once for ent-7) and is no longer an entries-only item — unverified 2 (counted once through the rest, entry_fills_unread 0, no unread-entry clause), unverified_entries_only 1 (only the open-order list), and the note keeps the plain lead "the broker did not confirm every position closed". Round 17: unverified_entries_only 2 and the entries-only lead}.

    P.101 review 19 — updated (every case): no read before the cancel. Once the close has gone out the entry (it may still be working: the list was unreadable) is cancelled by its own id straight away, before the sweep's second open-order read, and every read of it comes after that cancel, after the sweep's second (failed) open-order read and after the verify's read of the close ('close-1'): {cancel_lands: cancel, one polled read (canceled, 4 filled); cancel_leaves_pending_cancel: cancel, KILL_REST_CONFIRM_READS polled reads (still pending_cancel); cancel_fails: cancel, one read (still working); cancel_lands_then_the_re_read_fails: cancel, a polled read that shows it still working (pending_cancel, 4 filled), then one that fails}. Round 18 read it once before the cancel (read, cancel, ...; the cancel_fails case was read, cancel with nothing read after it). The counts and the lead are as round 18 pinned them; an entry tracked as possibly working whose latest read failed is now counted in pending_entries_rest_working_unread {0; 0; 0; 1}, and in cancel_lands_then_the_re_read_fails the rest clause says so — "; part of an entry order may still be working at the broker and could fill, and it could not be read, so shares it filled past what was closed are unknown (check your broker's positions and open orders)", once, instead of the plain rest clause (round 18: the plain rest clause, which sent the operator to the open orders but not to the positions).

    P.103 (K2) — updated (every case): the second open-order read comes
    BEFORE the entry's cancel by its id (round 20: after it). That read
    fails too here, so the entry is still cancelled; every read of it still
    comes after the cancel, the second list read and the verify's read."""
    kw, calls, working, unread = _SNAPSHOT_FAILED[case]
    _book, broker, ks = _switch16(_entered(4), open_list_fails=5, **kw)
    body, counts, _a = await _operator_press(ks)
    assert [e for e in broker.events if e[0] == "list" and e[1] == "open"] == [
        ("list", "open", "failed"), ("list", "open", "failed"),
    ]
    assert broker.close_calls == [("AAA", 4)]
    assert broker.entry_calls() == calls
    # The entry's calls all come after the close.
    at = next(i for i, e in enumerate(broker.events) if e[0] == "close")
    assert [e for e in broker.events[:at] if e[1] == "ent-7" and e[0] == "cancel"] == []
    # P.101 review 18 — its cancel goes out before the sweep's second
    # open-order read. P.101 review 19 — every read of it comes after that
    # cancel, after the sweep's second open-order read and after the verify's
    # read of the close.
    second_list = [
        i for i, e in enumerate(broker.events) if e == ("list", "open", "failed")
    ][1]
    cancel_at = next(
        i for i, e in enumerate(broker.events) if e[0] == "cancel" and e[1] == "ent-7"
    )
    # P.103 (K2) — the list is read again BEFORE the post-close cancels.
    assert second_list < cancel_at
    verify_read = broker.events.index(("read", "close-1", False))
    reads = [i for i, e in enumerate(broker.events) if e == _READ]
    assert len(reads) == len(calls) - 1
    assert all(i > max(cancel_at, second_list, verify_read) for i in reads)
    assert ("id:7" in ks._entry_rest_working) is working
    assert ("id:7" in ks._entry_unread) is unread
    assert [r["order"] for r in _logged(kill_log, "kill.entry_fills_unread")] == (
        ["ent-7"] if unread else []
    )
    assert counts["pending_entries_rest_working"] == (1 if working else 0)
    assert counts["pending_entries_rest_working_unread"] == (1 if unread else 0)
    assert counts["pending_entries_rest_filled"] == 0
    assert counts["entry_fills_unread"] == 0
    assert counts["open_orders_unread"] == 1
    assert counts["unverified"] == (2 if working else 1)
    assert counts["unverified_entries_only"] == counts["unverified"] - (1 if unread else 0)
    assert body["complete"] is False
    note = body["note"] or ""
    assert note.startswith(_ENGAGED + (_PLAIN_LEAD if unread else _ENTRIES_ONLY_LEAD))
    assert note.count(_REST_CLAUSE) == (1 if working and not unread else 0)
    assert note.count(_REST_UNREAD_CLAUSE) == (1 if unread else 0)
    if unread:
        _in_body(note, _REST_UNREAD_CLAUSE)
    assert _entry_unread_clause(1) not in note
    _in_body(note, _OPEN_ORDERS_UNREAD_CLAUSE)


@pytest.mark.asyncio
async def test_a_booked_rows_entry_that_had_ended_is_cancelled_by_its_id_and_not_tracked_when_the_snapshot_failed(kill_log):
    """KR16-2 control — as above, but 'ent-7' filled 4 of 4 and ended: the read after the close shows it ended, so no cancel is sent and nothing is tracked; only the unreadable open-order list is counted (unverified 1). (Round 16 read it once after the close too.)

    P.101 review 19 — updated, and no longer a control (renamed from ``test_a_booked_rows_entry_that_reads_filled_is_not_cancelled_when_the_snapshot_failed``): no entry is read before its cancel, so with the open-order list unreadable the entry (it may still be working, for all the kill knows) is cancelled by its own id once the close has gone out — the broker refuses it 422 (the entry had filled and ended; kill.entry_cancel_by_id_err logs the refusal) — and read once after that, after the verify's read of the close: cancel (refused), read. The read shows it ended with the booked 4 filled, so nothing is tracked (pending_entries_rest_working 0, nothing unread) and only the unreadable open-order list is counted (unverified 1). Round 18 read it first and sent no cancel once that read showed it ended (read only)."""
    _book, broker, ks = _switch16(
        _entered(4), open_list_fails=5, status="filled", filled=4, ordered=4,
    )
    body, counts, _a = await _operator_press(ks)
    assert broker.close_calls == [("AAA", 4)]
    assert broker.entry_calls() == [("cancel", "ent-7", "refused"), _READ]
    assert broker.cancels_sent() == [("cancel", "ent-7", "refused")]
    # P.101 review 20 — the 422 is logged as a refusal (kill.entry_cancel_by_id_refused).
    assert [kw["order"] for kw in _logged(kill_log, "kill.entry_cancel_by_id_refused")] == ["ent-7"]
    assert _logged(kill_log, "kill.entry_cancel_by_id_err") == []
    assert broker.events.index(("read", "close-1", False)) < broker.events.index(_READ)
    assert ks._entry_rest_working == {}
    assert ks._entry_unread == {}
    assert counts["pending_entries_rest_working"] == 0
    assert counts["pending_entries_rest_filled"] == 0
    assert counts["open_orders_unread"] == 1
    assert counts["unverified"] == 1
    assert body["complete"] is False


# ─────────────── (3) KR16-3: closed elsewhere before the verify retry ───────────────


class _AnotherPathClosesBroker(_Broker16):
    """Right after the kill's first close is sent, another path writes row 7
    in the store as ``closed_as`` (books and closes it, or stamps it)."""

    def __init__(self, *, book, closed_as: dict, **kw):
        super().__init__(**kw)
        self.book = book
        self.closed_as = dict(closed_as)

    async def close_position(self, symbol, qty=None):
        out = await super().close_position(symbol, qty)
        for k, v in self.closed_as.items():
            setattr(self.book.rows[7], k, v)
        self.closed_as = {}
        return out


# how the other path left row 7 -> (store fields, the qty it closed,
# shares past it: P.101 review 18 — reported as possibly still held)
_OTHER_PATH = {
    "booked_at_4_and_closed": ({"sm_state": "ENTERED", "qty": 4, "status": "CLOSED"}, 4, 3),
    "stamped_canceled": ({"status": "CANCELED"}, 0, 7),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_OTHER_PATH))
async def test_a_pending_row_closed_elsewhere_before_the_retry_is_measured_against_what_was_closed(kill_log, case):
    """KR16-3 — row 7 PENDING_FILL (10 ordered); its entry is partially_filled 4 of 10 and its cancel lands but leaves it pending_cancel, so the settle closes the 4 (close_position(AAA, 4), 'close-1') and tracks the rest. The read after the closes shows the entry canceled with 7 filled. close-1 then reads canceled with nothing filled, so the verify would retry it — but another path has {booked the row at 4 and closed it; stamped the row CANCELED} (the store re-read shows it), so nothing is re-sent (closed_elsewhere 1). The 7 filled are measured against what that path closed ({4; nothing}): pending_entries_rest_filled 1, shares {3; 7}, unverified 1, NOT complete; the note has the round-17 rest-filled clause; kill.entry_rest_filled_after_close logs filled 7 and close_covered {4; 0} with the note "the entry filled more than was closed for its trade; the kill did not close those shares". Before: the base was the start-of-press PENDING_FILL row's ORDERED qty (10), so nothing was reported and the kill read complete with shares held by no trade.

    P.101 review 18 — updated: the trade was closed OUTSIDE the kill (the kill's own close-1 sold nothing), and the other path's close may have covered the shares, so the {3; 7} shares past what the trade recorded ({4; nothing}) are reported as possibly still held: closed_elsewhere_fills_unconfirmed 1, closed_elsewhere_fills_unconfirmed_shares {3; 7} (`_elsewhere_extra`), pending_entries_rest_filled 0 (`_entry_rest_filled` empty); still unverified 1, unverified_entries_only 0, NOT complete, the plain lead; the note says "; {3; 7} shares that an entry order filled beyond what its trade recorded may still be held: the trade was closed outside the kill, which did not sell them (check your broker's positions before selling anything)", once, and no "not closed by the kill" clause; kill.entry_fills_past_trade_closed_elsewhere logs order ent-7, symbol AAA, filled 7, trade_qty {4; 0}, beyond {3; 7} with its note, and kill.entry_rest_filled_after_close is not logged. Round 17: pending_entries_rest_filled 1 and "... were not closed by the kill"."""
    closed_as, covered, shares = _OTHER_PATH[case]
    book = _Book([_pending()])
    broker = _AnotherPathClosesBroker(
        book=book, closed_as=closed_as, cancels=("pending",),
        close_states={"close-1": "canceled"}, after_close=(("canceled", 7),),
    )
    ks = _kill(broker, book, _executor(broker, book))
    body, counts, _a = await _operator_press(ks)
    assert broker.close_calls == [("AAA", 4)]
    assert counts["closed_elsewhere"] == 1
    assert counts["retries"] == 0
    assert counts["pending_entries_rest_filled"] == 0
    assert counts["pending_entries_rest_filled_shares"] == 0
    assert ks._entry_rest_filled == {}
    assert counts["closed_elsewhere_fills_unconfirmed"] == 1
    assert counts["closed_elsewhere_fills_unconfirmed_shares"] == shares
    assert ks._elsewhere_extra == {"id:7": shares}
    assert counts["pending_entries_rest_working"] == 0
    assert counts["unverified"] == 1
    assert counts["unverified_entries_only"] == 0
    assert body["complete"] is False
    note = body["note"] or ""
    assert note.startswith(_ENGAGED + _PLAIN_LEAD)
    _in_body(note, _elsewhere_clause(shares))
    assert "not closed by the kill" not in note
    assert _KILLS_CLOSE_R16 not in note
    logged = _logged(kill_log, "kill.entry_fills_past_trade_closed_elsewhere")
    assert [
        (kw["order"], kw["symbol"], kw["filled"], kw["trade_qty"], kw["beyond"], kw["note"])
        for kw in logged
    ] == [("ent-7", "AAA", 7, covered, shares, _ELSEWHERE_NOTE)]
    assert "kill.entry_rest_filled_after_close" not in kill_log.events


@pytest.mark.asyncio
async def test_a_pending_row_another_path_closed_at_what_filled_reports_nothing(kill_log):
    """KR16-3 control — as above, but the other path booked the row at the 7 that filled and closed it: nothing past what was closed, so nothing is reported — closed_elsewhere 1, pending_entries_rest_filled 0, unverified 0, complete. (Round 16 reported nothing either, measuring against the ordered 10.)"""
    book = _Book([_pending()])
    broker = _AnotherPathClosesBroker(
        book=book, closed_as={"sm_state": "ENTERED", "qty": 7, "status": "CLOSED"},
        cancels=("pending",), close_states={"close-1": "canceled"},
        after_close=(("canceled", 7),),
    )
    ks = _kill(broker, book, _executor(broker, book))
    body, counts, _a = await _operator_press(ks)
    assert broker.close_calls == [("AAA", 4)]
    assert counts["closed_elsewhere"] == 1
    assert counts["pending_entries_rest_filled"] == 0
    assert counts["unverified"] == 0
    assert body["complete"] is True


# ─────────────── (4) KR16-4: a residual entry read after its cancel ───────────────


# what 'orph-9' reads after the sweep's accepted cancel -> (read step,
# plain reads, filled_unowned, uncancelled, unread, lead, clause, and —
# P.101 review 18 — residual_entries_partially_filled and the (state,
# verdict, filled_qty) kill.residual_entry_read logs)
_AFTER_ACCEPTED = {
    "canceled_with_2_filled": (
        ("canceled", 2), 1, 1, 0, 0, _PLAIN_LEAD, _UNOWNED_CLAUSE, 0,
        ("ended", "filled", 2),
    ),
    # P.101 review 18 — still working with 2 filled: partly filled (its rest
    # may still fill), not filled-unowned (round 17).
    "pending_cancel_with_2_filled": (
        ("pending_cancel", 2), 3, 0, 0, 0, _PLAIN_LEAD, _PARTIAL_CLAUSE, 1,
        ("working", "partial", 2),
    ),
    "pending_cancel_unfilled": (
        ("pending_cancel", 0), 3, 0, 1, 0, _ENTRIES_ONLY_LEAD, _uncancelled_clause(1), 0,
        ("working", "working", 0),
    ),
    "unreadable": (
        "fail", 1, 0, 0, 1, _PLAIN_LEAD, _residual_unread_clause(1), 0,
        ("unknown", "unread", None),
    ),
}
# Round 17's events for the residual reads, gone in round 18.
_RESIDUAL_EVENTS_R17 = (
    "kill.residual_entry_after_cancel",
    "kill.residual_cancel_refused_unread",
    "kill.residual_cancel_refused_unconfirmed",
)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_AFTER_ACCEPTED))
async def test_a_residual_entry_whose_cancel_was_accepted_is_read_and_counted(kill_log, case):
    """KR16-4 — row 7 settles cleanly. The snapshot lists 'orph-9', this install's unfilled ('new') entry on CCC with no open trade; the sweep's cancel of it is ACCEPTED (residual_entries_canceled 1), and it is then read (polled while it still works): {canceled with 2 filled; still pending_cancel with 2 filled; still pending_cancel with nothing filled; the read fails}. {A position no trade holds: residual_entries_filled_unowned 1 (twice); an order that may still fill: residual_entries_uncancelled 1, entries-only, the note says "an unfilled entry order of this install was not confirmed cancelled"; unknown: residual_entries_unread 1 (not entries-only), the note says "an entry order of this install with no open trade could not be read after the kill tried to cancel it: it may have filled (a position no trade holds) or may still fill (check your broker's positions and open orders)"} — unverified 1, NOT complete, kill.residual_entry_after_cancel logs the verdict. Before: an accepted cancel was taken as the end of the order, never read, and the kill read complete.

    P.101 review 18 — updated: the read (polled, as the cancel was accepted) runs after every cancel has gone out, and logs kill.residual_entry_read (order orph-9, symbol CCC, how 'accepted', state {'ended'; 'working'; 'working'; 'unknown'}, verdict {'filled'; 'partial'; 'working'; 'unread'}, filled_qty {2; 2; 0; None}) once; kill.residual_entry_after_cancel is no longer logged. {canceled with 2 filled: as round 17 pinned it, and kill.residual_entry_filled_unowned logs order orph-9, CCC, filled_qty 2, how 'accepted'; pending_cancel with 2 filled: still working, so its rest may still fill — residual_entries_partially_filled 1 (residual_entries_filled_unowned 0), the note says "; a partly filled entry order of this install with no open trade was left working: its rest may still fill, and what it filled is held by no trade (check your broker's positions and open orders)" after the plain lead, and kill.residual_entry_filled_unowned is not logged (round 17: filled-unowned); pending_cancel unfilled: as round 17 pinned it; unreadable: the clause reads "; an entry order of this install with no open trade was not confirmed cancelled and could not be read: it may have filled (a position no trade holds) or may still fill (check your broker's positions and open orders)" (round 17: "... could not be read after the kill tried to cancel it: ...")}. unverified 1 and NOT complete in each.

    P.101 review 19 — updated (pending_cancel_with_2_filled; the other three cases are unchanged and pass on the pre-round-19 code too): the partly-filled clause reads "; a partly filled entry order of this install with no open trade may still be working: its rest may still fill, and what it filled is held by no trade (check your broker's positions and open orders)" (round 18: "... was left working: ..." — its cancel was accepted, so 'left working' was not true); "left working" appears in no note."""
    step, reads, filled, uncancelled, unread, lead, clause, partial, read_as = (
        _AFTER_ACCEPTED[case]
    )
    _book, broker, ks = _switch16(
        _pending(), cancels=("lands",), extra_open=(_orphan(),),
        order_reads={"orph-9": step},
    )
    body, counts, actions = await _operator_press(ks)
    assert broker.close_calls == [("AAA", 4)]
    assert _order_events(broker, "orph-9") == [
        ("cancel", "orph-9", "landed"), *([("read", "orph-9", False)] * reads),
    ]
    assert counts["residual_entries_canceled"] == 1
    assert counts["residual_entries_filled_unowned"] == filled
    assert counts["residual_entries_partially_filled"] == partial
    assert counts["residual_entries_uncancelled"] == uncancelled
    assert counts["residual_entries_unread"] == unread
    assert counts["unverified"] == 1
    assert counts["unverified_entries_only"] == uncancelled
    assert body["complete"] is False
    note = body["note"] or ""
    assert note.startswith(_ENGAGED + lead)
    _in_body(note, clause)
    assert [
        c for c in (_UNOWNED_CLAUSE, _PARTIAL_CLAUSE, _uncancelled_clause(1),
                    _residual_unread_clause(1))
        if c in note
    ] == [clause]
    assert _PARTIAL_R18 not in note
    assert _UNCANCELLED_R16 not in note
    assert _RESIDUAL_UNREAD_R17 not in note
    assert "KILL_SWITCH_INCOMPLETE" in actions
    logged = _logged(kill_log, "kill.residual_entry_read")
    assert [
        (kw["order"], kw["symbol"], kw["how"], kw["state"], kw["verdict"], kw["filled_qty"])
        for kw in logged
    ] == [("orph-9", "CCC", "accepted", *read_as)]
    unowned = _logged(kill_log, "kill.residual_entry_filled_unowned")
    assert [(kw["order"], kw["symbol"], kw["filled_qty"], kw["how"]) for kw in unowned] == (
        [("orph-9", "CCC", 2, "accepted")] if filled else []
    )
    for event in _RESIDUAL_EVENTS_R17:
        assert event not in kill_log.events


@pytest.mark.asyncio
async def test_a_residual_entry_whose_accepted_cancel_ended_it_unfilled_is_complete(kill_log):
    """KR16-4 control — the sweep's cancel of the unfilled 'orph-9' is accepted and the order reads canceled with nothing filled: nothing to report — residual_entries_canceled 1, unverified 0, complete, no note. (Round 16 did not read it and was complete too.)"""
    _book, broker, ks = _switch16(
        _pending(), cancels=("lands",), extra_open=(_orphan(),),
        order_reads={"orph-9": ("canceled", 0)},
    )
    body, counts, _a = await _operator_press(ks)
    assert _order_events(broker, "orph-9")[0] == ("cancel", "orph-9", "landed")
    assert counts["residual_entries_canceled"] == 1
    assert counts.get("residual_entries_filled_unowned", 0) == 0
    assert counts.get("residual_entries_uncancelled", 0) == 0
    assert counts.get("residual_entries_unread", 0) == 0
    assert counts["unverified"] == 0
    assert body["complete"] is True
    assert body["note"] is None


# what 'orph-9' reads after a 422 refusal -> (read step, filled_unowned,
# unread, clause, and — P.101 review 18 — residual_entries_partially_filled
# and the (state, verdict, filled_qty) kill.residual_entry_read logs)
_AFTER_REFUSED = {
    # P.101 review 18 — still working with 2 filled: partly filled, not
    # filled-unowned (round 17).
    "pending_cancel_with_2_filled": (
        ("pending_cancel", 2), 0, 0, _PARTIAL_CLAUSE, 1, ("working", "partial", 2),
    ),
    "unreadable": (
        "fail", 0, 1, _residual_unread_clause(1), 0, ("unknown", "unread", None),
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_AFTER_REFUSED))
async def test_a_residual_entry_refused_422_is_counted_by_what_its_read_shows(kill_log, case):
    """KR16-4 — the sweep's cancel of 'orph-9' is refused 422 and the one read {shows it pending_cancel with 2 filled; fails}: {a position no trade holds — residual_entries_filled_unowned 1, logged kill.residual_entry_filled_unowned; unknown — residual_entries_unread 1, logged kill.residual_cancel_refused_unread}. Not an unfilled entry: residual_entries_uncancelled 0, unverified 1, unverified_entries_only 0 (the plain lead, not the entries-only one), NOT complete, and the note has the matching clause. Before: both were counted as an unfilled entry the sweep could not cancel (residual_entries_uncancelled 1, entries-only lead).

    P.101 review 18 — updated: the read (one plain read) runs after every cancel has gone out and logs kill.residual_entry_read (order orph-9, symbol CCC, how 'refused', state {'working'; 'unknown'}, verdict {'partial'; 'unread'}, filled_qty {2; None}) once; kill.residual_cancel_refused_unread / kill.residual_cancel_refused_unconfirmed are no longer logged, nor is kill.residual_entry_filled_unowned. {pending_cancel with 2 filled: still working, so its rest may still fill — residual_entries_partially_filled 1 (residual_entries_filled_unowned 0) and the note says "; a partly filled entry order of this install with no open trade was left working: its rest may still fill, and what it filled is held by no trade (check your broker's positions and open orders)" (round 17: filled-unowned, "... filled before the kill could cancel it ..."); unreadable: residual_entries_unread 1 with the clause "; an entry order of this install with no open trade was not confirmed cancelled and could not be read: it may have filled (a position no trade holds) or may still fill (check your broker's positions and open orders)" (round 17: "... could not be read after the kill tried to cancel it: ...")}. Still not an unfilled entry: residual_entries_uncancelled 0, unverified 1, unverified_entries_only 0, the plain lead, NOT complete.

    P.101 review 19 — updated (both cases): the broker's refusal text is kept in the log — kill.residual_cancel_refused logs order orph-9 and err "422 order is not cancelable", once (round 18 logged nothing for the refusal itself, only the later read). {pending_cancel with 2 filled: the partly-filled clause reads "; a partly filled entry order of this install with no open trade may still be working: its rest may still fill, and what it filled is held by no trade (check your broker's positions and open orders)" (round 18: "... was left working: ..."), and "left working" appears nowhere; unreadable: as round 18 pinned it}."""
    step, filled, unread, clause, partial, read_as = _AFTER_REFUSED[case]
    _book, broker, ks = _switch16(
        _pending(), cancels=("lands",), extra_open=(_orphan(),),
        residual={"orph-9": "reject"}, order_reads={"orph-9": step},
    )
    body, counts, _a = await _operator_press(ks)
    assert _order_events(broker, "orph-9") == [
        ("cancel", "orph-9", "refused"), ("read", "orph-9", False),
    ]
    refused = _logged(kill_log, "kill.residual_cancel_refused")
    assert [(kw["order"], kw["err"]) for kw in refused] == [
        ("orph-9", "422 order is not cancelable"),
    ]
    assert counts["residual_entries_uncancelled"] == 0
    assert counts["residual_entries_filled_unowned"] == filled
    assert counts["residual_entries_partially_filled"] == partial
    assert counts["residual_entries_unread"] == unread
    assert counts["unverified"] == 1
    assert counts["unverified_entries_only"] == 0
    assert body["complete"] is False
    note = body["note"] or ""
    assert note.startswith(_ENGAGED + _PLAIN_LEAD)
    _in_body(note, clause)
    assert [
        c for c in (_UNOWNED_CLAUSE, _PARTIAL_CLAUSE, _uncancelled_clause(1),
                    _residual_unread_clause(1))
        if c in note
    ] == [clause]
    assert _PARTIAL_R18 not in note
    assert _UNCANCELLED_R16 not in note
    assert _RESIDUAL_UNREAD_R17 not in note
    logged = _logged(kill_log, "kill.residual_entry_read")
    assert [
        (kw["order"], kw["symbol"], kw["how"], kw["state"], kw["verdict"], kw["filled_qty"])
        for kw in logged
    ] == [("orph-9", "CCC", "refused", *read_as)]
    assert "kill.residual_entry_filled_unowned" not in kill_log.events
    for event in _RESIDUAL_EVENTS_R17:
        assert event not in kill_log.events


# ─────────────── (5) R16NK-3: entry reads after every close ───────────────


class _TwoEntryBroker(_Broker16):
    """_Broker16 plus row 8's entry 'ent-8' on BBB: filled 4 of 4 (ended,
    not listed). Every read of it is an event ("read", "ent-8", nested)."""

    async def get_order(self, oid, *, nested=False):
        if str(oid) == "ent-8":
            self.events.append(("read", "ent-8", bool(nested)))
            return SimpleNamespace(
                id="ent-8", symbol="BBB", client_order_id=f"{_PREFIX}8", side="buy",
                status="filled", qty=4, filled_qty=4, filled_avg_price=50.0, legs=[],
            )
        return await super().get_order(oid, nested=nested)


@pytest.mark.asyncio
async def test_the_entry_reads_of_closed_rows_come_after_every_close(kill_log):
    """R16NK-3 — rows 7 (AAA) and 8 (BBB) are booked at 4, each with its entry id ('ent-7', 'ent-8'), both filled 4 of 4. Both close_position calls go out before either entry is read (one plain read each, after the row loop), so the reads never spend the flatten budget between closes; both read filled 4, nothing past the closes: complete. Before: each row's entry was read right after its own close (close AAA, read ent-7, close BBB, read ent-8)."""
    book = _Book([_entered(4), _krow(8, "BBB", qty=4, alpaca_order_id="ent-8")])
    broker = _TwoEntryBroker(status="filled", filled=4, ordered=4)
    ks = _kill(broker, book, _executor(broker, book))
    body, counts, _a = await _operator_press(ks)
    assert sorted(broker.close_calls) == [("AAA", 4), ("BBB", 4)]
    seq = [
        e for e in broker.events
        if e[0] == "close" or (e[0] == "read" and e[1] in ("ent-7", "ent-8") and not e[2])
    ]
    assert sorted(seq[:2]) == [("close", "AAA", 4), ("close", "BBB", 4)]
    assert sorted(seq[2:]) == [("read", "ent-7", False), ("read", "ent-8", False)]
    assert counts["pending_entries_rest_filled"] == 0
    assert counts["unverified"] == 0
    assert body["complete"] is True


# ─────────────── (6) CR16-1: an entry read that fails is counted ───────────────


@pytest.mark.asyncio
async def test_a_closed_rows_entry_that_cannot_be_read_is_counted_and_re_read_by_a_re_press(kill_log):
    """CR16-1 — row 7 booked at 4; its entry 'ent-7' (4 ordered) is not listed (it ended). close_position(AAA, 4) fills; the one read of the entry after the closes fails (503): what it filled past the 4 is unknown — entry_fills_unread 1, unverified 1 (not entries-only), NOT complete; the note says "the entry order of a closed trade could not be read, so shares it filled past what was closed are unknown (check your broker's positions)" after the plain lead; kill.entry_fills_unread is logged once. A re-press whose read fails again keeps it counted (no second log, no second close). A re-press whose read succeeds (filled 4) clears it: entry_fills_unread 0, unverified 0, complete, no note, and nothing is re-sent. Before: a failed read counted as nothing to report — the kill read complete, and no re-press read the entry again."""
    _book, broker, ks = _switch16(
        _entered(4), status="filled", filled=4, ordered=4, after_close=("fail",),
    )
    body, counts, actions = await _operator_press(ks)
    assert broker.close_calls == [("AAA", 4)]
    assert broker.entry_calls() == [_READ]
    assert body["complete"] is False
    assert counts["unverified"] == 1
    note = body["note"] or ""
    assert note.startswith(_ENGAGED + _PLAIN_LEAD)
    _in_body(note, _entry_unread_clause(1))
    assert counts["entry_fills_unread"] == 1
    assert counts["pending_entries_rest_working"] == 0
    assert counts["pending_entries_rest_filled"] == 0
    assert counts["unverified_entries_only"] == 0
    assert "KILL_SWITCH_INCOMPLETE" in actions
    assert list(ks._entry_unread) == ["id:7"]
    logged = _logged(kill_log, "kill.entry_fills_unread")
    assert [(kw["order"], kw["symbol"]) for kw in logged] == [("ent-7", "AAA")]
    # Re-press: the read fails again.
    broker.reads = ["fail"]
    mark = len(broker.events)
    body2, c2, _a = await _operator_press(ks)
    assert broker.entry_calls(mark) == [_READ]
    assert broker.close_calls == [("AAA", 4)]
    assert c2["entry_fills_unread"] == 1
    assert c2["unverified"] == 1
    assert body2["complete"] is False
    _in_body(body2["note"] or "", _entry_unread_clause(1))
    assert len(_logged(kill_log, "kill.entry_fills_unread")) == 1
    # Re-press: the read succeeds (filled 4, ended).
    mark = len(broker.events)
    body3, c3, _a = await _operator_press(ks)
    assert broker.entry_calls(mark) == [_READ]
    assert broker.close_calls == [("AAA", 4)]
    assert c3["entry_fills_unread"] == 0
    assert c3["pending_entries_rest_filled"] == 0
    assert c3["unverified"] == 0
    assert body3["complete"] is True
    assert body3["note"] is None
    assert ks._entry_unread == {}


@pytest.mark.asyncio
async def test_a_re_press_reads_the_unread_entry_and_reports_shares_past_the_close(kill_log):
    """CR16-1 — as above, but between the presses the read works again and shows the entry filled 6 (ended): the re-press reads it before the row loop and reports the 2 shares past the 4 that were closed — entry_fills_unread 0, pending_entries_rest_filled 1, shares 2, unverified 1 (the row counted once), NOT complete, no second close. Before: the failed read was dropped, the first press read complete, and no re-press read the entry again (nothing reported)."""
    _book, broker, ks = _switch16(
        _entered(4), status="filled", filled=4, ordered=6, after_close=("fail",),
    )
    first = await _engage(ks)
    assert kill_result_incomplete(first) is True
    assert first["entry_fills_unread"] == 1
    broker.filled = 6
    mark = len(broker.events)
    body, counts, _a = await _operator_press(ks)
    assert broker.entry_calls(mark) == [_READ]
    assert broker.close_calls == [("AAA", 4)]
    assert counts["entry_fills_unread"] == 0
    assert counts["pending_entries_rest_filled"] == 1
    assert counts["pending_entries_rest_filled_shares"] == 2
    assert counts["unverified"] == 1
    assert body["complete"] is False
    note = body["note"] or ""
    _in_body(note, _filled_clause(2))
    assert _entry_unread_clause(1) not in note


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["reset", "fresh_kill"])
async def test_the_unread_entry_record_is_dropped_by_reset_and_a_fresh_kill(kill_log, how):
    """CR16-1 — press 1 leaves row 7's entry unread (entry_fills_unread 1, `_entry_unread` holds 'id:7'). Then the trade leaves the book and {reset() lifts the kill (it drops the record); the kill is lifted without reset() (the record stays) and a new kill starts}. The new kill starts from a clean record: it does not read the entry, entry_fills_unread 0, unverified 0, `_entry_unread` empty. Before: round 16 kept no such record (the first press read complete)."""
    book, broker, ks = _switch16(
        _entered(4), status="filled", filled=4, ordered=4, after_close=("fail",),
    )
    first = await _engage(ks)
    assert kill_result_incomplete(first) is True
    assert first["entry_fills_unread"] == 1
    assert list(ks._entry_unread) == ["id:7"]
    book.rows[7].status = "CLOSED"
    if how == "reset":
        await ks.reset()
        assert ks._entry_unread == {}
    else:
        ks.restore_killed_state(False)
        assert list(ks._entry_unread) == ["id:7"]
    mark = len(broker.events)
    res = await _engage(ks)
    assert res["retry"] is False
    assert broker.entry_calls(mark) == []
    assert res["entry_fills_unread"] == 0
    assert res["unverified"] == 0
    assert ks._entry_unread == {}


class _SlowCloseBroker(_Broker16):
    """close_position takes ``close_s`` seconds (a slow broker)."""

    def __init__(self, *, close_s: float, **kw):
        super().__init__(**kw)
        self.close_s = close_s

    async def close_position(self, symbol, qty=None):
        await asyncio.sleep(self.close_s)
        return await super().close_position(symbol, qty)


@pytest.mark.asyncio
async def test_a_closed_rows_entry_not_reached_within_the_grace_is_counted_unread(kill_log, monkeypatch):
    """CR16-1 / R16NK-3 — the flatten budget is 0.05 s with no residual grace, and row 7's close (booked at 4; its entry filled 4 of 4, not listed) takes 0.3 s to go out: by then the follow-up read is past the grace, so the entry is not read and is counted as unread — entry_fills_unread 1, unverified 1, NOT complete, the unread-entry clause, kill.entry_fills_unread logged; the close itself went out and filled. Before: the read ran right after the close whatever the time (one plain read), showed filled 4 and the kill read complete."""
    monkeypatch.setattr(ks_mod, "KILL_FLATTEN_BUDGET_S", 0.05)
    monkeypatch.setattr(ks_mod, "KILL_RESIDUAL_GRACE_S", 0.0)
    book = _Book([_entered(4)])
    broker = _SlowCloseBroker(close_s=0.3, status="filled", filled=4, ordered=4)
    ks = _kill(broker, book, _executor(broker, book))
    body, counts, _a = await _operator_press(ks)
    assert broker.close_calls == [("AAA", 4)]
    assert broker.filled_closes() == 4
    assert body["complete"] is False
    assert counts["unverified"] == 1
    assert broker.entry_calls() == []
    assert counts["not_attempted"] == 0
    _in_body(body["note"] or "", _entry_unread_clause(1))
    assert counts["entry_fills_unread"] == 1
    assert [kw["order"] for kw in _logged(kill_log, "kill.entry_fills_unread")] == ["ent-7"]


@pytest.mark.asyncio
async def test_a_tracked_working_entry_whose_read_fails_is_not_counted_as_unread(kill_log):
    """CR16-1 control — row 7 booked at 4, its entry partially_filled 4 of 10, the open-order list unreadable: the entry is tracked as working before its close. The read after the closes fails and its cancel by id fails: it stays counted once as a working rest (pending_entries_rest_working 1), not also as an unread entry — entry_fills_unread 0, unverified 2 (the rest and the open-order list). (Round 16 counted the same.)"""
    _book, broker, ks = _switch16(_entered(4), open_list_fails=5, after_close=("fail",))
    body, counts, _a = await _operator_press(ks)
    assert broker.close_calls == [("AAA", 4)]
    assert counts["pending_entries_rest_working"] == 1
    assert counts.get("entry_fills_unread", 0) == 0
    assert counts["unverified"] == 2
    assert body["complete"] is False
    assert _entry_unread_clause(1) not in (body["note"] or "")


# ─────────────── (7) R16-CLAIM-1: an open trade's unfilled entry ───────────────


@pytest.mark.asyncio
async def test_an_open_trades_unfilled_entry_not_confirmed_cancelled_is_entries_only(kill_log):
    """R16-CLAIM-1 — row 7 PENDING_FILL; its entry 'ent-7' reads 'new' with nothing filled on both of the settle's reads, and every cancel of it fails (500). No close is needed (nothing filled): the only open item is an entry order that may still fill. pending_entries_unverified 1 and pending_entries_unfilled_uncancelled 1 (the same row), unverified 1, unverified_entries_only 1 (== unverified); the note leads with "not every entry order of this install was confirmed ended (no position close is unconfirmed)" and says "an unfilled entry order of an open trade was not confirmed cancelled and may still fill (check the open orders at your broker)". Before: counted only as an unverified pending entry — the plain "the broker did not confirm every position closed" lead and no clause naming the entry order."""
    _book, broker, ks = _switch16(_pending(), status="new", filled=0)
    body, counts, _a = await _operator_press(ks)
    assert broker.close_calls == []
    assert broker.status == "new"
    assert [e for e in broker.entry_calls() if e == _READ] == [_READ, _READ]
    assert counts["unverified"] == 1
    assert counts["unverified_entries_only"] == 1
    assert body["complete"] is False
    note = body["note"] or ""
    assert note.startswith(_ENGAGED + _ENTRIES_ONLY_LEAD)
    assert _PLAIN_LEAD not in note
    _in_body(note, _open_trade_clause(1))
    assert counts["pending_entries_unverified"] == 1
    assert counts["pending_entries_unfilled_uncancelled"] == 1


@pytest.mark.asyncio
async def test_a_guards_unread_open_trades_unfilled_entry_is_named(kill_log):
    """R16-CLAIM-1 (the guards-unread settle) — the stored close guards cannot be read; row 7 PENDING_FILL, its entry reads 'new' with nothing filled on both reads and its cancel fails. pending_entries_unverified 1, pending_entries_unfilled_uncancelled 1, guards_unread_unverified 1, unverified 2, unverified_entries_only 1; the note keeps the guards-unread lead and says "an unfilled entry order of an open trade was not confirmed cancelled". Before: no such count or clause."""
    book = _Book([_pending()])
    broker = _Broker16(status="new", filled=0)
    ex = _guarded_executor(broker, book, _GuardStore(None, fails=None))
    ks = _kill(broker, book, ex)
    body, counts, _a = await _operator_press(ks)
    assert "kill.pending_entry_settled_guards_unread" in kill_log.events
    assert broker.close_calls == []
    assert counts["guards_unread_unverified"] == 1
    assert counts["unverified"] == 2
    assert counts["unverified_entries_only"] == 1
    assert body["complete"] is False
    note = body["note"] or ""
    assert note.startswith(_ENGAGED + _GUARDS_LEAD)
    _in_body(note, _open_trade_clause(1))
    assert counts["pending_entries_unverified"] == 1
    assert counts["pending_entries_unfilled_uncancelled"] == 1


@pytest.mark.asyncio
async def test_an_open_trades_entry_that_cannot_be_read_is_not_an_entries_only_item(kill_log):
    """R16-CLAIM-1 control — the settle's read of 'ent-7' fails (503) and its blind cancel fails: the entry may have filled (a position), so it is not an entries-only item — pending_entries_unverified 1, pending_entries_unfilled_uncancelled 0, unverified_entries_only 0, the plain lead, no open-trade clause. (Round 16 reported the same.)"""
    _book, broker, ks = _switch16(_pending(), status="new", filled=0, reads=("fail",))
    body, counts, _a = await _operator_press(ks)
    assert broker.close_calls == []
    assert counts["pending_entries_unverified"] == 1
    assert counts.get("pending_entries_unfilled_uncancelled", 0) == 0
    assert counts["unverified"] == 1
    assert counts["unverified_entries_only"] == 0
    note = body["note"] or ""
    assert note.startswith(_ENGAGED + _PLAIN_LEAD)
    assert "unfilled entry order of an open trade" not in note
    assert body["complete"] is False


# ─────────────── (8) R16-CLAIM-6: the stale close row of a booked trade ───────────────


@pytest.mark.asyncio
async def test_a_re_press_retries_a_booked_trade_at_its_qty_after_an_accepted_close_ended_unfilled(kill_log):
    """R16-CLAIM-6 — press 1: row 7 PENDING_FILL, its entry partially_filled 4 of 10; the settle's cancel lands but leaves it pending_cancel, so close_position(AAA, 4) ('close-1', kept with the settle's qty-4 close row) goes out, is accepted and stays working: not complete. Between the presses the entry fills to 7 and ends, the stream books row 7 ENTERED at 7, and close-1 is canceled unfilled. Press 2 (prior outcome 'submitted') verifies close-1 and retries the row at its booked qty — close_position(AAA, 7), which fills: complete, pending_entries_rest_filled 0, unverified 0, the 7 shares sold. Before: the stale close row was retried — close_position(AAA, 4) — and 3 shares were reported as not closed by the kill."""
    book, broker, ks = _switch16(_pending(), cancels=("pending",), close_status="accepted")
    first = await _engage(ks)
    assert broker.close_calls == [("AAA", 4)]
    assert kill_result_incomplete(first) is True
    assert ks._row_outcomes["id:7"][0] == "submitted"
    # The entry filled to 7 and ended; the stream booked the row at 7.
    broker.status, broker.filled = "canceled", 7
    book.rows[7].sm_state = "ENTERED"
    book.rows[7].qty = 7
    for oid in list(broker._closes):
        broker.close_states[oid] = "canceled"
    broker.close_status = "filled"
    body, counts, _a = await _operator_press(ks)
    assert broker.close_calls == [("AAA", 4), ("AAA", 7)]
    assert broker.filled_closes() == 7
    assert counts["retries"] == 1
    assert counts["pending_entries_rest_filled"] == 0
    assert counts["pending_entries_rest_working"] == 0
    assert counts["unverified"] == 0
    assert body["complete"] is True
    assert body["note"] is None
    assert "id:7" not in ks._row_close_rows


# ─────────────── (9) control.py: the kill note ───────────────


async def _note_for(**extra) -> str:
    counts = _counts(**{
        "pending_entries_breaker_refused": 0, "pending_entries_unverified": 0, **extra,
    })
    body = await kill_endpoint(_request(kill_switch=_CountsSwitch(counts)))
    assert body["complete"] is False
    return body["note"] or ""


_REST_FILLED_FORMS = {
    "one_share_one_entry": (
        {"pending_entries_rest_filled": 1, "pending_entries_rest_filled_shares": 1},
        "; 1 share that an entry order filled beyond what was closed for its "
        "trade was not closed by the kill",
    ),
    "three_shares_one_entry": (
        {"pending_entries_rest_filled": 1, "pending_entries_rest_filled_shares": 3},
        "; 3 shares that an entry order filled beyond what was closed for its "
        "trade were not closed by the kill",
    ),
    "five_shares_two_entries": (
        {"pending_entries_rest_filled": 2, "pending_entries_rest_filled_shares": 5},
        "; 5 shares that 2 entry orders filled beyond what was closed for their "
        "trades were not closed by the kill",
    ),
    "one_share_two_entries": (
        {"pending_entries_rest_filled": 2, "pending_entries_rest_filled_shares": 1},
        "; 1 share that 2 entry orders filled beyond what was closed for their "
        "trades was not closed by the kill",
    ),
    "generic_one_entry": (
        {"pending_entries_rest_filled": 1},
        "; an entry order filled more shares than were closed for its trade, "
        "and the kill did not close them",
    ),
    "generic_two_entries": (
        {"pending_entries_rest_filled": 2, "pending_entries_rest_filled_shares": 0},
        "; entry orders filled more shares than were closed for their trades, "
        "and the kill did not close them",
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_REST_FILLED_FORMS))
async def test_the_rest_filled_clause_says_beyond_what_was_closed_for_the_trade(case):
    """control.py (_rest_filled_clause, CR16-2) — the shares are measured against what was closed for the trade (the trade's legs or another path may have closed it, with no close from the kill): {"; 1 share that an entry order filled beyond what was closed for its trade was not closed by the kill"; "; 3 shares ... were ..."; "; 5 shares that 2 entry orders filled beyond what was closed for their trades were not closed by the kill"; "; 1 share that 2 entry orders ... was not closed ..." (share and verb agree with the count); "; an entry order filled more shares than were closed for its trade, and the kill did not close them"; "; entry orders filled more shares than were closed for their trades, ..."} — exactly once, after the lead and before the unconfirmed count, and "the kill's close" appears nowhere. Before: "... beyond what the kill's close(s) covered ..." (and "1 shares ... were" with two entries)."""
    extra, clause = _REST_FILLED_FORMS[case]
    note = await _note_for(**extra)
    _in_body(note, clause)
    assert note.index(_PLAIN_LEAD) < note.index(clause)
    assert _KILLS_CLOSE_R16 not in note
    assert [c for _k, (_e, c) in _REST_FILLED_FORMS.items() if c in note] == [clause]


@pytest.mark.asyncio
@pytest.mark.parametrize(("u", "clause"), [(1, _uncancelled_clause(1)), (2, _uncancelled_clause(2))],
                         ids=["one", "two"])
async def test_the_uncancelled_clause_counts_and_says_not_confirmed_cancelled(u, clause):
    """control.py (_uncancelled_clause) — residual_entries_uncancelled {1: "; an unfilled entry order of this install was not confirmed cancelled and may still fill (check the open orders at your broker)"; 2: "; 2 unfilled entry orders of this install were not confirmed cancelled and may still fill (check the open orders at your broker)"} (a cancel the broker accepted that left the order working counts here too) — exactly once, after the lead and before the unconfirmed count. Before: one fixed singular sentence, "... could not be cancelled and may still fill ...", whatever the count."""
    note = await _note_for(residual_entries_uncancelled=u, unverified=u)
    _in_body(note, clause)
    assert _UNCANCELLED_R16 not in note
    assert clause == (
        "; an unfilled entry order of this install was not confirmed cancelled "
        "and may still fill (check the open orders at your broker)"
        if u == 1
        else "; 2 unfilled entry orders of this install were not confirmed "
        "cancelled and may still fill (check the open orders at your broker)"
    )


_NEW_CLAUSES = {
    "open_trade_unfilled_one": ("pending_entries_unfilled_uncancelled", 1, _open_trade_clause(1)),
    "open_trade_unfilled_two": ("pending_entries_unfilled_uncancelled", 2, _open_trade_clause(2)),
    "residual_unread_one": ("residual_entries_unread", 1, _residual_unread_clause(1)),
    "residual_unread_two": ("residual_entries_unread", 2, _residual_unread_clause(2)),
    "entry_fills_unread_one": ("entry_fills_unread", 1, _entry_unread_clause(1)),
    "entry_fills_unread_two": ("entry_fills_unread", 2, _entry_unread_clause(2)),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_NEW_CLAUSES))
async def test_the_kill_note_names_each_new_round_17_count(case):
    """control.py (_entry_read_clauses) — {pending_entries_unfilled_uncancelled 1: "; an unfilled entry order of an open trade was not confirmed cancelled and may still fill (check the open orders at your broker)"; 2: "; 2 unfilled entry orders of open trades were not confirmed cancelled ..."; residual_entries_unread 1: "; an entry order of this install with no open trade could not be read after the kill tried to cancel it: it may have filled (a position no trade holds) or may still fill (check your broker's positions and open orders)"; 2: "; 2 entry orders ... could not be read after the kill tried to cancel them: they may have filled ..."; entry_fills_unread 1: "; the entry order of a closed trade could not be read, so shares it filled past what was closed are unknown (check your broker's positions)"; 2: "; the entry orders of 2 closed trades could not be read, so shares they filled past what was closed are unknown ..."} — exactly once, after the lead and before the unconfirmed count, and no other form of the three. Before: no such clause.

    P.101 review 18 — updated: residual_entries_unread {1: "; an entry order of this install with no open trade was not confirmed cancelled and could not be read: it may have filled (a position no trade holds) or may still fill (check your broker's positions and open orders)"; 2: "; 2 entry orders of this install with no open trade were not confirmed cancelled and could not be read: they may have filled (a position no trade holds) or may still fill (check your broker's positions and open orders)"} — round 18 also reads (and counts here) orders whose cancel failed, timed out or never went out; round 17's "... could not be read after the kill tried to cancel it/them: ..." appears in no note. The other four forms are as round 17 pinned them."""
    key, n, clause = _NEW_CLAUSES[case]
    note = await _note_for(**{key: n, "unverified": n})
    _in_body(note, clause)
    assert [c for _k, (_key, _n, c) in _NEW_CLAUSES.items() if c in note] == [clause]
    assert clause.count("(check ") == 1
    assert _RESIDUAL_UNREAD_R17 not in note


@pytest.mark.asyncio
async def test_the_kill_note_orders_every_entry_clause_of_round_17():
    """control.py — every entry clause set on a re-press that held back a timed-out close: the lead, the breaker-refused entry clause, the rest clause, the (count-aware) unfilled-entry clause, the residual clauses (partly filled, filled with no open trade, open-order list), then (new) the open trade's unfilled entry, the residual entry that could not be read and the closed trade's unread entry, then the rest-filled clause ("4 shares that 2 entry orders filled beyond what was closed for their trades were not closed by the kill"), the retry clause naming timed-out closes, the unconfirmed count and the check-OPEN-POSITIONS close, in that order. Before: none of the round-17 clauses.

    P.101 review 18 — updated: the same counts and order; the residual-unread clause now reads "; an entry order of this install with no open trade was not confirmed cancelled and could not be read: it may have filled (a position no trade holds) or may still fill (check your broker's positions and open orders)" (round 17: "... could not be read after the kill tried to cancel it: ..."), and the retry clause is still "; this press re-attempted the flatten, and closes that timed out earlier were NOT re-sent (they may have landed)" (no close in flight was held back).

    P.101 review 19 — updated: the same counts and order; the partly-filled clause now reads "; a partly filled entry order of this install with no open trade may still be working: its rest may still fill, and what it filled is held by no trade (check your broker's positions and open orders)" (round 18: "... was left working: ..."), and "left working" appears nowhere. No pending_entries_rest_working_unread or closes_not_sent_guards_unread count is set, so the rest clause is the plain one and there is no guards-unread clause."""
    note = await _note_for(
        pending_entries_breaker_refused=1, pending_entries_rest_working=1,
        residual_entries_uncancelled=2, residual_entries_partially_filled=1,
        residual_entries_filled_unowned=1, open_orders_unread=1,
        pending_entries_unfilled_uncancelled=1, residual_entries_unread=1,
        entry_fills_unread=1,
        pending_entries_rest_filled=2, pending_entries_rest_filled_shares=4,
        retry=True, skipped_prior_timeouts=1, unverified=11, unverified_entries_only=4,
    )
    parts = [
        _PLAIN_LEAD, _BREAKER_ENTRY_CLAUSE, _REST_CLAUSE, _uncancelled_clause(2),
        _PARTIAL_CLAUSE, _UNOWNED_CLAUSE, _OPEN_ORDERS_UNREAD_CLAUSE,
        _open_trade_clause(1), _residual_unread_clause(1), _entry_unread_clause(1),
        _filled_clause(4, rows=2), _RETRY_TIMEOUTS_CLAUSE, "(11 unconfirmed)",
        _CHECK_POSITIONS,
    ]
    for p in parts:
        assert note.count(p) == 1, p
    order = [note.index(p) for p in parts]
    assert order == sorted(order)
    assert _ENTRIES_ONLY_LEAD not in note
    assert _RESIDUAL_UNREAD_R17 not in note
    assert _PARTIAL_R18 not in note
    assert "could fill, and it could not be read" not in note
    assert "saved record of closes already sent" not in note
    assert "may still land" not in note


@pytest.mark.asyncio
async def test_the_retry_clause_names_timed_out_closes_only_when_this_press_held_one_back():
    """control.py (PKA-1) — a re-press that held back no timed-out close (skipped_prior_timeouts 0 or absent) says only "; this press re-attempted the flatten", once, after the other clauses and before the unconfirmed count; with an entries-only lead nothing contradicts it. Before: every re-press said "... and closes that timed out earlier were NOT re-sent (they may have landed)"."""
    for extra in ({}, {"skipped_prior_timeouts": 0}):
        note = await _note_for(
            retry=True, unverified=1, unverified_entries_only=1,
            residual_entries_uncancelled=1, **extra,
        )
        assert note.startswith(_ENGAGED + _ENTRIES_ONLY_LEAD)
        _in_body(note, _RETRY_CLAUSE)
        assert "timed out" not in note
        assert note.index(_uncancelled_clause(1)) < note.index(_RETRY_CLAUSE)


@pytest.mark.asyncio
async def test_the_retry_clause_still_names_timed_out_closes_a_re_press_held_back():
    """control.py control — a re-press that held back a timed-out close (skipped_prior_timeouts 1) keeps "; this press re-attempted the flatten, and closes that timed out earlier were NOT re-sent (they may have landed)", once; a first press (retry False) has no retry clause. (Round 16 wrote the long clause on every re-press, so it passes there too.)"""
    note = await _note_for(retry=True, skipped_prior_timeouts=1)
    _in_body(note, _RETRY_TIMEOUTS_CLAUSE)
    first = await _note_for(retry=False)
    assert _RETRY_CLAUSE not in first
