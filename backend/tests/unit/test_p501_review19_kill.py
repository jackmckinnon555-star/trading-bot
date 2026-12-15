"""P.101 review 19 — the kill switch: rows held back only because the stored
close guards could not be read; the order of a press (closes, then cancels,
the verify and its retry closes, and only then the report-only reads); no
read before a cancel; a re-press cancels the entries an earlier press left
working after its closes; a cancel refused because the entry just filled; a
residual order last seen working with fills; an entry this press read
ended; a post-close cancel the breaker refused; entries tracked working
whose latest read failed; the residual refusal text and the partly filled
wording; the legs-unreadable skip's log; and a kill persisted over another
mode's kill row.

1. RK18-1 / C18-1 — a row the kill held back only because the executor's
   stored close guards could not be read (at its turn, or at the verify
   retry) had no close sent for it at all, yet counted in
   ``closes_in_flight_held_back`` and the note said a close "already in
   flight ... may still land". It is now ``closes_not_sent_guards_unread``
   with its own clause ("no close was sent for a trade because the saved
   record of closes already sent could not be read ...").
2. RK18-2 — the report-only reads ran before the verify loop, so a failed
   close whose position had no stop was re-sent only after reads that only
   report. They run after the verify and its retry closes now.
3. RK18-3 — with the open-order list unreadable every booked entry is
   flagged; round 18 read each before cancelling it, the reads used up the
   grace, and the sweep never cancelled an orphan entry. No read comes
   before a cancel now.
4. RK18-4 — a re-press re-checked (cancel + read) the entries an earlier
   press left working BEFORE its closes; on a slow broker a failed close was
   then never re-sent. They join the post-close cancel pass.
5. RK18-5 — a cancel refused 422 because the entry had just filled left the
   stale pre-cancel read as the entry's last word; the read after the cancel
   decides now (shares past the close are reported).
6. RK18-6 / C18-2 — a residual order last read working with fills whose
   next read failed was 'filled before the kill could cancel it'; it is a
   partly filled order that may still be working now.
7. R18-PKA-1 — an entry whose settle this press read ended is not read again
   (a later failed read cannot mark it unread).
8. R18-KILL-FOLLOW-BREAKER-UNCOUNTED — a post-close cancel by id the breaker
   refused, for an entry still tracked working, counts in
   ``pending_entries_breaker_refused``.
9. PKB-1 — ``pending_entries_rest_working_unread`` and its note wording
   (one entry; "one of them"; "N of them").
10. PKB-2 / PKB-3 — the broker's refusal text of a residual 404/422 is
    logged; the partly filled residual clause says "may still be working".
11. C18-8 — the legs-unreadable skip (no close sent) no longer logs its
    unread entry as "the entry order of a closed trade".
12. ``_persist_kill_state`` / ``reset()`` — a DEMO or PAPER kill over
    another non-LIVE mode's killed row rides under ``other_modes``; a reset
    lifts only its own mode's kill (and hands the row to a rider).
13. control.py — the guards-unread clause's place before the held-back
    clause.

Tests named as controls in their docstring pass on the pre-round-19 code
too; every other test fails on it for the behaviour described.
"""
from __future__ import annotations

import asyncio
import re
from types import SimpleNamespace

import app.modules.executor.kill_switch as ks_mod
import app.modules.market_data.alpaca_client as ac
import pytest
from app.api.control import kill as kill_endpoint
from app.api.settings import kill_row_applies_to_mode
from app.modules.executor.kill_switch import KillSwitch
from app.modules.market_data.alpaca_client import AlpacaCircuitOpen, BrokerCallTimeout

from tests.unit.test_p100_kill_switch_bounded import _Broker as _P100Broker
from tests.unit.test_p100_kill_switch_bounded import _Repo
from tests.unit.test_p100_verify_kill import _ES
from tests.unit.test_p501_review6_kill import _Book, _Broker, _kill, paper_mod
from tests.unit.test_p501_review6_kill import _row as _krow
from tests.unit.test_p501_review7_kill import _guarded_executor, _GuardStore, _KwLogSpy
from tests.unit.test_p501_review11_kill import _PREFIX, _TAG, _NotCancelableError
from tests.unit.test_p501_review12_kill import _counts, _CountsSwitch, _request
from tests.unit.test_p501_review13_kill import _engage, _operator_press
from tests.unit.test_p501_review15_kill import _entered, _logged, _NotFoundError
from tests.unit.test_p501_review16_kill import _switch16
from tests.unit.test_p501_review17_kill import _elsewhere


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
_NOT_SENT_AGAIN = "NOT sent again"


def _in_body(note: str, clause: str) -> None:
    """``clause`` appears once, after the lead and before the "(N
    unconfirmed)" count (the entries-only lead says "unconfirmed" too)."""
    assert note.count(clause) == 1, clause
    count = re.search(r" \(\d+ unconfirmed\)", note)
    assert count is not None
    assert note.index(_ENGAGED) < note.index(clause) < count.start()
    assert count.start() < note.index(_CHECK_POSITIONS)


# ─────────────── a broker holding this install's orders by id ───────────────


_OPEN = ("new", "accepted", "partially_filled", "pending_cancel", "held", "done_for_day")
_ENDED = ("filled", "canceled", "expired", "rejected")


