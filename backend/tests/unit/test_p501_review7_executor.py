"""Round-7 review — the executor's close path while the stored close guards
cannot be read.

- C1: hydrate_guards() swallows a failed engine_state read, so after a boot
  read AND close()'s own re-read both failed, _close_unverified was empty,
  the guard check was skipped and a close the previous process left
  unverified (it may have filled) was sent again. close() now sends nothing
  (and cancels nothing) while the guards stay unread, close_guard_verdict
  refuses in the same state, and the first such refusal per process writes
  one CRITICAL CLOSE_GUARDS_UNREADABLE audit. Executors with no store (or
  DEMO) are not affected, and closes resume once a read succeeds.
"""
from __future__ import annotations

import copy
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from app.modules.executor.paper import PaperExecutor

from tests.unit.test_p501_review6_guard import (
    _ES,
    _Broker,
    _drain,
    _executor,
    _live_ex,
    _process_one,
    _row,
)

_KEY = "executor_guards:LIVE"


def _audits(ex, action="CLOSE_GUARDS_UNREADABLE"):
    return [
        c.kwargs["payload"]
        for c in ex._audit_logger.record.await_args_list
        if c.kwargs.get("action") == action
    ]


def _with_legs(broker, ex, tid=7):
    """The row has resting bracket legs the close would cancel first."""
    broker.cancel_order = AsyncMock()
    ex._trade_order_ids[tid] = {f"tp-{tid}", f"sl-{tid}"}


@pytest.mark.asyncio
async def test_a_close_while_the_stored_guards_stay_unreadable_sends_and_cancels_nothing():
    """review 7 C1 — process 1 left guard 7; every read fails in process 2:
    close() refuses before the leg cancels and the send, the stored guard is
    untouched, the claim is released, and one CRITICAL audit is written."""
    es = _ES()
    await _process_one(es, 7)
    stored_before = copy.deepcopy(es.d[_KEY])
    broker = _Broker()
    second = _live_ex(es, broker=broker, row=_row())
    _with_legs(broker, second)
    es.always_fail = True
    await second.hydrate_guards()  # the boot read fails
    assert second._guards_loaded is False

    assert await second.close(7, reason="MAX_HOLD") is False
    await _drain(second)
    assert broker.close_calls == 0
    broker.cancel_order.assert_not_awaited()
    second.trades.close_if_open.assert_not_awaited()
    second.trades.update_fields.assert_not_awaited()
    assert second._guards_loaded is False
    assert es.d[_KEY] == stored_before
    assert 7 not in second._closing
    (payload,) = _audits(second)
    assert (payload["trade_id"], payload["reason"], payload["mode"]) == (7, "MAX_HOLD", "LIVE")


@pytest.mark.asyncio
async def test_a_close_of_a_row_already_guarded_in_memory_is_refused_and_audited_while_unreadable():
    """review 7 C1 (strengthened) — guard 7 is in memory, the store stays unreadable: close() itself refuses and writes the one CRITICAL audit."""
    es = _ES()
    broker = _Broker()
    ex = _live_ex(es, broker=broker, row=_row())
    _with_legs(broker, ex)
    es.always_fail = True
    await ex.hydrate_guards()  # the boot read fails
    assert ex._guards_loaded is False
    ex.note_close_in_flight(7, qty=10, symbol="SPY")  # e.g. the kill's timed-out close
    assert 7 in ex._close_unverified

    assert await ex.close(7, reason="MAX_HOLD") is False
    assert await ex.close(7, reason="MAX_HOLD") is False
    await _drain(ex)
    assert broker.close_calls == 0
    broker.cancel_order.assert_not_awaited()
    assert broker.list_calls == 0
    ex.trades.close_if_open.assert_not_awaited()
    ex.trades.update_fields.assert_not_awaited()
    assert 7 in ex._close_unverified
    assert 7 not in ex._closing
    (payload,) = _audits(ex)
    assert (payload["trade_id"], payload["reason"], payload["mode"]) == (7, "MAX_HOLD", "LIVE")


