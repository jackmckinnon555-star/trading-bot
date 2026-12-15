"""P.101 review 20 — the kill switch (round-19 review findings).

1. RK19-1 — a re-press past the residual grace sent no cancel for an entry
   an earlier press left working; it is now cancelled by its id after the
   verify and its retry closes (only its read is skipped). The skeptic's
   correction: the deferred cancels go out AFTER the retry closes (failed
   cancels count toward the broker's circuit breaker, and the verify does
   not re-send a close once the breaker is open), and stop at the first
   that fails for a reason other than the order having ended.
2. RK19-2 — a booked row held back (a close in flight elsewhere, a failed
   re-read, unreadable close guards) or not reached before the budget ran
   out had its working entry left uncancelled, untracked and unreported.
3. RK19-3 / CLM19-KILL-1 — an unread working entry of a trade the kill did
   not close was described as shares filled "past what was closed"; the
   note now says the kill did not close its trade and its position may
   still be open (the skeptic: not "no close went out", since a held-back
   row may have a close in flight elsewhere).
4. RK19-4 / R19-BRK-DOUBLE — one entry refused by the breaker on a re-press
   was counted twice.
5. R19-KILL-CANCEL-BY-ID-ENDED-LOGGED-AS-ERR — a 404/422 by-id cancel is
   logged as a refusal.
6. RK19-6 — an engage over this mode's own killed row dropped the other
   modes' kills riding on it.
7. RK19-7 — a LIVE Start whose read of the saved kill failed wrote an
   unkilled LIVE row over another mode's kill.

Each test fails on the pre-round-20 code unless labelled control.
"""
from __future__ import annotations

import asyncio

import app.modules.executor.kill_switch as ks_mod
import pytest
from app.api.control import kill as kill_endpoint
from app.api.settings import kill_row_applies_to_mode
from app.modules.market_data.alpaca_client import AlpacaCircuitOpen

from tests.unit.test_p100_verify_kill import _ES
from tests.unit.test_p501_review6_kill import _Book, _kill
from tests.unit.test_p501_review6_kill import _row as _krow
from tests.unit.test_p501_review7_kill import _guarded_executor, _GuardStore, _KwLogSpy
from tests.unit.test_p501_review8_pending_entry import _pending
from tests.unit.test_p501_review12_kill import _counts, _CountsSwitch, _request
from tests.unit.test_p501_review13_kill import _engage, _operator_press
from tests.unit.test_p501_review15_kill import _entered, _logged
from tests.unit.test_p501_review16_kill import _Broker16, _switch16
from tests.unit.test_p501_review18_kill import _IN_FLIGHT_1_PART
from tests.unit.test_p501_review19_kill import (  # noqa: F401
    _BREAKER_1, _ONE_OF_THEM_UNREAD, _REST_CLAUSE, _REST_WORKING_2, _Orders,
    _booked, _in_body, _mode_switch, _press_switch,
)


@pytest.fixture
def kill_log(monkeypatch):
    spy = _KwLogSpy()
    monkeypatch.setattr(ks_mod, "log", spy)
    return spy


# ─────────────── 1. RK19-1: a re-press past the grace still cancels ───────────────


