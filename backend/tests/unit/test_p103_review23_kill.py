"""P.103 round 23 — the kill switch after review round 2.

kill#0: round 22 (R1) deferred the orphan-entry sweep's cancels at its
first failure even when the verify had no close to re-send or read (no open
trade, a failed book read, every trade held back). The deferral protected
nothing, and the late sweep's stop at its first failure left entry orders
working that round 21 cancelled. A failure now defers the rest only when a
close was sent this press and the broker can be asked about it.
kill#1: the same trigger left a held-back trade's unfilled entry uncancelled.

The rest pin round-22 behaviour the review found untested (tests#0, #1, #2
and #6 in the round-2 review): a TIMED-OUT sweep cancel defers the rest; the
late sweep stops at its own first failure (a 500 or a timeout); a late-swept
order that filled before its cancel landed is read and reported; and R2's
second path (a trade whose executor close finished during the press).

Tests named ``test_pin_`` pass on the round-22 code too and hold that
behaviour in place; every other test fails on the round-22 code.
"""
from __future__ import annotations

from types import SimpleNamespace

import app.modules.executor.kill_switch as ks_mod
import app.modules.executor.paper as paper_mod
import app.modules.market_data.alpaca_client as ac
import pytest
from app.modules.executor.kill_switch import KillSwitch

from tests.unit.test_p501_review11_kill import _TAG
from tests.unit.test_p501_review6_kill import _Book
from tests.unit.test_p501_review6_kill import _row as _krow
from tests.unit.test_p501_review7_kill import _KwLogSpy
from tests.unit.test_p501_review13_kill import _engage, _operator_press
from tests.unit.test_p501_review19_kill import _booked, _press_switch
from tests.unit.test_p501_review21_kill import _SlowCancel
from tests.unit.test_p501_review22_kill import (
    _cancel_index,
    _FaithfulBrk,
    _two_working_entries_and_a_failed_close,
)


@pytest.fixture(autouse=True)
def _tag(monkeypatch):
    """As tests/unit/test_p501_review22_kill.py."""
    monkeypatch.setattr(ac, "_INSTANCE_TAG", _TAG)
    monkeypatch.setattr(paper_mod, "LEG_RELEASE_POLL_S", 0.0)
    monkeypatch.setattr(ks_mod, "KILL_FLATTEN_BUDGET_S", 60.0)
    monkeypatch.setattr(ks_mod, "KILL_REST_CONFIRM_POLL_S", 0.0)


@pytest.fixture
def kill_log(monkeypatch):
    spy = _KwLogSpy()
    monkeypatch.setattr(ks_mod, "log", spy)
    return spy


def _events(kill_log, since=0):
    return [e for e, _kw in kill_log.records[since:]]


def _kw(kill_log, event, since=0):
    return [kw for e, kw in kill_log.records[since:] if e == event]


# ─────────────── 1. kill#0: no close to verify, no deferral ───────────────


class _BookReadFails(_Book):
    """The open-trades read fails (a locked database): the kill has no rows,
    so every live entry of this install is an orphan to the sweep."""

    async def list_open(self, **kwargs):
        raise RuntimeError("database is locked")


