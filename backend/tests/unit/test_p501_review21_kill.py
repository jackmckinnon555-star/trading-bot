"""P.103 — the kill switch (round-20 review findings).

1. K1 (kill#0) — the post-close entry cancels sent inside the grace had no
   stop: failing ones could open the broker's circuit breaker ahead of the
   verify, which then did not re-send a failed close (a position with no
   stop). They now stop at the first that fails for a reason other than the
   order having ended, or while the breaker is waiting; the rest go out
   after the verify's re-sent closes (``kill.entry_cancels_deferred``).
2. K2 (kill#1) — with the open-order list unreadable at the start of the
   flatten, every booked entry was flagged and cancelled by id before the
   list was read again; refused cancels used up the grace and the residual
   sweep never cancelled an orphan unfilled entry. The list is now read
   again BEFORE those cancels, and an entry flagged only because the list
   was unreadable, and not open in the fresh list, is not cancelled.
3. K3 (kill#3, claims#1) — a close the broker accepted and then ended with
   nothing filled, not re-sent, still counted as "closed by the kill": the
   note said "shares it filled past what was closed" when nothing was
   closed. It now reads as a trade the kill did not close.
4. T2 (tests#2) — pin: an ended-order refusal (404/422) does not stop the
   deferred cancels.

Each test fails on the pre-P.103 code unless labelled pin or control.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import app.modules.executor.kill_switch as ks_mod
import app.modules.executor.paper as paper_mod
import app.modules.market_data.alpaca_client as ac
import pytest

from tests.unit.test_p501_review11_kill import _TAG
from tests.unit.test_p501_review6_kill import _row as _krow
from tests.unit.test_p501_review7_kill import _KwLogSpy
from tests.unit.test_p501_review13_kill import _engage, _operator_press
from tests.unit.test_p501_review15_kill import _logged
from tests.unit.test_p501_review19_kill import _Orders, _booked, _press_switch
from tests.unit.test_p501_review20_kill import _Brk, _SlowClose


@pytest.fixture(autouse=True)
def _tag(monkeypatch):
    """As tests/unit/test_p501_review19_kill.py: this install's order prefix,
    no leg-release wait, the production 60 s budget, no rest-poll wait."""
    monkeypatch.setattr(ac, "_INSTANCE_TAG", _TAG)
    monkeypatch.setattr(paper_mod, "LEG_RELEASE_POLL_S", 0.0)
    monkeypatch.setattr(ks_mod, "KILL_FLATTEN_BUDGET_S", 60.0)
    monkeypatch.setattr(ks_mod, "KILL_REST_CONFIRM_POLL_S", 0.0)


@pytest.fixture
def kill_log(monkeypatch):
    spy = _KwLogSpy()
    monkeypatch.setattr(ks_mod, "log", spy)
    return spy


# ─────────────── 1. K1: in-grace cancels stop at the first failure ───────────────


@pytest.mark.asyncio
async def test_failing_in_grace_cancels_do_not_stop_a_failed_close_being_re_sent(kill_log):
    """Press 1 leaves ent-7 and ent-8 working (every cancel fails) and CCC's
    close failed. The re-press runs well inside its budget and grace: CCC's
    close fails once more, then the in-grace cancels go out. Before: both
    failing cancels were sent, the third consecutive failure opened the
    breaker, and the verify did not re-send CCC's close (positions_closed 0,
    breaker_open True). Now the first failing cancel stops the pass, ent-8's
    cancel waits for the verify, CCC's close is re-sent and lands."""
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
    broker.model = True
    mark = len(broker.events)
    lmark = len(kill_log.records)
    body, counts, _a = await _operator_press(ks)
    calls = broker.calls(mark)
    assert ("close", "CCC", 3) in calls
    assert counts["positions_closed"] == 1
    assert counts["breaker_open"] is False
    # the first cancel fails in the grace; ent-8's goes out after the close
    cancels = [c for c in calls if c[0] == "cancel"]
    assert cancels[0] == ("cancel", "ent-7", "failed")
    assert calls.index(("close", "CCC", 3)) < calls.index(("cancel", "ent-8", "failed"))
    press_log = [e for e, _kw in kill_log.records[lmark:]]
    assert press_log.count("kill.entry_cancels_deferred") == 1
    assert counts["pending_entries_rest_working"] == 2
    assert body["complete"] is False


