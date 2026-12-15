"""P.103 round 22 — the kill switch after the round-21 review.

R1: the residual sweep (this install's orphan unfilled entries) now stops
and defers the way the in-grace entry cancels do (K1). Round 21 stopped the
in-grace pass at its first failed cancel, but the sweep ran next, still
before the verify, and kept sending cancels into a failing broker: two
failing orphan cancels after one in-grace failure opened the breaker, and
the verify did not re-send a failed close (a position with no stop).

R2: K2's fresh-list check also covers the entries of trades found closed
during the press (closed elsewhere, or their close finished). Round 21
checked only the entries flagged through ``_track_booked_entry``, so these
were still cancelled by id (each refused) and the grace could run out
before the sweep reached an orphan entry.

tests#2: the in-grace pass defers while the breaker is waiting (a K1 branch
round 21 did not test; this test passes on round 21 and pins it).

P.103 round 23 — labels: a test named ``test_pin_`` holds behaviour both
rounds share; the R2 test once named a pin also asserts R2 itself (the
filled entry gets no cancel), so it fails on round 21 and is renamed.
"""
from __future__ import annotations

import asyncio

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
from tests.unit.test_p501_review20_kill import _Brk
from tests.unit.test_p501_review21_kill import _SlowCancel


@pytest.fixture(autouse=True)
def _tag(monkeypatch):
    """As tests/unit/test_p501_review21_kill.py: this install's order
    prefix, no leg-release wait, the production 60 s budget, no rest-poll
    wait."""
    monkeypatch.setattr(ac, "_INSTANCE_TAG", _TAG)
    monkeypatch.setattr(paper_mod, "LEG_RELEASE_POLL_S", 0.0)
    monkeypatch.setattr(ks_mod, "KILL_FLATTEN_BUDGET_S", 60.0)
    monkeypatch.setattr(ks_mod, "KILL_REST_CONFIRM_POLL_S", 0.0)


@pytest.fixture
def kill_log(monkeypatch):
    spy = _KwLogSpy()
    monkeypatch.setattr(ks_mod, "log", spy)
    return spy


class _FaithfulBrk(_Brk):
    """_Brk whose successful open-order list also resets the failure count,
    as the real AlpacaClient.list_orders does (``_note_success``). Without
    this, a failed close followed by the symbol-wide free's list read left
    the count at 1, which the real client does not."""

    async def list_orders(self, *, status="all", limit=100, **kw):
        self._check(("list", status))
        try:
            out = await super().list_orders(status=status, limit=limit, **kw)
        except Exception:
            self._fail()
            raise
        self._ok()
        return out


def _cancel_index(calls, oid):
    return next(i for i, c in enumerate(calls) if c[0] == "cancel" and c[1] == oid)


def _two_working_entries_and_a_failed_close(broker, ent8_steps):
    """Press 1 (the daily-loss breaker's) leaves ent-7 and ent-8 working
    (their cancels fail) and CCC's close failed; as the round-21 K1 test."""
    broker.add("ent-7", "AAA", qty=10, filled=4, status="partially_filled", n=7)
    broker.add("ent-8", "BBB", qty=10, filled=4, status="partially_filled", n=8)
    broker.cancel_steps["ent-7"] = ["fail"] * 10
    broker.cancel_steps["ent-8"] = list(ent8_steps)
    broker.close_fail["CCC"] = 4
    return _press_switch(
        broker, [_booked(7, "AAA"), _booked(8, "BBB"), _krow(9, "CCC", qty=3)],
    )


# ─────────────── 1. R1: the residual sweep stops and defers like K1 ───────────────


@pytest.mark.asyncio
async def test_failing_orphan_cancels_do_not_stop_a_failed_close_being_re_sent(kill_log):
    """The reviewers' corrected trigger. The re-press: CCC's close fails
    (1; the symbol-wide free's list read resets the count, as the real
    client does), ent-7's in-grace cancel fails (1) and stops that pass.
    Two orphan unfilled entries of this install have failing cancels too.
    Before: the sweep sent both (2, 3), the breaker opened, and the verify
    did not re-send CCC's close (positions_closed 0, breaker_open True).
    Now the sweep defers them behind the verify: CCC's close is re-sent and
    lands; ent-8's late cancel fails, so the late passes stop there and the
    orphans are not sent (reported, not cancelled)."""
    broker = _FaithfulBrk()
    _book, ks = _two_working_entries_and_a_failed_close(broker, ["fail"] * 10)
    await _engage(ks)
    for i in range(2):
        oid = f"orph-{90 + i}"
        broker.add(oid, "ZZZ", qty=5, filled=0, status="new", n=90 + i)
        broker.cancel_steps[oid] = ["fail"] * 10
    broker.model = True
    broker.fails = 0
    mark = len(broker.events)
    lmark = len(kill_log.records)
    body, counts, _a = await _operator_press(ks)
    calls = broker.calls(mark)
    assert ("close", "CCC", 3) in calls, calls
    assert counts["positions_closed"] == 1
    assert counts["breaker_open"] is False
    assert not any(c[0] == "cancel" and c[1].startswith("orph-") for c in calls), calls
    press_log = [e for e, _kw in kill_log.records[lmark:]]
    assert press_log.count("kill.residual_entry_cancels_deferred") == 1
    stopped = [kw for e, kw in kill_log.records[lmark:] if e == "kill.late_residual_cancels_stopped"]
    assert len(stopped) == 1 and stopped[0]["not_sent"] == 2
    assert counts["residual_entries_canceled"] == 0
    # both orphans are still reported (working or unread), not hidden
    assert (
        counts["residual_entries_uncancelled"] + counts["residual_entries_unread"]
    ) == 2
    assert body["complete"] is False


