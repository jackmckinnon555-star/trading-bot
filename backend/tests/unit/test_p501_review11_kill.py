"""P.101 review 11 — the kill switch's PENDING_FILL settle.

- The PENDING_FILL branch cancelled every order of ours on the symbol before
  it read the entry. An entry that had already FILLED but was not booked yet
  (row still PENDING_FILL) has its stop and target legs back top-level in the
  open-order snapshot, with bare-UUID client ids that only the executor's
  order index attributes to us; the symbol-wide cancel took both, and when
  the entry read then failed no close went out, so the position was left with
  neither a stop nor a target. Only the entry order itself is cancelled before
  the read now; the symbol's legs are cancelled right before a close is sent.
- ``_settle_pending_after_breaker``: an outage that fails the reads before the
  row loop opens the broker's circuit breaker, and the settle (entry read and
  blind cancel) was then refused locally in milliseconds, so a working entry
  could fill after the kill. A settle the breaker refused now waits out the
  cooldown once, inside the flatten budget, and tries again; a wait that does
  not fit the budget sleeps nothing and the press reports it (review 12:
  as ``pending_entries_breaker_refused``, not as a refused close).
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import app.modules.executor.kill_switch as ks_mod
import app.modules.market_data.alpaca_client as ac
import pytest
from app.modules.executor.kill_switch import KillSwitch, kill_result_incomplete
from app.modules.market_data.alpaca_client import AlpacaCircuitOpen

from tests.unit.test_p501_review6_kill import _Book, _executor, _kill, paper_mod
from tests.unit.test_p501_review7_kill import _guarded_executor, _GuardStore, _KwLogSpy
from tests.unit.test_p501_review8_pending_entry import _pending

_TAG = "abcd1234"
_PREFIX = f"tra-{_TAG}-"
# The bracket's legs: broker order ids, and bare-UUID client ids (Alpaca
# stamps our client id on the parent only).
_TP = "3f9d2c1e-8b7a-4c55-9e10-6a2b4d8c0f11"
_SL = "a71e5b09-2c4d-4f8e-b3a6-9d0c1e2f3a44"
_TP_COID = "5d0b7e3a-1f2c-4a9d-8e6b-0c4f2a7d9b12"
_SL_COID = "c28e4f61-7a3b-4d0e-9f5c-1b6a8d2e4c73"


@pytest.fixture(autouse=True)
def _tag(monkeypatch):
    monkeypatch.setattr(ac, "_INSTANCE_TAG", _TAG)
    monkeypatch.setattr(paper_mod, "LEG_RELEASE_POLL_S", 0.0)


@pytest.fixture
def kill_log(monkeypatch):
    spy = _KwLogSpy()
    monkeypatch.setattr(ks_mod, "log", spy)
    return spy


@pytest.fixture
def sleeps(monkeypatch):
    """Every asyncio.sleep the test's code asks for (still slept)."""
    real = asyncio.sleep
    seen: list[float] = []

    async def _spy(delay, *a, **kw):
        seen.append(float(delay))
        return await real(delay, *a, **kw)

    monkeypatch.setattr(ks_mod.asyncio, "sleep", _spy)
    return seen


async def _press(broker, book, ex):
    return await asyncio.wait_for(_kill(broker, book, ex).engage(reason="DAILY_LOSS_5PCT"), 20)


class _NotCancelableError(Exception):
    status_code = 422


# ─────────────── (1) the PENDING_FILL branch cancels only the entry itself ───────────────


