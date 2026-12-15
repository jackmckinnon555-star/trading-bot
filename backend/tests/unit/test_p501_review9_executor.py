"""Round-9 review H3 — the executor while its saved guards cannot be read.

(a) CLOSE_GUARDS_UNREADABLE / ENTRY_GUARDS_UNREADABLE were written once per
    process, with the flag set BEFORE a best-effort write: a write that
    raised was never retried, and a single audit fell out of the health
    badge's 1-hour window while closes or entries stayed held. `_audit` now
    reports whether it recorded anything, and each audit is written at most
    once per ET day while the hold lasts (the day is claimed before the
    write, released when the write failed). Entry and close keep separate
    keys.
(b) An operator-APPROVED HITL review dispatched while the guards were unread
    was marked [dispatched] and then refused (entry_guard:guards_unread), so
    the approval was consumed. The dispatch now re-reads the guards first and
    leaves the row APPROVED while the read still fails, bounded by the review
    window.
"""
from __future__ import annotations

import asyncio
import gc
import warnings
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from tests.unit.test_p501_review6_guard import _ES, _Broker, _live_ex, _row
from tests.unit.test_p501_review8_entry_guards import _CountingES, _ex, _SubBroker, _submit

_D1 = date(2026, 9, 17)
_D2 = date(2026, 9, 18)


def _on_day(ex, d=_D1):
    """Pin the executor's ET day (never the wall clock)."""
    ex._et_today = lambda: d
    return ex


def _payloads(ex, action):
    return [
        c.kwargs["payload"]
        for c in ex._audit_logger.record.await_args_list
        if c.kwargs.get("action") == action
    ]


def _raise_on_first_write(ex):
    """record() raises 'database is locked' on its first call only."""
    calls: list[str] = []

    async def _record(**kw):
        calls.append(kw.get("action"))
        if len(calls) == 1:
            raise RuntimeError("database is locked")

    ex._audit_logger.record.side_effect = _record
    return calls


def _refused_entry_ex():
    es = _ES()
    b = _SubBroker()
    ex = _on_day(_ex(es, b))
    es.always_fail = True
    return ex, b


def _held_close_ex():
    es = _ES()
    es.always_fail = True
    broker = _Broker()
    ex = _on_day(_live_ex(es, broker=broker, row=_row()))
    ex.trades.get = AsyncMock(side_effect=lambda tid: _row(id=tid))
    return ex, broker


async def _close(ex, tid=7, reason="MAX_HOLD"):
    return await asyncio.wait_for(ex.close(tid, reason=reason), 10)


# ─────────────────────────── (a) the audit reports success ───────────────────────────


@pytest.mark.asyncio
async def test_audit_reports_whether_it_was_recorded():
    """review 9 H3(a) — `_audit` returns True when recorded, False when the logger raised (never raising out) or there is no logger."""
    ex, _ = _refused_entry_ex()
    assert await ex._audit("X", {"k": 1}) is True
    ex._audit_logger.record.side_effect = RuntimeError("database is locked")
    assert await asyncio.wait_for(ex._audit("X", {"k": 2}), 5) is False
    ex._audit_logger = None
    assert await ex._audit("X", {"k": 3}) is False


@pytest.mark.asyncio
async def test_an_executor_with_no_logger_refuses_and_writes_the_audit_once_a_logger_exists():
    """review 9 H3(a) — with no logger nothing counts as written: entries stay refused without raising, and the first refusal after a logger is attached writes the audit."""
    ex, b = _refused_entry_ex()
    ex._audit_logger = None
    for sym in ("QQQ", "IWM", "SPY"):
        assert await _submit(ex, sym) is None
        assert ex.last_block_reasons == ["entry_guard:guards_unread"]
    ex._audit_logger = SimpleNamespace(record=AsyncMock())
    assert await _submit(ex, "DIA") is None
    assert await _submit(ex, "XLF") is None
    assert [p["symbol"] for p in _payloads(ex, "ENTRY_GUARDS_UNREADABLE")] == ["DIA"]
    assert b.submits == []


@pytest.mark.asyncio
async def test_a_none_returning_audit_counts_as_written():
    """review 9 H3(a) (pin) — only an explicit False releases the day: a patched `_audit` that returns None is written once, not per refusal."""
    ex, b = _refused_entry_ex()
    ex._audit = AsyncMock(return_value=None)
    for sym in ("QQQ", "IWM", "SPY"):
        assert await _submit(ex, sym) is None
    assert [c.args[0] for c in ex._audit.await_args_list] == ["ENTRY_GUARDS_UNREADABLE"]
    assert b.submits == []


