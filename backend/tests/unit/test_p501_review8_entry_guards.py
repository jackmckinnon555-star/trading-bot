"""Round-8 review G2 — the entry side while the stored executor guards
cannot be read.

The untracked-order records (a broker-accepted entry whose OPEN row failed to
persist, or a submit whose outcome is unknown) are stored with the close
guards under executor_guards:<mode>. A failed boot read left them out of
memory: untracked_symbols() was empty, the concurrent / exposure / PDT
counters built from them were 0, and nothing on the entry path read the
store again, so a second entry could go out on the symbol. submit() now
re-reads the store before its gates, refuses every PAPER/LIVE entry while
that read still fails (one CRITICAL ENTRY_GUARDS_UNREADABLE per ET day since
review 9; see test_p501_review9_executor.py), and refuses a symbol with a
recorded untracked order.
"""
from __future__ import annotations

import asyncio
import time
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from app.modules.executor.paper import PaperExecutor
from app.modules.risk.sizing import OrderPlan

from tests.unit.test_p501_review6_guard import _ES, _drain

_PKEY = "executor_guards:PAPER"
_LKEY = "executor_guards:LIVE"


class _SubBroker:
    def __init__(self):
        self.submits: list[tuple[str, int]] = []

    async def get_account(self):
        return SimpleNamespace(equity=100_000.0)

    async def submit_bracket(self, req):
        self.submits.append((req.symbol, req.qty))
        return SimpleNamespace(id=f"ord-{len(self.submits)}", legs=[], status="accepted")

    async def list_orders(self, **kw):
        return []

    async def list_positions(self):
        return []


class _CountingES(_ES):
    def __init__(self, **data):
        super().__init__(**data)
        self.gets = 0

    async def get(self, k):
        self.gets += 1
        return await super().get(k)


def _plan(sym="SPY"):
    return OrderPlan(
        symbol=sym, side="BUY", qty=10, entry_price=500.0, stop_price=495.0,
        target_price=510.0, stop_limit_price=494.5, max_hold_seconds=3600,
        price_tier="MID", atr_stop_mult=1.0, atr_target_mult=2.0, hold_mult=1.0,
        binding_cap="risk",
    )


def _ex(es, broker, *, mode="PAPER", insert_fails=False, open_rows=()):
    trades = MagicMock()
    trades.list_open = AsyncMock(return_value=list(open_rows))
    trades.insert = (
        AsyncMock(side_effect=RuntimeError("database is locked"))
        if insert_fails else AsyncMock(return_value=42)
    )
    ex = PaperExecutor(
        alpaca=broker, trades=trades, slippage=MagicMock(), mode=mode,
        audit_logger=SimpleNamespace(record=AsyncMock()), engine_state_repo=es,
    )
    # a priced marketable limit, no quote round trip
    ex._entry_order_decision = AsyncMock(return_value=("limit", 500.05, None, None))
    return ex


def _audits(ex, action="ENTRY_GUARDS_UNREADABLE"):
    return [
        c.kwargs["payload"]
        for c in ex._audit_logger.record.await_args_list
        if c.kwargs.get("action") == action
    ]


async def _submit(ex, sym="SPY"):
    return await asyncio.wait_for(ex.submit(_plan(sym), signal_score=0.9, signal_tags=[]), 10)


async def _process_one_untracked(es):
    """Process 1: the broker accepts SPY, the OPEN row insert fails, and the
    untracked record is persisted."""
    b1 = _SubBroker()
    p1 = _ex(es, b1, insert_fails=True)
    await p1.rehydrate_order_index()
    assert await _submit(p1) is None
    await _drain(p1)
    assert b1.submits == [("SPY", 10)]
    assert es.d[_PKEY]["untracked"]["ord-1"]["symbol"] == "SPY"


@pytest.mark.asyncio
async def test_a_failed_boot_read_does_not_let_a_second_entry_out_on_the_untracked_symbol():
    """review 8 G2 — boot read fails, ticks pass, SPY is proposed: submit() reads the store, finds the untracked SPY order and refuses."""
    es = _ES()
    await _process_one_untracked(es)
    b2 = _SubBroker()
    p2 = _ex(es, b2)
    es.get_failures = 1
    await p2.rehydrate_order_index()
    assert p2._guards_loaded is False
    assert p2.untracked_symbols() == set()
    for _ in range(3):
        p2.reset_tick_pending()

    assert await _submit(p2, "SPY") is None
    assert b2.submits == []
    assert p2.last_block_reasons == ["entry_guard:untracked_order_on_symbol"]
    assert p2._guards_loaded is True
    assert p2.untracked_symbols() == {"SPY"}
    assert p2._live_pending_opens == 1
    assert _audits(p2) == []  # the read succeeded: no unreadable audit