class _Orders:
    """A broker holding orders by id (all of this install: client ids
    ``_PREFIX + n``), several at once.

    ``add(oid, symbol, qty, filled, status, n)`` places one. The open-order
    list returns the orders whose status is open; the first ``list_fails``
    lists raise a 503 (event ("list", "open", "failed")). A cancel of an
    open order lands (it ends canceled with what it had filled); a cancel of
    an ended order is refused 422. ``cancel_steps[oid]``: a step for each
    cancel of that order in turn — "fail" (a 500), "timeout"
    (BrokerCallTimeout; the cancel still reaches the broker and lands),
    "circuit" (AlpacaCircuitOpen: the breaker refused it), "missing" (404
    order not found) or "fills" (the order fills in full just before the
    cancel arrives, so it is refused 422). ``read_steps[oid]``: a step for
    each plain read in turn — "fail" (a 503) or (status, filled) (the broker
    moved the order, then answers); past the list a read answers as the
    order is. ``read_delay[oid]``: seconds a plain read waits before it
    answers (a slow broker). ``fail_read_after_refused``: orders whose plain
    read fails (503) when the call right before it on that order was a
    refused cancel. ``fail_reads_from_close[oid] = n``: every plain read of
    that order fails once more than ``n`` closes have been sent.
    ``close_fail[symbol]``: close_position raises a 500 that many times.
    Reads of the kill's own close orders answer filled. ``events``: every
    call on an order or position, in order — ("close", symbol, qty),
    ("close_failed", symbol, qty), ("cancel", oid, how), ("read", oid)."""

    def __init__(self, *, list_fails: int = 0):
        self.orders: dict = {}
        self.events: list[tuple] = []
        self.list_fails = list_fails
        self.cancel_steps: dict = {}
        self.read_steps: dict = {}
        self.read_delay: dict = {}
        self.fail_read_after_refused: set = set()
        self.fail_reads_from_close: dict = {}
        self.close_fail: dict = {}
        self.closes: dict = {}
        self.close_calls: list[tuple[str, int]] = []
        self._cb_open_until = 0.0

    def add(self, oid, symbol, *, qty, filled, status, n):
        self.orders[oid] = SimpleNamespace(
            id=oid, symbol=symbol, client_order_id=f"{_PREFIX}{n}", side="buy",
            status=status, qty=qty, filled_qty=filled,
            filled_avg_price=(50.0 if filled else None), legs=[],
        )

    def _copy(self, oid):
        return SimpleNamespace(**vars(self.orders[oid]))

    async def list_orders(self, *, status="all", limit=100, **_kw):
        if status != "open":
            return []
        if self.list_fails > 0:
            self.list_fails -= 1
            self.events.append(("list", "open", "failed"))
            raise RuntimeError("503 service unavailable")
        self.events.append(("list", "open"))
        return [self._copy(o) for o, v in self.orders.items() if v.status in _OPEN]

    async def cancel_order(self, oid):
        oid = str(oid)
        o = self.orders.get(oid)
        steps = self.cancel_steps.get(oid)
        step = steps.pop(0) if steps else None
        if step == "fail":
            self.events.append(("cancel", oid, "failed"))
            raise RuntimeError("500 internal server error")
        if step == "circuit":
            self.events.append(("cancel", oid, "breaker"))
            raise AlpacaCircuitOpen("Alpaca circuit open; cooling down")
        if step == "missing":
            self.events.append(("cancel", oid, "refused"))
            raise _NotFoundError("404 order not found")
        if step == "fills" and o is not None:
            o.status, o.filled_qty = "filled", o.qty
        if o is None or o.status in _ENDED:
            self.events.append(("cancel", oid, "refused"))
            raise _NotCancelableError("422 order is not cancelable")
        o.status = "canceled"
        if step == "timeout":
            self.events.append(("cancel", oid, "timed_out"))
            raise BrokerCallTimeout("cancel_order timed out")
        self.events.append(("cancel", oid, "landed"))

    async def get_order(self, oid, *, nested=False):
        oid = str(oid)
        if oid in self.closes:
            q = self.closes[oid]
            return SimpleNamespace(id=oid, status="filled", filled_qty=q, qty=q,
                                   filled_avg_price=50.0, legs=[])
        if nested:
            return self._copy(oid)
        prev = next((e for e in reversed(self.events) if len(e) > 1 and e[1] == oid), None)
        self.events.append(("read", oid))
        d = self.read_delay.get(oid)
        if d:
            await asyncio.sleep(d)
        if oid in self.fail_read_after_refused and prev == ("cancel", oid, "refused"):
            raise RuntimeError("503 service unavailable")
        n = self.fail_reads_from_close.get(oid)
        if n is not None and len(self.close_calls) > n:
            raise RuntimeError("503 service unavailable")
        steps = self.read_steps.get(oid)
        step = steps.pop(0) if steps else None
        if step == "fail":
            raise RuntimeError("503 service unavailable")
        if step is not None:
            self.orders[oid].status, self.orders[oid].filled_qty = step
        return self._copy(oid)

    async def close_position(self, symbol, qty=None):
        q = int(qty or 0)
        if self.close_fail.get(symbol, 0) > 0:
            self.close_fail[symbol] -= 1
            self.events.append(("close_failed", symbol, q))
            raise RuntimeError("500 internal server error")
        self.events.append(("close", symbol, q))
        self.close_calls.append((symbol, q))
        cid = f"close-{len(self.close_calls)}"
        self.closes[cid] = q
        return SimpleNamespace(id=cid, filled_avg_price=None)

    async def list_positions(self):
        return []

    def calls(self, since: int = 0) -> list[tuple]:
        """Closes, cancels and plain reads, from event ``since`` on."""
        return [e for e in self.events[since:] if e[0] != "list"]


def _booked(n: int, symbol: str, qty: int = 4):
    """Row ``n`` on ``symbol``, booked (ENTERED) at ``qty``; its entry is
    'ent-<n>'."""
    return _krow(n, symbol, qty=qty, alpaca_order_id=f"ent-{n}")


def _press_switch(broker, rows):
    """A LIVE switch over ``rows`` (no executor: no claims, no stored
    guards, no leg reads)."""
    book = _Book(rows)
    ks = KillSwitch(alpaca=broker, trades_repo=book, mode="LIVE", executor=None)  # type: ignore[arg-type]
    ks._verify_delay_s = 0.0
    return book, ks


# ─────────────── (1) RK18-1 / C18-1: rows held back because the guards cannot be read ───────────────


class _GuardReads(_GuardStore):
    """engine_state double: the reads of the guard key numbered in
    ``fail_reads`` (1-based) fail; the store holds no guard."""

    def __init__(self, *, fail_reads):
        super().__init__({}, fails=0)
        self.fail_reads = set(fail_reads)

    async def get(self, key):
        if key == "executor_guards:LIVE":
            self.guard_reads += 1
            if self.guard_reads in self.fail_reads:
                raise RuntimeError("database is locked")
        return self.data.get(key)


class _CloseFailsOnce(_Broker):
    """review 6's broker whose first close of each symbol raises a 500."""

    def __init__(self):
        super().__init__()
        self.failed: set[str] = set()

    async def close_position(self, symbol, qty=None):
        if symbol not in self.failed:
            self.failed.add(symbol)
            raise RuntimeError("500 internal server error")
        return await super().close_position(symbol, qty)


def _guards_unread(case: str):
    """Rows 7 (AAA) and 8 (BBB) booked at 4 (no entry id), the real
    PaperExecutor keeping its close guards in the store; no guard is stored
    for either row, so no close was ever sent for them. ``case``:
    "one_row" / "two_rows" — every guard read of the press fails but the
    last one (the kill's own untracked-order check); "never_readable" —
    every guard read fails; "at_the_verify_retry" — row 7 only: its guard
    reads fine at its turn, its close is refused (500), and every guard read
    from then on raises."""
    rows = [_krow(7, "AAA", qty=4), _krow(8, "BBB", qty=4)]
    if case == "one_row":
        rows, es = rows[:1], _GuardReads(fail_reads=(1, 2))
    elif case == "two_rows":
        es = _GuardReads(fail_reads=(1, 2, 3))
    elif case == "never_readable":
        es = _GuardStore(None, fails=None)
    else:
        rows, es = rows[:1], _GuardStore({}, fails=0)
    book = _Book(rows)
    broker = _CloseFailsOnce() if case == "at_the_verify_retry" else _Broker()
    ex = _guarded_executor(broker, book, es)
    if case == "at_the_verify_retry":
        real = ex.hydrate_guards

        async def _hydrate():
            if broker.failed:
                raise RuntimeError("database is locked")
            await real()

        ex.hydrate_guards = _hydrate
    return broker, _kill(broker, book, ex)


_GUARDS_UNREAD_1 = (
    "; no close was sent for a trade because the saved record of closes "
    "already sent could not be read (its position may still be open)"
)
_GUARDS_UNREAD_2 = (
    "; no close was sent for 2 trades because the saved record of closes "
    "already sent could not be read (their positions may still be open)"
)