class _BracketBroker:
    """Row 7's bracket on AAA: entry 'ent-7' (this install's client id) with a
    take-profit and a stop leg.

    ``entry="filled"``: the parent filled (10 shares) but the book has not
    booked it; its working legs come back top-level in the open snapshot and a
    cancel of the parent is refused 422. ``entry="new"``: the unfilled parent is
    listed itself (its legs are held under it). ``entry_read_fails``: every
    read of 'ent-7' raises. Every call is recorded, in order, in ``events``."""

    def __init__(self, *, entry: str, entry_read_fails: bool = False):
        self.entry_status = entry
        self.entry_read_fails = entry_read_fails
        held = "new" if entry == "filled" else "held"
        self.leg_status = {_TP: held, _SL: held}
        self.events: list[tuple] = []
        self.canceled: list[str] = []
        self.close_calls: list[tuple[str, int]] = []

    def _filled_qty(self) -> int:
        return 10 if self.entry_status == "filled" else 0

    def _legs(self) -> list:
        return [
            SimpleNamespace(id=lid, symbol="AAA", client_order_id=coid, side="sell",
                            status=self.leg_status[lid], qty=10, filled_qty=0,
                            filled_avg_price=None, legs=[])
            for lid, coid in ((_TP, _TP_COID), (_SL, _SL_COID))
        ]

    def _entry(self, *, nested: bool = False):
        fq = self._filled_qty()
        return SimpleNamespace(
            id="ent-7", symbol="AAA", client_order_id=f"{_PREFIX}7", side="buy",
            status=self.entry_status, qty=10, filled_qty=fq,
            filled_avg_price=(100.0 if fq else None),
            legs=(self._legs() if nested else []),
        )

    def _working_legs(self) -> list:
        return [leg for leg in self._legs() if leg.status in ("new", "accepted")]

    async def list_orders(self, *, status="all", limit=100, **_kw):
        self.events.append(("list", status))
        if status != "open":
            return []
        if self.entry_status in ("new", "accepted"):
            return [self._entry()]
        return self._working_legs()

    async def get_order(self, oid, *, nested=False):
        oid = str(oid)
        self.events.append(("read", oid, bool(nested)))
        if oid == "ent-7":
            if self.entry_read_fails:
                raise RuntimeError("503 service unavailable")
            return self._entry(nested=nested)
        # A close this kill sent: filled.
        return SimpleNamespace(id=oid, status="filled", filled_qty=10, qty=10,
                               filled_avg_price=99.0, legs=[])

    async def cancel_order(self, oid):
        oid = str(oid)
        self.events.append(("cancel", oid))
        self.canceled.append(oid)
        if oid == "ent-7":
            if self.entry_status == "filled":
                raise _NotCancelableError("422 order is not cancelable")
            self.entry_status = "canceled"
            for lid in self.leg_status:
                self.leg_status[lid] = "canceled"
        elif oid in self.leg_status:
            self.leg_status[oid] = "canceled"

    async def close_position(self, symbol, qty=None):
        q = int(qty or 0)
        self.events.append(("close", symbol, q))
        self.close_calls.append((symbol, q))
        if self._working_legs():
            raise RuntimeError("403 insufficient qty available for order")
        return SimpleNamespace(id=f"close-{len(self.close_calls)}", filled_avg_price=None)

    async def list_positions(self):
        return []


def _indexed_executor(broker, book):
    """The real executor, with the bracket's legs in its order index as
    submit() leaves them (the parent plus its broker-generated legs)."""
    ex = _executor(broker, book)
    ex._index_trade_orders(
        7, "ent-7", SimpleNamespace(legs=[SimpleNamespace(id=_TP), SimpleNamespace(id=_SL)])
    )
    assert {_TP, _SL, "ent-7"} <= set(ex._order_index)
    return ex


@pytest.mark.asyncio
async def test_a_filled_unbooked_entry_that_cannot_be_read_keeps_its_stop_and_target(kill_log):
    """review 11 — entry filled but still PENDING_FILL, the snapshot lists its legs, the entry read fails: no leg cancelled, nothing sold, row unverified."""
    book = _Book([_pending()])
    broker = _BracketBroker(entry="filled", entry_read_fails=True)
    ex = _indexed_executor(broker, book)
    res = await _press(broker, book, ex)
    # The snapshot did list both legs, and both are ours by the order index.
    assert ("list", "open") in broker.events
    assert _TP not in broker.canceled
    assert _SL not in broker.canceled
    assert broker.leg_status == {_TP: "new", _SL: "new"}
    # Only the entry itself was tried, by its own id (refused: it filled).
    assert broker.canceled == ["ent-7"]
    assert broker.close_calls == []
    assert res["orders_canceled"] == 0
    assert res["positions_closed"] == 0
    assert res["pending_entries_unverified"] == 1
    assert res["pending_entries_settled"] == 0
    assert res["unverified"] == 1
    assert res["breaker_open"] is False
    assert kill_result_incomplete(res) is True
    assert "kill.pending_entry_read_err" in kill_log.events
    assert (book.rows[7].status, book.rows[7].sm_state) == ("OPEN", "PENDING_FILL")
    assert ex._closing == set()


