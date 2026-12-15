"""Round-8 review fixes — the kill switch's leg release.

- G5 (raw#5): ``_release_working_legs`` freed the symbol whenever no leg cancel
  landed, including when every leg cancel was refused because the leg had
  already ended (404/422). Nothing held the shares any more, so the
  symbol-wide cancel only took unattributed (manual) orders on the symbol with
  it. An ended leg now counts as released; the free still runs when a cancel
  did not land or no leg id could be tried, and the release log reports
  ``already_ended``.
- raw#6 (document only): a working leg the nested read lists without an id is
  neither cancelled nor counted. Real nested reads always carry leg ids; the
  outcome is pinned here as fail-safe (nothing sent, the stop keeps working,
  the row is unverified).

G1's kill half (a PENDING_FILL entry cancelled by id while the guards are
unread) is pinned in test_p501_review8_pending_entry.py, not here.

P.101 review 19 — the full-kill pins below were updated: the bracket row's
entry 'ent-9' (may still be working, since the open-order snapshot failed) is
now cancelled by its own id in the post-close pass, after the row's close (or
after the row was passed over with nothing sent), and read after the verify.
Round 18 read it first, saw it filled, and sent no cancel. The leg release
itself is unchanged: it never tries the entry.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import app.modules.executor.kill_switch as ks_mod
import pytest
from app.modules.market_data.alpaca_client import BrokerCallTimeout

from tests.unit.test_p501_review6_kill import (
    _Book,
    _bracket_row,
    _Broker,
    _canceled,
    _executor,
    _filled,
    _kill,
    _LegsBroker,
    _row,
    paper_mod,
)
from tests.unit.test_p501_review7_kill import _KwLogSpy, _NotCancelableError, _OneLegFails


@pytest.fixture
def kill_log(monkeypatch):
    spy = _KwLogSpy()
    monkeypatch.setattr(ks_mod, "log", spy)
    return spy


@pytest.fixture(autouse=True)
def _no_leg_wait(monkeypatch):
    monkeypatch.setattr(paper_mod, "LEG_RELEASE_POLL_S", 0.0)


def _release_log(kill_log) -> dict:
    (kw,) = [kw for e, kw in kill_log.records if e == "kill.working_legs_released_before_close"]
    return kw


class _NotFoundError(Exception):
    """A 404 with no body text: only the status says the leg is gone."""

    status_code = 404

    def __str__(self) -> str:
        return ""


def _ended_422():
    return _NotCancelableError("order is not cancelable")


def _ended_404():
    return _NotFoundError()


def _ended_text_only():
    return RuntimeError("order is not cancellable")  # no status code at all


class _ScriptedLegs(_LegsBroker):
    """Leg cancels follow ``script`` (per leg id, one step per attempt):
    'ended' — the leg had already ended (marked canceled) and the broker
    refuses the cancel with ``ended_exc()``; 'tp_filled' — the take-profit
    fills 10@104 as the cancel arrives and the OCO sibling is cancelled,
    answered 422; an exception is raised as is. With ``manual``, an
    unattributed 'manual-1' rests on AAA until cancelled."""

    def __init__(self, legs, script, *, manual=False, ended_exc=_ended_422, **kw):
        super().__init__(legs, **kw)
        self.script = {k: list(v) for k, v in script.items()}
        self.manual = manual
        self.ended_exc = ended_exc
        self.cancel_attempts: list[str] = []
        self.open_lists = 0

    async def list_orders(self, *, status="all", limit=100, **kw):
        out = await super().list_orders(status=status, limit=limit, **kw)
        if status == "open":
            self.open_lists += 1
            if self.manual and "manual-1" not in self.canceled:
                out = [*out, SimpleNamespace(id="manual-1", symbol="AAA", client_order_id="",
                                             status="new")]
        return out

    async def cancel_order(self, oid):
        oid = str(oid)
        self.cancel_attempts.append(oid)
        steps = self.script.get(oid)
        if steps:
            step = steps.pop(0)
            if step == "ended":
                if self.legs[oid][0] not in paper_mod._LEG_RELEASED:
                    self.legs[oid][0] = "canceled"
                raise self.ended_exc()
            if step == "tp_filled":
                self.legs["l-tp"] = ["filled", 10, 104.0]
                self.legs["l-sl"][0] = "canceled"
                raise _NotCancelableError("order is not cancelable")
            raise step
        await super().cancel_order(oid)


# ─────────────── G5 — every leg already ended: the symbol is not freed ───────────────


@pytest.mark.asyncio
async def test_a_single_leg_that_had_already_ended_does_not_free_the_symbol(kill_log):
    """review 8 G5 (raw#5 as reported) — the only working leg answers 422: manual-1 stays, the close goes out.

    P.101 review 19 — after the close, the entry 'ent-9' is cancelled by its
    own id and read after the verify (round 18 read it first, saw it filled,
    and sent no cancel, so nothing at all was cancelled). manual-1 still
    stays.

    P.103 (K2) — updated: the open-order list (unreadable at the start of
    the flatten) is read again before the post-close cancels, and it lists
    only the working legs: the entry 'ent-9' filled, so it is not open and
    gets no cancel by its id (it is still read, report only). Round 20
    cancelled it blind, before the list was read again."""
    book = _Book([_bracket_row()])
    broker = _OneLegFails({"l-sl": ["new", 0, None]}, "ended", manual=True, list_failures=2)
    ex = _executor(broker, book)
    res = await _kill(broker, book, ex).engage(reason="DAILY_LOSS_5PCT")
    assert broker.cancel_attempts == ["l-sl"]
    # manual-1 stays: nothing held the shares. The one cancel is the entry's,
    # by its id, after the close.
    assert broker.seq == [
        ("close", "AAA", 10), ("read", "close-1"), ("read", "ent-9"),
    ]
    assert broker.canceled == []
    assert "kill.freed_symbol_orders" not in kill_log.events
    assert broker.close_calls == [("AAA", 10)]
    assert res["orders_canceled"] == 0
    assert res["legs_unsettled"] == 0
    assert res["unverified"] == 0
    kw = _release_log(kill_log)
    assert (kw["trade_id"], kw["symbol"]) == (1, "AAA")
    assert (kw["cancelled"], kw["already_ended"]) == (0, 1)
    assert ex._closing == set()


@pytest.mark.asyncio
async def test_a_take_profit_filling_under_the_kill_leaves_the_manual_order_alone(kill_log):
    """review 8 G5 — the TP fills as the kill cancels it and its OCO sibling ends: both legs 422, nothing freed, no close.

    P.101 review 19 — the entry 'ent-9' (may still be working: the snapshot
    failed) is then cancelled by its own id in the post-close pass and read
    after it; round 18 read it first (filled) and sent no cancel, so nothing
    at all was cancelled. manual-1 still stays and no close goes out.

    P.103 (K2) — updated: the open-order list (unreadable at the start of
    the flatten) is read again before the post-close cancels, and it lists
    only the working legs: the entry 'ent-9' filled, so it is not open and
    gets no cancel by its id (it is still read, report only). Round 20
    cancelled it blind, before the list was read again."""
    book = _Book([_bracket_row()])
    broker = _ScriptedLegs(
        {"l-tp": ["new", 0, None], "l-sl": ["held", 0, None]},
        {"l-tp": ["tp_filled"], "l-sl": ["ended"]},
        manual=True, list_failures=2,
    )
    ex = _executor(broker, book)
    res = await _kill(broker, book, ex).engage(reason="DAILY_LOSS_5PCT")
    assert broker.cancel_attempts == ["l-tp", "l-sl"]
    # manual-1 stays: nothing held the shares. The entry's cancel comes
    # before its only plain read.
    assert broker.seq == [("read", "ent-9")]
    assert broker.canceled == []
    assert "kill.freed_symbol_orders" not in kill_log.events
    assert broker.close_calls == []  # the take-profit sold all 10
    assert res["orders_canceled"] == 0
    assert res["closed_by_legs"] == 1
    assert res["legs_unsettled"] == 0
    assert res["unverified"] == 0
    assert (_release_log(kill_log)["cancelled"], _release_log(kill_log)["already_ended"]) == (0, 2)
    assert ex._closing == set()


@pytest.mark.parametrize(
    "ended_exc",
    [_ended_422, _ended_404, _ended_text_only],
    ids=["422_not_cancelable", "404_status_only", "text_only"],
)
@pytest.mark.asyncio
async def test_release_returns_zero_without_listing_orders_when_every_leg_had_ended(
    kill_log, ended_exc
):
    """review 8 G5 — direct: all ids tried and refused as ended (any reject form) -> 0, no open-order read, manual kept."""
    broker = _ScriptedLegs(
        {"l-tp": ["new", 0, None], "l-sl": ["new", 0, None]},
        {"l-tp": ["ended"], "l-sl": ["ended"]}, manual=True, ended_exc=ended_exc,
    )
    book = _Book([_bracket_row()])
    ks = _kill(broker, book, _executor(broker, book))
    freed = await ks._release_working_legs(_bracket_row(), "AAA", ["l-tp", "l-sl"], [])
    assert freed == 0
    assert broker.cancel_attempts == ["l-tp", "l-sl"]
    assert broker.open_lists == 0
    assert broker.canceled == []
    assert "kill.freed_symbol_orders" not in kill_log.events
    assert "kill.leg_cancel_timeout" not in kill_log.events
    assert (_release_log(kill_log)["cancelled"], _release_log(kill_log)["already_ended"]) == (0, 2)


class _ManualHoldsShares(_ScriptedLegs):
    """Every leg had ended, but the unattributed SELL 'manual-1' holds the
    shares: close_position is refused until manual-1 is cancelled.
    (P.101 review 19 — a refused close is recorded in ``seq`` too.)"""

    async def close_position(self, symbol, qty=None):
        if "manual-1" not in self.canceled:
            self.close_calls.append((symbol, int(qty or 0)))
            self.seq.append(("close_refused", symbol, int(qty or 0)))
            raise RuntimeError("insufficient qty available for order")
        return await super().close_position(symbol, qty=qty)


@pytest.mark.asyncio
async def test_every_leg_ended_then_a_refused_close_still_frees_and_retries(kill_log):
    """review 8 G5 (docstring promise, review 9 gap) — release frees nothing; the refused close frees manual-1 and retries.

    P.101 review 19 — after the retried close, the entry 'ent-9' (may still
    be working: the snapshot failed) is cancelled by its own id and read
    after the verify; round 18 read it first (filled) and sent no cancel, so
    this pin listed manual-1 as the only cancel.

    P.103 (K2) — updated: the open-order list (unreadable at the start of
    the flatten) is read again before the post-close cancels, and it lists
    only the working legs: the entry 'ent-9' filled, so it is not open and
    gets no cancel by its id (it is still read, report only). Round 20
    cancelled it blind, before the list was read again."""
    book = _Book([_bracket_row()])
    broker = _ManualHoldsShares(
        {"l-tp": ["new", 0, None], "l-sl": ["held", 0, None]},
        {"l-tp": ["ended"], "l-sl": ["ended"]},
        manual=True, list_failures=2,
    )
    ex = _executor(broker, book)
    ks = _kill(broker, book, ex)
    res = await asyncio.wait_for(ks.engage(reason="DAILY_LOSS_5PCT"), 20)
    # The release tried both legs, both had ended, so it freed nothing.
    assert (_release_log(kill_log)["cancelled"], _release_log(kill_log)["already_ended"]) == (0, 2)
    # The close was refused; the refused-close free cancelled manual-1 and the
    # retry went out. Only then is the entry cancelled by its id.
    assert broker.cancel_attempts == ["l-tp", "l-sl", "manual-1"]
    assert broker.seq == [
        ("close_refused", "AAA", 10), ("cancel", "manual-1"), ("close", "AAA", 10),
        ("read", "close-1"), ("read", "ent-9"),
    ]
    assert broker.canceled == ["manual-1"]
    assert kill_log.events.count("kill.freed_symbol_orders") == 1
    assert broker.close_calls == [("AAA", 10), ("AAA", 10)]
    assert ks._row_outcomes[ks._row_key(book.rows[1])] == ("submitted", "close-1")
    assert res["orders_canceled"] == 0
    assert res["retries"] == 0  # the in-close retry, not a verify-loop retry
    assert res["legs_unsettled"] == 0
    assert res["unverified"] == 0
    assert ex._closing == set()


# ─────────────── G5 regression guards — the free still runs where it must ───────────────


@pytest.mark.parametrize(
    "fail",
    [BrokerCallTimeout("cancel l-sl never answered"), RuntimeError("connection reset by peer")],
    ids=["timeout", "transport"],
)
@pytest.mark.asyncio
async def test_an_ended_leg_next_to_a_cancel_that_did_not_land_still_frees(kill_log, fail):
    """review 8 G5 (regression guard) — l-tp 422 (ended), l-sl did not land: free the symbol, recount, close once.

    P.101 review 19 — after the close, the entry 'ent-9' (may still be
    working: the snapshot failed) is cancelled by its own id and read after
    the verify; round 18 read it first (filled) and sent no cancel, so this
    pin listed three cancel attempts and l-sl as the only cancel.

    P.103 (K2) — updated: the open-order list (unreadable at the start of
    the flatten) is read again before the post-close cancels, and it lists
    only the working legs: the entry 'ent-9' filled, so it is not open and
    gets no cancel by its id (it is still read, report only). Round 20
    cancelled it blind, before the list was read again."""
    book = _Book([_bracket_row()])
    broker = _ScriptedLegs(
        {"l-tp": ["new", 0, None], "l-sl": ["new", 0, None]},
        {"l-tp": ["ended"], "l-sl": [fail]},
        list_failures=2,
    )
    ex = _executor(broker, book)
    res = await _kill(broker, book, ex).engage(reason="DAILY_LOSS_5PCT")
    assert "kill.freed_symbol_orders" in kill_log.events
    # l-sl's own cancel failed; the free cancelled it on its second attempt.
    # The entry's own cancel comes only after the close.
    assert broker.cancel_attempts == ["l-tp", "l-sl", "l-sl"]
    assert broker.seq == [
        ("cancel", "l-sl"), ("close", "AAA", 10),
        ("read", "close-1"), ("read", "ent-9"),
    ]
    assert broker.canceled == ["l-sl"]
    # Freed before the close: no refused first close, no retry.
    assert broker.close_calls == [("AAA", 10)]
    assert res["orders_canceled"] == 0
    assert res["retries"] == 0
    assert res["legs_unsettled"] == 0
    assert res["unverified"] == 0
    assert (_release_log(kill_log)["cancelled"], _release_log(kill_log)["already_ended"]) == (1, 1)
    assert ex._closing == set()


@pytest.mark.asyncio
async def test_only_the_entry_echo_as_a_working_id_still_frees_the_symbol(kill_log):
    """review 8 G5 (regression guard) — the one working id is the entry itself (skipped): nothing tried, so free.

    P.101 review 19 — the release still skips the entry echo and frees the
    symbol (l-sl) before the close; the entry 'ent-9' (may still be
    working: the snapshot failed) is then cancelled by its own id after the
    close and read after the verify. Round 18 read it first (filled) and sent
    no cancel, so this pin said 'ent-9' was never cancelled.

    P.103 (K2) — updated: the open-order list (unreadable at the start of
    the flatten) is read again before the post-close cancels, and it lists
    only the working legs: the entry 'ent-9' filled, so it is not open and
    gets no cancel by its id (it is still read, report only). Round 20
    cancelled it blind, before the list was read again."""
    book = _Book([_bracket_row()])
    broker = _LegsBroker({"l-sl": ["new", 0, None]}, list_failures=2, anon_legs=True,
                         entry_echo=True)
    ex = _executor(broker, book)
    res = await _kill(broker, book, ex).engage(reason="DAILY_LOSS_5PCT")
    assert "kill.freed_symbol_orders" in kill_log.events
    # The echo is never cancelled as a leg: nothing touches 'ent-9' before
    # the close; its one cancel is by its own id after it.
    assert broker.seq == [
        ("cancel", "l-sl"), ("close", "AAA", 10),
        ("read", "close-1"), ("read", "ent-9"),
    ]
    assert broker.canceled == ["l-sl"]
    # Freed before the close: no refused first close, no retry.
    assert broker.close_calls == [("AAA", 10)]
    assert res["orders_canceled"] == 0
    assert res["retries"] == 0
    assert res["unverified"] == 0
    assert (_release_log(kill_log)["cancelled"], _release_log(kill_log)["already_ended"]) == (1, 0)


@pytest.mark.asyncio
async def test_release_frees_the_symbol_when_no_leg_id_could_be_tried(kill_log):
    """review 8 G5 (regression guard) — direct: only a blank id and the entry's own id: the free runs."""
    broker = _ScriptedLegs({"l-sl": ["new", 0, None]}, {}, manual=True)
    book = _Book([_bracket_row()])
    ks = _kill(broker, book, _executor(broker, book))
    freed = await ks._release_working_legs(_bracket_row(), "AAA", ["", None, "ent-9"], [])
    assert broker.open_lists == 1
    assert sorted(broker.canceled) == ["l-sl", "manual-1"]
    assert "ent-9" not in broker.cancel_attempts
    assert freed == 2
    assert (_release_log(kill_log)["cancelled"], _release_log(kill_log)["already_ended"]) == (2, 0)


# ─────────────── raw#6 (document only) — an id-less working leg fails safe ───────────────


class _MixedIds(_LegsBroker):
    """The nested read lists l-sl without an id (real Alpaca legs always carry one)."""

    async def get_order(self, oid, *, nested=False):
        o = await super().get_order(oid, nested=nested)
        for leg in list(getattr(o, "legs", None) or []):
            if getattr(leg, "id", None) == "l-sl":
                leg.id = None
        return o


@pytest.mark.asyncio
async def test_an_id_less_working_leg_next_to_a_cancelled_one_sends_nothing(kill_log):
    """review 8 raw#6 (pin) — l-tp cancelled, id-less l-sl still working: nothing sent, stop kept, unverified.

    P.101 review 19 — no close goes out, but the entry 'ent-9' (may still be
    working: the snapshot failed) is still cancelled by its own id in the
    post-close pass and read after it; round 18 read it first (filled) and
    sent no cancel, so l-tp was the only cancel. The stop leg is untouched.

    P.103 (K2) — updated: the open-order list (unreadable at the start of
    the flatten) is read again before the post-close cancels, and it lists
    only the working legs: the entry 'ent-9' filled, so it is not open and
    gets no cancel by its id (it is still read, report only). Round 20
    cancelled it blind, before the list was read again."""
    book = _Book([_bracket_row()])
    broker = _MixedIds({"l-tp": ["new", 0, None], "l-sl": ["new", 0, None]}, list_failures=2)
    ex = _executor(broker, book)
    res = await _kill(broker, book, ex).engage(reason="DAILY_LOSS_5PCT")
    assert broker.seq == [("cancel", "l-tp"), ("read", "ent-9")]
    assert broker.canceled == ["l-tp"]
    assert broker.legs["l-sl"][0] == "new"  # the stop keeps protecting the position
    assert broker.close_calls == []
    assert res["orders_canceled"] == 0
    assert res["legs_unsettled"] == 1
    assert res["unverified"] == 1
    assert "kill.close_not_sent_legs_unsettled" in kill_log.events
    assert book.rows[1].status == "OPEN"
    assert ex._closing == set()


# ─────────────── the row's close claim is held THROUGH the kill's own close ───────────────


class _GatedClose(_Broker):
    """Close number ``gate_on`` waits on ``gate`` (``reached`` set on entry).
    With ``first_canceled``, the first close reads back canceled with nothing
    filled, so the verify loop retries the row."""

    def __init__(self, *, gate_on: int, first_canceled: bool = False):
        super().__init__()
        self.gate_on = gate_on
        self.first_canceled = first_canceled
        self.gate = asyncio.Event()

    async def close_position(self, symbol, qty=None):
        self.close_calls.append((symbol, int(qty or 0)))
        self._n += 1
        n = self._n
        if n == self.gate_on:
            self.reached.set()
            await self.gate.wait()
        return SimpleNamespace(id=f"close-{n}", filled_avg_price=101.0)

    async def get_order(self, oid, *, nested=False):
        if self.first_canceled and oid == "close-1":
            return _canceled(oid)
        return _filled(oid)


@pytest.mark.parametrize("phase", ["per_row_close", "verify_retry_close"])
@pytest.mark.asyncio
async def test_the_kill_holds_the_rows_close_claim_through_its_own_close(kill_log, phase):
    """review 8 claim (review 9 gap) — while the kill is inside close_position for row 1, the executor's close of it is refused."""
    book = _Book([_row(1, "AAA")])
    retry = phase == "verify_retry_close"
    broker = _GatedClose(gate_on=2 if retry else 1, first_canceled=retry)
    ex = _executor(broker, book)
    ks = _kill(broker, book, ex)
    engaging = asyncio.create_task(ks.engage(reason="DAILY_LOSS_5PCT"))
    try:
        await asyncio.wait_for(broker.reached.wait(), 5)
        closing_inside = set(ex._closing)
        outcome = await asyncio.wait_for(ex.close(1, reason="MAX_HOLD"), 5)
    finally:
        broker.gate.set()
    res = await asyncio.wait_for(engaging, 20)
    assert closing_inside == {1}  # the kill held the claim inside close_position
    assert outcome is False  # so the executor's close was refused
    # Only the kill's closes went out (one, or the close and its verify retry).
    assert broker.close_calls == [("AAA", 10)] * (2 if retry else 1)
    last = "close-2" if retry else "close-1"
    assert ks._row_outcomes[ks._row_key(book.rows[1])] == ("submitted", last)
    assert res["retries"] == (1 if retry else 0)
    assert res["unverified"] == 0
    assert book.rows[1].status == "OPEN"  # the executor closed nothing
    assert ex._closing == set()
