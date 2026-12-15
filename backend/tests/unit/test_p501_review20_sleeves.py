"""P.101 review 20 — the sleeve lock and unlock notes say what a relaunch,
a recovery and a re-lock actually do, and the drawdown throttle's RECOVERY
audit says what each strategy runs at.

1. CLM19-SLV-1 / THR-R19-3 / R19-*-ENTRY-NOTE-RELAUNCH: a lock during a tier
   that recorded a sleeve for the strategy: a relaunch during the tier cuts
   from that recorded sleeve (reapply_active_tier), not from the lock. The
   skeptic: the number is this tier's cut, not a bound: a step-down to a
   less severe tier while one is active cuts less.
2. THR-R19-4: a correlation cut that also caps the lock still applies after
   the tier recovers (relaunch, re-lock); an unreadable cut store is not a cut.
3. THR-R19-1: an unlock whose restore is followed by a waiting throttle run
   that engages names no correlation cut and reports what it wrote.
4. THR-R19-2: a first throttle read that fails, followed by a snapshot
   rewrite, owes nothing: no retry-first warning.
5. R19-PINSLV-RECOVERY-AUDIT-OVER-LOCK: DRAWDOWN_RECOVERY's restored_sleeves
   is what the sleeve setter wrote (a held lock, None when nothing was
   written) — the skeptic: from the writes, not from the throttle's
   orchestrator reference, which lags a soft_restart.

Each test fails on the pre-round-20 code.
"""
from __future__ import annotations

import asyncio
import copy
from typing import Any

import app.api.strategies as strategies_mod
import app.modules.risk.drawdown_throttle as dt
import pytest
from app.api.strategies import SleeveLockIn, lock_sleeve, unlock_sleeve

from types import SimpleNamespace

from tests.unit.test_p501_review6_sleeves import _Tom
from tests.unit.test_p501_review13_sleeves import _CopyRepo
from tests.unit.test_p501_review15_sleeves import _tom_req
from tests.unit.test_p501_review16_sleeves import (
    _approx_map,
    _recover,
    _relaunch,
    _Row,
    _sleeve,
    _snap,
    _state_of,
    _throttle,
)

THROTTLE = "drawdown_throttle_state"
LOCKS = "sleeve_operator_locks"
PK = "sleeve_operator_prelock"
CUTS = "correlation_cuts_applied"
LEVELS = "correlation_cut_levels"
UNLOCKED = "SLEEVE_UNLOCKED"
RECOVERY = "DRAWDOWN_RECOVERY"
T50 = "DRAWDOWN_THROTTLE_50PCT"
T25 = "DRAWDOWN_THROTTLE_25PCT"


@pytest.fixture(autouse=True)
def fresh_locks(monkeypatch) -> asyncio.Lock:
    lock = asyncio.Lock()
    monkeypatch.setattr(dt, "THROTTLE_STATE_LOCK", lock, raising=True)
    monkeypatch.setattr(strategies_mod, "_SLEEVE_OP_LOCK", asyncio.Lock(), raising=True)
    return lock


async def _lock(req: Any, pct: float) -> dict[str, Any]:
    return await asyncio.wait_for(lock_sleeve("TOM", SleeveLockIn(sleeve_pct=pct), req), 5)


async def _unlock(req: Any) -> dict[str, Any]:
    return await asyncio.wait_for(unlock_sleeve("TOM", req), 5)


def _cut(level: float) -> dict[str, Any]:
    return {CUTS: ["TOM"], LEVELS: {"TOM": {"level": level, "design": 0.08, "on_lock": None}}}


_OLD_ENTRY_PHRASE = "a relaunch while the tier is active runs it at the tier's cut of the lock."
_ROUND19_FULL = "The lock applies in full once the tier has recovered"


def _entry_note(lock: float, runs: float, cut: float, entry: float, after: str | None = None) -> str:
    return (
        f"lock recorded at {lock:.4f}; the strategy runs at {runs:.4f} because a "
        "drawdown-throttle tier is active. When the tier recovers the strategy "
        "returns to the sleeve the tier recorded before it engaged (no higher than "
        "the lock); a relaunch while a tier is active runs it at no more than that "
        f"tier's cut of the {entry:.4f} it recorded for it ({cut:.4f} at this tier; "
        "a less severe tier the throttle steps down to allows more)"
        + (", not of the lock" if abs(entry - lock) > 1e-9 else "")
        + ". "
        + (after or "The lock applies in full once the tier has recovered, from the "
           "next relaunch, or if you lock it again then.")
    )


def _after_cut(level: float) -> str:
    return (
        "Once the tier has recovered, a relaunch or a re-lock runs it at no more "
        f"than the correlation cut on it, {level:.4f}; the lock applies in full "
        "once nothing cuts it."
    )