@pytest.mark.asyncio
async def test_an_unfilled_entry_in_the_snapshot_is_still_cancelled_and_settled(kill_log):
    """review 11 control — unfilled entry listed in the open snapshot: cancelled by the per-row pass (counted), settled done."""
    book = _Book([_pending()])
    broker = _BracketBroker(entry="new")
    ex = _executor(broker, book)
    res = await _press(broker, book, ex)
    # The per-row pass cancels the entry; the executor's CANCELED stamp then
    # cancels its held legs best-effort (they die with the parent anyway).
    assert broker.canceled[0] == "ent-7"
    assert set(broker.canceled[1:]) <= {_TP, _SL}
    assert broker.close_calls == []
    assert res["orders_canceled"] == 1
    assert res["residual_entries_canceled"] == 0  # the per-row pass cancelled it
    assert res["pending_entries_settled"] == 1
    assert res["pending_entries_unverified"] == 0
    assert res["unverified"] == 0
    assert res["breaker_open"] is False
    assert book.rows[7].status == "CANCELED"
    # Cancelled before the settle read it.
    first_read = broker.events.index(("read", "ent-7", False))
    assert broker.events.index(("cancel", "ent-7")) < first_read


@pytest.mark.asyncio
async def test_a_filled_entry_read_as_filled_cancels_its_legs_only_then_and_closes(kill_log):
    """review 11 — the read reports 10 filled: the legs are cancelled only after that read, right before close_position(AAA, 10) (before, they went ahead of the read)."""
    book = _Book([_pending()])
    broker = _BracketBroker(entry="filled")
    ex = _indexed_executor(broker, book)
    res = await _press(broker, book, ex)
    assert sorted(broker.canceled) == sorted([_TP, _SL])
    assert broker.close_calls == [("AAA", 10)]
    ev = broker.events
    settle_read = ev.index(("read", "ent-7", False))
    close_at = ev.index(("close", "AAA", 10))
    for lid in (_TP, _SL):
        assert settle_read < ev.index(("cancel", lid)) < close_at
    assert res["orders_canceled"] == 2
    assert res["positions_closed"] == 1
    assert res["pending_entries_unverified"] == 0
    assert res["unverified"] == 0
    assert res["breaker_open"] is False


# ─────────────── (2) a settle refused by the circuit breaker waits it out once ───────────────


class _BreakerBroker:
    """The REST circuit breaker is open until ``_cb_open_until`` (loop time):
    until then every call is refused locally with AlpacaCircuitOpen, as the
    real client does. ``always_open``: it trips again on every call. After it
    closes, 'ent-7' reads as a working unfilled entry and a cancel ends it."""

    def __init__(self, open_for: float, *, always_open: bool = False, fail_reads: bool = False):
        self._cb_open_until = asyncio.get_running_loop().time() + open_for
        self.always_open = always_open
        self.fail_reads = fail_reads
        self.entry_status = "new"
        self.refused: list[str] = []
        self.sent: list[tuple[str, float]] = []  # cancels that reached the broker
        self.close_calls: list[tuple[str, int]] = []

    def _gate(self, what: str) -> None:
        if self.always_open or asyncio.get_running_loop().time() < self._cb_open_until:
            self.refused.append(what)
            raise AlpacaCircuitOpen("Alpaca circuit open; cooling down")

    async def list_orders(self, *, status="all", limit=100, **_kw):
        self._gate(f"list:{status}")
        if status == "open" and self.entry_status == "new":
            return [SimpleNamespace(id="ent-7", symbol="AAA", client_order_id=f"{_PREFIX}7",
                                    status="new", qty=10, filled_qty=0)]
        return []

    async def get_order(self, oid, *, nested=False):
        self._gate(f"read:{oid}")
        if self.fail_reads:
            raise RuntimeError("503 service unavailable")
        return SimpleNamespace(id=str(oid), status=self.entry_status, filled_qty=0, qty=10,
                               filled_avg_price=None, legs=[])

    async def cancel_order(self, oid):
        self._gate(f"cancel:{oid}")
        self.sent.append((str(oid), asyncio.get_running_loop().time()))
        if str(oid) == "ent-7":
            self.entry_status = "canceled"

    async def close_position(self, symbol, qty=None):
        self._gate(f"close:{symbol}")
        self.close_calls.append((symbol, int(qty or 0)))
        return SimpleNamespace(id="close-1", filled_avg_price=None)

    async def list_positions(self):
        return []


