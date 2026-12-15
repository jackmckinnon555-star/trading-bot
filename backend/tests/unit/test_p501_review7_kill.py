"""Round-7 review fixes — the kill switch.

- C2: ``_guard_verdict_for`` tested membership in the executor's memory
  before anything had read the stored guards. With the boot read and the
  press's rehydrate read both failed, a row the previous process had guarded
  (a close whose outcome is unknown) looked unguarded and got a second close.
  The kill now hydrates the guards first and sends nothing while they cannot
  be read.
- C4: ``_release_working_legs`` freed the symbol only when NO leg cancel
  landed. One leg cancelled and its sibling's cancel failing left the row
  unsettled with nothing sent. It now frees the symbol when ANY cancel did not
  land, but not for a leg that had already ended (404/422). (The case where
  EVERY leg had ended is round 8 G5, pinned in test_p501_review8_kill.py.)
- C5: the ``in_progress`` answer named the kill's own reason, so a press
  during an operator RE-press flatten was told the breaker (or throttle) that
  engaged the kill was running it.

P.101 review 19 — the C4 pins were updated: the bracket row's entry 'ent-9'
(may still be working, since the open-order snapshot failed) is now cancelled
by its own id after the close and read after the verify; round 18 read it
first, saw it filled, and sent no cancel.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import app.modules.executor.kill_switch as ks_mod
from app.modules.executor.paper import PaperExecutor
from app.modules.market_data.alpaca_client import BrokerCallTimeout
from tests.unit.test_p501_review6_kill import (
    _Book,
    _Broker,
    _bracket_row,
    _executor,
    _kill,
    _LegsBroker,
    _Orch,
    _row,
    paper_mod,
)


class _KwLogSpy:
    def __init__(self):
        self.records: list[tuple[str, dict]] = []

    @property
    def events(self) -> list[str]:
        return [e for e, _ in self.records]

    def _rec(self, event, *_a, **kw):
        self.records.append((event, kw))

    info = warning = error = debug = exception = critical = _rec


@pytest.fixture
def kill_log(monkeypatch):
    spy = _KwLogSpy()
    monkeypatch.setattr(ks_mod, "log", spy)
    return spy


# ─────────────── C2 — the kill reads the stored guards before trusting memory ───────────────

_GUARD_KEY = "executor_guards:LIVE"


class _GuardStore:
    """engine_state double. Reads of the guard key fail for the first
    ``fails`` calls (every call when ``fails`` is None)."""

    def __init__(self, stored: dict | None, *, fails: int | None):
        self.data: dict = {} if stored is None else {_GUARD_KEY: stored}
        self.fails = fails
        self.guard_reads = 0

    async def get(self, key):
        if key == _GUARD_KEY:
            self.guard_reads += 1
            if self.fails is None or self.guard_reads <= self.fails:
                raise RuntimeError("database is locked")
        return self.data.get(key)

    async def set(self, key, value):
        self.data[key] = value


def _stored_guard(tid: int, age_s: float = 10.0) -> dict:
    at = (datetime.now(UTC) - timedelta(seconds=age_s)).isoformat()
    return {"close_unverified": {str(tid): at}}


def _guarded_executor(broker, book, es):
    return PaperExecutor(
        alpaca=broker, trades=book, slippage=MagicMock(), mode="LIVE",
        audit_logger=SimpleNamespace(record=AsyncMock()), engine_state_repo=es,
    )


class _LegacyLegBroker(_Broker):
    """A legacy-stamped open order on AAA, which the per-row pass cancels as
    ours right before the row's close."""

    async def list_orders(self, *, status="all", limit=100, **_kw):
        if status == "open":
            return [SimpleNamespace(id="leg-7", symbol="AAA", client_order_id="tra-legacy-7",
                                    status="new")]
        return []