# case -> (trades held back, the lead, the clause, the event logged per row)
_GUARDS_UNREAD_CASES = {
    "one_row": (1, _PLAIN_LEAD, _GUARDS_UNREAD_1, ["kill.close_not_sent_guards_unread"]),
    "two_rows": (2, _PLAIN_LEAD, _GUARDS_UNREAD_2, ["kill.close_not_sent_guards_unread"] * 2),
    "never_readable": (2, _GUARDS_LEAD, _GUARDS_UNREAD_2, ["kill.close_not_sent_guards_unread"] * 2),
    "at_the_verify_retry": (
        1, _GUARDS_LEAD, _GUARDS_UNREAD_1, ["kill.close_retry_not_sent_guards_unread"],
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_GUARDS_UNREAD_CASES))
async def test_a_row_held_back_because_the_guards_cannot_be_read_is_not_a_close_in_flight(kill_log, case):
    """RK18-1 / C18-1 — the executor's stored close guards cannot be read {for row 7, then the last read succeeds; for rows 7 and 8, then the last read succeeds; ever; at the verify retry of row 7, whose first close was refused}, so the kill sends no close for {row 7; rows 7 and 8; rows 7 and 8; row 7 (nothing went out)}: no close exists for it. It is counted as not sent because the guards could not be read — closes_not_sent_guards_unread {1; 2; 2; 1}, still in closes_in_flight_not_resent — and NOT as a close in flight: closes_in_flight_held_back 0. NOT complete; the note has {the plain lead; the plain lead; the guards-unread lead; the guards-unread lead} and exactly {"; no close was sent for a trade because the saved record of closes already sent could not be read (its position may still be open)"; "; no close was sent for 2 trades because ... (their positions may still be open)"; the plural; the singular}, once, before the unconfirmed count, and never "NOT sent again" or "may still land"; kill.{close_not_sent_guards_unread; close_retry_not_sent_guards_unread} is logged per row and kill.close_already_in_flight_not_resent / kill.close_retry_guarded_not_resent never. Before: each such row counted in closes_in_flight_held_back and the note said "a close already in flight for a trade was NOT sent again (it may still land)" (or "closes already in flight for 2 trades ...") for positions no close had been sent for."""
    n, lead, clause, logged = _GUARDS_UNREAD_CASES[case]
    broker, ks = _guards_unread(case)
    body, counts, _a = await _operator_press(ks)
    assert broker.close_calls == []
    note = body["note"] or ""
    assert _NOT_SENT_AGAIN not in note
    assert "may still land" not in note
    assert counts["closes_in_flight_held_back"] == 0
    assert counts["closes_in_flight_not_resent"] == n
    assert counts["closes_not_sent_guards_unread"] == n
    assert body["complete"] is False
    assert note.startswith(_ENGAGED + lead)
    _in_body(note, clause)
    assert [e for e in kill_log.events if "not_sent_guards_unread" in e] == logged
    assert "kill.close_already_in_flight_not_resent" not in kill_log.events
    assert "kill.close_retry_guarded_not_resent" not in kill_log.events


# ─────────────── (2) RK18-2: the verify retries a failed close before any report-only read ───────────────


def _failed_close_and_reads(**delays):
    """Rows 7 (AAA) and 8 (BBB) booked at 4; their entries 'ent-7' and
    'ent-8' filled 4 of 4 long ago (ended, not listed: read only to
    report). The first close of AAA is refused (500: its stop and target
    are gone by then). 'orph-9' is this install's unfilled entry on CCC
    with no open trade: the sweep's cancel of it times out (it reaches the
    broker and ends it canceled, nothing filled)."""
    broker = _Orders()
    broker.add("ent-7", "AAA", qty=4, filled=4, status="filled", n=7)
    broker.add("ent-8", "BBB", qty=4, filled=4, status="filled", n=8)
    broker.add("orph-9", "CCC", qty=5, filled=0, status="new", n=9)
    broker.cancel_steps["orph-9"] = ["timeout"]
    broker.close_fail["AAA"] = 1
    broker.read_delay.update(delays)
    _book, ks = _press_switch(broker, [_booked(7, "AAA"), _booked(8, "BBB")])
    return broker, ks


@pytest.mark.asyncio
@pytest.mark.parametrize("broker_speed", ["fast", "slow_reads"])
async def test_a_failed_close_is_retried_before_any_report_only_read(kill_log, broker_speed):
    """RK18-2 — the first close of AAA is refused (500) and its position has no stop; close BBB fills; the sweep's cancel of 'orph-9' times out. The verify loop re-sends close_position(AAA, 4) — it fills — BEFORE any report-only read {fast broker; every read of 'ent-7', 'ent-8' and 'orph-9' takes 0.3 s}: close_failed AAA, close BBB, cancel orph-9 (timed out), close AAA, and only then read ent-7, read ent-8 (both filled 4 of 4: nothing past the closes), read orph-9 (canceled, nothing filled: nothing to report). retries 1, cancel_timeouts 1, unverified 0, complete, no note. Before: the report-only reads ran before the verify loop, so the retry close of the naked position waited behind reads that only report — close_failed AAA, close BBB, cancel orph-9, read ent-7, read ent-8, read orph-9, then close AAA (0.9 s later on the slow broker)."""
    delays = {"ent-7": 0.3, "ent-8": 0.3, "orph-9": 0.3} if broker_speed == "slow_reads" else {}
    broker, ks = _failed_close_and_reads(**delays)
    body, counts, _a = await _operator_press(ks)
    assert broker.calls() == [
        ("close_failed", "AAA", 4),
        ("close", "BBB", 4),
        ("cancel", "orph-9", "timed_out"),
        ("close", "AAA", 4),
        ("read", "ent-7"),
        ("read", "ent-8"),
        ("read", "orph-9"),
    ]
    assert counts["retries"] == 1
    assert counts["cancel_timeouts"] == 1
    assert counts["residual_entries_unread"] == 0
    assert counts["residual_entries_uncancelled"] == 0
    assert counts["entry_fills_unread"] == 0
    assert counts["unverified"] == 0
    assert body["complete"] is True
    assert body["note"] is None


# ─────────────── (3) RK18-3: no read before a cancel (the open-order list unreadable) ───────────────


@pytest.mark.asyncio
async def test_with_the_open_orders_unreadable_every_cancel_goes_out_before_any_read(kill_log, monkeypatch):
    """RK18-3 — the open-order list fails at the start of the press (503), so every booked entry is flagged as possibly still working. Rows 7 (AAA) and 8 (BBB) are booked at 4 and their entries 'ent-7' and 'ent-8' filled 4 of 4 long ago; each read of them takes 0.6 s (a slow broker; flatten budget 0.5 s, residual grace 0.5 s). 'orph-9' is this install's unfilled entry on CCC with no open trade. NO read comes before a cancel: close AAA, close BBB, then each flagged entry is cancelled by its own id (refused 422: already ended), the sweep re-lists the open orders within the grace and cancels 'orph-9' (it lands: the broker shows it canceled), and only then are 'ent-7' and 'ent-8' read (ended, filled 4: nothing past the closes, nothing tracked). The report-only read of 'orph-9' falls past the grace, so it is counted unread (residual_entries_unread 1, its cancel not confirmed) — never uncancelled: open_orders_unread 0, residual_entries_canceled 1, residual_entries_uncancelled 0, pending_entries_rest_working 0, entry_fills_unread 0. Before: each flagged entry was read (0.6 s each) before it was cancelled, the reads used up the grace, the sweep never re-listed the open orders, and 'orph-9' was never cancelled — it stayed working and could fill after the kill (open_orders_unread 1).

    P.103 (K2) — updated: the open-order list is read again right after the
    closes, BEFORE the post-close cancels. 'ent-7' and 'ent-8' ended long
    ago, so they are not in it and get no cancel (round 20 cancelled each
    blind, refused 422); the sweep cancels 'orph-9' and the entries are
    read as before. The counts are unchanged."""
    monkeypatch.setattr(ks_mod, "KILL_FLATTEN_BUDGET_S", 0.5)
    monkeypatch.setattr(ks_mod, "KILL_RESIDUAL_GRACE_S", 0.5)
    broker = _Orders(list_fails=1)
    broker.add("ent-7", "AAA", qty=4, filled=4, status="filled", n=7)
    broker.add("ent-8", "BBB", qty=4, filled=4, status="filled", n=8)
    broker.add("orph-9", "CCC", qty=5, filled=0, status="new", n=9)
    broker.read_delay.update({"ent-7": 0.6, "ent-8": 0.6})
    _book, ks = _press_switch(broker, [_booked(7, "AAA"), _booked(8, "BBB")])
    body, counts, _a = await _operator_press(ks)
    # P.103 (K2) — the list is read again before the post-close cancels:
    # 'ent-7' and 'ent-8' are not open in it, so neither gets a cancel.
    assert broker.calls() == [
        ("close", "AAA", 4), ("close", "BBB", 4),
        ("cancel", "orph-9", "landed"),
        ("read", "ent-7"), ("read", "ent-8"),
    ]
    assert broker.orders["orph-9"].status == "canceled"
    assert counts["open_orders_unread"] == 0
    assert counts["residual_entries_canceled"] == 1
    assert counts["residual_entries_uncancelled"] == 0
    assert counts["residual_entries_unread"] == 1
    assert counts["pending_entries_rest_working"] == 0
    assert counts["entry_fills_unread"] == 0
    assert ks._entry_rest_working == {}
    assert counts["unverified"] == 1
    assert body["complete"] is False