class _SlowClose(_Orders):
    """_Orders whose close_position of a symbol in ``close_delay`` waits
    that many seconds before it answers (a slow broker)."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.close_delay: dict = {}

    async def close_position(self, symbol, qty=None):
        d = self.close_delay.get(symbol)
        if d:
            await asyncio.sleep(d)
        return await super().close_position(symbol, qty)


@pytest.mark.asyncio
async def test_a_re_press_past_the_grace_still_cancels_an_entry_left_working(kill_log, monkeypatch):
    """Press 1 leaves ent-7 working (its cancels failed). The re-press's
    close of BBB takes 1 s against a 0.3 s budget and 0.3 s grace, so the
    post-close pass is past the grace. Round 19: no cancel was sent (the
    entry stayed working). Now: cancelled by its id after the close; not
    read (still reported as possibly working, unread)."""
    broker = _SlowClose()
    broker.add("ent-7", "AAA", qty=10, filled=4, status="partially_filled", n=7)
    broker.cancel_steps["ent-7"] = ["fail", "fail"]
    broker.close_fail["BBB"] = 3
    _book, ks = _press_switch(broker, [_booked(7, "AAA"), _krow(8, "BBB", qty=3)])
    first = await _engage(ks)
    assert first["pending_entries_rest_working"] == 1
    assert list(ks._entry_rest_working) == ["id:7"]
    assert ks._row_outcomes["id:8"] == ("failed", None)
    monkeypatch.setattr(ks_mod, "KILL_FLATTEN_BUDGET_S", 0.3)
    monkeypatch.setattr(ks_mod, "KILL_RESIDUAL_GRACE_S", 0.3)
    broker.close_delay["BBB"] = 1.0
    mark = len(broker.events)
    lmark = len(kill_log.records)
    body, counts, _a = await _operator_press(ks)
    assert ("cancel", "ent-7", "landed") in broker.calls(mark)
    assert broker.orders["ent-7"].status == "canceled"
    assert counts["orders_canceled"] == 1
    press_log = [e for e, _kw in kill_log.records[lmark:]]
    assert press_log.count("kill.entry_cancels_past_grace") == 1
    # Not read past the grace: still reported as possibly working, unread.
    assert counts["pending_entries_rest_working"] == 1
    assert counts["pending_entries_rest_working_unread"] == 1
    assert body["complete"] is False


class _Brk(_SlowClose):
    """A broker whose circuit breaker is modelled on the real client: three
    consecutive failures open it (it then refuses every call), a success
    resets it, and a 404/422 is neutral."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.model = False
        self.fails = 0

    def _check(self, what):
        if self.model and self._cb_open_until > asyncio.get_running_loop().time():
            self.events.append(("breaker_refused", what))
            raise AlpacaCircuitOpen("Alpaca REST circuit open")

    def _fail(self):
        if self.model:
            self.fails += 1
            if self.fails >= 3:
                self._cb_open_until = asyncio.get_running_loop().time() + 60.0

    def _ok(self):
        if self.model:
            self.fails = 0
            self._cb_open_until = 0.0

    async def cancel_order(self, oid):
        self._check(("cancel", oid))
        try:
            await super().cancel_order(oid)
        except Exception as e:
            if "422" in str(e) or "404" in str(e):
                raise
            self._fail()
            raise
        self._ok()

    async def close_position(self, symbol, qty=None):
        self._check(("close", symbol))
        d = self.close_delay.get(symbol)
        if d:
            await asyncio.sleep(d)
        try:
            out = await _Orders.close_position(self, symbol, qty)
        except Exception:
            self._fail()
            raise
        self._ok()
        return out

    async def get_order(self, oid, *, nested=False):
        self._check(("read", oid))
        try:
            out = await super().get_order(oid, nested=nested)
        except Exception:
            self._fail()
            raise
        self._ok()
        return out