@pytest.mark.asyncio
@pytest.mark.parametrize("book_kind", ["no_rows", "book_read_failed"])
async def test_with_no_close_to_verify_a_failed_orphan_cancel_does_not_stop_the_sweep(
    kill_log, book_kind,
):
    """The reviewer's probe. Six unfilled entries of this install and no
    open trade (or an unreadable book); orph-1's and orph-3's cancels get a
    transient 500, the others land (a success resets the breaker's count).
    Round 22: orph-1 failed, so orph-2..6 were deferred behind a verify
    that had nothing to do; the late sweep cancelled orph-2, stopped at
    orph-3 and never sent orph-4..6 (5 left working). Now the sweep sends
    them all in the grace, as round 21 did: only the two that failed are
    left working, and both are reported."""
    broker = _FaithfulBrk()
    book = _Book([]) if book_kind == "no_rows" else _BookReadFails([])
    ks = KillSwitch(alpaca=broker, trades_repo=book, mode="LIVE", executor=None)  # type: ignore[arg-type]
    ks._verify_delay_s = 0.0
    for i in range(1, 7):
        broker.add(f"orph-{i}", "ZZZ", qty=5, filled=0, status="new", n=90 + i)
    broker.cancel_steps["orph-1"] = ["fail"]
    broker.cancel_steps["orph-3"] = ["fail"]
    broker.model = True
    out = await _engage(ks)
    calls = broker.calls()
    for i in (2, 4, 5, 6):
        assert ("cancel", f"orph-{i}", "landed") in calls, calls
        assert broker.orders[f"orph-{i}"].status == "canceled"
    assert ("cancel", "orph-1", "failed") in calls
    assert ("cancel", "orph-3", "failed") in calls
    assert out["residual_entries_canceled"] == 4
    assert out["residual_entries_uncancelled"] == 2
    assert "kill.residual_entry_cancels_deferred" not in _events(kill_log)
    assert "kill.late_residual_cancels_stopped" not in _events(kill_log)


@pytest.mark.asyncio
async def test_a_held_back_trades_entry_is_still_cancelled_when_orphan_cancels_fail(kill_log):
    """kill#1's probe. Row 7 is PENDING_FILL; its re-read fails, so the row
    is held back and nothing but the sweep cancels its unfilled entry
    (ent-7). Two orphan entries' cancels each fail once. Round 22: orph-1
    failed, so orph-2 and ent-7 were deferred; orph-2's late cancel failed
    and ent-7 was never sent (it could fill after the kill, and no row held
    it). Now there is no close to verify, so the sweep sends ent-7's cancel
    in the grace, as round 21 did."""
    broker = _FaithfulBrk()
    for i in (1, 2):
        broker.add(f"orph-{i}", "ZZZ", qty=5, filled=0, status="new", n=90 + i)
        broker.cancel_steps[f"orph-{i}"] = ["fail"]
    broker.add("ent-7", "AAA", qty=10, filled=0, status="new", n=7)
    row = _krow(7, "AAA", sm_state="PENDING_FILL", alpaca_order_id="ent-7")
    book = _Book([row], get_errors=[RuntimeError("database is locked")])
    ks = KillSwitch(alpaca=broker, trades_repo=book, mode="LIVE", executor=None)  # type: ignore[arg-type]
    ks._verify_delay_s = 0.0
    broker.model = True
    out = await _engage(ks)
    calls = broker.calls()
    assert "kill.row_unreadable_not_sent" in _events(kill_log)
    assert ("cancel", "ent-7", "landed") in calls, calls
    assert broker.orders["ent-7"].status == "canceled"
    assert out["residual_entries_uncancelled"] == 2


@pytest.mark.asyncio
async def test_pin_with_a_close_to_verify_a_failed_orphan_cancel_still_defers_the_rest(kill_log):
    """pin — the round-22 rule where it protects something: CCC's close
    failed, so after orph-90's cancel fails the rest wait behind the verify
    and its re-sent close."""
    broker = _FaithfulBrk()
    broker.close_fail["CCC"] = 4
    _book, ks = _press_switch(broker, [_krow(9, "CCC", qty=3)])
    await _engage(ks)
    for i in range(3):
        broker.add(f"orph-{90 + i}", "ZZZ", qty=5, filled=0, status="new", n=90 + i)
    broker.cancel_steps["orph-90"] = ["fail"]
    broker.model = True
    broker.fails = 0
    mark = len(broker.events)
    lmark = len(kill_log.records)
    _body, counts, _a = await _operator_press(ks)
    calls = broker.calls(mark)
    close_at = calls.index(("close", "CCC", 3))
    assert _cancel_index(calls, "orph-90") < close_at < _cancel_index(calls, "orph-91"), calls
    assert _kw(kill_log, "kill.residual_entry_cancels_deferred", lmark)[0]["count"] == 2
    assert counts["positions_closed"] == 1


# ─────────────── 2. tests#0: a TIMED-OUT sweep cancel defers the rest ───────────────