@pytest.mark.asyncio
async def test_pin_an_ended_order_refusal_does_not_stop_the_in_grace_cancels(kill_log):
    """pin — ent-7's cancel is refused 404 (the order ended), which is not
    a broker failure: ent-8's cancel is still sent in the grace."""
    broker = _Brk()
    broker.add("ent-7", "AAA", qty=10, filled=4, status="partially_filled", n=7)
    broker.add("ent-8", "BBB", qty=10, filled=4, status="partially_filled", n=8)
    broker.cancel_steps["ent-7"] = ["fail", "fail", "missing"]
    broker.cancel_steps["ent-8"] = ["fail", "fail"]
    broker.close_fail["CCC"] = 4
    _book, ks = _press_switch(
        broker, [_booked(7, "AAA"), _booked(8, "BBB"), _krow(9, "CCC", qty=3)],
    )
    await _engage(ks)
    broker.model = True
    mark = len(broker.events)
    lmark = len(kill_log.records)
    _body, counts, _a = await _operator_press(ks)
    calls = broker.calls(mark)
    assert ("cancel", "ent-7", "refused") in calls
    assert ("cancel", "ent-8", "landed") in calls
    press_log = [e for e, _kw in kill_log.records[lmark:]]
    assert "kill.entry_cancels_deferred" not in press_log


@pytest.mark.asyncio
async def test_pin_an_ended_order_refusal_does_not_stop_the_late_cancels(kill_log, monkeypatch):
    """pin (tests#2) — past the grace, ent-7's deferred cancel is refused
    422 (it filled just before the cancel arrived): that is not a failure,
    so ent-8's deferred cancel is still sent."""
    broker = _SlowClose()
    broker.add("ent-7", "AAA", qty=10, filled=4, status="partially_filled", n=7)
    broker.add("ent-8", "BBB", qty=10, filled=4, status="partially_filled", n=8)
    broker.cancel_steps["ent-7"] = ["fail", "fail", "fills"]
    broker.cancel_steps["ent-8"] = ["fail", "fail"]
    broker.close_fail["CCC"] = 2
    _book, ks = _press_switch(
        broker, [_booked(7, "AAA"), _booked(8, "BBB"), _krow(9, "CCC", qty=3)],
    )
    await _engage(ks)
    monkeypatch.setattr(ks_mod, "KILL_FLATTEN_BUDGET_S", 0.3)
    monkeypatch.setattr(ks_mod, "KILL_RESIDUAL_GRACE_S", 0.3)
    broker.close_delay["CCC"] = 1.0
    mark = len(broker.events)
    _body, _counts, _a = await _operator_press(ks)
    assert [c for c in broker.calls(mark) if c[0] == "cancel"] == [
        ("cancel", "ent-7", "refused"), ("cancel", "ent-8", "landed"),
    ]
    assert _logged(kill_log, "kill.late_entry_cancels_stopped") == []


# ─────────────── 2. K2: the order list is read again before those cancels ───────────────