def _pending_row():
    return SimpleNamespace(id=7, symbol="AAA", qty=10, alpaca_order_id="ent-7",
                           sm_state="PENDING_FILL", status="OPEN", side="BUY")


@pytest.mark.asyncio
async def test_a_settle_the_breaker_refused_waits_out_the_cooldown_and_cancels_the_entry(kill_log, sleeps):
    """review 11 — read and blind cancel refused by the breaker (open 0.2 s): one wait, then the cancel is sent and the entry settles done."""
    broker = _BreakerBroker(0.2)
    ks = KillSwitch(alpaca=broker, mode="LIVE")  # type: ignore[arg-type]
    loop = asyncio.get_running_loop()
    already: set = set()
    out = await asyncio.wait_for(
        ks._settle_pending_after_breaker(_pending_row(), already, loop.time() + 5.0), 5
    )
    assert out == ("done", 0, False)
    assert broker.refused == ["read:ent-7", "cancel:ent-7"]
    assert [oid for oid, _t in broker.sent] == ["ent-7"]
    assert broker.sent[0][1] >= broker._cb_open_until  # sent after the wait
    assert broker.entry_status == "canceled"
    assert "ent-7" in already
    assert len(sleeps) == 1
    assert 0.0 < sleeps[0] <= 0.3
    assert "kill.pending_entry_waiting_for_breaker" in kill_log.events
    assert ks._last_settle_circuit_refused is False


@pytest.mark.asyncio
async def test_a_breaker_wait_past_the_deadline_is_refused_without_sleeping(kill_log, sleeps):
    """review 11 — the cooldown (30 s) does not fit the deadline (1 s): refused=True, nothing slept, no second attempt."""
    broker = _BreakerBroker(30.0)
    ks = KillSwitch(alpaca=broker, mode="LIVE")  # type: ignore[arg-type]
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    out = await asyncio.wait_for(
        ks._settle_pending_after_breaker(_pending_row(), set(), loop.time() + 1.0), 5
    )
    assert out == ("unverified", 0, True)
    assert sleeps == []
    assert loop.time() - t0 < 0.5
    assert broker.refused == ["read:ent-7", "cancel:ent-7"]
    assert broker.sent == []
    assert "kill.pending_entry_waiting_for_breaker" not in kill_log.events


@pytest.mark.asyncio
async def test_a_breaker_that_trips_again_is_waited_out_only_once(kill_log, sleeps):
    """review 11 — still refused after the one wait: refused=True, exactly one sleep and two attempts."""
    broker = _BreakerBroker(0.1, always_open=True)
    ks = KillSwitch(alpaca=broker, mode="LIVE")  # type: ignore[arg-type]
    loop = asyncio.get_running_loop()
    out = await asyncio.wait_for(
        ks._settle_pending_after_breaker(_pending_row(), set(), loop.time() + 5.0), 5
    )
    assert out == ("unverified", 0, True)
    assert len(sleeps) == 1
    assert broker.refused == ["read:ent-7", "cancel:ent-7"] * 2
    assert broker.sent == []


