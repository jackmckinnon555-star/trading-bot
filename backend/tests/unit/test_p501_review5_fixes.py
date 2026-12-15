"""Round-5 review fixes — the over-sell class.

Every finding below ends the same way: a close is sent for more shares than
the row still holds. On a shared paper account, or next to the operator's own
shares on a real account, the broker accepts it and sells shares the bot does
not own.

- The close guard read only the newest 200 orders, so a busy account hid the
  earlier close and the guard read "no close at the broker".
- close() and the kill switch always closed the row's full qty, even when a
  bracket leg had already sold part or all of it.
- Nothing marked a close as in flight, so two closes of one row (or a close
  and a kill) both went out.
- An accepted close was not recorded before later awaits, so a failed row
  write or a cancellation left nothing to stop the next close.
- A kill re-press skipped the guard for a row whose first close failed, and
  the verify-loop retry never checked it.
- The guard matched a close only on the row's current qty.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import app.modules.executor.paper as paper_mod
from app.modules.executor.kill_switch import KillSwitch
from app.modules.executor.paper import PaperExecutor
from app.modules.market_data.alpaca_client import BrokerCallTimeout
from app.modules.market_data.models import OrderRef
from tests.unit.test_p100_kill_switch_bounded import _Broker as _KillBroker
from tests.unit.test_p100_kill_switch_bounded import _Repo
from tests.unit.test_p100_review_broker_outcome import _close_executor, _CloseBroker
from tests.unit.test_p50_close_paths import _Broker as _PaperBroker
from tests.unit.test_p50_close_paths import _open


def _past_holdoff(ex, tid=7):
    ex._close_unverified[tid] = datetime.now(UTC) - timedelta(
        seconds=ex.CLOSE_UNVERIFIED_HOLDOFF_S + 5
    )


def _order(oid, *, side="SELL", qty=10, status="new", filled_qty=0, fap=None,
           symbol="SPY", at=None):
    return SimpleNamespace(
        id=oid, symbol=symbol, side=side, qty=qty, status=status,
        filled_qty=filled_qty, filled_avg_price=fap,
        submitted_at=at or datetime.now(UTC),
    )


# ─────────────────────────── the guard's order lookup ───────────────────────────


class _BusyAccountBroker(_CloseBroker):
    """Every page the lookup asks for comes back full of other symbols' orders."""

    async def list_orders(self, *, status="all", limit=100, after=None):
        self.list_calls += 1
        return [_order(f"q-{i}", symbol="QQQ", status="filled") for i in range(limit)]


@pytest.mark.asyncio
async def test_a_full_order_page_is_not_proof_that_no_close_landed():
    broker = _BusyAccountBroker(first_error=BrokerCallTimeout("x"))
    ex, _ = _close_executor(broker)
    await ex.close(7)
    _past_holdoff(ex)
    assert await ex.close(7) is False
    assert broker.close_calls == 1
    assert 7 in ex._close_unverified


class _PagingBroker(_CloseBroker):
    """The guarded close is the OLDEST order, followed by 600 later ones. A
    newest-first page never reaches it; an oldest-first walk does."""

    def __init__(self):
        super().__init__(first_error=BrokerCallTimeout("x"))
        t0 = datetime.now(UTC)
        self.all = [_order("the-close", status="filled", filled_qty=10, fap=505.0, at=t0)]
        self.all += [
            _order(f"b-{i}", side="BUY", qty=1, status="filled",
                   at=t0 + timedelta(milliseconds=10 * (i + 1)))
            for i in range(600)
        ]
        self.seen_kwargs: list[dict] = []

    async def list_orders(self, *, status="all", limit=100, after=None,
                          symbols=None, direction=None):
        self.list_calls += 1
        self.seen_kwargs.append({"symbols": symbols, "direction": direction})
        rows = [o for o in self.all if after is None or o.submitted_at > after]
        if symbols:
            rows = [o for o in rows if o.symbol in symbols]
        if direction == "asc":
            return rows[:limit]
        return sorted(rows, key=lambda o: o.submitted_at, reverse=True)[:limit]