@pytest.mark.asyncio
async def test_a_kill_reads_a_stored_guard_the_boot_and_press_reads_missed(kill_log):
    """review 7 C2 — boot and rehydrate guard reads fail; the per-row read loads guard 7 and refuses."""
    es = _GuardStore(_stored_guard(7), fails=2)
    book = _Book([_row(7, "AAA")])
    broker = _Broker()
    ex = _guarded_executor(broker, book, es)
    await ex.hydrate_guards()  # the boot read
    assert ex._guards_loaded is False
    assert ex._close_unverified == {}
    res = await _kill(broker, book, ex).engage(reason="DAILY_LOSS_5PCT")
    assert broker.close_calls == []
    assert es.guard_reads == 3  # boot, rehydrate, then the kill's own read
    assert ex._guards_loaded is True
    assert 7 in ex._close_unverified
    assert res["closes_in_flight_not_resent"] == 1
    assert res["unverified"] == 1
    assert "kill.close_already_in_flight_not_resent" in kill_log.events
    assert "kill.guards_unreadable_not_sent" not in kill_log.events
    assert ex._closing == set()


@pytest.mark.asyncio
async def test_a_kill_sends_nothing_while_the_guards_cannot_be_read(kill_log):
    """review 7 C2 — every guard read fails: no cancel, no close, unverified, claim released."""
    es = _GuardStore(_stored_guard(7), fails=None)
    book = _Book([_row(7, "AAA")])
    broker = _LegacyLegBroker()
    ex = _guarded_executor(broker, book, es)
    res = await _kill(broker, book, ex).engage(reason="DAILY_LOSS_5PCT")
    assert broker.close_calls == []
    assert broker.canceled == []  # the row keeps its protective leg
    assert ex._guards_loaded is False
    assert res["closes_in_flight_not_resent"] == 1
    # P.101 review 9 — plus the stored untracked-order records, unread too.
    assert res["guards_unread_unverified"] == 1
    assert res["unverified"] == 2
    assert "kill.guards_unreadable_not_sent" in kill_log.events
    (kw,) = [kw for e, kw in kill_log.records if e == "kill.guards_unreadable_not_sent"]
    assert (kw["trade_id"], kw["symbol"]) == (7, "AAA")
    assert ex._closing == set()


@pytest.mark.asyncio
async def test_a_kill_closes_an_unguarded_row_once_the_guards_are_read(kill_log):
    """review 7 C2 (regression guard) — only the rehydrate read fails; an unguarded row still flattens."""
    es = _GuardStore(_stored_guard(7), fails=1)
    book = _Book([_row(8, "BBB")])
    broker = _Broker()
    ex = _guarded_executor(broker, book, es)
    res = await _kill(broker, book, ex).engage(reason="DAILY_LOSS_5PCT")
    assert broker.close_calls == [("BBB", 10)]
    assert es.guard_reads == 2
    assert ex._guards_loaded is True
    assert res["unverified"] == 0
    assert res["closes_in_flight_not_resent"] == 0
    assert "kill.guards_unreadable_not_sent" not in kill_log.events
    assert ex._closing == set()


class _StandIn:
    def __init__(self, *, guards=None, verdict="clear", hydrate=None, loaded=None):
        self._close_unverified = {} if guards is None else guards
        self.verdict_calls: list = []
        self._verdict = verdict
        if hydrate is not None:
            self.hydrate_guards = hydrate
        if loaded is not None:
            self._guards_loaded = loaded

    async def close_guard_verdict(self, row):
        self.verdict_calls.append(getattr(row, "id", None))
        return self._verdict


@pytest.mark.asyncio
async def test_the_gate_leaves_executors_without_a_guard_read_alone():
    """review 7 C2 (regression guard) — no hydrate_guards / _guards_loaded: membership decides as before."""
    stand_in = _StandIn(verdict="refuse")
    ks = _kill(_Broker(), _Book([]), stand_in)
    assert await ks._guard_verdict_for(_row(1, "AAA")) is None
    assert stand_in.verdict_calls == []
    stand_in._close_unverified[1] = datetime.now(UTC)
    assert await ks._guard_verdict_for(_row(1, "AAA")) == "refuse"
    assert stand_in.verdict_calls == [1]