# ─────────────── (4) RK18-4: a re-press re-sends a failed close before cancelling a working entry ───────────────


def _working_entry_and_failed_close():
    """Row 7 (AAA) booked at 4, its entry 'ent-7' filled 4 of 4 long ago
    (read only to report); every close of AAA in press 1 is refused (the
    first and both verify retries). Row 8 (BBB) booked at 4, its entry
    'ent-8' partially_filled 4 of 10 and listed: both cancels of it in
    press 1 fail (the symbol's, before the close, and the one by its id
    after the closes), and its read shows it still working."""
    broker = _Orders()
    broker.add("ent-7", "AAA", qty=4, filled=4, status="filled", n=7)
    broker.add("ent-8", "BBB", qty=10, filled=4, status="partially_filled", n=8)
    broker.cancel_steps["ent-8"] = ["fail", "fail"]
    broker.close_fail["AAA"] = 3
    _book, ks = _press_switch(broker, [_booked(7, "AAA"), _booked(8, "BBB")])
    return broker, ks


@pytest.mark.asyncio
@pytest.mark.parametrize("broker_speed", ["fast", "slow_reads"])
async def test_a_re_press_re_sends_a_failed_close_before_cancelling_an_entry_left_working(kill_log, monkeypatch, broker_speed):
    """RK18-4 — press 1 leaves row 7's close failed (3 attempts; its stop and target are gone) and row 8's entry 'ent-8' tracked as still working (pending_entries_rest_working 1). The operator re-presses {fast broker; flatten budget 0.2 s and every read of 'ent-8' takes 0.6 s}: close_position(AAA, 4) is re-sent FIRST (it fills); only then is 'ent-8' cancelled by its id (it lands) and read (canceled with its 4 filled: nothing past the close, no longer tracked); 'ent-7' is read to report. not_attempted 0, pending_entries_rest_working 0, unverified 0, complete, no note. Before: the re-press re-checked the entries an earlier press left working BEFORE its closes — cancel ent-8, read ent-8, then close AAA; on the slow broker that read used up the budget, no row was reached (not_attempted 2) and AAA, with no stop, got no close at all."""
    broker, ks = _working_entry_and_failed_close()
    first = await _engage(ks)
    assert [e for e in broker.calls() if e[1] == "AAA"] == [("close_failed", "AAA", 4)] * 3
    assert first["pending_entries_rest_working"] == 1
    assert list(ks._entry_rest_working) == ["id:8"]
    if broker_speed == "slow_reads":
        monkeypatch.setattr(ks_mod, "KILL_FLATTEN_BUDGET_S", 0.2)
        broker.read_delay["ent-8"] = 0.6
    mark = len(broker.events)
    body, counts, _a = await _operator_press(ks)
    assert counts["retry"] is True
    assert broker.calls(mark) == [
        ("close", "AAA", 4),
        ("cancel", "ent-8", "landed"),
        ("read", "ent-7"),
        ("read", "ent-8"),
    ]
    assert counts["not_attempted"] == 0
    assert counts["pending_entries_rest_working"] == 0
    assert ks._entry_rest_working == {}
    assert counts["unverified"] == 0
    assert body["complete"] is True
    assert body["note"] is None


# ─────────────── (5) RK18-5: a cancel refused because the entry just filled ───────────────


_REST_FILLED_6 = (
    "; 6 shares that an entry order filled beyond what was closed for its "
    "trade were not closed by the kill"
)
_REST_CLAUSE = (
    "; part of an entry order may still be working at the broker and could "
    "fill (check the open orders at your broker)"
)


@pytest.mark.asyncio
async def test_a_cancel_refused_because_the_entry_just_filled_is_settled_by_the_read_after_it(kill_log):
    """RK18-5 — row 7 (AAA) booked at 4; its entry 'ent-7' is partially_filled 4 of 10 and listed. The symbol's cancel of it fails (500) and close_position(AAA, 4) fills. After the closes 'ent-7' is cancelled by its id, but it has just filled all 10, so the broker refuses the cancel (422). The entry's last word is the read AFTER that cancel — filled, 10: the 6 shares past the close are reported, never sold — pending_entries_rest_filled 1, pending_entries_rest_filled_shares 6, pending_entries_rest_working 0, unverified 1, unverified_entries_only 0, NOT complete; the note has the plain lead and "; 6 shares that an entry order filled beyond what was closed for its trade were not closed by the kill", and not the rest-working clause; kill.entry_rest_filled_after_close logs filled 10, close_covered 4, filled_since 6. Before: the entry was read BEFORE its cancel (working, 4 filled) and settled on that stale read when the cancel was refused: tracked as still working (pending_entries_rest_working 1), shares 0, and the note led with 'not every entry order of this install was confirmed ended (no position close is unconfirmed)' and sent the operator to open orders while 6 shares no trade holds sat in the account."""
    broker = _Orders()
    broker.add("ent-7", "AAA", qty=10, filled=4, status="partially_filled", n=7)
    broker.cancel_steps["ent-7"] = ["fail", "fills"]
    _book, ks = _press_switch(broker, [_booked(7, "AAA")])
    body, counts, _a = await _operator_press(ks)
    note = body["note"] or ""
    assert note.startswith(_ENGAGED + _PLAIN_LEAD)
    assert _ENTRIES_ONLY_LEAD not in note
    _in_body(note, _REST_FILLED_6)
    assert _REST_CLAUSE not in note
    assert counts["pending_entries_rest_working"] == 0
    assert counts["pending_entries_rest_filled"] == 1
    assert counts["pending_entries_rest_filled_shares"] == 6
    assert counts["unverified"] == 1
    assert counts["unverified_entries_only"] == 0
    assert body["complete"] is False
    assert broker.calls() == [
        ("cancel", "ent-7", "failed"),
        ("close", "AAA", 4),
        ("cancel", "ent-7", "refused"),
        ("read", "ent-7"),
    ]
    assert broker.close_calls == [("AAA", 4)]
    logged = _logged(kill_log, "kill.entry_rest_filled_after_close")
    assert [(kw["order"], kw["filled"], kw["close_covered"], kw["filled_since"]) for kw in logged] == [
        ("ent-7", 10, 4, 6),
    ]


# ─────────────── (6) RK18-6 / C18-2: a residual order last seen working with fills ───────────────


_PARTIAL_1 = (
    "; a partly filled entry order of this install with no open trade may "
    "still be working: its rest may still fill, and what it filled is held by "
    "no trade (check your broker's positions and open orders)"
)
_PARTIAL_2 = (
    "; 2 partly filled entry orders of this install with no open trade may "
    "still be working: their rest may still fill, and what they filled is "
    "held by no trade (check your broker's positions and open orders)"
)
_UNOWNED_CLAUSE = (
    "; an entry order of this install filled before the kill could cancel it "
    "and has no open trade, so the kill did not close it (check your broker's "
    "positions)"
)