@pytest.mark.asyncio
async def test_the_lookup_asks_for_the_symbol_oldest_first():
    """P.101 review 6 (deliberate update) — renamed: the close is on the
    first page here, so this checks the request, not the paging (see
    test_p501_review6_fixes for a close only a later page holds)."""
    broker = _PagingBroker()
    ex, _ = _close_executor(broker)
    await ex.close(7)
    ex._close_unverified[7] = broker.all[0].submitted_at - timedelta(seconds=1)
    ex.CLOSE_UNVERIFIED_HOLDOFF_S = 0.0
    assert await ex.close(7) is True
    assert broker.close_calls == 1
    fields = ex.trades.close_if_open.await_args.kwargs
    assert fields["reason"] == "CLOSE_OUTCOME_RECOVERED" and fields["exit_price"] == 505.0
    assert broker.seen_kwargs[0] == {"symbols": ["SPY"], "direction": "asc"}


@pytest.mark.asyncio
async def test_the_guard_matches_the_qty_the_close_was_sent_for():
    broker = _CloseBroker(
        first_error=BrokerCallTimeout("x"),
        orders=[_order("c-1", qty=10, status="new")],
    )
    ex, row = _close_executor(broker)
    await ex.close(7)
    row.qty = 14  # the entry filled more after the close went out
    _past_holdoff(ex)
    assert await ex.close(7) is False
    assert broker.close_calls == 1


@pytest.mark.asyncio
async def test_a_close_found_filled_for_part_of_a_grown_row_is_not_finished():
    broker = _CloseBroker(
        first_error=BrokerCallTimeout("x"),
        orders=[_order("c-1", qty=10, status="filled", filled_qty=10, fap=505.0)],
    )
    ex, row = _close_executor(broker)
    await ex.close(7)
    row.qty = 14
    _past_holdoff(ex)
    assert await ex.close(7) is False
    assert broker.close_calls == 1
    ex.trades.update_fields.assert_not_awaited()


# ─────────────────────────── a close is recorded the moment it is sent ───────────────────────────


@pytest.mark.asyncio
async def test_an_accepted_close_is_guarded_before_the_row_is_written(monkeypatch):
    async def _locked(*_a, **_k):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(paper_mod, "close_trade_if_open", _locked)
    broker = _CloseBroker(first_error=None)
    ex, _ = _close_executor(broker)
    assert await ex.close(7) is False
    assert 7 in ex._close_unverified
    assert await ex.close(7) is False
    assert broker.close_calls == 1