@pytest.mark.asyncio
async def test_pin_a_timed_out_sweep_cancel_defers_the_rest_behind_the_re_sent_close(kill_log):
    """pin (round 22's R1, now tested for its likeliest trigger) — CCC's
    close failed and three orphan entries' cancels time out. orph-90's
    timeout defers the other two, so CCC's close is re-sent before they go
    out and the breaker stays closed. Without the stop on a timeout the
    three timeouts opened the breaker and CCC's close was never re-sent (a
    position with no stop) with the whole suite green."""
    broker = _FaithfulBrk()
    broker.close_fail["CCC"] = 4
    _book, ks = _press_switch(broker, [_krow(9, "CCC", qty=3)])
    await _engage(ks)
    for i in range(3):
        oid = f"orph-{90 + i}"
        broker.add(oid, "ZZZ", qty=5, filled=0, status="new", n=90 + i)
        broker.cancel_steps[oid] = ["timeout"]
    broker.model = True
    broker.fails = 0
    mark = len(broker.events)
    lmark = len(kill_log.records)
    _body, counts, _a = await _operator_press(ks)
    calls = broker.calls(mark)
    assert ("cancel", "orph-90", "timed_out") in calls, calls
    close_at = calls.index(("close", "CCC", 3))
    assert _cancel_index(calls, "orph-90") < close_at < _cancel_index(calls, "orph-91"), calls
    assert counts["positions_closed"] == 1
    assert counts["breaker_open"] is False
    assert _kw(kill_log, "kill.residual_entry_cancels_deferred", lmark)[0]["count"] == 2


# ─────────────── 3. tests#2: the late sweep's own stop ───────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("late_step", ["fail", "timeout"])
async def test_pin_the_late_sweep_stops_at_its_own_first_failed_cancel(kill_log, late_step):
    """pin — orph-90's cancel fails in the grace, so orph-91..93 are
    deferred. After the verify has re-sent CCC's close, orph-91's late
    cancel fails (or times out): the late sweep stops there, orph-92 and
    orph-93 are not sent (so no failures can open the breaker) and are
    still read and reported."""
    broker = _FaithfulBrk()
    broker.close_fail["CCC"] = 4
    _book, ks = _press_switch(broker, [_krow(9, "CCC", qty=3)])
    await _engage(ks)
    for i in range(4):
        oid = f"orph-{90 + i}"
        broker.add(oid, "ZZZ", qty=5, filled=0, status="new", n=90 + i)
        broker.cancel_steps[oid] = ["fail"]
    broker.cancel_steps["orph-91"] = [late_step]
    broker.model = True
    broker.fails = 0
    mark = len(broker.events)
    lmark = len(kill_log.records)
    _body, counts, _a = await _operator_press(ks)
    calls = broker.calls(mark)
    assert ("close", "CCC", 3) in calls
    assert _cancel_index(calls, "orph-91") > calls.index(("close", "CCC", 3))
    assert not any(c[0] == "cancel" and c[1] in ("orph-92", "orph-93") for c in calls), calls
    stopped = _kw(kill_log, "kill.late_residual_cancels_stopped", lmark)
    assert len(stopped) == 1 and stopped[0]["not_sent"] == 2
    read = {kw["order"]: kw["how"] for kw in _kw(kill_log, "kill.residual_entry_read", lmark)}
    assert read.get("orph-92") == "not_sent" and read.get("orph-93") == "not_sent"
    assert counts["breaker_open"] is False
    # orph-90 and orph-91 still working after a 500; a timed-out cancel
    # reaches the broker here, so orph-91 ended in that case
    expect = 4 if late_step == "fail" else 3
    assert counts["residual_entries_uncancelled"] + counts["residual_entries_unread"] == expect


# ─────────────── 4. tests#1: a late-swept order that filled is reported ───────────────