class _SlowCancel(_SlowClose):
    """_SlowClose whose cancels each take ``cancel_delay`` seconds."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.cancel_delay = 0.0

    async def cancel_order(self, oid):
        if self.cancel_delay:
            await asyncio.sleep(self.cancel_delay)
        return await super().cancel_order(oid)


@pytest.mark.asyncio
async def test_an_orphan_entry_is_still_cancelled_when_the_list_was_unreadable_at_the_start(
    kill_log, monkeypatch,
):
    """The open-order list fails at the start of the flatten, and the budget
    runs out after row 1 (its close is slow), leaving rows 2..8 unreached.
    Their entries all filled long ago (ended). This install also has an
    unfilled entry of no trade, orph-99. Before: each unreached entry was
    cancelled by id first (each refused 422, 0.2 s each), which used up the
    grace, so the list was never read again and orph-99 stayed working (it
    could fill after the kill). Now the list is read again first; the ended
    entries are not in it and get no cancel, and the sweep cancels orph-99."""
    broker = _SlowCancel(list_fails=1)
    rows = [_krow(1, "SYM1", qty=4, alpaca_order_id="ent-1")]
    broker.add("ent-1", "SYM1", qty=4, filled=4, status="filled", n=1)
    for n in range(2, 9):
        broker.add(f"ent-{n}", f"SYM{n}", qty=4, filled=4, status="filled", n=n)
        rows.append(_booked(n, f"SYM{n}"))
    broker.add("orph-99", "ZZZ", qty=5, filled=0, status="new", n=99)
    broker.close_delay["SYM1"] = 0.35
    broker.cancel_delay = 0.2
    monkeypatch.setattr(ks_mod, "KILL_FLATTEN_BUDGET_S", 0.3)
    monkeypatch.setattr(ks_mod, "KILL_RESIDUAL_GRACE_S", 1.0)
    _book, ks = _press_switch(broker, rows)
    out = await _engage(ks)
    assert broker.orders["orph-99"].status == "canceled"
    assert out["residual_entries_canceled"] == 1
    assert out["open_orders_unread"] == 0
    entry_cancels = [c for c in broker.calls() if c[0] == "cancel" and c[1].startswith("ent-")]
    assert entry_cancels == []


@pytest.mark.asyncio
async def test_control_an_entry_still_open_in_the_fresh_list_is_cancelled(kill_log, monkeypatch):
    """control — the same press, but row 2's entry is still partly filled
    and working: it is in the fresh list, so it is cancelled by its id."""
    broker = _SlowCancel(list_fails=1)
    rows = [_krow(1, "SYM1", qty=4, alpaca_order_id="ent-1")]
    broker.add("ent-1", "SYM1", qty=4, filled=4, status="filled", n=1)
    broker.add("ent-2", "SYM2", qty=10, filled=4, status="partially_filled", n=2)
    rows.append(_booked(2, "SYM2"))
    broker.close_delay["SYM1"] = 0.35
    monkeypatch.setattr(ks_mod, "KILL_FLATTEN_BUDGET_S", 0.3)
    monkeypatch.setattr(ks_mod, "KILL_RESIDUAL_GRACE_S", 1.0)
    _book, ks = _press_switch(broker, rows)
    await _engage(ks)
    assert ("cancel", "ent-2", "landed") in broker.calls()
    assert broker.orders["ent-2"].status == "canceled"


# ─────────────── 3. K3: a close that ended with nothing filled ───────────────


class _EndedClose(_Orders):
    """_Orders whose close of a symbol in ``ended`` is accepted and then
    ends with nothing filled (a read says rejected, 0 filled)."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.ended: set = set()
        self._ended_ids: set = set()

    async def close_position(self, symbol, qty=None):
        out = await super().close_position(symbol, qty)
        if symbol in self.ended:
            self._ended_ids.add(out.id)
        return out

    async def get_order(self, oid, *, nested=False):
        if str(oid) in self._ended_ids:
            return SimpleNamespace(id=str(oid), status="rejected", filled_qty=0,
                                   qty=1, filled_avg_price=None, legs=[])
        return await super().get_order(oid, nested=nested)


@pytest.mark.asyncio
async def test_a_close_that_ended_unfilled_is_not_counted_as_closed_by_the_kill(
    kill_log, monkeypatch,
):
    """Row 1 AAA: its close is accepted, then the broker ends it with
    nothing filled; the budget has run out (row 2 was not reached), so the
    verify does not re-send it. AAA's entry is partly filled and still
    working, and its reads fail. Before: the close counted as 'closed by the
    kill', so the note said shares filled 'past what was closed' are
    unknown. Now it reads as a trade the kill did not close."""
    broker = _EndedClose()
    broker.add("ent-1", "AAA", qty=10, filled=4, status="partially_filled", n=1)
    broker.cancel_steps["ent-1"] = ["fail"] * 10
    broker.read_steps["ent-1"] = ["fail"] * 10
    broker.ended.add("AAA")
    rows = [_booked(1, "AAA"), _booked(2, "BBB")]
    orig_close = broker.close_position

    async def _slow_close(symbol, qty=None):
        out = await orig_close(symbol, qty)
        await asyncio.sleep(0.35)
        return out

    broker.close_position = _slow_close  # type: ignore[method-assign]
    monkeypatch.setattr(ks_mod, "KILL_FLATTEN_BUDGET_S", 0.3)
    monkeypatch.setattr(ks_mod, "KILL_RESIDUAL_GRACE_S", 0.3)
    _book, ks = _press_switch(broker, rows)
    out = await _engage(ks)
    assert ks._row_closed_by_kill("id:1") is False
    assert out["pending_entries_rest_working_unread_not_closed_by_kill"] == 1


@pytest.mark.asyncio
async def test_control_a_close_that_filled_is_still_closed_by_the_kill(kill_log):
    """control — the same row whose close fills."""
    broker = _EndedClose()
    broker.add("ent-1", "AAA", qty=10, filled=4, status="partially_filled", n=1)
    broker.cancel_steps["ent-1"] = ["fail"] * 10
    broker.read_steps["ent-1"] = ["fail"] * 10
    _book, ks = _press_switch(broker, [_booked(1, "AAA")])
    await _engage(ks)
    assert ks._row_closed_by_kill("id:1") is True