# ─────────────────────────── (a) a failed write is retried ───────────────────────────


@pytest.mark.asyncio
async def test_an_entry_audit_whose_write_raised_is_written_on_the_next_refusal():
    """review 9 H3(a) — the first ENTRY_GUARDS_UNREADABLE write raises; the next refusal writes it, the one after does not."""
    ex, b = _refused_entry_ex()
    calls = _raise_on_first_write(ex)
    for sym in ("QQQ", "IWM", "SPY"):
        assert await _submit(ex, sym) is None
        assert ex.last_block_reasons == ["entry_guard:guards_unread"]
    assert b.submits == []
    assert calls == ["ENTRY_GUARDS_UNREADABLE", "ENTRY_GUARDS_UNREADABLE"]
    assert [p["symbol"] for p in _payloads(ex, "ENTRY_GUARDS_UNREADABLE")] == ["QQQ", "IWM"]


@pytest.mark.asyncio
async def test_a_close_audit_whose_write_raised_is_written_on_the_next_refusal():
    """review 9 H3(a) — the close twin: the first CLOSE_GUARDS_UNREADABLE write raises and is written on the next held close; nothing is sent."""
    ex, broker = _held_close_ex()
    calls = _raise_on_first_write(ex)
    for _ in range(3):
        assert await _close(ex) is False
    assert broker.close_calls == 0
    assert calls == ["CLOSE_GUARDS_UNREADABLE", "CLOSE_GUARDS_UNREADABLE"]


# ─────────────────────────── (a) once per ET day ───────────────────────────


@pytest.mark.asyncio
async def test_the_entry_audit_repeats_once_on_a_new_et_day_while_entries_stay_refused():
    """review 9 H3(a) — held across ET midnight: one ENTRY_GUARDS_UNREADABLE per day, none reaching the broker."""
    ex, b = _refused_entry_ex()
    for sym in ("QQQ", "IWM"):
        assert await _submit(ex, sym) is None
    _on_day(ex, _D2)
    for sym in ("SPY", "DIA"):
        assert await _submit(ex, sym) is None
    assert [p["symbol"] for p in _payloads(ex, "ENTRY_GUARDS_UNREADABLE")] == ["QQQ", "SPY"]
    assert b.submits == []
    assert ex.last_block_reasons == ["entry_guard:guards_unread"]


@pytest.mark.asyncio
async def test_the_close_audit_repeats_once_on_a_new_et_day_while_closes_stay_held():
    """review 9 H3(a) — the close twin: one CLOSE_GUARDS_UNREADABLE per held day; nothing sent."""
    ex, broker = _held_close_ex()
    for _ in range(2):
        assert await _close(ex, reason="MAX_HOLD") is False
    _on_day(ex, _D2)
    for _ in range(2):
        assert await _close(ex, reason="EOD_FLATTEN") is False
    assert [p["reason"] for p in _payloads(ex, "CLOSE_GUARDS_UNREADABLE")] == [
        "MAX_HOLD", "EOD_FLATTEN",
    ]
    assert broker.close_calls == 0


# ─────────────────────────── (a) concurrent refusals ───────────────────────────


@pytest.mark.asyncio
async def test_concurrent_refused_entries_write_one_audit():
    """review 9 H3(a) — gathered refusals inside a slow write claim the day once (no duplicates); when that one write fails, the next refusal alone retries it."""
    ex, b = _refused_entry_ex()
    fail = [False]

    async def _slow(**kw):
        await asyncio.sleep(0.05)
        if fail[0]:
            raise RuntimeError("database is locked")

    ex._audit_logger.record.side_effect = _slow
    await asyncio.wait_for(asyncio.gather(*[_submit(ex, s) for s in ("A", "B", "C", "D")]), 10)
    assert b.submits == []
    assert len(_payloads(ex, "ENTRY_GUARDS_UNREADABLE")) == 1

    # next day: the one gathered write fails; the refusal after it retries once
    _on_day(ex, _D2)
    fail[0] = True
    await asyncio.wait_for(asyncio.gather(*[_submit(ex, s) for s in ("E", "F", "G")]), 10)
    assert len(_payloads(ex, "ENTRY_GUARDS_UNREADABLE")) == 2
    fail[0] = False
    assert await _submit(ex, "H") is None
    assert await _submit(ex, "I") is None
    assert [p["symbol"] for p in _payloads(ex, "ENTRY_GUARDS_UNREADABLE")][-1] == "H"
    assert len(_payloads(ex, "ENTRY_GUARDS_UNREADABLE")) == 3
    assert b.submits == []