@pytest.mark.asyncio
async def test_pin_a_late_swept_order_that_filled_first_is_read_and_reported(kill_log):
    """pin — orph-91 is deferred (orph-90's cancel failed) and fills 2
    shares just before its late cancel lands. The read after the late sweep
    finds them: 2 shares no trade holds, reported, and the kill not
    complete. Without that read the shares went unreported."""
    broker = _FaithfulBrk()
    broker.close_fail["CCC"] = 4
    _book, ks = _press_switch(broker, [_krow(9, "CCC", qty=3)])
    await _engage(ks)
    for i in range(2):
        broker.add(f"orph-{90 + i}", "ZZZ", qty=5, filled=0, status="new", n=90 + i)
    broker.cancel_steps["orph-90"] = ["fail"]
    broker.read_steps["orph-91"] = [("canceled", 2)]
    broker.model = True
    broker.fails = 0
    mark = len(broker.events)
    lmark = len(kill_log.records)
    body, counts, _a = await _operator_press(ks)
    calls = broker.calls(mark)
    assert ("cancel", "orph-91", "landed") in calls, calls
    reads = [kw for kw in _kw(kill_log, "kill.residual_entry_read", lmark) if kw["order"] == "orph-91"]
    assert reads and reads[0]["how"] == "accepted" and reads[0]["filled_qty"] == 2
    assert counts["residual_entries_filled_unowned"] == 1
    assert body["complete"] is False


# ─────────────── 5. tests#6: R2 when the executor's close finished ───────────────


def _finished_executor(*ids):
    asked: list = []

    async def verdict(row):
        asked.append(int(row.id))
        return "finished"

    return SimpleNamespace(
        _close_unverified={i: {} for i in ids}, close_guard_verdict=verdict, asked=asked,
    )


@pytest.mark.asyncio
async def test_pin_entries_of_trades_whose_close_finished_are_checked_against_the_fresh_list(
    kill_log, monkeypatch,
):
    """pin (R2's second path) — the open-order list fails at the start; the
    executor's closes of rows 7 and 8 finished during the press (their
    guards say 'finished'; their entries filled long ago); orph-9 is an
    unfilled entry of this install with no trade. Cancels are slow (0.45 s
    each) against a 0.5 s grace. Without R2 on this path, ent-7 and ent-8
    were cancelled by id (each refused 422), the grace ran out, and orph-9
    stayed working."""
    monkeypatch.setattr(ks_mod, "KILL_FLATTEN_BUDGET_S", 0.3)
    monkeypatch.setattr(ks_mod, "KILL_RESIDUAL_GRACE_S", 0.5)
    broker = _SlowCancel(list_fails=1)
    broker.add("ent-7", "AAA", qty=4, filled=4, status="filled", n=7)
    broker.add("ent-8", "BBB", qty=4, filled=4, status="filled", n=8)
    broker.add("orph-9", "CCC", qty=5, filled=0, status="new", n=9)
    broker.cancel_delay = 0.45
    book = _Book([_booked(7, "AAA"), _booked(8, "BBB")])
    ex = _finished_executor(7, 8)
    ks = KillSwitch(alpaca=broker, trades_repo=book, mode="LIVE", executor=ex)  # type: ignore[arg-type]
    ks._verify_delay_s = 0.0
    out = await _engage(ks)
    calls = broker.calls()
    assert sorted(ex.asked) == [7, 8]
    assert not any(c[0] in ("close", "close_failed") for c in calls), calls
    assert not any(c[0] == "cancel" and c[1].startswith("ent-") for c in calls), calls
    assert broker.orders["orph-9"].status == "canceled"
    assert out["residual_entries_canceled"] == 1


# ─────────────── 6. kill#4 / claims#0: the deferral notes ───────────────


@pytest.mark.asyncio
async def test_pin_the_deferral_notes_do_not_promise_that_every_cancel_goes_out(kill_log):
    """pin (round 22's kill#4 note, never checked) — the in-grace deferral
    note says the held-back cancels stop at the first that fails, not that
    they all go out after the re-sent closes."""
    broker = _FaithfulBrk()
    _book, ks = _two_working_entries_and_a_failed_close(broker, ["fail"] * 10)
    await _engage(ks)
    broker.model = True
    broker.fails = 0
    lmark = len(kill_log.records)
    await _operator_press(ks)
    notes = [kw["note"] for kw in _kw(kill_log, "kill.entry_cancels_deferred", lmark)]
    assert notes and all("stopping at the first that fails" in n for n in notes)