# ───────────── 1. the entry-tier note: a relaunch cuts from the recorded sleeve ─────────────

# (mode, level, TOM's snapshot entry, running, lock, runs at = entry x multiplier)
_ENTRY = {
    "paper_entry_above_lock": ("PAPER", T50, 0.08, 0.04, 0.06, 0.04),
    "paper_entry_below_lock": ("PAPER", T50, 0.04, 0.02, 0.06, 0.02),
    "paper_entry_is_the_lock": ("PAPER", T50, 0.06, 0.03, 0.06, 0.03),
    "paper_25_entry_above_lock": ("PAPER", T25, 0.08, 0.02, 0.06, 0.02),
    "paper_entry_0.05_lock_0.08": ("PAPER", T50, 0.05, 0.025, 0.08, 0.025),
    "live_entry_above_lock": ("LIVE", T50, 0.08, 0.04, 0.06, 0.04),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_ENTRY))
async def test_the_entry_tier_note_names_what_a_relaunch_during_the_tier_gives(case):
    mode, level, entry, running, lock, runs = _ENTRY[case]
    repo = _CopyRepo({THROTTLE: _state_of(mode, level, {"TOM": entry, "OTHER": 0.08})})
    tom, req = _tom_req(running, repo, mode)

    out = await _lock(req, lock)

    assert out["applied_pct"] == pytest.approx(runs)
    assert out["drawdown_tier_capped"] is True
    assert out["note"] == _entry_note(lock, runs, runs, entry)
    assert _OLD_ENTRY_PHRASE not in out["note"]

    # A relaunch while the tier is active gives the number the note names
    # (not lock x multiplier), and the tier's snapshot is unchanged.
    relaunched = _CopyRepo(copy.deepcopy(repo.data))
    state = await _relaunch(relaunched, mode, _Tom)
    assert _sleeve(state, "TOM") == pytest.approx(runs)
    assert _snap(relaunched)["TOM"] == pytest.approx(entry)
    # RECOVERY returns it to the recorded sleeve, no higher than the lock.
    thr, eq, _a = _throttle(repo, req.app.state, mode)
    await _recover(thr, eq)
    assert tom.sleeve_pct == pytest.approx(min(entry, lock))


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,rows", [
    ("PAPER", [_Row(100_000.0)] * 12 + [_Row(75_000.0)]),  # 25%: the 50PCT band
    ("LIVE", [_Row(100_000.0)] * 12 + [_Row(94_000.0)]),   # 6%: the 50PCT band
])
async def test_a_step_down_while_a_tier_is_active_is_not_bounded_by_the_note(mode, rows):
    """The skeptic's case: a lock during the 25PCT tier (recorded 0.08) runs
    at 0.02. The note names 0.02 as this tier's cut and says a less severe
    tier allows more: the throttle then steps down to 50PCT (TOM 0.04), and
    a relaunch while that tier is active gives 0.04 = min(lock, 0.08 x 0.5).
    Round 20's first design said 'no more than 0.0200' as a bound."""
    repo = _CopyRepo({THROTTLE: _state_of(mode, T25, {"TOM": 0.08, "OTHER": 0.08})})
    tom, req = _tom_req(0.02, repo, mode)

    out = await _lock(req, 0.06)

    assert out["applied_pct"] == pytest.approx(0.02)
    assert out["note"] == _entry_note(0.06, 0.02, 0.02, 0.08)
    assert "a less severe tier the throttle steps down to allows more" in out["note"]
    thr, eq, _a = _throttle(repo, req.app.state, mode)
    eq.rows = list(rows)
    decision = await asyncio.wait_for(thr.run_once(), 5)
    assert decision.kind == "STEP_DOWN"
    assert repo.data[THROTTLE]["active_level"] == T50
    assert tom.sleeve_pct == pytest.approx(0.04)
    relaunched = _CopyRepo(copy.deepcopy(repo.data))
    state = await _relaunch(relaunched, mode, _Tom)
    assert _sleeve(state, "TOM") == pytest.approx(0.04)


# ───────────── 2. a correlation cut that also caps the lock (THR-R19-4) ─────────────