@pytest.mark.asyncio
async def test_the_gate_refuses_when_the_guard_read_raises_or_leaves_guards_unloaded(kill_log):
    """review 7 C2 (strengthened) — guard in memory, verdict 'clear': a failed or unloaded read refuses, verdict never asked."""
    # Both stand-ins hold a guard for row 1 whose verdict would be 'clear', so
    # a gate that fell through to membership would ask it and not refuse.
    boom = AsyncMock(side_effect=RuntimeError("store down"))
    raising = _StandIn(guards={1: datetime.now(UTC)}, verdict="clear", hydrate=boom, loaded=True)
    ks = _kill(_Broker(), _Book([]), raising)
    assert await ks._guard_verdict_for(_row(1, "AAA")) == "refuse"
    assert boom.await_count == 1
    assert "kill.guard_read_err" in kill_log.events
    assert raising.verdict_calls == []

    unloaded_read = AsyncMock()
    unloaded = _StandIn(guards={1: datetime.now(UTC)}, verdict="clear", hydrate=unloaded_read,
                        loaded=False)
    ks = _kill(_Broker(), _Book([]), unloaded)
    assert await ks._guard_verdict_for(_row(1, "AAA")) == "refuse"
    assert unloaded_read.await_count == 1
    assert "kill.guards_unreadable_not_sent" in kill_log.events
    assert unloaded.verdict_calls == []

    # Loaded after the read: membership and the verdict decide.
    hydrate = AsyncMock()
    loaded = _StandIn(hydrate=hydrate, loaded=True, verdict="finished")
    ks = _kill(_Broker(), _Book([]), loaded)
    assert await ks._guard_verdict_for(_row(1, "AAA")) is None
    assert hydrate.await_count == 1
    loaded._close_unverified[1] = datetime.now(UTC)
    assert await ks._guard_verdict_for(_row(1, "AAA")) == "finished"


# ─────────────── C4 — any leg cancel that did not land frees the symbol ───────────────


class _NotCancelableError(Exception):
    status_code = 422


class _OneLegFails(_LegsBroker):
    """The first cancel of 'l-sl' fails with ``fail``. 'ended': the leg had
    already ended (marked canceled) and the broker answers 422. With
    ``manual``, an unattributed 'manual-1' rests on AAA until cancelled."""

    def __init__(self, legs, fail, *, manual=False, **kw):
        super().__init__(legs, **kw)
        self.fail = [fail]
        self.manual = manual
        self.cancel_attempts: list[str] = []

    async def list_orders(self, *, status="all", limit=100, **kw):
        out = await super().list_orders(status=status, limit=limit, **kw)
        if status == "open" and self.manual and "manual-1" not in self.canceled:
            out = [*out, SimpleNamespace(id="manual-1", symbol="AAA", client_order_id="",
                                         status="new")]
        return out

    async def cancel_order(self, oid):
        oid = str(oid)
        self.cancel_attempts.append(oid)
        if oid == "l-sl" and self.fail:
            f = self.fail.pop(0)
            if f == "ended":
                self.legs["l-sl"][0] = "canceled"
                raise _NotCancelableError("order is not cancelable")
            raise f
        await super().cancel_order(oid)


@pytest.mark.parametrize(
    "fail",
    [BrokerCallTimeout("cancel l-sl never answered"), RuntimeError("connection reset by peer")],
    ids=["timeout", "transport"],
)
@pytest.mark.asyncio
async def test_one_leg_cancel_failing_after_another_succeeded_still_frees_the_symbol(
    monkeypatch, kill_log, fail
):
    """review 7 C4 — l-tp cancelled, l-sl's cancel did not land: free the symbol, recount, close.

    P.101 review 19 — after the free and the close, the entry 'ent-9' (may
    still be working: the snapshot failed) is cancelled by its own id and
    read after the verify. Round 18 read it first (filled) and sent no
    cancel, so this pin listed only the two legs as cancelled.

    P.103 (K2) — updated: the open-order list (unreadable at the start of
    the flatten) is read again before the post-close cancels, and it lists
    only the working legs: the entry 'ent-9' filled, so it is not open and
    gets no cancel by its id (it is still read, report only). Round 20
    cancelled it blind, before the list was read again."""
    monkeypatch.setattr(paper_mod, "LEG_RELEASE_POLL_S", 0.0)
    book = _Book([_bracket_row()])
    broker = _OneLegFails({"l-tp": ["new", 0, None], "l-sl": ["new", 0, None]}, fail,
                          list_failures=2)
    ex = _executor(broker, book)
    res = await _kill(broker, book, ex).engage(reason="DAILY_LOSS_5PCT")
    # l-tp, l-sl (did not land), the free's l-sl, then the entry by its id.
    assert broker.cancel_attempts == ["l-tp", "l-sl", "l-sl"]
    assert "kill.freed_symbol_orders" in kill_log.events
    assert broker.seq == [
        ("cancel", "l-tp"), ("cancel", "l-sl"), ("close", "AAA", 10),
        ("read", "close-1"), ("read", "ent-9"),
    ]
    assert broker.canceled == ["l-tp", "l-sl"]
    assert broker.close_calls == [("AAA", 10)]
    assert res["orders_canceled"] == 0
    assert res["legs_unsettled"] == 0
    assert res["unverified"] == 0
    assert ex._closing == set()
    # The release reports both cancels: the leg's own and the fallback's.
    (kw,) = [kw for e, kw in kill_log.records if e == "kill.working_legs_released_before_close"]
    assert kw["cancelled"] == 2
    assert ("kill.leg_cancel_timeout" in kill_log.events) is isinstance(fail, BrokerCallTimeout)