@pytest.mark.asyncio
async def test_concurrent_held_closes_write_one_audit():
    """review 9 H3(a) (pin) — three gathered held closes (different trades) inside a slow write give one CLOSE_GUARDS_UNREADABLE."""
    ex, broker = _held_close_ex()

    async def _slow(**kw):
        await asyncio.sleep(0.05)

    ex._audit_logger.record.side_effect = _slow
    got = await asyncio.wait_for(
        asyncio.gather(*[ex.close(t, reason="MAX_HOLD") for t in (7, 8, 9)]), 10
    )
    assert got == [False, False, False]
    assert broker.close_calls == 0
    assert len(_payloads(ex, "CLOSE_GUARDS_UNREADABLE")) == 1


# ─────────────────────────── (a) separate keys ───────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["close", "entry"])
async def test_the_close_and_entry_audits_do_not_suppress_each_other(first):
    """review 9 H3(a) (pin; r8 UNPINNED) — on one executor, a CLOSE_GUARDS_UNREADABLE does not stand in for the ENTRY_GUARDS_UNREADABLE of the same day, nor the reverse."""
    ex, b = _refused_entry_ex()
    ex.trades.get = AsyncMock(side_effect=lambda tid: _row(id=tid))

    async def _held_close():
        assert await _close(ex, 9, reason="EOD_FLATTEN") is False

    async def _refused_entry():
        assert await _submit(ex, "QQQ") is None
        assert ex.last_block_reasons == ["entry_guard:guards_unread"]

    steps = [_held_close, _refused_entry] if first == "close" else [_refused_entry, _held_close]
    for step in steps + steps:
        await step()
    (close_p,) = _payloads(ex, "CLOSE_GUARDS_UNREADABLE")
    (entry_p,) = _payloads(ex, "ENTRY_GUARDS_UNREADABLE")
    assert (close_p["mode"], close_p["trade_id"], close_p["reason"]) == ("PAPER", 9, "EOD_FLATTEN")
    assert (entry_p["mode"], entry_p["symbol"]) == ("PAPER", "QQQ")
    assert b.submits == []


# ─────────────────────────── (b) the HITL dispatch ───────────────────────────


def _proposal(symbol="AAPL"):
    from app.modules.strategies.base import BracketSpec, SizeHint, TradeProposal

    return TradeProposal(
        strategy_id="LLM_EVENT", tenant_id="default", symbol=symbol, side="BUY",
        size_hint=SizeHint.fixed(10),
        bracket=BracketSpec(entry_price=100.0, stop_price=99.0, target_price=102.0,
                            max_hold_seconds=3600),
        rationale="r", confidence=0.65,
    )


async def _approved_row(db, *, mode, symbol="AAPL"):
    from app.db.repos.pending_review_repo import APPROVED, PendingReviewRepo
    from app.modules.strategies.orchestrator import _serialize_proposal

    p = _proposal(symbol)
    repo = PendingReviewRepo(db)
    rid = await repo.create(
        tenant_id="default", strategy_id="LLM_EVENT", symbol=symbol, side="BUY",
        proposal_json=_serialize_proposal(p), rationale="r", confidence=0.65,
        extra_json={"mode": mode}, window_seconds=900, proposed_at=p.proposed_at,
    )
    await repo.decide(rid, decision=APPROVED, by="operator")
    return rid


def _orch(db, executor):
    """A stub orchestrator for the unbound `_dispatch_approved_reviews`."""
    from app.modules.strategies.orchestrator import StrategyOrchestrator

    slot = SimpleNamespace(enabled=True, strategy=SimpleNamespace(id="LLM_EVENT"))
    st = SimpleNamespace(
        db=db, tenant_id="default", slots={"LLM_EVENT": slot}, executor=executor,
        audit=None, _symbol_proposal_dedupe={},
        _refresh_account_cache=AsyncMock(), _think=MagicMock(),
        _handle_proposal=AsyncMock(),
    )
    st._executor_mode = lambda: StrategyOrchestrator._executor_mode(st)
    return st


async def _dispatch(st):
    from app.modules.strategies.orchestrator import StrategyOrchestrator

    return await asyncio.wait_for(StrategyOrchestrator._dispatch_approved_reviews(st), 10)


async def _review(db, rid):
    from app.db.models import PendingReviewModel

    async with db.session() as s:
        obj = await s.get(PendingReviewModel, rid)
        return obj.decision, obj.decided_reason or ""


