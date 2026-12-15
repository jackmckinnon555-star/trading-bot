"""P.101 review 12 — the kill switch's close path and PENDING_FILL settle.

- ``_legs_readable``: the close path cancelled every order of ours on the
  symbol (the row's stop and target included) and only then read the
  bracket legs. When that read failed no close went out, and the position
  was left with neither a stop nor a target. The legs are now read first; a
  failed read cancels nothing and sends nothing (the row is counted in
  ``legs_unsettled`` / ``unverified``).
- A partly filled entry whose cancel did not land (the re-read still shows
  ``partially_filled``): the filled part is closed, and the rest can still
  fill after the kill, so the row is counted in
  ``pending_entries_unverified`` and the kill is not reported complete.
- ``pending_entries_breaker_refused``: an entry cancel or read the circuit
  breaker kept refusing past the budget is its own count. It used to set
  ``breaker_open``, which the kill note reads as "some closes never went
  out"; the note now says the entry may still fill (check OPEN ORDERS).
- ``orders_canceled`` counts the cancels the settle itself landed (by the
  entry's own id: after a breaker wait, a blind cancel, or a normal settle
  of an entry the open-order snapshot did not list). They were not counted.
- R11-CRIT-1: each of the four places the settle notes a breaker refusal
  (entry read, blind cancel, normal cancel, re-read) is exercised on its
  own; each is waited out once and retried. The settle-level checks are
  controls (the wait landed in round 11); the press-level ones also pin the
  round-12 count of the cancel the retried settle landed.

Tests named as controls in their docstring pass on the pre-round-12 code
too; every other test fails on it for the behaviour described.

P.101 review 13 — updated pins: a partly filled entry whose rest is still
working is now reported as ``pending_entries_rest_working`` (tracked per
row across presses, counted once in ``unverified``) instead of in
``pending_entries_unverified``; and the kill note's breaker clause says the
entry order "may not have been cancelled" (was "could not be cancelled").

P.101 review 14 — updated pins: the kill note's breaker-refused entry
clause now ends "(check the open orders at your broker)" (was "(check OPEN
ORDERS)": the app has no OPEN ORDERS panel). The pins assert the new
clause in full, once, and that "OPEN ORDERS" no longer appears; the
controls assert no open-orders wording in either spelling.

P.101 review 16 — updated pins: an open-order list that cannot be read
(the breaker that outlasts the budget, or a scripted list that always
fails) leaves the residual sweep unable to run, so the press reports
``open_orders_unread`` 1, counted in ``unverified`` (and in
``unverified_entries_only``), and the kill note adds "the open-order list
could not be read, so an entry order of this install may still be working
(check the open orders at your broker)". A breaker that is still open
before the sweep keeps the list unread; the scripted list that always
fails is read a second time and still fails.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import app.modules.executor.kill_switch as ks_mod
import app.modules.market_data.alpaca_client as ac
import pytest
from app.api.control import kill as kill_endpoint
from app.modules.executor.kill_switch import KillSwitch, kill_result_incomplete
from app.modules.market_data.alpaca_client import AlpacaCircuitOpen

from tests.unit.test_p501_review6_kill import _Book, _executor, _kill, paper_mod
from tests.unit.test_p501_review6_kill import _row as _krow
from tests.unit.test_p501_review7_kill import _guarded_executor, _GuardStore, _KwLogSpy
from tests.unit.test_p501_review8_pending_entry import _pending
from tests.unit.test_p501_review11_kill import (
    _PREFIX,
    _SL,
    _TAG,
    _TP,
    _BracketBroker,
    _BreakerBroker,
    _indexed_executor,
    _pending_row,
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


@pytest.fixture
def sleeps(monkeypatch):
    """Every asyncio.sleep asked for while the test runs (still slept)."""
    real = asyncio.sleep
    seen: list[float] = []

    async def _spy(delay, *a, **kw):
        seen.append(float(delay))
        return await real(delay, *a, **kw)

    monkeypatch.setattr(ks_mod.asyncio, "sleep", _spy)
    return seen


async def _press(broker, book, ex):
    return await asyncio.wait_for(_kill(broker, book, ex).engage(reason="DAILY_LOSS_5PCT"), 20)


def _open_row():
    """Row 7: an OPEN (booked) bracket position on AAA, entry 'ent-7'."""
    return _krow(7, "AAA", alpaca_order_id="ent-7")


# ─────────────── (1) the legs are read before any cancel on the symbol ───────────────


class _NestedReadFailsBroker(_BracketBroker):
    """_BracketBroker whose nested read of 'ent-7' (the read that shows the
    bracket legs) fails; the plain read of the entry still answers."""

    async def get_order(self, oid, *, nested=False):
        if str(oid) == "ent-7" and nested:
            self.events.append(("read", "ent-7", True))
            raise RuntimeError("503 service unavailable")
        return await super().get_order(oid, nested=nested)


def _assert_legs_left_working(broker, res, kill_log, ex, book, state):
    assert broker.canceled == []
    assert not [e for e in broker.events if e[0] == "cancel"]
    assert broker.leg_status == {_TP: "new", _SL: "new"}
    assert broker.close_calls == []
    assert res["orders_canceled"] == 0
    assert res["positions_closed"] == 0
    assert res["legs_unsettled"] == 1
    assert res["unverified"] == 1
    assert kill_result_incomplete(res) is True
    assert "kill.legs_unreadable_nothing_cancelled" in kill_log.events
    assert "kill.close_not_sent_legs_unsettled" in kill_log.events
    assert (book.rows[7].status, book.rows[7].sm_state) == ("OPEN", state)
    assert ex._closing == set()


@pytest.mark.asyncio
async def test_an_open_row_whose_legs_cannot_be_read_keeps_its_stop_and_target(kill_log):
    """review 12 — OPEN row, both legs working and listed in the snapshot, the nested leg read fails: nothing on AAA is cancelled, no close is sent, the row is unverified (before: both legs were cancelled, then the read failed and no close went out)."""
    book = _Book([_open_row()])
    broker = _NestedReadFailsBroker(entry="filled")
    ex = _indexed_executor(broker, book)
    res = await _press(broker, book, ex)
    # Both legs were in the snapshot and are ours by the order index.
    assert ("list", "open") in broker.events
    _assert_legs_left_working(broker, res, kill_log, ex, book, "ENTERED")


@pytest.mark.asyncio
async def test_a_filled_unbooked_entry_whose_legs_cannot_be_read_keeps_its_stop_and_target(kill_log):
    """review 12 — PENDING_FILL row, the plain entry read reports 10 filled but the nested leg read fails: nothing is cancelled (not the legs, not the entry), no close is sent, the row is unverified."""
    book = _Book([_pending()])
    broker = _NestedReadFailsBroker(entry="filled")
    ex = _indexed_executor(broker, book)
    res = await _press(broker, book, ex)
    # The settle's plain read of the entry worked and saw the fill.
    assert ("read", "ent-7", False) in broker.events
    _assert_legs_left_working(broker, res, kill_log, ex, book, "PENDING_FILL")
    # It is not a pending entry the broker could not report: the close path
    # stopped on the legs.
    assert res["pending_entries_unverified"] == 0
    assert res["pending_entries_settled"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["open", "pending"])
async def test_legs_that_can_be_read_are_cancelled_then_the_row_is_closed(kill_log, kind):
    """review 12 control — the nested read succeeds (legs still working): both legs are cancelled, then close_position(AAA, 10) is sent; the kill is complete."""
    book = _Book([_open_row() if kind == "open" else _pending()])
    broker = _BracketBroker(entry="filled")
    ex = _indexed_executor(broker, book)
    res = await _press(broker, book, ex)
    assert sorted(broker.canceled) == sorted([_TP, _SL])
    assert broker.close_calls == [("AAA", 10)]
    ev = broker.events
    close_at = ev.index(("close", "AAA", 10))
    for lid in (_TP, _SL):
        assert ev.index(("cancel", lid)) < close_at
    assert res["orders_canceled"] == 2
    assert res["positions_closed"] == 1
    assert res["legs_unsettled"] == 0
    assert res["unverified"] == 0
    assert kill_result_incomplete(res) is False
    assert "kill.legs_unreadable_nothing_cancelled" not in kill_log.events


# ─────────────── (2) a partly filled entry whose rest is still working ───────────────


class _PartialEntryBroker:
    """Row 7's entry 'ent-7' on AAA (this install's client id) filled 4 of 10
    and is listed in the open-order snapshot. ``cancel_lands``: a cancel ends
    it (canceled, 4 filled); otherwise every cancel fails with a plain broker
    error and it stays partially_filled. It has no bracket legs."""

    def __init__(self, *, cancel_lands: bool):
        self.status = "partially_filled"
        self.cancel_lands = cancel_lands
        self.cancel_attempts: list[str] = []
        self.canceled: list[str] = []
        self.close_calls: list[tuple[str, int]] = []

    def _entry(self):
        return SimpleNamespace(
            id="ent-7", symbol="AAA", client_order_id=f"{_PREFIX}7", side="buy",
            status=self.status, qty=10, filled_qty=4, filled_avg_price=100.0, legs=[],
        )

    async def list_orders(self, *, status="all", limit=100, **_kw):
        if status == "open" and self.status == "partially_filled":
            return [self._entry()]
        return []

    async def get_order(self, oid, *, nested=False):
        if str(oid) == "ent-7":
            return self._entry()
        # The close this kill sent: filled.
        return SimpleNamespace(id=str(oid), status="filled", filled_qty=4, qty=4,
                               filled_avg_price=99.0, legs=[])

    async def cancel_order(self, oid):
        self.cancel_attempts.append(str(oid))
        if not self.cancel_lands:
            raise RuntimeError("500 internal server error")
        self.canceled.append(str(oid))
        if str(oid) == "ent-7":
            self.status = "canceled"

    async def close_position(self, symbol, qty=None):
        self.close_calls.append((symbol, int(qty or 0)))
        return SimpleNamespace(id=f"close-{len(self.close_calls)}", filled_avg_price=None)

    async def list_positions(self):
        return []


@pytest.mark.asyncio
async def test_a_partly_filled_entry_whose_rest_cannot_be_cancelled_is_closed_but_not_complete(kill_log):
    """review 12 — 4 of 10 filled, every cancel fails with a plain error and the re-read still says partially_filled: close_position(AAA, 4) is sent, and the kill is NOT complete (before: complete, with 6 shares still able to fill). P.101 review 13 — updated: the row is no longer counted in pending_entries_unverified; it is tracked per row as an entry whose rest is still working (pending_entries_rest_working 1, kept for a re-press to re-check) and counted once in unverified."""
    book = _Book([_pending()])
    broker = _PartialEntryBroker(cancel_lands=False)
    ex = _executor(broker, book)
    res = await _press(broker, book, ex)
    assert broker.close_calls == [("AAA", 4)]
    assert res["positions_closed"] == 1
    assert res["pending_entries_unverified"] == 0
    assert res["pending_entries_rest_working"] == 1
    assert res["legs_unsettled"] == 0
    assert res["unverified"] == 1  # once, not also as an unverified pending entry
    assert kill_result_incomplete(res) is True
    assert "kill.pending_entry_rest_still_working" in kill_log.events
    # The rest is still working: nothing landed.
    assert broker.status == "partially_filled"
    # The pre-settle cancel, the settle's own, and the close path's.
    assert broker.cancel_attempts == ["ent-7"] * 3
    assert broker.canceled == []
    assert res["orders_canceled"] == 0
    assert res["pending_entries_breaker_refused"] == 0
    assert res["breaker_open"] is False


@pytest.mark.asyncio
async def test_a_partly_filled_entry_whose_cancel_lands_is_closed_and_complete(kill_log):
    """review 12 control — 4 of 10 filled and the cancel lands (re-read: canceled, 4 filled): close_position(AAA, 4) is sent and the kill is complete."""
    book = _Book([_pending()])
    broker = _PartialEntryBroker(cancel_lands=True)
    ex = _executor(broker, book)
    res = await _press(broker, book, ex)
    assert broker.canceled == ["ent-7"]
    assert broker.close_calls == [("AAA", 4)]
    assert res["orders_canceled"] == 1
    assert res["positions_closed"] == 1
    assert res["pending_entries_unverified"] == 0
    assert res["unverified"] == 0
    assert kill_result_incomplete(res) is False
    assert "kill.pending_entry_rest_still_working" not in kill_log.events


# ─────────────── (3) an entry the breaker kept from being cancelled ───────────────


def _request(**state_attrs) -> SimpleNamespace:
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(**state_attrs)))


class _Audit:
    def __init__(self):
        self.rows: list[tuple[str, str, dict]] = []

    async def record(self, *, action: str, user: str, payload: dict):
        self.rows.append((action, user, payload))


_GUARDS_UNREAD = "the saved record of orders the book cannot see could not be read"
# P.101 review 13 — "may not have been cancelled" (was "could not be
# cancelled": a refused cancel may still have reached the broker).
# P.101 review 14 — "(check the open orders at your broker)" (was "(check
# OPEN ORDERS)": the app has no OPEN ORDERS panel).
_ENTRY_CLAUSE = (
    "an entry order may not have been cancelled while the broker's circuit "
    "breaker was refusing calls, so it may still fill (check the open orders "
    "at your broker)"
)
_ENTRY_CLAUSE_R12 = "an entry order could not be cancelled"
# P.101 review 14 — the round-13 pointer at a panel the app does not have.
_OPEN_ORDERS_R13 = "OPEN ORDERS"
_REST_CLAUSE = "part of an entry order may still be working"
_CLOSES_REFUSED = "some closes never went out"
# P.101 review 16 — the open-order list could not be read (the residual
# sweep could not run).
_ORDERS_UNREAD_CLAUSE = (
    "; the open-order list could not be read, so an entry order of this "
    "install may still be working (check the open orders at your broker)"
)
_ENTRIES_ONLY_LEAD = "not every entry order of this install was confirmed ended"


@pytest.mark.asyncio
@pytest.mark.parametrize("guards", ["readable", "unreadable"])
async def test_a_breaker_refused_entry_cancel_is_reported_as_an_entry_that_may_fill(kill_log, guards):
    """review 12 — the breaker (600 s) outlasts the budget, in both PENDING_FILL branches, pressed through the kill endpoint: breaker_open stays False, pending_entries_breaker_refused is 1, and the note says the entry may still fill (check OPEN ORDERS), not that closes never went out. P.101 review 14 — updated: the clause now says to check the open orders at your broker (the app has no OPEN ORDERS panel); asserted in full, exactly once, with no "OPEN ORDERS" left in the note and no partly-filled-entry clause (the entry was never read). P.101 review 16 — updated: the breaker also refused the open-order list and is still open before the residual sweep (no second read), so open_orders_unread is 1 and unverified gains 1 (2 readable, 3 unreadable); the note adds the unread-list clause once, after the entry clause and before the unconfirmed count. Only that item is entry-only (unverified_entries_only 1), so the lead stays the generic (or guards-unread) one, not the entries-only lead."""
    book = _Book([_pending()])
    broker = _BreakerBroker(600.0)
    ex = (_executor(broker, book) if guards == "readable"
          else _guarded_executor(broker, book, _GuardStore(None, fails=None)))
    audit = _Audit()
    req = _request(kill_switch=_kill(broker, book, ex), orchestrator=None, audit_logger=audit)
    body = await asyncio.wait_for(kill_endpoint(req), 20)
    counts = next(p for a, _u, p in audit.rows if a == "KILL_SWITCH_ENGAGED_API")
    assert counts["breaker_open"] is False
    note = body["note"] or ""
    assert note.count(_ENTRY_CLAUSE) == 1
    assert _OPEN_ORDERS_R13 not in note
    assert _REST_CLAUSE not in note
    assert _CLOSES_REFUSED not in note
    assert _ENTRIES_ONLY_LEAD not in note
    assert counts["pending_entries_breaker_refused"] == 1
    assert counts["pending_entries_unverified"] == 1
    assert counts["pending_entries_settled"] == 0
    assert counts["open_orders_unread"] == 1
    assert counts["unverified_entries_only"] == 1
    assert broker.refused.count("list:open") == 1
    assert broker.sent == []
    assert broker.close_calls == []
    assert body["complete"] is False
    n = 3 if guards == "unreadable" else 2
    assert body["unverified"] == n
    assert note.count(_ORDERS_UNREAD_CLAUSE) == 1
    assert (
        note.index(_ENTRY_CLAUSE) < note.index(_ORDERS_UNREAD_CLAUSE)
        < note.index(f"({n} unconfirmed)")
    )
    if guards == "unreadable":
        assert counts["guards_unread_unverified"] == 1
        assert _GUARDS_UNREAD in note
    else:
        assert "the broker did not confirm every position closed" in note
    assert "KILL_SWITCH_INCOMPLETE" in [a for a, _u, _p in audit.rows]


class _CountsSwitch:
    """A switch whose press returns the given counts."""

    def __init__(self, counts: dict):
        self.counts = counts
        self.killed = False

    async def engage(self, *, reason: str = "MANUAL", retry_incomplete: bool = False):
        self.killed = True
        return dict(self.counts)


def _counts(**kw) -> dict:
    base = {
        "orders_canceled": 0, "positions_closed": 0, "retries": 0, "own_rows": 1,
        "unverified": 1, "breaker_open": False, "pending_entries_unverified": 1,
        "pending_entries_breaker_refused": 1, "guards_unread_unverified": 0,
        "untracked_symbols": [],
    }
    base.update(kw)
    return base


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("extra", "lead"),
    [
        ({}, "the broker did not confirm every position closed"),
        ({"guards_unread_unverified": 1, "unverified": 2}, _GUARDS_UNREAD),
        ({"breaker_open": True}, "the broker's circuit breaker was refusing orders"),
    ],
    ids=["plain", "guards_unread", "closes_refused_too"],
)
async def test_the_kill_note_says_a_breaker_refused_entry_may_still_fill(extra, lead):
    """review 12 — pending_entries_breaker_refused set: the note keeps its lead sentence (the guards-unread one when that is set too) and adds that an entry order may still fill (check OPEN ORDERS), before the unconfirmed count. P.101 review 13 — updated to the new wording: the entry order "may not have been cancelled" (round 12: "could not be cancelled"), exactly once; without pending_entries_rest_working the partly-filled-entry clause is absent. P.101 review 14 — updated: the clause ends "(check the open orders at your broker)" (round 13: "(check OPEN ORDERS)", a panel the app does not have); "OPEN ORDERS" no longer appears."""
    counts = _counts(**extra)
    body = await kill_endpoint(_request(kill_switch=_CountsSwitch(counts)))
    note = body["note"] or ""
    assert note.count(_ENTRY_CLAUSE) == 1
    assert _ENTRY_CLAUSE_R12 not in note
    assert _OPEN_ORDERS_R13 not in note
    assert _REST_CLAUSE not in note
    assert lead in note
    n = counts["unverified"]
    assert note.index(lead) < note.index(_ENTRY_CLAUSE) < note.index(f"({n} unconfirmed)")
    assert body["complete"] is False


@pytest.mark.asyncio
async def test_the_kill_note_has_no_entry_clause_without_a_breaker_refused_entry():
    """review 12 control — pending_entries_breaker_refused 0: no "may still fill" clause. P.101 review 14 — no open-orders pointer in either spelling ("OPEN ORDERS" or "the open orders at your broker")."""
    body = await kill_endpoint(_request(kill_switch=_CountsSwitch(
        _counts(pending_entries_breaker_refused=0)
    )))
    note = body["note"] or ""
    assert "the broker did not confirm every position closed" in note
    assert "may still fill" not in note
    assert "open orders" not in note.lower()


# ─────────────── (4) cancels the settle landed are counted ───────────────


class _ScriptedBroker:
    """Row 7's working, unfilled entry 'ent-7' on AAA (this install's client id).

    ``snapshot``: "fails" (the open-order read raises), "missing" (it answers
    without the entry) or "listed". ``script`` scripts the plain calls on the
    entry by label — "read#n" (the n-th plain get_order of 'ent-7') or
    "cancel#n" (the n-th cancel_order): "circuit" opens the breaker for
    ``open_for`` s and the call is refused with AlpacaCircuitOpen, as the real
    client refuses a call while the breaker is open; "fail" raises a plain
    broker error; "fail+open" raises a plain broker error that is the failure
    which opens the breaker. Every other call answers normally (only the
    scripted call is refused, so each test isolates one refusal). A cancel
    that lands ends the entry. ``calls``: (label, outcome, loop time)."""

    def __init__(self, script: dict | None = None, *, snapshot: str = "fails",
                 open_for: float = 0.2):
        self.script = dict(script or {})
        self.snapshot = snapshot
        self.open_for = open_for
        self._cb_open_until = 0.0
        self.status = "new"
        self.n = {"read": 0, "cancel": 0}
        self.calls: list[tuple[str, str, float]] = []
        self.refused: list[str] = []
        self.close_calls: list[tuple[str, int]] = []

    @staticmethod
    def _now() -> float:
        return asyncio.get_running_loop().time()

    def _step(self, kind: str) -> str:
        self.n[kind] += 1
        label = f"{kind}#{self.n[kind]}"
        what = self.script.get(label)
        if what in ("circuit", "fail+open"):
            self._cb_open_until = self._now() + self.open_for
        if what == "circuit":
            self.refused.append(label)
            self.calls.append((label, "refused", self._now()))
            raise AlpacaCircuitOpen("Alpaca circuit open; cooling down")
        if what in ("fail", "fail+open"):
            self.calls.append((label, "failed", self._now()))
            raise RuntimeError("503 service unavailable")
        return label

    def _entry(self):
        return SimpleNamespace(
            id="ent-7", symbol="AAA", client_order_id=f"{_PREFIX}7", side="buy",
            status=self.status, qty=10, filled_qty=0, filled_avg_price=None, legs=[],
        )

    async def list_orders(self, *, status="all", limit=100, **_kw):
        if status != "open":
            return []
        if self.snapshot == "fails":
            raise RuntimeError("503 service unavailable")
        if self.snapshot == "listed" and self.status == "new":
            return [self._entry()]
        return []

    async def get_order(self, oid, *, nested=False):
        oid = str(oid)
        if oid != "ent-7":
            return SimpleNamespace(id=oid, status="filled", filled_qty=10, qty=10,
                                   filled_avg_price=99.0, legs=[])
        if nested:
            return self._entry()
        label = self._step("read")
        self.calls.append((label, self.status, self._now()))
        return self._entry()

    async def cancel_order(self, oid):
        label = self._step("cancel")
        self.calls.append((label, "landed", self._now()))
        if str(oid) == "ent-7":
            self.status = "canceled"

    async def close_position(self, symbol, qty=None):
        self.close_calls.append((symbol, int(qty or 0)))
        return SimpleNamespace(id=f"close-{len(self.close_calls)}", filled_avg_price=None)

    async def list_positions(self):
        return []

    def seq(self) -> list[tuple[str, str]]:
        return [(label, outcome) for label, outcome, _t in self.calls]


@pytest.mark.asyncio
async def test_orders_canceled_counts_the_entry_cancel_the_settle_landed_after_a_breaker_wait(kill_log):
    """review 12 — the breaker (0.2 s) refused the snapshot and the settle's first attempt; after the wait the settle cancels ent-7 by id: orders_canceled is 1 (before: 0, although the cancel went out)."""
    book = _Book([_pending()])
    broker = _BreakerBroker(0.2)
    ex = _executor(broker, book)
    res = await _press(broker, book, ex)
    assert "list:open" in broker.refused  # the snapshot failed
    assert [oid for oid, _t in broker.sent] == ["ent-7"]
    assert broker.sent[0][1] >= broker._cb_open_until
    assert res["orders_canceled"] == 1
    assert res["residual_entries_canceled"] == 0
    assert res["pending_entries_settled"] == 1
    assert res["pending_entries_breaker_refused"] == 0
    assert res["breaker_open"] is False
    assert res["unverified"] == 0
    assert book.rows[7].status == "CANCELED"


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["snapshot_missing", "blind_cancel", "guards_unread"])
async def test_orders_canceled_counts_the_entry_cancel_the_settle_landed(kill_log, case):
    """review 12 — the settle cancels ent-7 by its own id and the cancel lands: a normal settle of an entry the snapshot did not list, a blind cancel after a failed read (snapshot failed too), and the guards-unread branch's settle. orders_canceled is 1 in each (before: 0)."""
    book = _Book([_pending()])
    if case == "snapshot_missing":
        broker = _ScriptedBroker(snapshot="missing")
        ex = _executor(broker, book)
    elif case == "blind_cancel":
        broker = _ScriptedBroker({"read#1": "fail"}, snapshot="fails")
        ex = _executor(broker, book)
    else:
        broker = _ScriptedBroker(snapshot="listed")
        ex = _guarded_executor(broker, book, _GuardStore(None, fails=None))
    res = await _press(broker, book, ex)
    assert [c for c in broker.seq() if c[0].startswith("cancel")] == [("cancel#1", "landed")]
    assert broker.status == "canceled"
    assert res["orders_canceled"] == 1
    assert res["residual_entries_canceled"] == 0
    assert broker.close_calls == []
    assert res["breaker_open"] is False
    assert res["pending_entries_breaker_refused"] == 0
    if case == "blind_cancel":
        # The read failed, so what filled is unknown: unverified.
        assert broker.seq()[:2] == [("read#1", "failed"), ("cancel#1", "landed")]
        assert res["pending_entries_unverified"] == 1
        assert res["pending_entries_settled"] == 0
        assert kill_result_incomplete(res) is True
    else:
        assert broker.seq()[:3] == [
            ("read#1", "new"), ("cancel#1", "landed"), ("read#2", "canceled"),
        ]
        assert res["pending_entries_settled"] == 1
        assert res["pending_entries_unverified"] == 0
    if case == "guards_unread":
        assert res["guards_unread_unverified"] == 1
        assert "kill.pending_entry_settled_guards_unread" in kill_log.events