@pytest.mark.asyncio
async def test_an_ended_leg_next_to_a_cancelled_sibling_does_not_free_the_symbol(monkeypatch, kill_log):
    """review 7 C4 (mixed case) — l-tp cancelled, l-sl 422 (ended): the manual order stays; all-ended is review 8 G5.

    P.101 review 19 — after the close, the entry 'ent-9' (may still be
    working: the snapshot failed) is cancelled by its own id and read after
    the verify; round 18 read it first (filled) and sent no cancel, so this
    pin listed two cancel attempts. manual-1 still stays.

    P.103 (K2) — updated: the open-order list (unreadable at the start of
    the flatten) is read again before the post-close cancels, and it lists
    only the working legs: the entry 'ent-9' filled, so it is not open and
    gets no cancel by its id (it is still read, report only). Round 20
    cancelled it blind, before the list was read again."""
    monkeypatch.setattr(paper_mod, "LEG_RELEASE_POLL_S", 0.0)
    book = _Book([_bracket_row()])
    broker = _OneLegFails({"l-tp": ["new", 0, None], "l-sl": ["new", 0, None]}, "ended",
                          manual=True, list_failures=2)
    ex = _executor(broker, book)
    res = await _kill(broker, book, ex).engage(reason="DAILY_LOSS_5PCT")
    assert broker.cancel_attempts == ["l-tp", "l-sl"]
    assert "kill.freed_symbol_orders" not in kill_log.events
    # The sibling's own cancel, then the entry's by its id after the close;
    # manual-1 stays.
    assert broker.seq == [
        ("cancel", "l-tp"), ("close", "AAA", 10),
        ("read", "close-1"), ("read", "ent-9"),
    ]
    assert broker.canceled == ["l-tp"]
    assert broker.close_calls == [("AAA", 10)]
    assert res["orders_canceled"] == 0
    assert res["legs_unsettled"] == 0
    assert res["unverified"] == 0
    (kw,) = [kw for e, kw in kill_log.records if e == "kill.working_legs_released_before_close"]
    assert kw["cancelled"] == 1
    assert ex._closing == set()


# ─────────────── C5 — engaged_by names who started the RUNNING flatten ───────────────


def _control_req(ks, orch=None):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        kill_switch=ks, orchestrator=orch, audit_logger=None, engine_state_repo=None,
    )))


class _RefusingBroker(_Broker):
    def __init__(self):
        super().__init__()
        self.refuse = True

    async def close_position(self, symbol, qty=None):
        if self.refuse:
            self.close_calls.append((symbol, int(qty or 0)))
            raise RuntimeError("422 refused")
        return await super().close_position(symbol, qty=qty)