def _residual(steps):
    """Row 7 (AAA) booked at 4, its entry 'ent-7' filled 4 of 4 (read only
    to report). 'orph-9', this install's unfilled entry on CCC (5 ordered)
    with no open trade, is listed 'new': the sweep's cancel of it is
    accepted, and its polled reads after that take ``steps``."""
    broker = _Orders()
    broker.add("ent-7", "AAA", qty=4, filled=4, status="filled", n=7)
    broker.add("orph-9", "CCC", qty=5, filled=0, status="new", n=9)
    broker.read_steps["orph-9"] = list(steps)
    _book, ks = _press_switch(broker, [_booked(7, "AAA")])
    return broker, ks


@pytest.mark.asyncio
async def test_a_residual_order_last_seen_working_with_fills_whose_next_read_fails_may_still_be_working(kill_log):
    """RK18-6 / C18-2 — the sweep's cancel of 'orph-9' is accepted; its polled read shows it still pending_cancel with 2 of 5 filled, and the next read fails (503). The last good read showed it working, so its rest may still fill: residual_entries_partially_filled 1, residual_entries_filled_unowned 0, residual_entries_unread 0, unverified 1, not entries-only, NOT complete; the note has "; a partly filled entry order of this install with no open trade may still be working: its rest may still fill, and what it filled is held by no trade (check your broker's positions and open orders)" and not the filled-before-the-kill-could-cancel-it clause; kill.residual_entry_read logs how 'accepted', state 'unknown', verdict 'partial', filled 2, and kill.residual_entry_filled_unowned is never logged. Before: 'unknown' with fills was taken as 'filled' — "an entry order of this install filled before the kill could cancel it ... (check your broker's positions)" — with no word that the order could still fill (the same broker with three good pending_cancel reads was reported as partly filled)."""
    broker, ks = _residual([("pending_cancel", 2), "fail"])
    body, counts, _a = await _operator_press(ks)
    assert [e for e in broker.calls() if e[1] == "orph-9"] == [
        ("cancel", "orph-9", "landed"), ("read", "orph-9"), ("read", "orph-9"),
    ]
    note = body["note"] or ""
    assert _UNOWNED_CLAUSE not in note
    assert counts["residual_entries_filled_unowned"] == 0
    assert counts["residual_entries_partially_filled"] == 1
    assert counts["residual_entries_unread"] == 0
    assert counts["unverified"] == 1
    assert counts["unverified_entries_only"] == 0
    assert body["complete"] is False
    assert note.startswith(_ENGAGED + _PLAIN_LEAD)
    _in_body(note, _PARTIAL_1)
    read = _logged(kill_log, "kill.residual_entry_read")
    assert [(kw["order"], kw["how"], kw["state"], kw["verdict"], kw["filled_qty"]) for kw in read] == [
        ("orph-9", "accepted", "unknown", "partial", 2),
    ]
    assert _logged(kill_log, "kill.residual_entry_filled_unowned") == []


@pytest.mark.asyncio
async def test_a_residual_order_read_ended_with_fills_is_still_filled_unowned(kill_log):
    """RK18-6 control — as above, but the polled read shows 'orph-9' canceled with 2 filled (ended): a position no trade holds, nothing still working — residual_entries_filled_unowned 1, residual_entries_partially_filled 0, the filled-before-the-kill-could-cancel-it clause, kill.residual_entry_read verdict 'filled'. (Round 18 counted the same.)"""
    _broker, ks = _residual([("canceled", 2)])
    body, counts, _a = await _operator_press(ks)
    assert counts["residual_entries_filled_unowned"] == 1
    assert counts["residual_entries_partially_filled"] == 0
    assert body["complete"] is False
    _in_body(body["note"] or "", _UNOWNED_CLAUSE)
    read = _logged(kill_log, "kill.residual_entry_read")
    assert [(kw["state"], kw["verdict"]) for kw in read] == [("ended", "filled")]


# ─────────────── (7) R18-PKA-1: an entry this press read ended is not read again ───────────────


def _unsettled_pending_entry():
    """Row 7 PENDING_FILL on AAA (10 ordered); its entry 'ent-7' is
    partially_filled 4 of 10 and listed. Press 1: every cancel of it fails,
    the settle reads it still working (4 filled), every close of AAA is
    refused (the first and both verify retries), and the read of it after
    the closes fails: it is tracked as still working and marked unread."""
    broker = _Orders()
    broker.add("ent-7", "AAA", qty=10, filled=4, status="partially_filled", n=7)
    broker.cancel_steps["ent-7"] = ["fail"] * 10
    broker.read_steps["ent-7"] = [None, None, "fail"]
    broker.close_fail["AAA"] = 3
    row = _krow(7, "AAA", qty=10, sm_state="PENDING_FILL", alpaca_order_id="ent-7")
    _book, ks = _press_switch(broker, [row])
    return broker, ks


@pytest.mark.asyncio
async def test_an_entry_this_press_read_ended_is_not_read_again_or_marked_unread(kill_log):
    """R18-PKA-1 — press 1 leaves row 7 (PENDING_FILL) unclosed and its entry 'ent-7' both tracked as working and unread (counted once, through the rest). Between the presses the entry expires with 4 filled. The broker then fails a read that comes right after a refused cancel of 'ent-7', and every read of it once a close has gone out. On the re-press the row's own settle reads 'ent-7' expired with 4 filled — that is this press's word on it: close_position(AAA, 4) is sent (it fills) and the entry is NOT read again: one plain read of it in the whole re-press, before the close, and no cancel. entry_fills_unread 0, nothing marked unread or tracked, unverified 0, complete, no note. Before: the re-press re-checked it first (cancel refused 422, then a read that failed), and after the close read it again (report-only) because it was still marked unread; that read failed and the entry was reported as unread (entry_fills_unread 1, NOT complete) although the settle had read it ended."""
    broker, ks = _unsettled_pending_entry()
    first = await _engage(ks)
    assert [e for e in broker.calls() if e[0] in ("close", "close_failed")] == [("close_failed", "AAA", 4)] * 3
    assert first["pending_entries_rest_working"] == 1
    assert list(ks._entry_rest_working) == ["id:7"]
    assert list(ks._entry_unread) == ["id:7"]
    o = broker.orders["ent-7"]
    o.status, o.filled_qty = "expired", 4
    broker.read_steps["ent-7"] = []
    broker.cancel_steps["ent-7"] = []
    broker.fail_read_after_refused.add("ent-7")
    broker.fail_reads_from_close["ent-7"] = len(broker.close_calls)
    mark = len(broker.events)
    body, counts, _a = await _operator_press(ks)
    assert counts["entry_fills_unread"] == 0
    assert ks._entry_unread == {}
    assert broker.calls(mark) == [("read", "ent-7"), ("close", "AAA", 4)]
    assert ks._entry_rest_working == {}
    assert counts["pending_entries_rest_working"] == 0
    assert counts["unverified"] == 0
    assert body["complete"] is True
    assert body["note"] is None


# ─────────────── (8) R18-KILL-FOLLOW-BREAKER-UNCOUNTED: a post-close cancel the breaker refused ───────────────


