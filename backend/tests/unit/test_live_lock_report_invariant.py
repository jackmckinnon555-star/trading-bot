"""P.95 A5 — a LiveLockReport must never say "blocked" and "no blockers".

`LiveLockReport` carries two independently-derived notions of ready:

    unlocked        = not failed          (live_trading_lock.py:527)
    order_blockers  = [g for g in gates if not g.passing]   (:274)

Gate 1 can populate `failed` WITHOUT failing its gate: when the persisted
`live_trading_enabled` read raises, it appends `live_enabled_check_err(...)`
to `failed`, and then — if the env var is set — passes the gate anyway. The
result is a report where `unlocked is False` while `order_blockers() == []`.

`PaperExecutor.submit` decides on `order_blockers()`, and its `_eval_errs`
filter does not match that string. So with `LIVE_TRADING_ENABLED=1` in the
environment, a storage error reading the toggle let real orders through
while `/api/live-readiness` and `/api/live-trading/lock-status` — both of
which read `unlocked` — rendered RED.

The defect is the DIVERGENCE, not gate 1's policy: an env var is arguably a
legitimate independent enable signal. So the fix is structural (an
internally inconsistent report is itself a refusal) plus a policy decision
to fail gate 1 closed on a read error, since a DB failure there is the same
class that affects the LIVE daily counters and the persisted limits.
"""
from __future__ import annotations

import itertools
import sqlite3
from types import SimpleNamespace

import pytest

from app.modules.executor import live_trading_lock as ltl
from app.modules.executor.live_trading_lock import (
    LiveLockReport,
    LiveTradingLock,
)

from tests.unit._live_executor_harness import live_executor, live_submit


@pytest.fixture
def flags(monkeypatch, tmp_path):
    """Real gates against real flag files — every gate green EXCEPT the
    one under test."""
    monkeypatch.setattr(ltl, "KILL_FLAG", tmp_path / "kill.flag")
    monkeypatch.setattr(ltl, "UNLOCK_FLAG", tmp_path / "unlock.flag")
    monkeypatch.setattr(ltl, "QUIZ_FLAG", tmp_path / "quiz.flag")
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "1")
    LiveTradingLock.write_quiz_completed()
    LiveTradingLock.write_unlock_flag()
    return tmp_path


def _raising_toggle():
    def _boom():
        raise sqlite3.OperationalError("database is locked")

    return _boom


def _lock(**kw):
    base = dict(
        live_enabled=None,
        key_verified=lambda: {"key_last4": "ABCD"},
        account_check=lambda: (True, "ok"),
    )
    base.update(kw)
    return LiveTradingLock(**base)


# ─────────────────────── the invariant, stated once ───────────────────────


def test_report_invariant_holds_across_a_gate_matrix():
    """`bool(order_blockers()) == (not unlocked)` for EVERY combination of
    `failed` and gate-passing states. This is the structural statement; the
    scenario tests below just show it is reachable in practice."""
    gate_names = ("env", "key", "armed")
    for pass_bits in itertools.product((True, False), repeat=len(gate_names)):
        for failed in ([], ["some_eval_error"]):
            gates = [
                SimpleNamespace(
                    key=n, label=n, passing=p, hint="",
                    required_for_connect=True, detail=None,
                )
                for n, p in zip(gate_names, pass_bits)
            ]
            rep = LiveLockReport(
                unlocked=not failed, failed=list(failed), details={}, gates=gates
            )
            assert bool(rep.order_blockers()) == (not rep.orders_ready), (
                f"divergence: orders_ready={rep.orders_ready} "
                f"blockers={rep.order_blockers()} failed={failed} "
                f"gates={pass_bits}"
            )


def test_connect_blockers_mirror_connect_ready():
    """`connect_ready` is derived from the same gate list as
    `connect_blockers`, so the two cannot diverge the way the ORDER pair
    could — pin that they stay in step across the matrix anyway."""
    for passing in (True, False):
        gates = [
            SimpleNamespace(key="env", label="env", passing=passing, hint="",
                            required_for_connect=True, detail=None),
        ]
        rep = LiveLockReport(
            unlocked=passing, failed=[] if passing else ["x"],
            details={}, gates=gates,
        )
        assert bool(rep.connect_blockers()) == (not rep.connect_ready)


# ─────────────────── the reachable scenario (gate 1) ───────────────────


@pytest.mark.asyncio
async def test_order_blockers_nonempty_when_the_toggle_read_raises(flags):
    """With the env var set and the persisted toggle unreadable, the real
    evaluator must not produce an empty blocker list."""
    lock = _lock(live_enabled=_raising_toggle())
    rep = await lock.is_unlocked()

    assert rep.unlocked is False, "a failed toggle read should not be 'ready'"
    assert rep.order_blockers(), (
        "report says NOT unlocked but lists no order blockers — the executor "
        "decides on this list, so the order would be submitted"
    )


@pytest.mark.asyncio
async def test_executor_refuses_when_the_report_is_not_unlocked(flags):
    """End to end through `submit`: the order must NOT reach the broker."""
    lock = _lock(live_enabled=_raising_toggle())
    ex = live_executor(live_lock=lock)

    res = await live_submit(ex)

    assert res is None, "a real order was submitted on an inconsistent report"
    assert ex.alpaca.submit_bracket.await_count == 0
    assert ex.last_block_reasons, "blocked with no recorded reason"


@pytest.mark.asyncio
async def test_a_healthy_toggle_read_still_permits_the_order(flags):
    """The guard must not turn every LIVE submit into a refusal."""
    lock = _lock(live_enabled=lambda: True)
    ex = live_executor(live_lock=lock)
    assert await live_submit(ex) is not None
    assert ex.alpaca.submit_bracket.await_count == 1