@pytest.mark.asyncio
async def test_the_ceilings_count_the_stored_untracked_order_on_the_first_submit_after_a_failed_boot_read():
    """review 8 G2 — MAX-1 own rows plus the stored untracked order fill the PAPER concurrent cap on the first submit after a failed boot read."""
    from app.modules.risk.config import MAX_CONCURRENT_POSITIONS

    cap = MAX_CONCURRENT_POSITIONS

    es = _ES()
    await _process_one_untracked(es)
    rows = [
        SimpleNamespace(id=i, symbol=f"S{i}", qty=1, entry_price=10.0,
                        alpaca_order_id=f"o{i}")
        for i in range(cap - 1)
    ]
    b2 = _SubBroker()
    p2 = _ex(es, b2, open_rows=rows)
    es.get_failures = 1
    await p2.rehydrate_order_index()
    assert p2._guards_loaded is False
    p2.reset_tick_pending()
    assert await _submit(p2, "QQQ") is None
    assert b2.submits == []
    assert p2.last_block_reasons == [f"paper_ceiling:concurrent:{cap}>=cap:{cap}"]


@pytest.mark.asyncio
async def test_entries_are_refused_while_the_stored_guards_stay_unreadable_then_resume():
    """review 8 G2 — every read fails: entries refused before the broker, one CRITICAL audit; the first good read lifts it."""
    from app.api.health import is_critical_audit_action

    es = _ES()
    b = _SubBroker()
    ex = _ex(es, b)
    ex._et_today = lambda: date(2026, 9, 17)  # one ET day (review 9: once per day)
    es.always_fail = True
    assert await _submit(ex, "QQQ") is None
    assert await _submit(ex, "IWM") is None
    assert b.submits == []
    assert ex.last_block_reasons == ["entry_guard:guards_unread"]
    assert ex._guards_loaded is False
    (payload,) = _audits(ex)
    assert (payload["mode"], payload["symbol"]) == ("PAPER", "QQQ")
    assert is_critical_audit_action("ENTRY_GUARDS_UNREADABLE") is True

    es.always_fail = False
    assert await _submit(ex, "QQQ") is not None
    assert b.submits == [("QQQ", 10)]
    assert ex._guards_loaded is True
    assert len(_audits(ex)) == 1
    await _drain(ex)


@pytest.mark.asyncio
async def test_a_live_entry_on_a_stored_ambiguous_submit_symbol_is_refused_after_a_failed_boot_read():
    """review 8 G2 (LIVE) — the stored 'coid:' record refuses AAPL after a failed boot read; the counter lock is released."""
    from tests.unit._live_executor_harness import live_executor, live_plan, live_submit

    es = _ES(**{_LKEY: {"untracked": {
        "coid:tra-abc-1": {"symbol": "AAPL", "notional": 1000.0, "at": time.time()},
    }}})
    ex = live_executor(engine_state_repo=es)
    es.get_failures = 1
    await ex.rehydrate_order_index()
    assert ex.untracked_symbols() == set()

    assert await live_submit(ex, live_plan(symbol="AAPL")) is None
    ex.alpaca.submit_bracket.assert_not_called()
    assert ex.last_block_reasons == ["entry_guard:untracked_order_on_symbol"]
    assert not ex._live_counters_lock.locked()
    # another symbol still trades
    assert await live_submit(ex, live_plan(symbol="MSFT")) is not None
    await _drain(ex)


@pytest.mark.asyncio
async def test_the_live_ceilings_count_the_stored_untracked_orders_on_the_first_submit_after_a_failed_boot_read():
    """review 8 G2 (LIVE; r8 UNPINNED) — the read runs before the LIVE ceilings: 3 stored 'coid:' records fill LIVE max-concurrent 3 on the first submit after a failed boot read."""
    from app.modules.risk.live_ceilings import LiveCeilingConfig

    from tests.unit._live_executor_harness import live_executor, live_plan, live_submit

    now = time.time()
    es = _ES(**{_LKEY: {"untracked": {
        f"coid:tra-abc-{i}": {"symbol": f"U{i}", "notional": 10.0, "at": now} for i in range(3)
    }}})
    ex = live_executor(
        engine_state_repo=es, live_ceilings=LiveCeilingConfig(max_concurrent_positions=3),
    )
    ex._audit_logger = SimpleNamespace(record=AsyncMock())
    es.get_failures = 1
    await ex.rehydrate_order_index()
    assert ex._guards_loaded is False
    assert ex.untracked_symbols() == set()

    assert await live_submit(ex, live_plan(symbol="MSFT")) is None
    ex.alpaca.submit_bracket.assert_not_called()
    assert ex.last_block_reasons == ["live_ceiling:concurrent(3>=3)"]
    assert ex._guards_loaded is True
    assert ex.untracked_symbols() == {"U0", "U1", "U2"}
    assert not ex._live_counters_lock.locked()
    assert _audits(ex) == []