_BREAKER_1 = (
    "; an entry order may not have been cancelled while the broker's circuit "
    "breaker was refusing calls, so it may still fill (check the open orders "
    "at your broker)"
)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["closed_elsewhere", "guard_finished"])
async def test_a_post_close_cancel_the_breaker_refused_is_counted(kill_log, path):
    """R18-KILL-FOLLOW-BREAKER-UNCOUNTED — row 7 booked at 4; its entry 'ent-7' is listed partially_filled 4 of 10. At its turn the row is {found CLOSED by another path; 'finished' by the executor's guarded close}, so no close is sent. After the closes 'ent-7' is cancelled by its id and the broker's circuit breaker refuses the cancel; its read then shows it still working, so it stays tracked as possibly working — and the refused cancel is counted: pending_entries_breaker_refused 1 (with pending_entries_rest_working 1), and the note has "; an entry order may not have been cancelled while the broker's circuit breaker was refusing calls, so it may still fill (check the open orders at your broker)" before the rest clause, once each. Before: the post-close cancel's breaker refusal was never counted (pending_entries_breaker_refused 0) and the note had only the rest clause (the start-of-press re-check counted the same refusal)."""
    _book, broker, ks = _elsewhere(path, cancels=("circuit",))
    body, counts, _a = await _operator_press(ks)
    assert broker.close_calls == []
    note = body["note"] or ""
    _in_body(note, _BREAKER_1)
    _in_body(note, _REST_CLAUSE)
    assert note.index(_BREAKER_1) < note.index(_REST_CLAUSE)
    assert counts["pending_entries_breaker_refused"] == 1
    assert counts["pending_entries_rest_working"] == 1
    assert broker.entry_calls() == [("cancel", "ent-7", "breaker"), ("read", "ent-7", False)]
    assert body["complete"] is False


@pytest.mark.asyncio
async def test_a_post_close_cancel_the_breaker_refused_for_an_entry_read_ended_is_not_counted(kill_log):
    """R18-KILL-FOLLOW-BREAKER-UNCOUNTED control — as above (closed elsewhere), but by the read after the refused cancel 'ent-7' has ended (canceled with its 4 filled): nothing is still working, so the refusal is not counted — pending_entries_breaker_refused 0, pending_entries_rest_working 0, no breaker clause, unverified 0, complete. (Round 18 counted the same.)"""
    _book, _broker, ks = _elsewhere("closed_elsewhere", cancels=("circuit",), reads=(("canceled", 4),))
    body, counts, _a = await _operator_press(ks)
    assert counts["pending_entries_breaker_refused"] == 0
    assert counts["pending_entries_rest_working"] == 0
    assert counts["unverified"] == 0
    assert body["complete"] is True
    assert body["note"] is None


# ─────────────── (9) PKB-1: entries tracked working whose latest read failed ───────────────


_REST_UNREAD_1 = (
    "; part of an entry order may still be working at the broker and could "
    "fill, and it could not be read, so shares it filled past what was closed "
    "are unknown (check your broker's positions and open orders)"
)
_REST_WORKING_2 = (
    "; parts of 2 entry orders may still be working at the broker and could "
    "fill (check the open orders at your broker)"
)
_ONE_OF_THEM_UNREAD = (
    "; one of them could not be read, so shares it filled past what was "
    "closed are unknown (check your broker's positions)"
)


@pytest.mark.asyncio
async def test_an_entry_tracked_working_whose_read_failed_says_its_fills_are_unknown(kill_log):
    """PKB-1 — row 7 booked at 4; its entry 'ent-7' is listed partially_filled 4 of 10; the symbol's cancel of it fails and close_position(AAA, 4) fills. After the closes its cancel by id lands but leaves it pending_cancel, the polled read shows it still working, and the next read fails: it is tracked as possibly working AND its latest read failed — pending_entries_rest_working 1, pending_entries_rest_working_unread 1 (entry_fills_unread 0: counted once, through the rest). The note says both, in one clause: "; part of an entry order may still be working at the broker and could fill, and it could not be read, so shares it filled past what was closed are unknown (check your broker's positions and open orders)", and not the plain rest clause. Before: the note had only "; part of an entry order may still be working at the broker and could fill (check the open orders at your broker)" — nothing sent the operator to positions for the shares it may have filled past the close."""
    _book, broker, ks = _switch16(_entered(4), cancels=("fail", "pending"), after_close=(None, "fail"))
    body, counts, _a = await _operator_press(ks)
    assert broker.close_calls == [("AAA", 4)]
    note = body["note"] or ""
    assert note.startswith(_ENGAGED + _PLAIN_LEAD)
    _in_body(note, _REST_UNREAD_1)
    assert _REST_CLAUSE not in note
    assert counts["pending_entries_rest_working"] == 1
    assert counts["pending_entries_rest_working_unread"] == 1
    assert counts["entry_fills_unread"] == 0
    assert counts["unverified"] == 1
    assert body["complete"] is False


@pytest.mark.asyncio
async def test_two_entries_tracked_working_with_one_unread_name_the_unread_one(kill_log):
    """PKB-1 — rows 7 (AAA) and 8 (BBB) booked at 4; their entries 'ent-7' and 'ent-8' are listed partially_filled 4 of 10, and every cancel of them fails. Both closes fill. After the closes 'ent-7' reads still working and the read of 'ent-8' fails: both are tracked as possibly working, one of them unread — pending_entries_rest_working 2, pending_entries_rest_working_unread 1, entry_fills_unread 0. The note says "; parts of 2 entry orders may still be working at the broker and could fill (check the open orders at your broker); one of them could not be read, so shares it filled past what was closed are unknown (check your broker's positions)", once. Before: only the first half — nothing said that what one of them filled is unknown."""
    broker = _Orders()
    broker.add("ent-7", "AAA", qty=10, filled=4, status="partially_filled", n=7)
    broker.add("ent-8", "BBB", qty=10, filled=4, status="partially_filled", n=8)
    broker.cancel_steps.update({"ent-7": ["fail"] * 3, "ent-8": ["fail"] * 3})
    broker.read_steps["ent-8"] = ["fail"]
    _book, ks = _press_switch(broker, [_booked(7, "AAA"), _booked(8, "BBB")])
    body, counts, _a = await _operator_press(ks)
    assert broker.close_calls == [("AAA", 4), ("BBB", 4)]
    note = body["note"] or ""
    assert note.startswith(_ENGAGED + _PLAIN_LEAD)
    _in_body(note, _REST_WORKING_2 + _ONE_OF_THEM_UNREAD)
    assert counts["pending_entries_rest_working"] == 2
    assert counts["pending_entries_rest_working_unread"] == 1
    assert counts["entry_fills_unread"] == 0
    assert body["complete"] is False


async def _note19(**extra) -> str:
    counts = _counts(**{
        "pending_entries_breaker_refused": 0, "pending_entries_unverified": 0, **extra,
    })
    body = await kill_endpoint(_request(kill_switch=_CountsSwitch(counts)))
    assert body["complete"] is False
    return body["note"] or ""


# (tracked working, of them unread) -> the rest clause
_REST_UNREAD_FORMS = {
    "one_working_unread": ((1, 1), _REST_UNREAD_1),
    "two_working_one_unread": ((2, 1), _REST_WORKING_2 + _ONE_OF_THEM_UNREAD),
    "three_working_two_unread": (
        (3, 2),
        "; parts of 3 entry orders may still be working at the broker and could "
        "fill (check the open orders at your broker); 2 of them could not be "
        "read, so shares they filled past what was closed are unknown (check "
        "your broker's positions)",
    ),
    "unread_above_working_is_capped": ((1, 3), _REST_UNREAD_1),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_REST_UNREAD_FORMS))
async def test_the_kill_note_says_which_working_entries_could_not_be_read(case):
    """control.py (PKB-1) — pending_entries_rest_working / pending_entries_rest_working_unread {1/1: "; part of an entry order may still be working at the broker and could fill, and it could not be read, so shares it filled past what was closed are unknown (check your broker's positions and open orders)"; 2/1: "; parts of 2 entry orders may still be working ... (check the open orders at your broker); one of them could not be read, so shares it filled past what was closed are unknown (check your broker's positions)"; 3/2: "...; 2 of them could not be read, so shares they filled past what was closed are unknown (check your broker's positions)"; 1/3 (more unread than working): the 1/1 form} — the whole clause once, after the lead and before the unconfirmed count, and the plain singular rest clause never alongside the 1/1 form. Before: the unread count was not read, and the note had only the rest-working half."""
    (w, u), clause = _REST_UNREAD_FORMS[case]
    note = await _note19(
        pending_entries_rest_working=w, pending_entries_rest_working_unread=u, unverified=w,
    )
    _in_body(note, clause)
    if w == 1:
        assert _REST_CLAUSE not in note