@pytest.mark.asyncio
async def test_an_accepted_close_known_by_id_is_settled_without_the_holdoff(monkeypatch):
    """The guard keeps the close's order id, so a later close reads that order
    directly: filled → the row is finished from its fill."""
    calls = {"n": 0}
    real = paper_mod.close_trade_if_open

    async def _locked_once(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("database is locked")
        return await real(*a, **k)

    monkeypatch.setattr(paper_mod, "close_trade_if_open", _locked_once)

    class _Readable(_CloseBroker):
        async def get_order(self, oid, *, nested=False):
            return SimpleNamespace(id=oid, status="filled", filled_qty=10,
                                   qty=10, filled_avg_price=506.0)

    broker = _Readable(first_error=None)
    ex, _ = _close_executor(broker)
    assert await ex.close(7) is False
    assert await ex.close(7) is True
    assert broker.close_calls == 1
    assert broker.list_calls == 0
    # P.101 review 6 (deliberate update) — written through close_if_open.
    fields = ex.trades.close_if_open.await_args.kwargs
    assert fields["exit_price"] == 506.0 and fields["status"] == "CLOSED"


@pytest.mark.asyncio
async def test_a_close_cancelled_while_at_the_broker_still_leaves_a_guard():
    class _StoppedMidClose(_CloseBroker):
        async def close_position(self, symbol, qty=None):
            self.close_calls += 1
            raise asyncio.CancelledError()

    broker = _StoppedMidClose(first_error=None)
    ex, _ = _close_executor(broker)
    with pytest.raises(asyncio.CancelledError):
        await ex.close(7)
    assert 7 in ex._close_unverified


@pytest.mark.asyncio
async def test_two_closes_of_one_row_at_once_send_one_close():
    gate = asyncio.Event()

    class _Slow(_CloseBroker):
        async def close_position(self, symbol, qty=None):
            self.close_calls += 1
            await gate.wait()
            return SimpleNamespace(id=f"close-{self.close_calls}", filled_avg_price=501.0)

    broker = _Slow(first_error=None)
    ex, _ = _close_executor(broker)
    ex.trades.close_if_open = AsyncMock(return_value=True)
    first = asyncio.create_task(ex.close(7))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    second = asyncio.create_task(ex.close(7))
    await asyncio.sleep(0.05)
    gate.set()
    assert await second is False
    assert await first is True
    assert broker.close_calls == 1


@pytest.mark.asyncio
async def test_the_guard_keeps_what_it_protects_across_a_restart():
    class _ES:
        def __init__(self):
            self.d: dict = {}

        async def get(self, k):
            return self.d.get(k)

        async def set(self, k, v):
            self.d[k] = v

    es = _ES()

    def _ex():
        trades = MagicMock()
        trades.list_open = AsyncMock(return_value=[])
        return PaperExecutor(alpaca=SimpleNamespace(), trades=trades,
                             slippage=MagicMock(), mode="LIVE", engine_state_repo=es)

    first = _ex()
    first.note_close_in_flight(7, qty=40, order_id="close-a")
    await first._persist_guards()
    second = _ex()
    await second.hydrate_guards()
    assert 7 in second._close_unverified
    # P.101 review 6 (deliberate update) — each close also keeps when it was
    # recorded and its symbol.
    (entry,) = second._close_unverified_meta[7]
    assert (entry["qty"], entry["order_id"]) == (40, "close-a")
    assert entry["at"]


# ─────────────────────────── bracket legs that already sold ───────────────────────────


def _leg(lid, status, *, filled=0, px=None, order_type="limit"):
    return OrderRef(
        id=lid, client_order_id="", symbol="SPY", side="SELL", qty=10,
        status=status, submitted_at=datetime.now(UTC), filled_qty=filled,
        filled_avg_price=px, order_type=order_type,
    )


class _LegBroker(_PaperBroker):
    """Nested reads replay ``leg_reads`` (the last one repeats)."""

    def __init__(self, leg_reads, **kw):
        super().__init__(**kw)
        self.leg_reads = list(leg_reads)

    async def get_order(self, order_id, *, nested=False):
        self.events.append(("get_order", order_id, nested))
        legs = self.leg_reads.pop(0) if len(self.leg_reads) > 1 else self.leg_reads[0]
        if isinstance(legs, BaseException):
            raise legs
        return OrderRef(
            id=order_id, client_order_id="", symbol="SPY", side="BUY", qty=10,
            status="filled", submitted_at=datetime.now(UTC), filled_qty=10,
            filled_avg_price=100.0, legs=legs,
        )

    def close_qtys(self):
        return [e[2] for e in self.events if e[0] == "close_position"]


@pytest.mark.asyncio
async def test_close_sends_only_the_shares_the_legs_have_not_sold(db):
    broker = _LegBroker([[
        _leg("ent-1-tp", "canceled", filled=4, px=104.0),
        _leg("ent-1-sl", "canceled", order_type="stop"),
    ]])
    ex, trades, tid = await _open(db, broker, entered=True)
    assert await ex.close(tid, reason="MAX_HOLD") is True
    assert broker.close_qtys() == [6]
    row = await trades.get(tid)
    assert row.status == "CLOSED"
    assert row.exit_price == pytest.approx((4 * 104.0 + 6 * 101.0) / 10)


@pytest.mark.asyncio
async def test_legs_that_sold_everything_close_the_row_without_a_close(db):
    broker = _LegBroker([[
        _leg("ent-1-tp", "canceled"),
        _leg("ent-1-sl", "filled", filled=10, px=98.0, order_type="stop"),
    ]])
    ex, trades, tid = await _open(db, broker, entered=True)
    assert await ex.close(tid, reason="MAX_HOLD") is True
    assert broker.close_qtys() == []
    row = await trades.get(tid)
    assert (row.status, row.exit_price, row.reason) == ("CLOSED", 98.0, "STOP")


@pytest.mark.asyncio
async def test_a_leg_still_cancelling_is_awaited_and_its_late_fill_counted(db, monkeypatch):
    monkeypatch.setattr(paper_mod, "LEG_RELEASE_POLL_S", 0.0)
    broker = _LegBroker([
        [_leg("ent-1-tp", "pending_cancel"), _leg("ent-1-sl", "pending_cancel", order_type="stop")],
        [_leg("ent-1-tp", "canceled", filled=3, px=104.0),
         _leg("ent-1-sl", "canceled", order_type="stop")],
    ])
    ex, trades, tid = await _open(db, broker, entered=True)
    assert await ex.close(tid, reason="MAX_HOLD") is True
    assert broker.close_qtys() == [7]


@pytest.mark.asyncio
async def test_legs_that_cannot_be_read_send_nothing(db):
    broker = _LegBroker([RuntimeError("broker down")])
    ex, trades, tid = await _open(db, broker, entered=True)
    assert await ex.close(tid, reason="MAX_HOLD") is False
    assert broker.close_qtys() == []
    assert (await trades.get(tid)).status == "OPEN"


# ─────────────────────────── kill switch ───────────────────────────


def _kill_row(qty=10):
    return SimpleNamespace(
        id=1, symbol="AAA", qty=qty, side="BUY", sm_state="ENTERED",
        alpaca_order_id="ent-9", entry_price=100.0, status="OPEN",
        stop_price=98.0, target_price=104.0,
    )


class _KillLegBroker(_KillBroker):
    def __init__(self, legs, **kw):
        super().__init__(**kw)
        self.legs = legs

    async def get_order(self, oid, *, nested=False):
        if nested:
            return SimpleNamespace(id=oid, status="filled", filled_qty=10, legs=self.legs)
        return SimpleNamespace(status="filled", filled_qty=10, qty=10)


def _live_executor(broker, row):
    trades = MagicMock()
    trades.list_open = AsyncMock(return_value=[row])
    trades.get = AsyncMock(return_value=row)
    trades.update_fields = AsyncMock()
    return PaperExecutor(
        alpaca=broker, trades=trades, slippage=MagicMock(), mode="LIVE",
        audit_logger=SimpleNamespace(record=AsyncMock()),
    )


def _kill(broker, row, executor):
    ks = KillSwitch(alpaca=broker, trades_repo=_Repo([row]), mode="LIVE",  # type: ignore[arg-type]
                    executor=executor)
    ks._verify_delay_s = 0.0
    return ks


@pytest.mark.asyncio
async def test_the_kill_closes_only_what_the_legs_left():
    row = _kill_row()
    broker = _KillLegBroker([
        SimpleNamespace(id="l-tp", status="canceled", filled_qty=4, filled_avg_price=104.0, side="SELL"),
        SimpleNamespace(id="l-sl", status="canceled", filled_qty=0, filled_avg_price=None, side="SELL"),
    ])
    await _kill(broker, row, _live_executor(broker, row)).engage(reason="DAILY_LOSS_5PCT")
    assert broker.close_calls == [("AAA", 6)]


@pytest.mark.asyncio
async def test_the_kill_sends_nothing_for_a_row_its_legs_already_closed():
    row = _kill_row()
    broker = _KillLegBroker([
        SimpleNamespace(id="l-sl", status="filled", filled_qty=10, filled_avg_price=98.0, side="SELL"),
    ])
    res = await _kill(broker, row, _live_executor(broker, row)).engage(reason="DAILY_LOSS_5PCT")
    assert broker.close_calls == []
    assert res["unverified"] == 0
    assert res["closed_by_legs"] == 1


@pytest.mark.asyncio
async def test_the_kill_does_not_close_a_row_the_executor_is_closing():
    row = _kill_row()
    gate = asyncio.Event()

    class _Slow(_KillLegBroker):
        async def close_position(self, symbol, qty=None):
            self.close_calls.append((symbol, int(qty or 0)))
            await gate.wait()
            return SimpleNamespace(id="close-x", filled_avg_price=101.0)

    broker = _Slow([])
    ex = _live_executor(broker, row)
    closing = asyncio.create_task(ex.close(1, reason="MAX_HOLD"))
    for _ in range(5):
        await asyncio.sleep(0)
    engaging = asyncio.create_task(_kill(broker, row, ex).engage(reason="DAILY_LOSS_5PCT"))
    await asyncio.sleep(0.05)
    gate.set()
    res = await engaging
    await closing
    assert broker.close_calls == [("AAA", 10)]
    assert res["unverified"] >= 1


class _GuardExecutor:
    """Stands in for the executor: a close sent by the kill arms its guard,
    and the guard refuses a second close."""

    def __init__(self):
        self._close_unverified: dict = {}
        self.verdicts = 0

    def note_close_in_flight(self, tid, qty=None, order_id=None):
        self._close_unverified[int(tid)] = datetime.now(UTC)

    async def close_guard_verdict(self, row):
        self.verdicts += 1
        return "refuse"


@pytest.mark.asyncio
async def test_a_re_press_consults_the_guard_for_a_row_whose_first_close_failed():
    class _Refusing(_KillBroker):
        async def close_position(self, symbol, qty=None):
            self.close_calls.append((symbol, int(qty or 0)))
            raise RuntimeError("insufficient qty available")

    row = SimpleNamespace(id=1, symbol="AAA", qty=10, sm_state="ENTERED")
    broker = _Refusing()
    ex = _GuardExecutor()
    ks = _kill(broker, row, ex)
    await ks.engage(reason="DAILY_LOSS_5PCT")
    sent = len(broker.close_calls)
    ex._close_unverified[1] = datetime.now(UTC)  # the executor's own close timed out
    await ks.engage(reason="operator_kill_via_ui", retry_incomplete=True)
    assert len(broker.close_calls) == sent


@pytest.mark.asyncio
async def test_the_verify_retry_consults_the_guard():
    class _Canceled(_KillBroker):
        async def get_order(self, oid, *, nested=False):
            return SimpleNamespace(status="canceled", filled_qty=0, qty=10)

    row = SimpleNamespace(id=1, symbol="AAA", qty=10, sm_state="ENTERED")
    broker = _Canceled()
    ex = _GuardExecutor()
    res = await _kill(broker, row, ex).engage(reason="DAILY_LOSS_5PCT")
    assert broker.close_calls == [("AAA", 10)]
    assert ex.verdicts >= 1
    assert res["unverified"] >= 1


# ─────────────── correlation cuts vs the other sleeve controllers ───────────────

from tests.unit.test_p501_review3b_fixes import _ES, _Audit, _corr_rows, _mgr  # noqa: E402


def _level(es, sid):
    v = (es.store.get("correlation_cut_levels") or {}).get(sid)
    return v.get("level") if isinstance(v, dict) else v


@pytest.mark.asyncio
async def test_a_cut_made_during_a_throttle_records_the_unthrottled_level():
    es = _ES(drawdown_throttle_state={
        "mode": "PAPER", "active_level": "DRAWDOWN_THROTTLE_50PCT",
        "pre_throttle_sleeves": {"A": 0.2, "B": 0.2},
    })
    audit, calls = _Audit(), []
    mgr = _mgr(_corr_rows(), es=es, audit=audit, calls=calls)
    mgr.orchestrator.slots["A"].strategy.sleeve_pct = 0.1
    mgr.orchestrator.slots["B"].strategy.sleeve_pct = 0.1
    await mgr._correlation_aware_cuts(sleeves={"A": 0.1, "B": 0.1}, decay_inputs=[])
    assert calls == [("A", pytest.approx(0.05))]
    assert _level(es, "A") == pytest.approx(0.10)
    # The throttle's recovery restores the cut, not the pre-cut sleeve.
    assert es.store["drawdown_throttle_state"]["pre_throttle_sleeves"]["A"] == pytest.approx(0.10)


@pytest.mark.asyncio
async def test_a_skipped_run_still_brings_a_raised_cut_back_down():
    es = _ES(correlation_cuts_applied=["A"],
             correlation_cut_levels={"A": {"level": 0.1, "design": 0.2}})
    audit, calls = _Audit(), []
    rows = [r for r in _corr_rows() if "strat:A" in r.signal_tags]
    await _mgr(rows, es=es, audit=audit, calls=calls)._correlation_aware_cuts(
        sleeves={"A": 0.2, "B": 0.2}, decay_inputs=[])
    assert calls == [("A", pytest.approx(0.1))]


@pytest.mark.asyncio
async def test_a_relaunch_scales_a_cut_level_to_a_changed_design_sleeve():
    from app.api.settings import _rewire_sleeve_locks
    from tests.unit.test_p501_review3b_fixes import _StratA, _StratB

    # Cut at 0.02 when the design sleeve was 0.08; this build's design is 0.20.
    es = _ES(correlation_cuts_applied=["A"],
             correlation_cut_levels={"A": {"level": 0.02, "design": 0.08}})
    a, b = _StratA(), _StratB()
    orch = SimpleNamespace(slots={"A": SimpleNamespace(strategy=a), "B": SimpleNamespace(strategy=b)})
    await _rewire_sleeve_locks(SimpleNamespace(_prior_sleeve_locks=None, engine_state_repo=es), None, orch)
    assert a.sleeve_pct == pytest.approx(0.05)


@pytest.mark.asyncio
async def test_the_weekly_reallocation_never_raises_a_cut_strategy_above_its_cut():
    from app.modules.strategies.sleeve_realloc import run_sleeve_reallocation
    from tests.unit.test_p97_sleeve_realloc import _WINNING
    from tests.unit.test_p97_sleeve_realloc import _state as _realloc_state

    st = _realloc_state(pnls={"STRAT_A": _WINNING, "STRAT_B": _WINNING})
    st.engine_state_repo.data.update({
        "correlation_cuts_applied": ["STRAT_A"],
        "correlation_cut_levels": {"STRAT_A": {"level": 0.04, "design": 0.08}},
        # The loop's own earlier cut sits at the same value, so it reads as its own.
        "sleeve_realloc_applied": {"targets": {"STRAT_A": 0.04}},
    })
    st.orchestrator.slots["STRAT_A"].strategy.sleeve_pct = 0.04
    await run_sleeve_reallocation(st)
    assert st.orchestrator.slots["STRAT_A"].strategy.sleeve_pct <= 0.04 + 1e-9


@pytest.mark.asyncio
async def test_a_lock_never_lifts_a_cut_strategy_above_its_cut():
    from app.api.strategies import SleeveLockIn, lock_sleeve
    from tests.unit.test_p97_sleeve_lock_writethrough import _request, _Strat

    strat = _Strat("TOM")
    req = _request(slots={"TOM": SimpleNamespace(strategy=strat)})
    req.app.state.engine_state_repo.data.update({
        "correlation_cuts_applied": ["TOM"],
        "correlation_cut_levels": {"TOM": {"level": 0.04, "design": 0.08}},
    })
    strat.sleeve_pct = 0.04
    await lock_sleeve("TOM", SleeveLockIn(sleeve_pct=0.06), req)
    assert strat.sleeve_pct == pytest.approx(0.04)


@pytest.mark.asyncio
async def test_unlocking_a_lock_a_cut_sat_on_halves_the_restored_sleeve():
    from app.api.strategies import SleeveLockIn, lock_sleeve, unlock_sleeve
    from tests.unit.test_p97_sleeve_lock_writethrough import _request, _Strat

    strat = _Strat("TOM")
    req = _request(slots={"TOM": SimpleNamespace(strategy=strat)})
    await lock_sleeve("TOM", SleeveLockIn(sleeve_pct=0.04), req)  # pre-lock 0.08
    # The weekly run then halved the locked sleeve.
    req.app.state.engine_state_repo.data.update({
        "correlation_cuts_applied": ["TOM"],
        "correlation_cut_levels": {"TOM": {"level": 0.02, "design": 0.08, "on_lock": 0.04}},
    })
    strat.sleeve_pct = 0.02
    await unlock_sleeve("TOM", req)
    assert strat.sleeve_pct == pytest.approx(0.04)
    lv = req.app.state.engine_state_repo.data["correlation_cut_levels"]["TOM"]
    assert lv["level"] == pytest.approx(0.04) and not lv.get("on_lock")


@pytest.mark.asyncio
async def test_unlocking_a_lock_placed_after_a_cut_keeps_the_cut():
    from app.api.strategies import SleeveLockIn, lock_sleeve, unlock_sleeve
    from tests.unit.test_p97_sleeve_lock_writethrough import _request, _Strat

    strat = _Strat("TOM")
    req = _request(slots={"TOM": SimpleNamespace(strategy=strat)})
    req.app.state.engine_state_repo.data.update({
        "correlation_cuts_applied": ["TOM"],
        "correlation_cut_levels": {"TOM": {"level": 0.04, "design": 0.08}},
    })
    strat.sleeve_pct = 0.04
    await lock_sleeve("TOM", SleeveLockIn(sleeve_pct=0.06), req)
    await unlock_sleeve("TOM", req)
    assert strat.sleeve_pct == pytest.approx(0.04)