@pytest.mark.asyncio
async def test_a_settle_that_failed_for_another_reason_is_not_waited_on(kill_log, sleeps):
    """review 11 — the read fails with a plain broker error (breaker closed): no wait, not a breaker refusal; the blind cancel still goes out."""
    broker = _BreakerBroker(0.0, fail_reads=True)
    ks = KillSwitch(alpaca=broker, mode="LIVE")  # type: ignore[arg-type]
    loop = asyncio.get_running_loop()
    out = await asyncio.wait_for(
        ks._settle_pending_after_breaker(_pending_row(), set(), loop.time() + 5.0), 5
    )
    assert out == ("unverified", 0, False)
    assert sleeps == []
    assert [oid for oid, _t in broker.sent] == ["ent-7"]
    assert "kill.pending_entry_waiting_for_breaker" not in kill_log.events


@pytest.mark.asyncio
async def test_a_kill_waits_out_a_short_breaker_and_cancels_the_pending_entry(kill_log, monkeypatch):
    """review 11 — the outage opened the breaker (0.2 s) before the row loop: the press waits, cancels ent-7 and settles the row."""
    monkeypatch.setattr(ks_mod, "KILL_FLATTEN_BUDGET_S", 60.0)
    book = _Book([_pending()])
    broker = _BreakerBroker(0.2)
    ex = _executor(broker, book)
    res = await _press(broker, book, ex)
    assert [oid for oid, _t in broker.sent] == ["ent-7"]
    assert broker.sent[0][1] >= broker._cb_open_until
    assert broker.entry_status == "canceled"
    assert broker.close_calls == []
    assert res["pending_entries_settled"] == 1
    assert res["pending_entries_unverified"] == 0
    assert res["breaker_open"] is False
    assert res["unverified"] == 0
    assert book.rows[7].status == "CANCELED"
    assert "kill.pending_entry_waiting_for_breaker" in kill_log.events


@pytest.mark.asyncio
@pytest.mark.parametrize("guards", ["readable", "unreadable"])
async def test_a_pending_settle_the_breaker_keeps_refusing_is_reported(kill_log, monkeypatch, guards):
    """review 11/12 — the cooldown (600 s) outlasts the budget, in both PENDING_FILL branches: row unverified, nothing sent, reported as a refused entry cancel (not a refused close).

    P.101 review 16 — the breaker also refuses the open-order list at the
    start of the flatten, and it is still open before the residual sweep, so
    the list is not read again (one refused 'list:open'): the sweep could not
    run, ``open_orders_unread`` is 1 and ``unverified`` gains 1 (2 with the
    guards readable, 3 with them unreadable). The unread list is the only
    entry-only item (``unverified_entries_only`` 1): the row itself is not."""
    monkeypatch.setattr(ks_mod, "KILL_FLATTEN_BUDGET_S", 60.0)
    book = _Book([_pending()])
    broker = _BreakerBroker(600.0)
    ex = (_executor(broker, book) if guards == "readable"
          else _guarded_executor(broker, book, _GuardStore(None, fails=None)))
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    res = await _press(broker, book, ex)
    assert loop.time() - t0 < 5.0
    assert "read:ent-7" in broker.refused
    assert "cancel:ent-7" in broker.refused
    assert broker.refused.count("list:open") == 1  # the breaker never closed: no re-read
    assert broker.sent == []
    assert broker.close_calls == []
    assert res["breaker_open"] is False
    assert res["pending_entries_breaker_refused"] == 1
    assert res["pending_entries_unverified"] == 1
    assert res["pending_entries_settled"] == 0
    assert res["open_orders_unread"] == 1
    assert res["unverified_entries_only"] == 1
    assert res["unverified"] == (2 if guards == "readable" else 3)
    assert kill_result_incomplete(res) is True
    assert "kill.pending_entry_waiting_for_breaker" not in kill_log.events
    assert (book.rows[7].status, book.rows[7].sm_state) == ("OPEN", "PENDING_FILL")