@pytest.mark.asyncio
async def test_orphan_cancels_deferred_by_an_in_grace_failure_go_out_after_the_re_sent_close(kill_log):
    """ent-7's in-grace cancel fails, so the sweep defers the orphans'
    cancels (which would land). Before: they were sent in the sweep, ahead
    of the verify. Now they go out after the verify has re-sent CCC's close
    and after ent-8's deferred cancel (which lands), and they land."""
    broker = _FaithfulBrk()
    _book, ks = _two_working_entries_and_a_failed_close(broker, ["fail", "fail"])
    await _engage(ks)
    for i in range(2):
        broker.add(f"orph-{90 + i}", "ZZZ", qty=5, filled=0, status="new", n=90 + i)
    broker.model = True
    broker.fails = 0
    mark = len(broker.events)
    _body, counts, _a = await _operator_press(ks)
    calls = broker.calls(mark)
    close_at = calls.index(("close", "CCC", 3))
    assert close_at < _cancel_index(calls, "ent-8") < _cancel_index(calls, "orph-90"), calls
    assert ("cancel", "orph-90", "landed") in calls
    assert ("cancel", "orph-91", "landed") in calls
    assert counts["residual_entries_canceled"] == 2
    assert counts["breaker_open"] is False
    assert broker.orders["orph-90"].status == "canceled"
    assert broker.orders["orph-91"].status == "canceled"


@pytest.mark.asyncio
async def test_the_sweep_stops_at_its_own_first_failed_cancel(kill_log):
    """No in-grace failure this time (press 1 cancelled nothing it tracks):
    the sweep's own first failed cancel stops it, and the rest go out after
    the verify's re-sent close. Before: the sweep kept sending after the
    failure (three failures there would open the breaker)."""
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
    assert ("cancel", "orph-90", "failed") in calls, calls
    close_at = calls.index(("close", "CCC", 3))
    assert _cancel_index(calls, "orph-90") < close_at < _cancel_index(calls, "orph-91"), calls
    assert ("cancel", "orph-91", "landed") in calls
    assert ("cancel", "orph-92", "landed") in calls
    assert counts["residual_entries_canceled"] == 2
    deferred = [kw for e, kw in kill_log.records[lmark:] if e == "kill.residual_entry_cancels_deferred"]
    assert len(deferred) == 1 and deferred[0]["count"] == 2


@pytest.mark.asyncio
async def test_pin_an_ended_order_refusal_does_not_stop_the_sweep(kill_log):
    """pin — an orphan whose cancel is refused 422 (it filled just before
    the cancel arrived) is not a broker failure: the sweep goes on and the
    next orphan's cancel is sent in the grace, before the verify."""
    broker = _FaithfulBrk()
    broker.close_fail["CCC"] = 4
    _book, ks = _press_switch(broker, [_krow(9, "CCC", qty=3)])
    await _engage(ks)
    broker.add("orph-90", "ZZZ", qty=5, filled=0, status="new", n=90)
    broker.add("orph-91", "ZZZ", qty=5, filled=0, status="new", n=91)
    broker.cancel_steps["orph-90"] = ["fills"]
    broker.model = True
    broker.fails = 0
    mark = len(broker.events)
    lmark = len(kill_log.records)
    _body, _counts, _a = await _operator_press(ks)
    calls = broker.calls(mark)
    assert ("cancel", "orph-90", "refused") in calls
    assert _cancel_index(calls, "orph-91") < calls.index(("close", "CCC", 3)), calls
    assert not any(
        e == "kill.residual_entry_cancels_deferred" for e, _kw in kill_log.records[lmark:]
    )


# ─────────────── 2. R2: K2 also covers trades closed during the press ───────────────


class _ClosedAfterRead(_Book):
    """The book read returns the rows OPEN; their stops sell them before the
    row loop reaches them (the loop's re-read sees them CLOSED)."""

    async def list_open(self, **kwargs):
        out = await super().list_open(**kwargs)
        for r in self.rows.values():
            r.status = "CLOSED"
        return out