def _guarded_ex(es, mode="PAPER"):
    from app.modules.executor.paper import PaperExecutor

    trades = MagicMock()
    trades.list_open = AsyncMock(return_value=[])
    return PaperExecutor(
        alpaca=MagicMock(), trades=trades, slippage=MagicMock(), mode=mode,
        audit_logger=SimpleNamespace(record=AsyncMock()), engine_state_repo=es,
    )


def _thoughts(st):
    return [str(c.args[0]) for c in st._think.call_args_list if c.args]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["PAPER", "LIVE"])
async def test_an_approved_review_is_left_approved_while_the_executor_guards_are_unreadable(db, mode):
    """review 9 H3(b) — while the saved guards cannot be read the approval stays APPROVED (no [dispatched], not handled); it dispatches once the read succeeds."""
    es = _ES()
    es.always_fail = True
    ex = _guarded_ex(es, mode)
    rid = await _approved_row(db, mode=mode)
    st = _orch(db, ex)

    for _ in range(2):  # retried every tick while the read keeps failing
        assert await _dispatch(st) == 0
        assert await _review(db, rid) == ("APPROVED", "")
    st._handle_proposal.assert_not_awaited()
    assert any("deferred" in t and "guards" in t for t in _thoughts(st)), _thoughts(st)
    assert ex._guards_loaded is False

    es.always_fail = False
    assert await _dispatch(st) == 1
    decision, why = await _review(db, rid)
    assert decision == "APPROVED"
    assert "[dispatched]" in why
    st._handle_proposal.assert_awaited_once()
    (_slot, proposal), _ = st._handle_proposal.await_args
    assert (proposal.symbol, proposal.side) == ("AAPL", "BUY")
    assert ex._guards_loaded is True
    # consumed exactly once
    assert await _dispatch(st) == 0
    st._handle_proposal.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_guard_read_that_raises_defers_the_approval(db):
    """review 9 H3(b) — a hydrate that raises is judged by the flag: the dispatch does not raise and the approval stays APPROVED."""
    ex = _guarded_ex(_ES())
    ex.hydrate_guards = AsyncMock(side_effect=RuntimeError("boom"))
    rid = await _approved_row(db, mode="PAPER")
    st = _orch(db, ex)
    assert await _dispatch(st) == 0
    assert await _review(db, rid) == ("APPROVED", "")
    st._handle_proposal.assert_not_awaited()
    ex.hydrate_guards.assert_awaited()


@pytest.mark.asyncio
async def test_a_deferred_approval_still_expires_at_its_window(db):
    """review 9 H3(b) — the deferral is bounded by the review window: past it the row is EXPIRED [expired_after_window], never handled."""
    from app.db.models import PendingReviewModel

    es = _ES()
    es.always_fail = True
    rid = await _approved_row(db, mode="PAPER")
    st = _orch(db, _guarded_ex(es))
    assert await _dispatch(st) == 0
    assert await _review(db, rid) == ("APPROVED", "")

    async with db.session() as s:
        obj = await s.get(PendingReviewModel, rid)
        obj.decision_window_until = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=30)
        await s.commit()
    assert await _dispatch(st) == 0
    decision, why = await _review(db, rid)
    assert decision == "EXPIRED"
    assert "[expired_after_window]" in why
    assert "[dispatched]" not in why
    st._handle_proposal.assert_not_awaited()


@pytest.mark.asyncio
async def test_demo_storeless_and_mock_executors_are_never_deferred(db):
    """review 9 H3(b) (pin) — no guard key (DEMO, no store) or a mock executor: the approval dispatches as before, the DEMO store is never read, and no mock coroutine is left un-awaited."""
    demo_es = _CountingES()
    demo_es.always_fail = True
    mm = MagicMock(mode="PAPER")
    mm.trades.list_open = AsyncMock(return_value=[])
    am = AsyncMock(mode="PAPER")
    cases = [
        ("DEMO", _guarded_ex(demo_es, mode="DEMO")),
        ("PAPER", _guarded_ex(None)),
        ("PAPER", mm),
        ("PAPER", am),
    ]
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always")
        for i, (mode, ex) in enumerate(cases):
            rid = await _approved_row(db, mode=mode, symbol=f"S{i}")
            st = _orch(db, ex)
            assert await _dispatch(st) == 1, (mode, ex)
            decision, why = await _review(db, rid)
            assert decision == "APPROVED", (mode, ex)
            assert "[dispatched]" in why, (mode, ex)
            st._handle_proposal.assert_awaited_once()
        gc.collect()
    assert demo_es.gets == 0
    unawaited = [str(w.message) for w in seen if "never awaited" in str(w.message)]
    assert unawaited == []