@pytest.mark.asyncio
async def test_a_press_during_an_operator_re_press_flatten_names_the_press():
    """review 7 C5 — breaker kill ends incomplete; a press lands during the operator's re-press flatten."""
    from app.api.control import kill

    book = _Book([_row(1, "AAA")])
    broker = _RefusingBroker()
    ks = _kill(broker, book, _executor(broker, book))
    first = await ks.engage(reason="DAILY_LOSS_5PCT")
    assert first["unverified"] == 1
    broker.refuse = False
    refused_calls = len(broker.close_calls)
    gate = asyncio.Event()
    broker.gates["AAA"] = gate
    orch = _Orch()
    req = _control_req(ks, orch)
    press1 = asyncio.create_task(kill(req))
    try:
        await asyncio.wait_for(broker.reached.wait(), 5)
        direct = await ks.engage(reason="operator_kill_via_ui", retry_incomplete=True)
        assert direct["in_progress"] is True
        assert direct["engaged_by"] == "operator_kill_via_ui"
        # Not the pressing caller's reason either: an automated engage landing
        # now is still told the operator's flatten is running.
        auto = await ks.engage(reason="DAILY_LOSS_10PCT_7D")
        assert auto["in_progress"] is True
        assert auto["engaged_by"] == "operator_kill_via_ui"

        body = await kill(req)
        assert body["in_progress"] is True
        assert body["complete"] is False
        assert "a flatten started by an earlier KILL press is still running" in body["note"]
        assert "daily-loss breaker" not in body["note"]
        assert ks._kill_reason == "DAILY_LOSS_5PCT"
    finally:
        gate.set()
        res1 = await asyncio.wait_for(press1, 10)
    assert res1["retry"] is True
    assert res1["complete"] is True
    assert broker.close_calls[refused_calls:] == [("AAA", 10)]
    assert ks._kill_reason == "DAILY_LOSS_5PCT"
    assert orch.calls == ["pause", "pause"]


@pytest.mark.asyncio
async def test_a_press_during_a_re_press_after_a_relaunch_names_the_press():
    """review 7 C5 — kill restored at boot with the throttle's reason; a press during the re-press flatten."""
    from app.api.control import kill

    book = _Book([_row(1, "AAA")])
    broker = _Broker()
    ks = _kill(broker, book, _executor(broker, book))
    ks.restore_killed_state(True, "drawdown_kill: 0.52")
    gate = asyncio.Event()
    broker.gates["AAA"] = gate
    running = asyncio.create_task(ks.engage(reason="operator_kill_via_ui", retry_incomplete=True))
    try:
        await asyncio.wait_for(broker.reached.wait(), 5)
        second = await ks.engage(reason="operator_kill_via_ui", retry_incomplete=True)
        assert second["in_progress"] is True
        assert second["engaged_by"] == "operator_kill_via_ui"
        body = await kill(_control_req(ks))
        assert "a flatten started by an earlier KILL press is still running" in body["note"]
        assert "drawdown throttle" not in body["note"]
    finally:
        gate.set()
        res = await asyncio.wait_for(running, 10)
    assert res["retry"] is True
    assert res["unverified"] == 0
    assert ks._kill_reason == "drawdown_kill: 0.52"


@pytest.mark.asyncio
async def test_a_new_kill_after_a_lift_names_its_own_starter_not_the_last_press():
    """review 7 C5 (regression guard) — a re-press, a lift, then a new throttle kill: no stale starter."""
    book = _Book([_row(1, "AAA")])
    broker = _Broker()
    ks = _kill(broker, book, _executor(broker, book))
    assert (await ks.engage(reason="DAILY_LOSS_5PCT"))["unverified"] == 0
    # An operator re-press of the engaged kill runs (and finishes) a flatten.
    again = await ks.engage(reason="operator_kill_via_ui", retry_incomplete=True)
    assert again["retry"] is True
    assert again["unverified"] == 0
    await ks.reset()
    assert ks.killed is False
    book.rows[1].status = "CLOSED"  # the reconciler booked row 1's close
    book.rows[2] = _row(2, "BBB")
    gate = asyncio.Event()
    broker.reached = asyncio.Event()
    broker.gates["BBB"] = gate
    running = asyncio.create_task(ks.engage(reason="drawdown_kill: 0.2"))
    try:
        await asyncio.wait_for(broker.reached.wait(), 5)
        press = await ks.engage(reason="operator_kill_via_ui", retry_incomplete=True)
        assert press["in_progress"] is True
        assert press["engaged_by"] == "drawdown_kill: 0.2"
    finally:
        gate.set()
        res = await asyncio.wait_for(running, 10)
    assert res["retry"] is False
    assert ks._kill_reason == "drawdown_kill: 0.2"