@pytest.mark.asyncio
async def test_late_cancels_go_out_after_a_failed_close_is_re_sent(kill_log, monkeypatch):
    """The skeptic's double fault. Press 1 leaves ent-7 and ent-8 working
    (their cancels always fail) and CCC's close failed. On the re-press
    CCC's close takes 1 s and fails once more, past a 0.3 s budget and
    grace. The deferred entry cancels go out only after the verify has
    re-sent CCC's close (which lands), and stop at the first that fails:
    ent-8's cancel is not sent (kill.late_entry_cancels_stopped), so the
    breaker never opens. Round 20's first design sent both failing cancels
    first, opened the breaker, and CCC's close was never re-sent."""
    broker = _Brk()
    broker.add("ent-7", "AAA", qty=10, filled=4, status="partially_filled", n=7)
    broker.add("ent-8", "BBB", qty=10, filled=4, status="partially_filled", n=8)
    broker.cancel_steps["ent-7"] = ["fail"] * 10
    broker.cancel_steps["ent-8"] = ["fail"] * 10
    broker.close_fail["CCC"] = 4
    _book, ks = _press_switch(
        broker, [_booked(7, "AAA"), _booked(8, "BBB"), _krow(9, "CCC", qty=3)],
    )
    await _engage(ks)
    assert sorted(ks._entry_rest_working) == ["id:7", "id:8"]
    monkeypatch.setattr(ks_mod, "KILL_FLATTEN_BUDGET_S", 0.3)
    monkeypatch.setattr(ks_mod, "KILL_RESIDUAL_GRACE_S", 0.3)
    broker.close_delay["CCC"] = 1.0
    broker.model = True
    mark = len(broker.events)
    lmark = len(kill_log.records)
    body, counts, _a = await _operator_press(ks)
    calls = broker.calls(mark)
    ccc = [i for i, c in enumerate(calls) if c[:2] == ("close", "CCC")]
    cancels = [i for i, c in enumerate(calls) if c[0] == "cancel"]
    assert ccc and cancels and max(ccc) < min(cancels)
    assert counts["positions_closed"] == 1
    assert counts["breaker_open"] is False
    assert [c for c in calls if c[0] == "cancel"] == [("cancel", "ent-7", "failed")]
    stopped = _logged(kill_log, "kill.late_entry_cancels_stopped")
    assert [kw["not_sent"] for kw in stopped] == [1]
    press_log = [e for e, _kw in kill_log.records[lmark:]]
    assert press_log.count("kill.entry_cancels_past_grace") == 1
    # both stay reported as possibly working
    assert counts["pending_entries_rest_working"] == 2
    assert body["complete"] is False


@pytest.mark.asyncio
async def test_control_late_cancels_that_land_are_all_sent(kill_log, monkeypatch):
    """control (new cap) — deferred cancels that land do not stop the
    rest: both ent-7 and ent-8 are cancelled."""
    broker = _SlowClose()
    broker.add("ent-7", "AAA", qty=10, filled=4, status="partially_filled", n=7)
    broker.add("ent-8", "BBB", qty=10, filled=4, status="partially_filled", n=8)
    broker.cancel_steps["ent-7"] = ["fail", "fail"]
    broker.cancel_steps["ent-8"] = ["fail", "fail"]
    broker.close_fail["CCC"] = 2
    _book, ks = _press_switch(
        broker, [_booked(7, "AAA"), _booked(8, "BBB"), _krow(9, "CCC", qty=3)],
    )
    await _engage(ks)
    assert sorted(ks._entry_rest_working) == ["id:7", "id:8"]
    monkeypatch.setattr(ks_mod, "KILL_FLATTEN_BUDGET_S", 0.3)
    monkeypatch.setattr(ks_mod, "KILL_RESIDUAL_GRACE_S", 0.3)
    broker.close_delay["CCC"] = 1.0
    mark = len(broker.events)
    _body, counts, _a = await _operator_press(ks)
    assert [c for c in broker.calls(mark) if c[0] == "cancel"] == [
        ("cancel", "ent-7", "landed"), ("cancel", "ent-8", "landed"),
    ]
    assert counts["orders_canceled"] == 2
    assert _logged(kill_log, "kill.late_entry_cancels_stopped") == []


# ─────────────── 2. RK19-2: a held-back or unreached row's working entry ───────────────


def _held_back(case: str, cancels, reads=()):
    book = _Book(
        [_entered(4)],
        get_errors=[RuntimeError("database is locked")] if case == "reread_failed" else (),
    )
    broker = _Broker16(cancels=cancels, reads=reads)
    es = _GuardStore(None, fails=None if case == "guards_unread" else 0)
    ex = _guarded_executor(broker, book, es)
    if case == "claim_refused":
        ex.try_claim_close = lambda _rid: False
    return broker, _kill(broker, book, ex)