@pytest.mark.asyncio
async def test_a_close_whose_own_re_read_also_fails_sends_nothing_and_the_guard_holds_later():
    """review 7 C1 — the boot read and close()'s re-read both fail (before
    the fix the close went out and the guard was merged only afterwards);
    once the store reads again the previous process's guard is enforced."""
    es = _ES()
    await _process_one(es, 7)
    broker = _Broker()
    second = _live_ex(es, broker=broker, row=_row())
    es.get_failures = 2
    await second.hydrate_guards()  # read 1 fails
    assert await second.close(7, reason="MAX_HOLD") is False  # read 2 fails
    assert broker.close_calls == 0
    assert 7 not in second._close_unverified

    assert await second.close(7, reason="MAX_HOLD") is False  # readable: hold-off
    assert broker.close_calls == 0
    assert second._guards_loaded is True
    assert 7 in second._close_unverified
    assert second._close_unverified_meta[7][0]["qty"] == 40


@pytest.mark.asyncio
async def test_an_unguarded_close_waits_for_a_readable_store_then_goes_out():
    """review 7 C1 — no guard is stored, but that cannot be known while the
    store is unreadable: refuse; the refusal lifts on the first good read."""
    es = _ES()
    broker = _Broker()
    ex = _live_ex(es, broker=broker, row=_row(id=9))
    es.always_fail = True
    assert await ex.close(9, reason="EOD_FLATTEN") is False
    assert broker.close_calls == 0
    es.always_fail = False
    assert await ex.close(9, reason="EOD_FLATTEN") is True
    assert broker.close_calls == 1
    assert ex._guards_loaded is True
    assert len(_audits(ex)) == 1


@pytest.mark.asyncio
async def test_the_audit_is_written_once_per_process_not_per_sweep():
    """review 7 C1 — repeated refusals (any row) write one CLOSE_GUARDS_UNREADABLE;
    a new process writes its own; the action is a CRITICAL badge event."""
    from app.api.health import is_critical_audit_action

    es = _ES()
    es.always_fail = True
    ex = _live_ex(es, broker=_Broker(), row=_row())
    for tid in (7, 7, 8, 7):
        assert await ex.close(tid, reason="MAX_HOLD") is False
    audits = _audits(ex)
    assert [a["trade_id"] for a in audits] == [7]

    restarted = _live_ex(es, broker=_Broker(), row=_row())
    assert await restarted.close(8, reason="EOD_FLATTEN") is False
    assert [a["trade_id"] for a in _audits(restarted)] == [8]
    assert is_critical_audit_action("CLOSE_GUARDS_UNREADABLE") is True


@pytest.mark.asyncio
async def test_the_verdict_refuses_while_the_stored_guards_are_unreadable():
    """review 7 C1 — close_guard_verdict (the kill switch's and the sweeps'
    gate) refuses unread guards: an in-memory guard past the hold-off is not
    settled from the order list, and a row with no guard in memory is not
    'clear'."""
    es = _ES()
    broker = _Broker()  # empty order list: a readable lookup would say "clear"
    ex = _live_ex(es, broker=broker, row=_row())
    es.always_fail = True
    past = datetime.now(UTC) - timedelta(seconds=PaperExecutor.CLOSE_UNVERIFIED_HOLDOFF_S + 110)
    ex._close_unverified[7] = past
    ex._close_unverified_meta[7] = [
        {"qty": 10, "order_id": None, "at": past.isoformat(), "symbol": "SPY"}
    ]
    assert await ex.close_guard_verdict(_row()) == "refuse"
    assert await ex.close_guard_verdict(_row(id=8)) == "refuse"
    assert await ex._close_unverified_is_clear(_row(id=8)) is False
    assert broker.list_calls == 0
    assert 7 in ex._close_unverified
    ex.trades.close_if_open.assert_not_awaited()

    es.always_fail = False
    assert await ex.close_guard_verdict(_row(id=8)) == "clear"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "store"),
    [("PAPER", None), ("LIVE", None), ("DEMO", "unreadable")],
    ids=["paper_no_store", "live_no_store", "demo_unreadable_store"],
)
async def test_an_executor_without_a_guard_store_is_not_blocked(mode, store):
    """review 7 C1 (control) — with no guard key (no store, or DEMO) nothing
    can be unread: the close goes out and nothing is audited."""
    es = None
    if store == "unreadable":
        es = _ES()
        es.always_fail = True
    broker = _Broker()
    ex, _ = _executor(broker, repo=es, mode=mode)
    assert ex._guards_key() is None
    assert await ex.close(7, reason="MAX_HOLD") is True
    assert broker.close_calls == 1
    assert _audits(ex) == []
    assert await ex.close_guard_verdict(_row(id=8)) == "clear"