@pytest.mark.asyncio
async def test_a_tier_capped_lock_under_a_cut_says_the_cut_applies_after_the_tier_entry():
    repo = _CopyRepo({THROTTLE: _state_of("PAPER", T50, {"TOM": 0.06, "OTHER": 0.08}), **_cut(0.06)})
    tom, req = _tom_req(0.03, repo, "PAPER")

    out = await _lock(req, 0.08)

    assert out["applied_pct"] == pytest.approx(0.03)
    assert out["correlation_cut_capped"] is True and out["drawdown_tier_capped"] is True
    assert out["note"] == _entry_note(0.08, 0.03, 0.03, 0.06, _after_cut(0.06))
    assert _ROUND19_FULL not in out["note"]

    thr, eq, _a = _throttle(repo, req.app.state, "PAPER")
    await _recover(thr, eq)
    assert tom.sleeve_pct == pytest.approx(0.06)  # the recorded 0.06, not the 0.08 lock
    state = await _relaunch(repo, "PAPER", _Tom)
    assert _sleeve(state, "TOM") == pytest.approx(0.06)  # the cut, not the lock
    again = await _lock(req, 0.08)
    assert again["applied_pct"] == pytest.approx(0.06)


@pytest.mark.asyncio
async def test_a_tier_capped_lock_under_a_cut_says_the_cut_applies_after_the_tier_no_entry():
    repo = _CopyRepo({THROTTLE: _state_of("PAPER", T50, {"OTHER": 0.08}), **_cut(0.06)})
    tom, req = _tom_req(0.03, repo, "PAPER")

    out = await _lock(req, 0.08)

    assert out["applied_pct"] == pytest.approx(0.03)
    assert out["note"] == (
        "lock recorded at 0.0800; the strategy runs at 0.0300 because a "
        "drawdown-throttle tier is active. The tier recorded no sleeve for this "
        "strategy, so if it recovers before the next relaunch the strategy stays at "
        "0.0300; a relaunch while the tier is active runs it at the tier's cut of the "
        "correlation cut on it (0.0600, below the lock), and the tier's recovery then "
        "restores 0.0600. " + _after_cut(0.06)
    )
    assert "the tier's recovery then restores the lock" not in out["note"]

    state = await _relaunch(repo, "PAPER", _Tom)
    assert _sleeve(state, "TOM") == pytest.approx(0.03)
    assert _snap(repo)["TOM"] == pytest.approx(0.06)
    thr, eq, _a = _throttle(repo, state, "PAPER")
    await _recover(thr, eq)
    assert _sleeve(state, "TOM") == pytest.approx(0.06)
    state = await _relaunch(repo, "PAPER", _Tom)
    assert _sleeve(state, "TOM") == pytest.approx(0.06)


@pytest.mark.asyncio
async def test_a_lock_over_an_unreadable_cut_store_does_not_claim_a_cut():
    repo = _CopyRepo({})
    repo.fail_keys = {CUTS}
    tom, req = _tom_req(0.04, repo, "PAPER")

    out = await _lock(req, 0.08)

    assert out["applied_pct"] == pytest.approx(0.04)
    assert out["correlation_cut_capped"] is True
    assert out["note"] == (
        "lock recorded at 0.0800; the strategy runs at 0.0400, no higher than it "
        "ran, because the correlation-cut store could not be read. The lock applies "
        "in full once nothing cuts it: a correlation cut or a drawdown-throttle tier "
        "still applies under it at a relaunch or a re-lock."
    )
    assert "still in place" not in out["note"]
    repo.fail_keys = set()
    state = await _relaunch(repo, "PAPER", _Tom)
    assert _sleeve(state, "TOM") == pytest.approx(0.08)  # nothing cuts it


# ───────────── 3. THR-R19-1 — a tier that engages right after the restore ─────────────


class _GateRepo(_CopyRepo):
    """Pauses the `gate_n`-th read of the throttle state until `go` is set."""

    def __init__(self, data: dict[str, Any], gate_n: int) -> None:
        super().__init__(data)
        self.gate_n, self.n = gate_n, 0
        self.reached, self.go = asyncio.Event(), asyncio.Event()

    async def get(self, key: str, default: Any = None) -> Any:
        if key == THROTTLE:
            self.n += 1
            if self.n == self.gate_n:
                self.reached.set()
                await self.go.wait()
        return await super().get(key, default)


@pytest.mark.asyncio
async def test_an_unlock_restore_cut_by_a_waiting_tier_names_no_correlation_cut():
    repo = _GateRepo({THROTTLE: _state_of("PAPER", None, {}), PK: {"TOM": 0.04}}, gate_n=2)
    tom, req = _tom_req(0.06, repo, "PAPER", lock=0.06)
    thr, eq, _a = _throttle(repo, req.app.state, "PAPER")
    eq.rows = [_Row(100_000.0)] * 12 + [_Row(75_000.0)]  # 25%: PAPER 50PCT
    unlocking = asyncio.create_task(unlock_sleeve("TOM", req))
    await asyncio.wait_for(repo.reached.wait(), 5)
    assert dt.THROTTLE_STATE_LOCK.locked()  # the unlock's re-read holds it
    run = asyncio.create_task(thr.run_once())
    for _ in range(20):
        await asyncio.sleep(0)
    assert not run.done()
    repo.go.set()
    out = await asyncio.wait_for(unlocking, 5)
    decision = await asyncio.wait_for(run, 5)

    assert decision.kind == "ENGAGE_LEVEL_N"
    assert _snap(repo) == _approx_map({"TOM": 0.04})
    assert out["restored"] is True
    assert out["current_pct"] == pytest.approx(0.02)
    assert out["note"] == (
        "lock released; sleeve restored to its pre-lock value 0.0400 (clamped to "
        "design). It runs at 0.0200 now: its sleeve was changed after the restore "
        "(a drawdown-throttle tier that engaged since, or another cut)."
    )
    assert "correlation cut" not in out["note"]
    assert req.app.state.audit_logger.payloads(UNLOCKED)[-1]["restored_pct"] == pytest.approx(0.04)