@pytest.mark.asyncio
@pytest.mark.parametrize("w", [1, 2])
async def test_the_rest_clause_without_an_unread_entry_is_unchanged(w):
    """control.py control — pending_entries_rest_working {1; 2} with pending_entries_rest_working_unread 0: {"; part of an entry order may still be working at the broker and could fill (check the open orders at your broker)"; "; parts of 2 entry orders may still be working ... (check the open orders at your broker)"}, once, and nothing about a read that failed. (Round 18 wrote the same.)"""
    note = await _note19(
        pending_entries_rest_working=w, pending_entries_rest_working_unread=0, unverified=w,
    )
    _in_body(note, _REST_CLAUSE if w == 1 else _REST_WORKING_2)
    assert "could not be read" not in note


# ─────────────── (10) PKB-2 / PKB-3: the residual refusal text; 'may still be working' ───────────────


# how the broker refuses the sweep's cancel of 'orph-9' -> (its cancel step,
# what the read after it shows, the refusal text, the logged verdict)
_REFUSALS = {
    "filled_422": ("fills", None, "422 order is not cancelable", "filled"),
    "missing_404": ("missing", ("canceled", 0), "404 order not found", None),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_REFUSALS))
async def test_the_brokers_refusal_of_a_residual_cancel_is_logged(kill_log, case):
    """PKB-2 — row 7 settles cleanly. The sweep's cancel of 'orph-9' (this install's entry on CCC with no open trade) is refused {422: it filled all 5 just before the cancel; 404: the broker has no such order}. The broker's own refusal text is kept in the log: kill.residual_cancel_refused logs the order and err {"422 order is not cancelable"; "404 order not found"}, once, before the read of 'orph-9' (kill.residual_entry_read how 'refused'; verdict {'filled': a position no trade holds; none: it ended with nothing filled}). Before: nothing logged the refusal (round 18 only queued the read), so the broker's message was lost."""
    step, read, err, verdict = _REFUSALS[case]
    broker = _Orders()
    broker.add("ent-7", "AAA", qty=4, filled=4, status="filled", n=7)
    broker.add("orph-9", "CCC", qty=5, filled=0, status="new", n=9)
    broker.cancel_steps["orph-9"] = [step]
    if read is not None:
        broker.read_steps["orph-9"] = [read]
    _book, ks = _press_switch(broker, [_booked(7, "AAA")])
    _body, counts, _a = await _operator_press(ks)
    refused = _logged(kill_log, "kill.residual_cancel_refused")
    assert [(kw["order"], kw["err"]) for kw in refused] == [("orph-9", err)]
    assert [e for e in broker.calls() if e[1] == "orph-9"] == [
        ("cancel", "orph-9", "refused"), ("read", "orph-9"),
    ]
    read_log = _logged(kill_log, "kill.residual_entry_read")
    if verdict is None:
        assert read_log == []
        assert counts["unverified"] == 0
    else:
        assert [(kw["order"], kw["how"], kw["verdict"]) for kw in read_log] == [
            ("orph-9", "refused", verdict),
        ]
        events = kill_log.events
        assert events.index("kill.residual_cancel_refused") < events.index("kill.residual_entry_read")
        assert counts["residual_entries_filled_unowned"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("n", [1, 2])
async def test_the_partly_filled_residual_clause_says_it_may_still_be_working(n):
    """PKB-3 — residual_entries_partially_filled {1; 2}: {"; a partly filled entry order of this install with no open trade may still be working: its rest may still fill, and what it filled is held by no trade (check your broker's positions and open orders)"; "; 2 partly filled entry orders of this install with no open trade may still be working: their rest may still fill, and what they filled is held by no trade (check your broker's positions and open orders)"}, once, and never "left working" (the kill sent a cancel that did not end the order, or last read it working before a read failed). Before: "... was left working: ..." / "... were left working: ...", which read as if no cancel had been sent."""
    note = await _note19(residual_entries_partially_filled=n, unverified=n)
    _in_body(note, _PARTIAL_1 if n == 1 else _PARTIAL_2)
    assert "left working" not in note


# ─────────────── (11) C18-8: the legs-unreadable skip is not 'a closed trade' ───────────────


_NOT_CLOSED_UNREAD_NOTE = (
    "the entry order of a trade the kill did not close could not be read, so "
    "what it filled is unknown"
)
_CLOSED_UNREAD_NOTE = (
    "the entry order of a closed trade could not be read, so shares it filled "
    "past what was closed are unknown"
)


@pytest.mark.asyncio
async def test_an_unread_entry_of_a_trade_the_kill_did_not_close_is_not_logged_as_a_closed_trade(kill_log):
    """C18-8 — row 7 booked at 4; its entry 'ent-7' is listed partially_filled 4 of 10. The read of the row's legs fails, so no close is sent (outcome 'unsettled'). After the closes 'ent-7' is cancelled by its id (fails) and read (fails). kill.entry_fills_unread logs, once, "the entry order of a trade the kill did not close could not be read, so what it filled is unknown" — never "the entry order of a closed trade ... past what was closed". Before: the log called it "the entry order of a closed trade" whose shares "past what was closed" were unknown, although no close went out for the trade."""
    _book, broker, ks = _switch16(_entered(4), nested_fails=True, cancels=("fail",), reads=("fail",) * 5)
    _body, _counts, _a = await _operator_press(ks)
    assert broker.close_calls == []
    assert ks._row_outcomes["id:7"] == ("unsettled", None)
    logged = _logged(kill_log, "kill.entry_fills_unread")
    assert [(kw["order"], kw["note"]) for kw in logged] == [("ent-7", _NOT_CLOSED_UNREAD_NOTE)]


@pytest.mark.asyncio
async def test_an_unread_entry_of_a_trade_the_kill_closed_is_still_logged_as_a_closed_trade(kill_log):
    """C18-8 control — row 7 booked at 4, its entry 'ent-7' filled 4 of 4 (not listed); close_position(AAA, 4) fills and the report-only read of 'ent-7' after it fails: kill.entry_fills_unread logs "the entry order of a closed trade could not be read, so shares it filled past what was closed are unknown", once (entry_fills_unread 1). (Round 18 logged the same.)"""
    broker = _Orders()
    broker.add("ent-7", "AAA", qty=4, filled=4, status="filled", n=7)
    broker.read_steps["ent-7"] = ["fail"]
    _book, ks = _press_switch(broker, [_booked(7, "AAA")])
    _body, counts, _a = await _operator_press(ks)
    assert broker.close_calls == [("AAA", 4)]
    logged = _logged(kill_log, "kill.entry_fills_unread")
    assert [(kw["order"], kw["note"]) for kw in logged] == [("ent-7", _CLOSED_UNREAD_NOTE)]
    assert counts["entry_fills_unread"] == 1


# ─────────────── (12) _persist_kill_state / reset: another mode's kill row ───────────────


def _mode_switch(mode: str, es):
    ks = KillSwitch(  # type: ignore[arg-type]
        alpaca=_P100Broker(), trades_repo=_Repo([]), mode=mode, engine_state_repo=es,
    )
    ks._verify_delay_s = 0.0
    return ks


# (the mode killed first, the mode killed over its row)
_OVER = {"demo_over_paper": ("PAPER", "DEMO"), "paper_over_demo": ("DEMO", "PAPER")}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_OVER))
async def test_a_kill_over_another_modes_killed_row_rides_along_under_other_modes(kill_log, case):
    """(i) _persist_kill_state — {PAPER; DEMO} is killed ('DAILY_LOSS_5PCT'), then {DEMO; PAPER} is killed ('operator_kill_via_ui') on the same shared kill_paused row. The first kill keeps the row: its stamp, its reason and its ts; the second rides along under other_modes ({killed: True, reason, ts}); both modes read as killed (kill_row_applies_to_mode); kill.persist_preserved_other_mode_kill logs the second mode and the stamp it kept. Before: only a LIVE-stamped row was kept, so the second kill replaced the row and erased the first mode's kill — pressing Start in the second mode then wrote an unkilled row, and the first mode was no longer killed."""
    first_mode, second_mode = _OVER[case]
    es = _ES()
    await _mode_switch(first_mode, es).engage(reason="DAILY_LOSS_5PCT")
    stamped = dict(es.d["kill_paused"])
    await _mode_switch(second_mode, es).engage(reason="operator_kill_via_ui")
    row = es.d["kill_paused"]
    assert row["mode"] == first_mode
    assert row["killed"] is True
    assert row["reason"] == "DAILY_LOSS_5PCT"
    assert row["ts"] == stamped["ts"]
    rider = row["other_modes"][second_mode]
    assert rider["killed"] is True
    assert rider["reason"] == "operator_kill_via_ui"
    assert set(row["other_modes"]) == {second_mode}
    assert kill_row_applies_to_mode(row, first_mode) is True
    assert kill_row_applies_to_mode(row, second_mode) is True
    preserved = _logged(kill_log, "kill.persist_preserved_other_mode_kill")
    assert [(kw["mode"], kw["stamped"]) for kw in preserved] == [(second_mode, first_mode)]
    assert "kill.persist_preserved_live_kill" not in kill_log.events