class _GuardKeyFailES(_ES):
    """Only the executor_guards:<mode> read fails (the LIVE daily counters,
    stored under other keys, read fine)."""

    def __init__(self, **data):
        super().__init__(**data)
        self.guard_key_fails = True
        self.guard_reads = 0

    async def get(self, k):
        if str(k).startswith("executor_guards:"):
            self.guard_reads += 1
            if self.guard_key_fails:
                raise RuntimeError("database is locked")
        return await super().get(k)


@pytest.mark.asyncio
async def test_a_live_entry_is_refused_while_only_the_stored_guards_are_unreadable():
    """review 8 G2 (LIVE; r8 UNPINNED) — counters readable, guard key not: ['entry_guard:guards_unread'], nothing sent, the counter lock released, one LIVE audit; the first good read lifts it."""
    from tests.unit._live_executor_harness import live_executor, live_plan, live_submit

    es = _GuardKeyFailES()
    ex = live_executor(engine_state_repo=es)
    ex._audit_logger = SimpleNamespace(record=AsyncMock())
    ex._et_today = lambda: date(2026, 9, 17)  # one ET day for the whole test

    for sym in ("MSFT", "NVDA"):
        assert await live_submit(ex, live_plan(symbol=sym)) is None
        ex.alpaca.submit_bracket.assert_not_called()
        assert ex.last_block_reasons == ["entry_guard:guards_unread"]
        assert not ex._live_counters_lock.locked()
    assert es.guard_reads >= 2  # re-read on every submit while it fails
    assert [(a["mode"], a["symbol"]) for a in _audits(ex)] == [("LIVE", "MSFT")]
    assert ex._guards_loaded is False

    es.guard_key_fails = False
    assert await live_submit(ex, live_plan(symbol="MSFT")) is not None
    ex.alpaca.submit_bracket.assert_awaited_once()
    assert ex.last_block_reasons == []
    assert ex._guards_loaded is True
    assert not ex._live_counters_lock.locked()
    assert len(_audits(ex)) == 1
    await _drain(ex)


@pytest.mark.asyncio
async def test_the_live_daily_counters_refusal_is_still_reported_first_when_every_read_fails():
    """review 8 G2 (pin) — the refusal sits after the ceilings: an unreadable store still reports the counters refusal."""
    from tests.unit._live_executor_harness import live_executor, live_plan, live_submit

    es = _ES()
    es.always_fail = True
    ex = live_executor(engine_state_repo=es)
    ex._audit_logger = SimpleNamespace(record=AsyncMock())
    assert await live_submit(ex, live_plan()) is None
    assert ex.last_block_reasons == ["live_ceiling:daily_counters_unavailable(RuntimeError)"]
    assert _audits(ex) == []
    assert not ex._live_counters_lock.locked()


@pytest.mark.parametrize(("mode", "repo"), [("DEMO", "failing"), ("PAPER", None)])
@pytest.mark.asyncio
async def test_demo_and_storeless_executors_are_not_refused(mode, repo):
    """review 8 G2 (control) — no guard key (DEMO, or no store) means nothing to read and nothing refused."""
    es = _ES()
    es.always_fail = True
    b = _SubBroker()
    ex = _ex(es if repo == "failing" else None, b, mode=mode)
    assert await _submit(ex, "SPY") is not None
    assert b.submits == [("SPY", 10)]
    assert _audits(ex) == []


@pytest.mark.asyncio
async def test_a_loaded_executor_does_not_read_the_store_again_on_submit():
    """review 8 G2 (pin) — once a read succeeded, submit() adds no store read."""
    es = _CountingES()
    b = _SubBroker()
    ex = _ex(es, b)
    await ex.rehydrate_order_index()
    assert ex._guards_loaded is True
    n = es.gets
    assert await _submit(ex, "SPY") is not None
    await _drain(ex)
    assert es.gets == n
