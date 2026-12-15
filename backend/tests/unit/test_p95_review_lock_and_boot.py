"""P.95 review — three more confirmed defects.

1. **The daily-counter lock was held across an unbounded broker call.**
   A1 fixed the SAME-TASK re-acquire deadlock; the CROSS-TASK leak
   survived. `_submit_inner` acquires `_live_counters_lock` and it is
   released only when `_submit_inner` RETURNS — and the held span covers
   `alpaca.submit_bracket`, which is `asyncio.to_thread(...submit_order)`
   with NO timeout passed to `requests`. A half-open socket (VPN drop,
   laptop sleep/wake, proxy black-hole) blocks that thread indefinitely,
   so the lock is never released and EVERY later LIVE submit parks
   forever on a bare `acquire()`: no exception, no audit, empty
   `last_block_reasons`. A silent, permanent halt of all real-money
   entries — with the dashboard green.

   A hung thread cannot be safely cancelled (cancelling mid-submit
   orphans a real broker order — the whole A2 argument), so the fix
   bounds the WAIT instead: later submits fail fast, loudly, fail-safe.

2. **`stop()` neither cancelled, awaited nor drained in-flight ticks.**
   A2 swapped `gather` for `ensure_future` + `wait`, which stopped
   propagating cancellation to the children.

3. **A brand-new install false-reported PROCESS_RESTART_UNEXPECTED.**
   A fresh DB has no `clean_shutdown` key, and the probe read a missing
   key as "unclean".
"""
from __future__ import annotations

import asyncio

import pytest

from tests.unit._live_executor_harness import (
    FakeEngineState,
    live_executor,
    live_plan,
)


# ═════════════ 1. bounded daily-counter lock ═════════════


def test_lock_timeout_default_and_env_override(monkeypatch):
    ex = live_executor(engine_state_repo=FakeEngineState())
    assert ex._live_counters_lock_timeout_s() == 30.0

    monkeypatch.setenv("TRA_LIVE_COUNTER_LOCK_TIMEOUT_S", "120")
    assert ex._live_counters_lock_timeout_s() == 120.0

    # Floored — an operator cannot set it so low it fires on normal latency.
    monkeypatch.setenv("TRA_LIVE_COUNTER_LOCK_TIMEOUT_S", "0.1")
    assert ex._live_counters_lock_timeout_s() == 5.0

    monkeypatch.setenv("TRA_LIVE_COUNTER_LOCK_TIMEOUT_S", "nonsense")
    assert ex._live_counters_lock_timeout_s() == 30.0


@pytest.mark.asyncio
async def test_a_wedged_lock_refuses_fast_instead_of_parking_forever(
    monkeypatch,
):
    """THE regression: previously this call never returned."""
    monkeypatch.setenv("TRA_LIVE_COUNTER_LOCK_TIMEOUT_S", "5")  # floored to 5
    ex = live_executor(engine_state_repo=FakeEngineState())

    # Simulate a prior submit whose broker thread is hung: the lock is
    # held and never released.
    await ex._live_counters_lock.acquire()

    res = await asyncio.wait_for(
        ex.submit(live_plan(), signal_score=1.0, signal_tags=[], regime="BULL"),
        timeout=20.0,
    )

    assert res is None, "a wedged lock must refuse the entry, not place it"
    assert ex.last_block_reasons == ["live_counter_lock_timeout"], (
        f"the refusal must be visible to the operator, got "
        f"{ex.last_block_reasons!r}"
    )


@pytest.mark.asyncio
async def test_the_wedge_is_audited_critical(monkeypatch):
    """A halt of all LIVE entries must reach the operator off-dashboard."""
    monkeypatch.setenv("TRA_LIVE_COUNTER_LOCK_TIMEOUT_S", "5")
    rows: list[dict] = []

    class _Audit:
        async def record(self, *, action, user, payload):
            rows.append({"action": action, "payload": payload})

    ex = live_executor(engine_state_repo=FakeEngineState(), audit_logger=_Audit())
    await ex._live_counters_lock.acquire()

    await asyncio.wait_for(
        ex.submit(live_plan(), signal_score=1.0, signal_tags=[], regime="BULL"),
        timeout=20.0,
    )

    assert [r["action"] for r in rows] == ["LIVE_COUNTER_LOCK_TIMEOUT"]

    from app.api.health import is_critical_audit_action

    assert is_critical_audit_action("LIVE_COUNTER_LOCK_TIMEOUT"), (
        "must be CRITICAL or it inherits no alert fan-out"
    )


