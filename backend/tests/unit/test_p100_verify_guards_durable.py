"""P.100 verification V03 / K1 — the executor's real-money guards survive a
restart, and a close sent by someone else is guarded too.

Before this, the close hold-off (no second close for a close that may have
landed) and the ambiguous-submit block (no second entry on a symbol with an
order the book cannot see) lived only in the executor instance. A soft
restart or a relaunch — exactly what an operator does after a CRITICAL alert —
re-armed the double close and the double entry.
"""
from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.modules.executor.paper import PaperExecutor


class _ES:
    def __init__(self):
        self.d: dict = {}

    async def get(self, k):
        return self.d.get(k)

    async def set(self, k, v):
        self.d[k] = v


def _ex(es, *, mode="LIVE"):
    trades = MagicMock()
    trades.list_open = AsyncMock(return_value=[])
    return PaperExecutor(
        alpaca=SimpleNamespace(), trades=trades, slippage=MagicMock(), mode=mode,
        engine_state_repo=es,
    )


@pytest.mark.asyncio
async def test_both_guards_survive_a_new_executor():
    es = _ES()
    first = _ex(es)
    first._note_untracked_order("coid:tra-x", "AAPL", 1500.0)
    first._close_unverified[7] = datetime.now(UTC) - timedelta(seconds=10)
    await first._persist_guards()

    second = _ex(es)
    assert second.untracked_symbols() == set()
    await second.rehydrate_order_index()
    assert second.untracked_symbols() == {"AAPL"}
    assert 7 in second._close_unverified
    assert second._live_pending_opens == 1


@pytest.mark.asyncio
async def test_a_restored_untracked_order_still_expires_on_its_original_clock():
    es = _ES()
    first = _ex(es)
    first._note_untracked_order("coid:tra-y", "MSFT", 900.0)
    first._untracked_orders["coid:tra-y"]["at"] = time.time() - first.UNTRACKED_TTL_S - 5
    await first._persist_guards()
    second = _ex(es)
    await second.hydrate_guards()
    second._prune_untracked([])
    assert second.untracked_symbols() == set()


@pytest.mark.asyncio
async def test_demo_never_persists_guards():
    es = _ES()
    ex = _ex(es, mode="DEMO")
    ex._note_untracked_order("o1", "SPY", 10.0)
    await ex._persist_guards()
    assert es.d == {}


@pytest.mark.asyncio
async def test_an_unreadable_store_keeps_memory_and_retries():
    class _Boom(_ES):
        async def get(self, k):
            raise RuntimeError("locked")

    ex = _ex(_Boom())
    ex._note_untracked_order("o1", "SPY", 10.0)
    await ex.hydrate_guards()
    assert ex._guards_loaded is False
    assert ex.untracked_symbols() == {"SPY"}


@pytest.mark.asyncio
async def test_a_close_sent_by_the_kill_switch_is_guarded_in_the_executor():
    es = _ES()
    ex = _ex(es)
    ex.note_close_in_flight(42)
    assert 42 in ex._close_unverified
    ex.note_close_in_flight("junk")  # never raises
    await ex._persist_guards()
    assert "42" in es.d["executor_guards:LIVE"]["close_unverified"]
