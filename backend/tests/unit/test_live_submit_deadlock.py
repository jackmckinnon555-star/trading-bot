"""P.95 A1 — the LIVE submit path must not deadlock on its own lock.

The bug these pin (found by the pre-real-money audit, reproduced against
the real class):

    submit()                     paper.py:1020  acquire(_live_counters_lock)
      └─ _live_ceilings_block    paper.py:1022
           └─ _ensure_live_day   paper.py:541
                └─ async with self._live_counters_lock   paper.py:757
                   ^^^ same task, non-reentrant asyncio.Lock -> deadlock

`_live_counters_loaded` starts False and `engine_state_repo` IS wired at
all three production construction sites (lifespan.py:1205,
api/settings.py:1564, api/settings.py:1934), so the early-return at
paper.py:755 never saves it. The release lives in submit()'s `finally`,
which only runs if `_submit_inner` RETURNS — so the lock is also LEAKED,
wedging every later LIVE submit.

Blast radius, and the reason this is a stop-ship rather than "orders are
blocked": `executor.submit` is awaited inside `_handle_proposal` ->
`_run_strategy_tick` -> `asyncio.gather` with no timeout, so `_tick()`
never returns, `_loop()` never iterates, and `_run_exit_management()` --
which runs at the TOP of the tick -- stops for the life of the process.
No max-hold sweep. No 15:55 EOD flatten. And `orchestrator.py`'s
`try/except Exception` around submit cannot catch a hang, so it is silent.

Two intents must SURVIVE the fix, and are pinned separately below,
because the obvious "fixes" break one or the other:
  (a) hydrate-once-per-process, under mutual exclusion
  (b) serialize read->submit->increment so two concurrent proposals
      cannot both pass at count 9 against a cap of 10
"""
from __future__ import annotations

import ast
import asyncio
import inspect

import pytest

from app.modules.risk.live_ceilings import LiveCeilingConfig

from tests.unit._live_executor_harness import (
    FakeEngineState,
    live_executor,
    live_submit,
)