@pytest.mark.asyncio
async def test_a_free_lock_is_unaffected():
    """The bound must not change the happy path."""
    ex = live_executor(engine_state_repo=FakeEngineState())
    # P.100 review C23 — this test calls submit() directly (not live_submit),
    # so it supplies the fresh quote a LIVE entry now needs.
    from unittest.mock import AsyncMock as _AM

    from tests.unit._live_executor_harness import fresh_quote

    ex.alpaca.get_quote = _AM(return_value=fresh_quote("AAPL", 10.0))
    res = await asyncio.wait_for(
        ex.submit(live_plan(), signal_score=1.0, signal_tags=[], regime="BULL"),
        timeout=10.0,
    )
    assert res is not None
    assert not ex._live_counters_lock.locked(), "lock leaked on the happy path"


# ═════════════ 2. stop() drains in-flight ticks ═════════════


@pytest.mark.asyncio
async def test_stop_waits_for_an_inflight_tick_instead_of_racing_teardown():
    from app.modules.strategies.orchestrator import StrategyOrchestrator

    orch = object.__new__(StrategyOrchestrator)
    orch._stop = asyncio.Event()
    orch._task = None
    finished: list[str] = []
    gate = asyncio.Event()

    async def _work():
        await gate.wait()
        finished.append("submit")

    task = asyncio.ensure_future(_work())
    orch._inflight_ticks = {"S": task}

    async def _release():
        await asyncio.sleep(0.05)
        gate.set()

    asyncio.ensure_future(_release())
    await asyncio.wait_for(orch.stop(), timeout=5.0)

    assert finished == ["submit"], (
        "stop() returned while a strategy tick was still submitting — the "
        "DB/write-queue teardown can then orphan a real broker order"
    )


@pytest.mark.asyncio
async def test_stop_does_not_cancel_a_hung_tick():
    """Cancelling mid-submit orphans a broker order — stop() must WAIT,
    bounded, and leave a genuinely hung task running."""
    from app.modules.strategies.orchestrator import StrategyOrchestrator

    orch = object.__new__(StrategyOrchestrator)
    orch._stop = asyncio.Event()
    orch._task = None
    forever = asyncio.Event()

    async def _hang():
        await forever.wait()

    task = asyncio.ensure_future(_hang())
    orch._inflight_ticks = {"S": task}

    await asyncio.wait_for(orch._drain_inflight_ticks(timeout_s=0.1), timeout=5.0)
    assert not task.cancelled(), "a hung submit must not be cancelled"
    forever.set()
    await task


# ═════════════ 3. first boot is not a crash ═════════════


def _clean_shutdown_verdict(prev):
    """Mirror of the lifespan probe's decision, kept in lockstep with
    `app/lifespan.py`'s `first_ever` / `clean` computation."""
    clean = bool(prev.get("clean")) if isinstance(prev, dict) else False
    first_ever = prev is None
    return (not clean) and (not first_ever)


@pytest.mark.parametrize(
    "prev,should_audit,label",
    [
        (None, False, "first-ever boot — no previous run existed"),
        ({"clean": False}, True, "flag exists and says unclean — real crash"),
        ({"clean": True}, False, "clean shutdown"),
        ({}, True, "malformed record — treated as unclean, conservatively"),
    ],
)
def test_process_restart_critical_only_when_a_previous_run_existed(
    prev, should_audit, label
):
    assert _clean_shutdown_verdict(prev) is should_audit, label


def test_lifespan_probe_uses_a_first_boot_guard():
    """Structural pin: the guard must remain in the shipped probe."""
    from pathlib import Path

    src = Path("app/lifespan.py").read_text(encoding="utf-8")
    assert "first_ever = prev is None" in src
    assert "if not clean and not first_ever:" in src