@pytest.mark.asyncio
async def test_entries_of_trades_closed_during_the_press_are_checked_against_the_fresh_list(
    kill_log, monkeypatch,
):
    """The reviewers' probe. The open-order list fails at the start; rows 7
    and 8 are closed by their stops during the press (their entries filled
    long ago); orph-9 is an unfilled entry of this install with no trade.
    Cancels are slow (0.45 s each) against a 0.5 s grace. Before: ent-7 and
    ent-8 were cancelled by id (each refused 422), the grace ran out, and
    orph-9 stayed working. Now the fresh list shows they are not open: no
    cancel, and the sweep cancels orph-9."""
    monkeypatch.setattr(ks_mod, "KILL_FLATTEN_BUDGET_S", 0.3)
    monkeypatch.setattr(ks_mod, "KILL_RESIDUAL_GRACE_S", 0.5)
    broker = _SlowCancel(list_fails=1)
    broker.add("ent-7", "AAA", qty=4, filled=4, status="filled", n=7)
    broker.add("ent-8", "BBB", qty=4, filled=4, status="filled", n=8)
    broker.add("orph-9", "CCC", qty=5, filled=0, status="new", n=9)
    broker.cancel_delay = 0.45
    book = _ClosedAfterRead([_booked(7, "AAA"), _booked(8, "BBB")])
    ks = KillSwitch(alpaca=broker, trades_repo=book, mode="LIVE", executor=None)  # type: ignore[arg-type]
    ks._verify_delay_s = 0.0
    out = await _engage(ks)
    calls = broker.calls()
    assert out["closed_elsewhere"] == 2
    assert not any(c[0] == "cancel" and c[1].startswith("ent-") for c in calls), calls
    assert broker.orders["orph-9"].status == "canceled"
    assert out["residual_entries_canceled"] == 1
    assert out["open_orders_unread"] == 0


@pytest.mark.asyncio
async def test_a_closed_trades_entry_still_listed_is_cancelled_and_a_filled_one_is_not(
    kill_log, monkeypatch,
):
    """The same, but ent-7's entry is still open in the fresh list (a partly
    filled entry of a trade its stop sold): it is still cancelled, while
    ent-8, filled and not listed, gets no cancel (R2; round 21 sent one,
    refused 422). P.103 round 23 — renamed: round 22 called this a pin,
    but its second assertion fails on round 21."""
    monkeypatch.setattr(ks_mod, "KILL_FLATTEN_BUDGET_S", 0.3)
    monkeypatch.setattr(ks_mod, "KILL_RESIDUAL_GRACE_S", 5.0)
    broker = _SlowCancel(list_fails=1)
    broker.add("ent-7", "AAA", qty=10, filled=4, status="partially_filled", n=7)
    broker.add("ent-8", "BBB", qty=4, filled=4, status="filled", n=8)
    book = _ClosedAfterRead([_booked(7, "AAA"), _booked(8, "BBB")])
    ks = KillSwitch(alpaca=broker, trades_repo=book, mode="LIVE", executor=None)  # type: ignore[arg-type]
    ks._verify_delay_s = 0.0
    await _engage(ks)
    calls = broker.calls()
    assert ("cancel", "ent-7", "landed") in calls, calls
    assert not any(c[0] == "cancel" and c[1] == "ent-8" for c in calls), calls


# ─────────────── 3. tests#2: the in-grace pass defers while the breaker waits ───────────────


class _BreakerAtClose(_Brk):
    """On the re-press, CCC's first close fails and opens the breaker for
    0.3 s (a broker the rest of the app has been failing on)."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.arm = False

    async def close_position(self, symbol, qty=None):
        if self.arm and symbol == "CCC":
            self.arm = False
            self.events.append(("close_failed", "CCC", int(qty or 0)))
            self._cb_open_until = asyncio.get_running_loop().time() + 0.3
            raise RuntimeError("503 service unavailable")
        return await super().close_position(symbol, qty)


@pytest.mark.asyncio
async def test_in_grace_cancels_wait_while_the_breaker_is_open(kill_log):
    """The breaker is open when the post-close pass starts: both entry
    cancels are deferred (none is sent into the open breaker), the verify
    waits it out and re-sends CCC's close, then the deferred cancels go
    out and land."""
    broker = _BreakerAtClose()
    _book, ks = _two_working_entries_and_a_failed_close(broker, ["fail", "fail"])
    broker.cancel_steps["ent-7"] = ["fail", "fail"]
    broker.close_fail["CCC"] = 3
    await _engage(ks)
    assert sorted(ks._entry_rest_working) == ["id:7", "id:8"]
    broker.model = True
    broker.arm = True
    mark = len(broker.events)
    lmark = len(kill_log.records)
    _body, counts, _a = await _operator_press(ks)
    calls = broker.calls(mark)
    close_at = calls.index(("close", "CCC", 3))
    assert close_at < _cancel_index(calls, "ent-7") < _cancel_index(calls, "ent-8"), calls
    assert ("cancel", "ent-7", "landed") in calls
    assert ("cancel", "ent-8", "landed") in calls
    deferred = [kw for e, kw in kill_log.records[lmark:] if e == "kill.entry_cancels_deferred"]
    assert len(deferred) == 1 and deferred[0]["count"] == 2
    assert counts["breaker_open"] is False
    assert broker.orders["ent-7"].status == "canceled"
    assert broker.orders["ent-8"].status == "canceled"