def _paper_row_with_demo_rider() -> dict:
    return {
        "killed": True, "reason": "DAILY_LOSS_5PCT", "ts": "2026-09-21T14:00:00+00:00",
        "mode": "PAPER",
        "other_modes": {
            "DEMO": {"killed": True, "reason": "operator_kill_via_ui", "ts": "2026-09-21T14:05:00+00:00"},
        },
    }


@pytest.mark.asyncio
async def test_resetting_the_riding_mode_lifts_only_its_own_kill(kill_log):
    """(i) reset() — the row is PAPER's kill with DEMO's riding under other_modes. DEMO's switch (restored killed) is reset — Start pressed in DEMO: only DEMO's kill is lifted. The row keeps PAPER's stamp, reason and ts, other_modes is dropped (nothing else rides), PAPER still reads as killed and DEMO no longer does; kill.reset_preserved_other_mode_kill logs mode DEMO, stamped PAPER. Before: a DEMO reset kept only a LIVE-stamped row, so it wrote {killed: False, mode: DEMO} over PAPER's kill."""
    es = _ES(kill_paused=_paper_row_with_demo_rider())
    demo = _mode_switch("DEMO", es)
    demo.restore_killed_state(True, "operator_kill_via_ui")
    await demo.reset()
    assert demo.killed is False
    row = es.d["kill_paused"]
    assert kill_row_applies_to_mode(row, "PAPER") is True
    assert kill_row_applies_to_mode(row, "DEMO") is False
    assert row == {
        "killed": True, "reason": "DAILY_LOSS_5PCT", "ts": "2026-09-21T14:00:00+00:00",
        "mode": "PAPER",
    }
    preserved = _logged(kill_log, "kill.reset_preserved_other_mode_kill")
    assert [(kw["mode"], kw["stamped"]) for kw in preserved] == [("DEMO", "PAPER")]


@pytest.mark.asyncio
async def test_resetting_the_stamped_mode_hands_the_row_to_the_riding_mode(kill_log):
    """(i) reset() — the same row; PAPER's switch (restored killed) is reset — Start pressed in PAPER: PAPER's kill is lifted and DEMO's rider becomes the row's kill: {killed: True, mode: DEMO, reason 'operator_kill_via_ui', its ts} with no other_modes. DEMO still reads as killed and PAPER does not. Before: lifting PAPER wrote {killed: False, mode: PAPER}, erasing DEMO's kill (only a LIVE reset carried a rider forward)."""
    es = _ES(kill_paused=_paper_row_with_demo_rider())
    paper = _mode_switch("PAPER", es)
    paper.restore_killed_state(True, "DAILY_LOSS_5PCT")
    await paper.reset()
    row = es.d["kill_paused"]
    assert kill_row_applies_to_mode(row, "DEMO") is True
    assert kill_row_applies_to_mode(row, "PAPER") is False
    assert row == {
        "killed": True, "reason": "operator_kill_via_ui", "ts": "2026-09-21T14:05:00+00:00",
        "mode": "DEMO",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["DEMO", "PAPER"])
async def test_a_kill_over_a_live_killed_row_still_rides_along(kill_log, mode):
    """(i) control — LIVE is killed, then {DEMO; PAPER} is killed on the same row: the LIVE row is kept (stamp and reason) and the second kill rides under other_modes; both read as killed; kill.persist_preserved_live_kill is logged (not the other-mode event). (Round 18 kept a LIVE-stamped row the same way.)"""
    es = _ES()
    await _mode_switch("LIVE", es).engage(reason="operator_kill_via_ui")
    await _mode_switch(mode, es).engage(reason="DAILY_LOSS_5PCT")
    row = es.d["kill_paused"]
    assert row["mode"] == "LIVE"
    assert row["killed"] is True
    assert row["reason"] == "operator_kill_via_ui"
    assert row["other_modes"][mode]["killed"] is True
    assert kill_row_applies_to_mode(row, "LIVE") is True
    assert kill_row_applies_to_mode(row, mode) is True
    assert "kill.persist_preserved_live_kill" in kill_log.events
    assert "kill.persist_preserved_other_mode_kill" not in kill_log.events


# ─────────────── (13) control.py: the guards-unread clause in the note ───────────────


_IN_FLIGHT_1_PART = (
    "a close already in flight for a trade was NOT sent again (it may still "
    "land)"
)


@pytest.mark.asyncio
@pytest.mark.parametrize("retry", [False, True], ids=["first_press", "re_press"])
async def test_the_guards_unread_clause_comes_before_the_held_back_clause(retry):
    """control.py (RK18-1 / C18-1) — closes_not_sent_guards_unread 2 with a close really in flight (closes_in_flight_held_back 1), on {a first press; a re-press}: "; no close was sent for 2 trades because the saved record of closes already sent could not be read (their positions may still be open)" once, then the held-back clause ({"; a close already in flight for a trade was NOT sent again (it may still land)"; "; this press re-attempted the flatten, and a close already in flight ..."}), then the unconfirmed count; "NOT sent again" once (only for the close in flight). Before: closes_not_sent_guards_unread was not read, so nothing said that no close went out for those trades."""
    note = await _note19(
        closes_not_sent_guards_unread=2, closes_in_flight_held_back=1,
        closes_in_flight_not_resent=3, unverified=3, retry=retry,
    )
    held = (
        "; this press re-attempted the flatten, and " + _IN_FLIGHT_1_PART
        if retry else "; " + _IN_FLIGHT_1_PART
    )
    assert note.count(_GUARDS_UNREAD_2 + held + " (3 unconfirmed)") == 1
    assert note.count(_NOT_SENT_AGAIN) == 1
    assert _GUARDS_UNREAD_1 not in note