_HELD = ["guards_unread", "reread_failed", "claim_refused"]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", _HELD)
async def test_a_held_back_booked_rows_working_entry_is_cancelled_by_its_id(kill_log, case):
    """The row's close is held back (no close sent), but its partly filled
    entry is cancelled by its id. Round 19 left it working, untracked."""
    broker, ks = _held_back(case, ("lands",) * 5)
    body, counts, _a = await _operator_press(ks)
    assert broker.close_calls == []
    assert ("cancel", "ent-7", "landed") in broker.events
    assert broker.status == "canceled"
    assert counts["pending_entries_rest_working"] == 0
    assert body["complete"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("case", _HELD)
async def test_a_held_back_booked_rows_entry_its_cancel_cannot_end_is_reported_working(kill_log, case):
    broker, ks = _held_back(case, ("fail",) * 5)
    body, counts, _a = await _operator_press(ks)
    assert broker.close_calls == []
    assert broker.status == "partially_filled"
    assert ("cancel", "ent-7", "failed") in broker.events
    assert counts["pending_entries_rest_working"] == 1
    # the row once (and, guards unread, the untracked-order records once)
    assert counts["unverified"] == (2 if case == "guards_unread" else 1)
    _in_body(body["note"] or "", _REST_CLAUSE)
    assert list(ks._entry_rest_working) == ["id:7"]


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_ok", [True, False], ids=["lands", "fails"])
async def test_a_row_the_budget_never_reached_has_its_working_entry_cancelled(kill_log, monkeypatch, cancel_ok):
    """The skeptic's case: AAA's close takes 0.6 s against a 0.3 s budget,
    so BBB is not reached. BBB's partly filled entry is still cancelled by
    its id and read. Round 19: never cancelled, tracked or reported."""
    broker = _SlowClose()
    broker.add("ent-7", "AAA", qty=10, filled=4, status="partially_filled", n=7)
    broker.add("ent-8", "BBB", qty=10, filled=4, status="partially_filled", n=8)
    if not cancel_ok:
        broker.cancel_steps["ent-8"] = ["fail"] * 5
    broker.close_delay["AAA"] = 0.6
    monkeypatch.setattr(ks_mod, "KILL_FLATTEN_BUDGET_S", 0.3)
    _book, ks = _press_switch(broker, [_booked(7, "AAA"), _booked(8, "BBB")])
    body, counts, _a = await _operator_press(ks)
    assert counts["not_attempted"] == 1
    assert ("cancel", "ent-8", "landed" if cancel_ok else "failed") in broker.calls()
    if cancel_ok:
        assert broker.orders["ent-8"].status == "canceled"
        assert counts["orders_canceled"] == 2
        assert counts["unverified"] == 1
    else:
        assert broker.orders["ent-8"].status == "partially_filled"
        assert counts["pending_entries_rest_working"] == 1
        assert (body["note"] or "").count(_REST_CLAUSE) == 1
    assert body["complete"] is False


# ─────────────── 3. RK19-3 / CLM19-KILL-1: the kill did not close its trade ───────────────


_REST_UNREAD_NOT_CLOSED_1 = (
    "; part of an entry order may still be working at the broker and could "
    "fill, and it could not be read, so what it filled is unknown; the kill "
    "did not close its trade, so its position may still be open (check your "
    "broker's positions and open orders)"
)


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["legs_unreadable", "close_failed"])
async def test_an_unread_working_entry_of_a_trade_the_kill_did_not_close_says_so(kill_log, why):
    """Round 19 named 'shares it filled past what was closed' though
    nothing was closed."""
    kw = (
        dict(nested_fails=True, cancels=("fail",), reads=("fail",) * 5)
        if why == "legs_unreadable"
        else dict(fail_closes=50, cancels=("fail",) * 5, after_close=("fail",) * 20)
    )
    _book, broker, ks = _switch16(_entered(4), **kw)
    body, counts, _a = await _operator_press(ks)
    assert broker.close_calls == []
    note = body["note"] or ""
    assert "past what was closed" not in note
    _in_body(note, _REST_UNREAD_NOT_CLOSED_1)
    assert counts["pending_entries_rest_working_unread"] == 1
    assert counts["pending_entries_rest_working_unread_not_closed_by_kill"] == 1


