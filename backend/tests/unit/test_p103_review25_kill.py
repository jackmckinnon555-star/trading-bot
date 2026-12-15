"""P.103 round 25 — the kill switch after reviewing the round-23/24 fixes.

KS-1: the verify re-sends nothing once the flatten's budget has blown
(`if retry_rows and not budget_expired`), so a press that blew its budget
must not defer its entry cancels either — rounds 23/24 read `submitted`
alone and did.
KS-2: the breaker-past-budget break left every unreached row's working entry
untracked and unqueued — no cancel, no read, not even named in the report —
while the budget break above it queues them all (P.101 review 20).
KS-3: a cancel the client's own circuit breaker refuses is raised before the
request and never counts toward that breaker, yet it halted the late
entry-cancel pass and discarded every deferred residual cancel with it.

Each test fails on the round-24 code for the reason in its docstring.
"""
from __future__ import annotations

import asyncio

import app.modules.executor.kill_switch as ks_mod
import app.modules.executor.paper as paper_mod
import app.modules.market_data.alpaca_client as ac
import pytest

from tests.unit.test_p501_review11_kill import _TAG
from tests.unit.test_p501_review7_kill import _KwLogSpy
from tests.unit.test_p501_review13_kill import _engage
from tests.unit.test_p501_review19_kill import _booked, _press_switch
from tests.unit.test_p501_review22_kill import _FaithfulBrk

_ROWS = ((10, "CCC"), (11, "DDD"), (12, "EEE"))


@pytest.fixture(autouse=True)
def _tag(monkeypatch):
    """As tests/unit/test_p103_review24_kill.py."""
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


def _unfilled_entries(broker, steps=("fail",)):
    for n, sym in _ROWS:
        broker.add(f"ent-{n}", sym, qty=10, filled=0, status="new", n=n)
        broker.cancel_steps[f"ent-{n}"] = list(steps)


# ─────────── 1. KS-1: a blown budget is not a close to verify ───────────


@pytest.mark.asyncio
async def test_a_press_that_blew_its_budget_does_not_defer_its_entry_cancels(
    kill_log, monkeypatch,
):
    """Row 9 on FFF takes longer to close than the whole budget, so the
    three booked rows behind it are never reached and their working entries
    are queued for a cancel by id. The verify cannot re-send anything past
    the budget (`retry_rows and not budget_expired`), so ent-10's cancel
    failing protects nothing. Rounds 23/24 deferred ent-11 and ent-12 anyway
    — the late pass sent ent-11, it failed, and ent-12 was never sent. Now
    all three go out in the grace and ent-12's cancel lands."""
    monkeypatch.setattr(ks_mod, "KILL_FLATTEN_BUDGET_S", 0.4)
    monkeypatch.setattr(ks_mod, "KILL_RESIDUAL_GRACE_S", 20.0)
    broker = _FaithfulBrk()
    _unfilled_entries(broker)
    broker.cancel_steps["ent-12"] = []  # would land
    broker.close_delay["FFF"] = 0.8     # blows the 0.4 s budget
    from tests.unit.test_p501_review6_kill import _row as _krow

    _book, ks = _press_switch(
        broker,
        [_krow(9, "FFF", qty=3)] + [_booked(n, sym) for n, sym in _ROWS],
    )
    out = await _engage(ks)
    calls = broker.calls()
    assert "kill.flatten_budget_expired" in _events(kill_log)
    assert out["budget_expired"] is True
    assert ("cancel", "ent-10", "failed") in calls, calls
    assert ("cancel", "ent-11", "failed") in calls, calls
    assert ("cancel", "ent-12", "landed") in calls, calls
    assert broker.orders["ent-12"].status == "canceled"
    assert "kill.late_entry_cancels_stopped" not in _events(kill_log)


# ─────────── 2. KS-2: the breaker break queues the rows it never reached ───────────


@pytest.mark.asyncio
async def test_rows_the_breaker_break_never_reached_are_still_tracked_and_reported(
    kill_log,
):
    """The broker's REST breaker is open for longer than the flatten's
    budget allows waiting, so the row loop breaks before any close. Round 24
    left every row after the first untracked: their working entries were
    never cancelled, never read, and not even counted as possibly working.
    They are queued now, exactly as the budget break above already does."""
    broker = _FaithfulBrk()
    _unfilled_entries(broker, steps=[])
    _book, ks = _press_switch(broker, [_booked(n, sym) for n, sym in _ROWS])
    broker.model = True
    broker._cb_open_until = asyncio.get_running_loop().time() + 600.0
    out = await _engage(ks)
    assert "kill.flatten_breaker_open_past_budget" in _events(kill_log)
    assert sorted(ks._entry_rest_working) == ["id:10", "id:11", "id:12"]
    assert out["pending_entries_rest_working"] == 3


# ─────────── 3. KS-3: a breaker refusal does not halt the late pass ───────────


@pytest.mark.asyncio
async def test_entry_cancels_deferred_by_the_breaker_wait_it_out_instead_of_halting(
    kill_log,
):
    """Press 1 leaves the three entries working and closes every row, so the
    re-press has no book. Its breaker is open for 2 s, so all three cancels
    are deferred; round 24's late pass then sent one straight away, the
    client refused it before it reached the broker (free, and never counted
    against that breaker), and the stop rule discarded the other two. The
    late pass waits the breaker out first now — within the grace it has —
    and all three cancels land."""
    broker = _FaithfulBrk()
    _unfilled_entries(broker, steps=["fail"] * 5)
    _book, ks = _press_switch(broker, [_booked(n, sym) for n, sym in _ROWS])
    await _engage(ks)
    assert sorted(ks._entry_rest_working) == ["id:10", "id:11", "id:12"]
    broker.cancel_steps.clear()
    broker.model = True
    broker._cb_open_until = asyncio.get_running_loop().time() + 2.0
    mark = len(broker.events)
    lmark = len(kill_log.records)
    from tests.unit.test_p501_review13_kill import _operator_press

    await _operator_press(ks)
    calls = broker.calls(mark)
    press_log = _events(kill_log, lmark)
    assert "kill.entry_cancels_deferred" in press_log
    assert "kill.late_cancels_waiting_for_breaker" in press_log
    assert "kill.late_entry_cancels_stopped" not in press_log
    for n, _sym in _ROWS:
        assert ("cancel", f"ent-{n}", "landed") in calls, calls
        assert broker.orders[f"ent-{n}"].status == "canceled"