@pytest.mark.asyncio
async def test_an_entry_cancelled_before_the_settle_is_counted_once(kill_log):
    """review 12 control — the snapshot lists ent-7, the per-row pass cancels it, and the settle only reads it (no second cancel): orders_canceled is 1, not 2."""
    book = _Book([_pending()])
    broker = _ScriptedBroker(snapshot="listed")
    ex = _executor(broker, book)
    res = await _press(broker, book, ex)
    assert broker.seq()[:2] == [("cancel#1", "landed"), ("read#1", "canceled")]
    assert [c for c in broker.seq() if c[0].startswith("cancel")] == [("cancel#1", "landed")]
    assert res["orders_canceled"] == 1
    assert res["pending_entries_settled"] == 1
    assert res["unverified"] == 0


# ─────────────── (5) R11-CRIT-1: each breaker refusal in the settle is waited out ───────────────

# place -> (script, the settle's calls, index of the retry's first call)
_PLACES = {
    # The entry read is refused; the blind cancel fails for another reason.
    "read": (
        {"read#1": "circuit", "cancel#1": "fail"},
        [("read#1", "refused"), ("cancel#1", "failed"),
         ("read#2", "new"), ("cancel#2", "landed"), ("read#3", "canceled")],
        2,
    ),
    # The read fails for real (the failure that opens the breaker); the blind
    # cancel is then refused by the breaker.
    "blind_cancel": (
        {"read#1": "fail+open", "cancel#1": "circuit"},
        [("read#1", "failed"), ("cancel#1", "refused"),
         ("read#2", "new"), ("cancel#2", "landed"), ("read#3", "canceled")],
        2,
    ),
    # The read works (a working entry); its cancel is refused; the re-read
    # still shows it working.
    "cancel": (
        {"cancel#1": "circuit"},
        [("read#1", "new"), ("cancel#1", "refused"), ("read#2", "new"),
         ("read#3", "new"), ("cancel#2", "landed"), ("read#4", "canceled")],
        3,
    ),
    # The read works and the cancel lands; the re-read is refused.
    "reread": (
        {"read#2": "circuit"},
        [("read#1", "new"), ("cancel#1", "landed"), ("read#2", "refused"),
         ("read#3", "canceled")],
        3,
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("place", list(_PLACES))
async def test_each_breaker_refusal_in_the_settle_is_waited_out_and_retried(kill_log, sleeps, place):
    """review 12 control (R11-CRIT-1) — only one settle call is refused by the breaker (open 0.2 s): the entry read, the blind cancel, the normal cancel or the re-read. Each is waited out once, then the settle is retried and ends the entry: ("done", 0, False)."""
    script, expected, retry_at = _PLACES[place]
    broker = _ScriptedBroker(script)
    ks = KillSwitch(alpaca=broker, mode="LIVE")  # type: ignore[arg-type]
    loop = asyncio.get_running_loop()
    already: set = set()
    out = await asyncio.wait_for(
        ks._settle_pending_after_breaker(_pending_row(), already, loop.time() + 5.0), 5
    )
    assert broker.seq() == expected
    assert out == ("done", 0, False)
    assert broker.refused == [label for label, what in script.items() if what == "circuit"]
    # One wait, of about the cooldown, and the retry started after it.
    assert len(sleeps) == 1
    assert 0.0 < sleeps[0] <= 0.35
    assert broker.calls[retry_at][2] >= broker._cb_open_until
    assert broker.status == "canceled"
    assert "ent-7" in already
    assert kill_log.events.count("kill.pending_entry_waiting_for_breaker") == 1
    assert ks._last_settle_circuit_refused is False


@pytest.mark.asyncio
@pytest.mark.parametrize("place", list(_PLACES))
async def test_a_kill_waits_out_each_breaker_refusal_in_the_settle(kill_log, sleeps, place):
    """review 12 — the same four refusals in a press (snapshot failed): one wait, the retried settle ends ent-7, the row settles CANCELED, and orders_canceled is 1 — the cancel the settle landed (before: 0). P.101 review 16 — updated: this harness's open-order list always fails, and the second read before the residual sweep (the breaker has closed by then) fails too, so the sweep could not run: open_orders_unread is 1, the press's only unconfirmed item (unverified 1, all of it entry-only: unverified_entries_only 1), and the kill is no longer reported complete. The row itself still settles as before."""
    script, expected, _retry_at = _PLACES[place]
    book = _Book([_pending()])
    broker = _ScriptedBroker(script, snapshot="fails")
    ex = _executor(broker, book)
    res = await _press(broker, book, ex)
    # The settle's calls, then the executor's CANCELED stamp reads it once.
    n_reads = sum(1 for label, _o in expected if label.startswith("read"))
    assert broker.seq() == [*expected, (f"read#{n_reads + 1}", "canceled")]
    assert kill_log.events.count("kill.pending_entry_waiting_for_breaker") == 1
    assert len([s for s in sleeps if s > 0]) == 1
    assert res["orders_canceled"] == 1
    assert res["pending_entries_settled"] == 1
    assert res["pending_entries_unverified"] == 0
    assert res["pending_entries_breaker_refused"] == 0
    assert res["breaker_open"] is False
    # The snapshot and the re-read before the sweep both failed.
    assert kill_log.events.count("kill.list_orders_err") == 2
    assert res["open_orders_unread"] == 1
    assert res["unverified_entries_only"] == 1
    assert res["unverified"] == 1
    assert kill_result_incomplete(res) is True
    assert broker.close_calls == []
    assert book.rows[7].status == "CANCELED"