def _et_today_str() -> str:
    """The ET date key `_roll_live_day` uses for the counters."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    return str(datetime.now(ZoneInfo("America/New_York")).date())


# ───────────────────────────── the bug itself ─────────────────────────────


@pytest.mark.asyncio
async def test_first_live_submit_with_engine_state_repo_completes():
    """The deadlock. Fails on the pre-fix tree as a TimeoutError."""
    ex = live_executor()
    res = await live_submit(ex)
    assert res is not None, "the order should have been submitted"
    assert ex.alpaca.submit_bracket.await_count == 1


@pytest.mark.asyncio
async def test_second_live_submit_also_completes_lock_not_leaked():
    """The release is in a `finally` that never ran, so the lock leaked and
    every LATER submit blocked too. Pin that it is free between calls."""
    ex = live_executor()
    await live_submit(ex)
    assert ex._live_counters_lock.locked() is False
    await live_submit(ex)
    assert ex._live_counters_lock.locked() is False
    assert ex.alpaca.submit_bracket.await_count == 2


@pytest.mark.asyncio
async def test_deadlock_does_not_wedge_a_concurrent_submit():
    """A wedged first submit used to strand the lock for everyone else."""
    ex = live_executor()
    a, b = await asyncio.wait_for(
        asyncio.gather(live_submit(ex), live_submit(ex)), timeout=8.0
    )
    assert a is not None and b is not None


# ─────────────────── intent (a): hydrate-once, under the lock ───────────────────


@pytest.mark.asyncio
async def test_hydrated_counters_bind_the_cap_on_the_first_submit():
    """The counters persisted for TODAY must be adopted BEFORE the cap is
    evaluated — a mid-session restart must not hand back a fresh cap.

    This is the test that stops someone "fixing" the hang by deleting the
    hydrate: with the hydrate gone the order would be ACCEPTED.
    """
    repo = FakeEngineState(
        {PaperCountersKey(): {"date": _et_today_str(), "trades": 10, "risk": 0.0}}
    )
    ex = live_executor(
        engine_state_repo=repo,
        live_ceilings=LiveCeilingConfig(max_trades_per_day=10),
    )
    res = await live_submit(ex)
    assert res is None, "the daily trade cap was already exhausted"
    assert any("trades_today" in r for r in ex.last_block_reasons), (
        ex.last_block_reasons
    )
    assert ex.alpaca.submit_bracket.await_count == 0


@pytest.mark.asyncio
async def test_counters_for_a_prior_day_are_not_adopted():
    repo = FakeEngineState(
        {PaperCountersKey(): {"date": "2001-01-01", "trades": 999, "risk": 9e9}}
    )
    ex = live_executor(
        engine_state_repo=repo,
        live_ceilings=LiveCeilingConfig(max_trades_per_day=10),
    )
    assert await live_submit(ex) is not None


# ─────────────── intent (b): serialize read -> submit -> increment ───────────────


@pytest.mark.asyncio
async def test_two_concurrent_submits_cannot_both_pass_at_the_cap():
    """With a cap of 1 and a broker round-trip in between, exactly ONE of
    two concurrent proposals may get through. Pins the reason the lock is
    held across the gate at all — a refactor that drops it fails here."""
    gate = asyncio.Event()
    calls = {"n": 0}

    async def _slow_bracket(_req):
        calls["n"] += 1
        await gate.wait()
        from types import SimpleNamespace

        return SimpleNamespace(id=f"ord-{calls['n']}", legs=[], status="accepted")

    ex = live_executor(
        live_ceilings=LiveCeilingConfig(max_trades_per_day=1),
        submit_bracket=_slow_bracket,
    )

    async def _release_soon():
        await asyncio.sleep(0.05)
        gate.set()

    results = await asyncio.wait_for(
        asyncio.gather(live_submit(ex), live_submit(ex), _release_soon()),
        timeout=10.0,
    )
    submitted = [r for r in results[:2] if r is not None]
    assert len(submitted) == 1, "the cap of 1 was breached by a race"
    assert calls["n"] == 1, "a second order reached the broker past the cap"


# ────────────────────────── the misuse guard ──────────────────────────


@pytest.mark.asyncio
async def test_ensure_live_day_locked_refuses_when_the_lock_is_not_held():
    """The locked variant assumes the caller holds the lock. Calling it
    unlocked is a programming error and must be loud, not a silent
    corruption of the hydrate-once invariant."""
    ex = live_executor()
    with pytest.raises(RuntimeError):
        await ex._ensure_live_day_locked()


@pytest.mark.asyncio
async def test_public_ensure_live_day_still_acquires_for_outside_callers():
    """The public wrapper keeps working for any caller OUTSIDE the held
    span (this is what `test_p91_batch7_review_fixes` exercises)."""
    repo = FakeEngineState(
        {PaperCountersKey(): {"date": _et_today_str(), "trades": 4, "risk": 12.5}}
    )
    ex = live_executor(engine_state_repo=repo)
    await asyncio.wait_for(ex._ensure_live_day(), timeout=5.0)
    assert ex._live_trades_today == 4
    assert ex._live_risk_today == pytest.approx(12.5)
    assert ex._live_counters_lock.locked() is False


# ─────────────────── the bug CLASS, pinned structurally ───────────────────


def test_submit_path_never_calls_the_lock_acquiring_variant():
    """The instance-agnostic guard.

    Any future edit that reintroduces an `_ensure_live_day()` call inside
    the held-lock span fails HERE, at import speed, without needing anyone
    to have thought to write a runtime test for it. This is the test the
    project's history demands: the failure mode is controls that read as
    correct in a docstring and deadlock in code.
    """
    from app.modules.executor import paper as paper_mod

    for fn_name in ("_submit_inner", "_live_ceilings_block"):
        fn = getattr(paper_mod.PaperExecutor, fn_name)
        tree = ast.parse(inspect.cleandoc(inspect.getsource(fn)))
        called = {
            node.func.attr
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        }
        assert "_ensure_live_day" not in called, (
            f"{fn_name} calls the lock-ACQUIRING _ensure_live_day() while the "
            "daily-counter lock is already held — that is the P.95 deadlock. "
            "Call _ensure_live_day_locked() instead."
        )


def PaperCountersKey() -> str:
    from app.modules.executor.paper import PaperExecutor

    return PaperExecutor.LIVE_COUNTERS_KEY
