"""P.103 round 24 — the kill switch after review round 3.

kill#1: round 23 stopped the residual sweep deferring its cancels when the
verify had no close to re-send, but left the SAME deferral on the K1 entry
cancels above it. With nothing to verify, a failed cancel there handed the
rest to the late loop, which stops at its first failure — so entry orders
round 21 cancelled in the grace were left working. The deferral now reads
the same `_closes_to_verify` the sweep does.

kill#0: the late entry-cancel loop treated an entry the residual sweep had
already cancelled as a failed cancel (`_cancel_entry_by_id` answers 0 for an
id in `already` and does not set the ended-refusal flag), so it halted every
cancel behind it. It is skipped as landed now, exactly as the in-grace pass
skips one with `_fpoll`.

Both tests named after a finding fail on the round-23 code; the ``pin_``
test passes there too and holds the deferral in place where it protects a
close the verify can re-send.
"""
from __future__ import annotations

import app.modules.executor.kill_switch as ks_mod
import app.modules.executor.paper as paper_mod
import app.modules.market_data.alpaca_client as ac
import pytest

from tests.unit.test_p501_review11_kill import _TAG
from tests.unit.test_p501_review6_kill import _Book
from tests.unit.test_p501_review6_kill import _row as _krow
from tests.unit.test_p501_review7_kill import _KwLogSpy
from tests.unit.test_p501_review13_kill import _engage, _operator_press
from tests.unit.test_p501_review19_kill import _booked, _press_switch
from tests.unit.test_p501_review22_kill import _FaithfulBrk

_ROWS = ((10, "CCC"), (11, "DDD"), (12, "EEE"))


@pytest.fixture(autouse=True)
def _tag(monkeypatch):
    """As tests/unit/test_p103_review23_kill.py."""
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


def _add_entries(broker, *, unfilled=False, steps=("fail",)):
    for n, sym in _ROWS:
        broker.add(
            f"ent-{n}", sym, qty=10,
            filled=0 if unfilled else 4,
            status="new" if unfilled else "partially_filled",
            n=n,
        )
        broker.cancel_steps[f"ent-{n}"] = list(steps)


# ─────────── 1. kill#1: no close to verify, no K1 deferral either ───────────


@pytest.mark.asyncio
async def test_with_no_close_to_verify_a_failed_entry_cancel_does_not_defer_the_rest(
    kill_log,
):
    """Every row's re-read fails (a locked database), so all three are held
    back and no close is sent: the verify has nothing to re-send, and
    ent-10's cancel failing protects nothing by deferring. Round 23 deferred
    ent-11 and ent-12 anyway; the late loop sent ent-11, it failed too, and
    ent-12 was never sent — an unfilled entry left working that round 21
    cancelled here. Now all three go out in the grace and ent-12's lands."""
    broker = _FaithfulBrk()
    _add_entries(broker)
    broker.cancel_steps["ent-12"] = []  # this one would land
    book = _Book(
        [_booked(n, sym) for n, sym in _ROWS],
        get_errors=[RuntimeError("database is locked")] * 3,
    )
    from app.modules.executor.kill_switch import KillSwitch

    ks = KillSwitch(alpaca=broker, trades_repo=book, mode="LIVE", executor=None)  # type: ignore[arg-type]
    ks._verify_delay_s = 0.0
    out = await _engage(ks)
    calls = broker.calls()
    assert _events(kill_log).count("kill.row_unreadable_not_sent") == 3
    assert ("cancel", "ent-10", "failed") in calls, calls
    assert ("cancel", "ent-11", "failed") in calls, calls
    assert ("cancel", "ent-12", "landed") in calls, calls
    assert broker.orders["ent-12"].status == "canceled"
    press_log = _events(kill_log)
    assert "kill.entry_cancels_deferred" not in press_log
    assert "kill.late_entry_cancels_stopped" not in press_log
    # Only the two whose cancels failed are still reported as working.
    assert out["pending_entries_rest_working"] == 2


@pytest.mark.asyncio
async def test_pin_with_a_close_to_verify_a_failed_entry_cancel_still_defers_the_rest(
    kill_log,
):
    """pin — the deferral where it protects something. Rows 10-12 are held
    back as above, but row 9 on FFF is closed and its close fails, so the
    verify has a close to re-send: ent-10's failure still defers ent-11 and
    ent-12 behind it, and the late loop stops at ent-11's failure."""
    broker = _FaithfulBrk()
    _add_entries(broker)
    broker.cancel_steps["ent-12"] = []
    broker.close_fail["FFF"] = 1
    book = _Book(
        [_booked(n, sym) for n, sym in _ROWS] + [_krow(9, "FFF", qty=3)],
        get_errors=[RuntimeError("database is locked")] * 3,
    )
    from app.modules.executor.kill_switch import KillSwitch

    ks = KillSwitch(alpaca=broker, trades_repo=book, mode="LIVE", executor=None)  # type: ignore[arg-type]
    ks._verify_delay_s = 0.0
    await _engage(ks)
    calls = broker.calls()
    press_log = _events(kill_log)
    assert "kill.entry_cancels_deferred" in press_log
    assert "kill.late_entry_cancels_stopped" in press_log
    assert ("cancel", "ent-12", "landed") not in calls, calls


# ─────────── 2. kill#0: an entry the sweep cancelled is not a failure ───────────


@pytest.mark.asyncio
async def test_a_late_cancel_of_an_entry_the_sweep_already_cancelled_does_not_stop_the_rest(
    kill_log, monkeypatch,
):
    """The broker's circuit breaker is waiting while the K1 entry cancels
    run, so all three are deferred; it has closed again by the time the
    residual sweep runs, and the sweep cancels ent-10 and ent-11 (ent-12
    carries no instance tag, so the sweep leaves it alone). Round 23's late
    loop then read ent-10's 'already cancelled' as a failed cancel and
    stopped, so ent-12 — the one entry still working — was never sent. Now
    the landed ones are skipped and ent-12's cancel goes out."""
    broker = _FaithfulBrk()
    _add_entries(broker, unfilled=True, steps=["fail"] * 5)
    _book, ks = _press_switch(broker, [_booked(n, sym) for n, sym in _ROWS])
    # ent-12 was stamped by an earlier install: the sweep's ownership check
    # skips it, but its row still cancels it by its own id.
    broker.orders["ent-12"].client_order_id = "legacy-12"
    await _engage(ks)
    assert sorted(ks._entry_rest_working) == ["id:10", "id:11", "id:12"]
    broker.cancel_steps.clear()
    lmark = len(kill_log.records)

    def _wait_until_k1_deferred():
        # Waiting while K1 runs; closed again by the time the sweep reaches
        # its cancels (K1 logs its deferral once its pass is done).
        deferred = any(
            e == "kill.entry_cancels_deferred"
            for e, _kw in kill_log.records[lmark:]
        )
        return 0.0 if deferred else 0.5

    monkeypatch.setattr(ks, "_circuit_wait_s", _wait_until_k1_deferred)
    mark = len(broker.events)
    await _operator_press(ks)
    calls = broker.calls(mark)
    press_log = _events(kill_log, lmark)
    assert "kill.entry_cancels_deferred" in press_log
    # The sweep cancelled the two tagged entries…
    assert ("cancel", "ent-10", "landed") in calls, calls
    assert ("cancel", "ent-11", "landed") in calls, calls
    # …and the late loop still reached the one it did not.
    assert ("cancel", "ent-12", "landed") in calls, calls
    assert broker.orders["ent-12"].status == "canceled"
    assert "kill.late_entry_cancels_stopped" not in press_log