@pytest.mark.asyncio
async def test_a_held_back_rows_unread_entry_is_not_said_to_have_no_close_out(kill_log):
    """The skeptic's case: a close is in flight elsewhere (the claim was
    refused), and the entry can be neither cancelled nor read. The note
    says the kill did not close the trade and names the close in flight;
    it never says no close went out."""
    broker, ks = _held_back("claim_refused", ("fail",) * 5, reads=("fail",) * 20)
    body, counts, _a = await _operator_press(ks)
    note = body["note"] or ""
    assert "no close went out" not in note
    assert note.count(_REST_UNREAD_NOT_CLOSED_1) == 1
    assert note.count(_IN_FLIGHT_1_PART) == 1
    assert counts["closes_in_flight_held_back"] == 1


async def _note20(**extra) -> str:
    counts = _counts(**{
        "pending_entries_breaker_refused": 0, "pending_entries_unverified": 0, **extra,
    })
    body = await kill_endpoint(_request(kill_switch=_CountsSwitch(counts)))
    return body["note"] or ""


_NOT_CLOSED_FORMS = {
    "one_of_one": ((1, 1, 1), _REST_UNREAD_NOT_CLOSED_1),
    "two_one_not_closed": (
        (2, 1, 1),
        _REST_WORKING_2 + "; one of them could not be read and the kill did not "
        "close its trade, so what it filled is unknown and its position may "
        "still be open (check your broker's positions)",
    ),
    "three_two_unread_one_not_closed": (
        (3, 2, 1),
        "; parts of 3 entry orders may still be working at the broker and could "
        "fill (check the open orders at your broker)" + _ONE_OF_THEM_UNREAD
        + "; another could not be read and the kill did not close its trade, so "
        "what it filled is unknown and its position may still be open (check "
        "your broker's positions)",
    ),
    "three_three_unread_two_not_closed": (
        (3, 3, 2),
        "; parts of 3 entry orders may still be working at the broker and could "
        "fill (check the open orders at your broker)" + _ONE_OF_THEM_UNREAD
        + "; 2 others could not be read and the kill did not close their trades, "
        "so what they filled is unknown and their positions may still be open "
        "(check your broker's positions)",
    ),
    "not_closed_capped_by_unread": ((2, 1, 5), None),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_NOT_CLOSED_FORMS))
async def test_the_rest_clause_names_unread_entries_of_trades_the_kill_did_not_close(case):
    (w, u, n), clause = _NOT_CLOSED_FORMS[case]
    note = await _note20(
        pending_entries_rest_working=w, pending_entries_rest_working_unread=u,
        pending_entries_rest_working_unread_not_closed_by_kill=n, unverified=w,
    )
    if clause is None:
        clause = _NOT_CLOSED_FORMS["two_one_not_closed"][1]
    _in_body(note, clause)
    assert note.count(clause) == 1
    if n >= u:
        assert "past what was closed" not in note


# ─────────────── 4. RK19-4 / R19-BRK-DOUBLE: one entry, one breaker count ───────────────


@pytest.mark.asyncio
async def test_a_re_press_counts_one_breaker_refused_entry_once(kill_log):
    """Round 19: the row-loop settle and the post-close cancel each added
    1 (count 2 for one entry)."""
    _book, broker, ks = _switch16(_pending(), fail_closes=3, cancels=("fail",))
    await _engage(ks)
    assert list(ks._entry_rest_working) == ["id:7"]
    broker._trip()
    broker.cancels = ["circuit"] * 6
    broker.reads = ["circuit"] * 6
    body, counts, _a = await _operator_press(ks)
    assert counts["pending_entries_breaker_refused"] == 1
    assert counts["pending_entries_rest_working"] == 1
    note = body["note"] or ""
    _in_body(note, _BREAKER_1)
    assert "2 entry orders may not have been cancelled" not in note


# ─────────────── 5. a by-id cancel refused because the order ended ───────────────