# ───────────── 4. THR-R19-2 — nothing owed after a snapshot rewrite ─────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("running,recut", [(0.03, True), (0.02, False)])
async def test_a_failed_first_read_then_a_snapshot_rewrite_asks_for_no_retry(running, recut):
    repo = _CopyRepo({THROTTLE: _state_of("PAPER", T50, {"TOM": 0.06, "OTHER": 0.08}), PK: {"TOM": 0.04}})
    repo.fail_nth = {THROTTLE: {1}}
    tom, req = _tom_req(running, repo, "PAPER", lock=0.06)

    out = await _unlock(req)

    assert out["restored"] is False and out["snapshot_rewritten"] is True
    assert tom.sleeve_pct == pytest.approx(0.02)
    assert _snap(repo)["TOM"] == pytest.approx(0.04)
    assert repo.data[PK] == {}
    tail = (
        "lock released; a drawdown-throttle tier is active, so the strategy now runs "
        "at 0.0200, what the tier allows for its pre-lock value — its RECOVERY "
        "snapshot now carries the pre-lock value and restores it when the drawdown "
        "clears."
        if recut else
        "lock released; a drawdown-throttle tier is active, so the sleeve is left "
        "where it is — its RECOVERY snapshot now carries the pre-lock value and "
        "restores it when the drawdown clears."
    )
    assert out["note"] == tail
    assert "Do this before re-locking" not in out["note"]
    retry = await _unlock(req)  # nothing was owed: a retry changes nothing
    assert retry["restored"] is False and tom.sleeve_pct == pytest.approx(0.02)


# ───────────── 5. the RECOVERY audit names what each strategy runs at ─────────────


@pytest.mark.asyncio
async def test_the_recovery_audit_names_a_held_lock_not_the_recorded_sleeve():
    repo = _CopyRepo({THROTTLE: _state_of("PAPER", T50, {"TOM": 0.08, "GONE": 0.05})})
    tom, req = _tom_req(0.04, repo, "PAPER")
    await _lock(req, 0.06)
    thr, eq, taudit = _throttle(repo, req.app.state, "PAPER")

    await _recover(thr, eq)

    assert tom.sleeve_pct == pytest.approx(0.06)
    rec = taudit.payloads(RECOVERY)
    assert len(rec) == 1
    assert rec[0]["restored_sleeves"] == {"TOM": pytest.approx(0.06), "GONE": None}
    assert rec[0].get("recorded_sleeves") == _approx_map({"TOM": 0.08, "GONE": 0.05})
    assert rec[0].get("held_by_lock") == {"TOM": pytest.approx(0.06)}


@pytest.mark.asyncio
async def test_the_recovery_audit_follows_the_engine_the_setter_wrote():
    """The skeptic's case: a soft_restart swaps `state.orchestrator` before
    the throttle is re-pointed. The setter writes the new engine's strategy
    (no lock held there), so the audit names what it wrote (0.08) and holds
    nothing, never the old engine's cut sleeve."""
    repo = _CopyRepo({THROTTLE: _state_of("PAPER", T50, {"TOM": 0.08})})
    old_tom, req = _tom_req(0.04, repo, "PAPER")
    thr, eq, taudit = _throttle(repo, req.app.state, "PAPER")
    new_tom = _Tom("TOM")
    new_tom.sleeve_pct = 0.04
    req.app.state.orchestrator = SimpleNamespace(slots={"TOM": SimpleNamespace(strategy=new_tom)})

    await _recover(thr, eq)

    assert new_tom.sleeve_pct == pytest.approx(0.08)
    assert old_tom.sleeve_pct == pytest.approx(0.04)
    rec = taudit.payloads(RECOVERY)
    assert len(rec) == 1
    assert rec[0]["restored_sleeves"] == {"TOM": pytest.approx(0.08)}
    assert rec[0].get("held_by_lock") == {}