@pytest.mark.asyncio
async def test_a_by_id_cancel_refused_as_ended_is_logged_as_a_refusal(kill_log):
    # P.103 (K2) — the list stays unreadable (the snapshot and the re-read
    # before the post-close cancels): a list that answered would show the
    # ended entry is not open, and no cancel would be sent at all.
    broker = _Orders(list_fails=2)
    broker.add("ent-7", "AAA", qty=4, filled=4, status="filled", n=7)
    _book, ks = _press_switch(broker, [_booked(7, "AAA")])
    await _operator_press(ks)
    assert ("cancel", "ent-7", "refused") in broker.calls()
    refused = _logged(kill_log, "kill.entry_cancel_by_id_refused")
    assert [(kw["order"], kw["err"]) for kw in refused] == [("ent-7", "422 order is not cancelable")]
    assert "kill.entry_cancel_by_id_err" not in kill_log.events


# ─────────────── 6. RK19-6: an engage over this mode's own killed row ───────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("own,rider", [("DEMO", "PAPER"), ("PAPER", "DEMO")])
async def test_an_engage_over_its_own_killed_row_keeps_the_other_modes_kill(kill_log, own, rider):
    rider_kill = {"killed": True, "reason": "operator_kill_via_ui",
                  "ts": "2026-09-21T11:00:00+00:00"}
    es = _ES(kill_paused={
        "killed": True, "reason": "DAILY_LOSS_5PCT", "ts": "2026-09-21T10:00:00+00:00",
        "mode": own, "other_modes": {rider: dict(rider_kill)},
    })
    ks = _mode_switch(own, es)
    assert ks.killed is False  # un-killed in memory, its own stamp still on the row
    await ks.engage(reason="operator_kill_via_ui")
    row = es.d["kill_paused"]
    assert kill_row_applies_to_mode(row, rider) is True
    assert row["mode"] == own and row["killed"] is True
    assert row["reason"] == "operator_kill_via_ui"
    assert row["other_modes"] == {rider: rider_kill}
    assert kill_row_applies_to_mode(row, own) is True
    kept = _logged(kill_log, "kill.persist_kept_other_mode_kills")
    assert [kw["kept"] for kw in kept] == [[rider]]


# ─────────────── 7. RK19-7: a LIVE Start whose read fails keeps the row ───────────────


class _ReadFails(_ES):
    def __init__(self, **d):
        super().__init__(**d)
        self.get_fails = 1

    async def get(self, k):
        if self.get_fails > 0:
            self.get_fails -= 1
            raise RuntimeError("database is locked")
        return await super().get(k)


_PAPER_ROW = {"killed": True, "reason": "operator_kill_via_ui", "ts": "t1", "mode": "PAPER"}
_LIVE_ROW = {
    "killed": True, "reason": "operator_kill_via_ui", "ts": "t2", "mode": "LIVE",
    "other_modes": {"PAPER": {"killed": True, "reason": "DRAWDOWN_KILL", "ts": "t1"}},
}


@pytest.mark.asyncio
@pytest.mark.parametrize("stored", [_PAPER_ROW, _LIVE_ROW], ids=["paper_stamp", "live_with_paper_rider"])
async def test_a_live_start_whose_read_fails_keeps_the_other_modes_kill(kill_log, stored):
    """Round 19 wrote {killed: False, mode: LIVE} over the row and erased
    PAPER's kill. Now the row is left alone (the in-memory kill is lifted:
    the operator pressed Start)."""
    es = _ReadFails(kill_paused=dict(stored))
    ks = _mode_switch("LIVE", es)
    ks.restore_killed_state(True, "operator_kill_via_ui")
    await ks.reset()
    assert es.d["kill_paused"] == stored
    assert kill_row_applies_to_mode(es.d["kill_paused"], "PAPER") is True
    assert ks.killed is False
    logged = _logged(kill_log, "kill.reset_preserved_row_unreadable")
    assert [kw["mode"] for kw in logged] == ["LIVE"]
