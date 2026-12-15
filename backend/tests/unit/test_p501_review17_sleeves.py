"""P.101 review 17 — the drawdown tier's re-apply records what it cut from in
the same hold of the state lock, a lock is refused while the throttle state
cannot be read, the lock-during-a-tier note says what the tier's recovery
does, an unlock during a tier cuts the strategy to what the tier now allows,
another mode's tier entry is rewritten only when it holds the released lock,
the unlock words an unreadable state as that, and a DEMO launch clears only
its own (or an unstamped) tier.

1. THR-R16-1. A PAPER 50PCT tier whose snapshot holds only OTHER 0.10; S
   (design 0.10) has no entry. `reapply_active_tier` now reads the state,
   cuts and records S: 0.10 in ONE hold of THROTTLE_STATE_LOCK, reading the
   state once. A task queued on the lock while the re-apply reads it sees
   the cuts and S's record together; a throttle run queued there (an
   escalation to 25PCT, or the last recovery evaluation) runs after the
   record, so S is escalated from 0.10 (0.025) or restored to 0.10. Round
   16 let go of the lock between the read and the record (and read the
   state twice): the queued task saw S cut but not recorded, the escalation
   left S at 0.05 above the 25PCT tier, the recovery left S at 0.05 with no
   tier active, and the record was then skipped (the tier had moved).
2. R16-CLAIM-2/3. While the throttle state cannot be read the lock is
   refused: HTTP 503 with the new detail, a SLEEVE_LOCK_REFUSED audit with
   reason "throttle_state_unreadable", nothing written (no pre-lock record,
   no saved lock), the sleeve and the allocator's lock set unchanged, for a
   first lock and a re-lock. When only one read fails, the retry reads the
   state once and records the tier's snapshot value. Round 16 applied the
   lock capped at the running sleeve, recorded that running sleeve (the
   tier's cut) as the pre-lock value, and said a tier was active. Control:
   a readable state with no tier in this mode lets the lock apply.
3. THR-R16-3 / R16-CLAIM-4. The lock-during-a-tier note now says what the
   tier's recovery does: "When the tier recovers the strategy returns to the
   sleeve the tier recorded before it engaged (no higher than the lock); the
   lock applies in full from the next relaunch, or if you lock it again
   then." (round 16: "(the lower of the two applies until the tier
   recovers)"). What round 17 pinned of it: RECOVERY restores the tier's
   0.05 under a 0.08 lock, and a relaunch after the RECOVERY or a re-lock
   applies 0.08. (A relaunch while the tier is still active re-applies the
   tier and was not covered; the note said nothing of it until P.101
   review 19, below.)
4. THR-R16-2. PAPER: TOM (design 0.08) under a reallocator cut of 0.02 is
   locked at 0.08 (pre-lock 0.02); a 50PCT tier engaged over the lock
   (snapshot TOM 0.08, TOM runs 0.04). The unlock rewrites the snapshot to
   0.02 and now cuts TOM to what the tier allows for it, 0.01
   (`tier_recut_pct` 0.01 in the SLEEVE_UNLOCKED audit, the new note), which
   is what a relaunch during the tier gives. Round 16 left TOM at 0.04 (4x
   the tier's cap, 2x the reallocator's cut) with no lock held. Control: a
   strategy already at or under the new cap is left where it is (the round
   16 note).
5. R16-SLV-OTHERMODE-1. An unlock in PAPER rewrites a LIVE tier's TOM entry
   only when that entry holds the lock the unlock released. An entry that
   differs from it (the restore would raise it, or lower it) and an unlock
   with no lock held leave the LIVE state untouched, and a LIVE relaunch
   cuts from the entry LIVE recorded. Round 16 rewrote any entry present.
   Control: an entry equal to the released lock is rewritten, as before.
6. An unlock while the throttle state cannot be read says so: "lock
   released; the drawdown-throttle state could not be read, so the sleeve
   is left where it is. The pre-lock value is kept on record — call unlock
   again to restore it." (with the owed-restore suffix) and, with no
   pre-lock record, "... left where it is — call unlock again to restore
   it."; the audit carries `throttle_state_unreadable` True. Round 16 said a
   drawdown-throttle tier was active.
7. R16-CLAIM-7. The DEMO launch's stuck-kill sweep (the real lifespan,
   booted through the soft_restart suite's harness) keeps a stored tier
   stamped LIVE or PAPER, and still clears a DEMO-stamped or unstamped one
   (audited in DEMO_STUCK_KILL_CLEARED_ON_BOOT). Round 16 reset any active
   tier, so after switching back LIVE traded at full size until its
   throttle re-engaged.

Tests named `..._control` pass on the pre-round-17 code too; every other
test fails there and passes now, for the behavioural reason given in its
docstring.

P.101 review 18 — updated pins (each test says what changed; each updated
case fails on the pre-round-18 code and passes now, except
`test_an_unlock_leaves_another_modes_entry_that_is_not_the_released_lock`:
its update only moved a case out, and its two remaining cases pass on the
pre-round-18 code too, so it is a control for round 18; see CRIT18-5 in its
docstring):
- Section 2. The 503 refusal detail now ends "try again. To cut this
  strategy's risk now, disable it or pause trading.". The lock now re-reads
  the tier right before the slot write (THR-R17-2), so a lock that is applied
  reads the throttle state twice: the retry after a refused lock makes the
  2nd and 3rd reads (round 17: one read per lock call). The refused lock
  still stops at its one read. The test is renamed
  `test_after_a_refused_lock_the_retry_records_the_tiers_value_and_re_reads_the_tier_before_the_write`.
- Section 3. A tier that recorded no sleeve for the strategy gets its own
  note: "The tier recorded no sleeve for this strategy, so its recovery
  leaves it at Y; the lock applies in full from the next relaunch, or if you
  lock it again after the tier recovers." Two of its claims were pinned
  (RECOVERY before any relaunch leaves TOM where it runs; a re-lock after it
  applies the lock). A relaunch while the tier is active was not covered,
  and there the note was false (C18-5): the relaunch ran TOM at the tier's
  cut of the lock and RECOVERY then restored the lock. P.101 review 19
  rewords the note.
- Section 5. Another mode's entry that does not hold the released lock is
  now LOWERED to the restored sleeve when it is above it, and still never
  raised (THR-R17-1 / R17-CRIT-3). The `entry_above_the_restore` case moved
  from the "leaves" test to
  `test_an_unlock_lowers_another_modes_entry_above_the_restored_sleeve`,
  which also re-pins the confirmed THR-R17-1 regression that the round-17
  `no_lock_held` case had pinned as intended: an unlock holding no lock (a
  retry after a failed read, or a lock set lost at a restart) now lowers the
  entry that holds the released 0.08 lock to the restored 0.02, so LIVE's
  relaunch gives 0.01 and its RECOVERY 0.02. The "leaves" test keeps the
  entries at or below the restore (never raised), including one with no
  lock held.

P.101 review 19 — updated pins (each test says what changed; each updated
case fails on the pre-round-19 code and passes now; the cases a test names
as unchanged still pass there):
- Section 3. Both lock-during-a-tier notes now say what a relaunch while the
  tier is active does (C18-5 / R18-PINSLV-NOTE-1): "a relaunch while the
  tier is active runs it at the tier's cut of the lock", and the lock
  applies in full only once the tier has recovered; with no entry for the
  strategy it stays where it runs only if the tier recovers before the next
  relaunch, and after such a relaunch the tier's recovery restores the
  lock. Round 18's "the lock applies in full from the next relaunch" is
  asserted absent. `test_what_the_note_says_happens_at_recovery_and_after`
  gains a `relaunch_during_the_tier` case: the relaunch keeps TOM at 0.025
  (the tier's cap from its recorded 0.05, under the 0.08 lock) and the
  RECOVERY then restores 0.05.
- Section 6. With no pre-lock record, the unlock note for an unreadable
  throttle state now carries the owed-restore suffix too ("Do this before
  re-locking this strategy: ..."; THR-R18-1 / C18-7): the unlock keeps a
  correlation cut's marker of the released lock (when there is one), so the
  retry has to come before a re-lock.
- CRIT18-5: the round-18 control above is named as such in its docstring.
"""
from __future__ import annotations

import asyncio
import copy
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import app.modules.risk.drawdown_throttle as dt
import pytest
from app.api.strategies import SleeveLockIn, lock_sleeve, unlock_sleeve
from app.modules.strategies.sleeve_allocator import SleeveAllocator
from fastapi import HTTPException

from tests.unit.test_p501_review6_sleeves import _CountingLock, _Tom
from tests.unit.test_p501_review13_sleeves import _CopyRepo
from tests.unit.test_p501_review15_sleeves import _tom_req
from tests.unit.test_p501_review16_sleeves import (
    _HEALTHY,
    _S,
    _approx_map,
    _Other,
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
RK = "sleeve_realloc_applied"
LOCKED = "SLEEVE_LOCKED"
LOCK_REFUSED = "SLEEVE_LOCK_REFUSED"
UNLOCKED = "SLEEVE_UNLOCKED"
RECOVERY = "DRAWDOWN_RECOVERY"
DEMO_SWEPT = "DEMO_STUCK_KILL_CLEARED_ON_BOOT"

T50 = "DRAWDOWN_THROTTLE_50PCT"
T25 = "DRAWDOWN_THROTTLE_25PCT"

_OWED = (
    "Do this before re-locking this strategy: a lock placed first can record "
    "the sleeve it runs at now in place of what this unlock owes, and its "
    "unlock would then restore less."
)
_REWRITTEN_NOTE = (
    "lock released; a drawdown-throttle tier is active, so the sleeve is left "
    "where it is — its RECOVERY snapshot now carries the pre-lock value and "
    "restores it when the drawdown clears."
)


@pytest.fixture(autouse=True)
def state_lock(monkeypatch) -> _CountingLock:
    """A new THROTTLE_STATE_LOCK for each test, numbering its holds: a
    module-level asyncio.Lock binds to the first event loop that waits on it,
    each test runs on its own loop, and the races below wait on it. The code
    reads the module global at call time."""
    lock = _CountingLock()
    monkeypatch.setattr(dt, "THROTTLE_STATE_LOCK", lock, raising=True)
    return lock


# ───────────── 1. THR-R16-1 — the re-apply's read, cuts and record in one hold ─────────────


class _YieldingRepo(_CopyRepo):
    """Each read of the throttle state yields to the loop (as the real SQLite
    read does). Just before the first one, `before_first_read` starts a task
    that then queues on THROTTLE_STATE_LOCK (the re-apply holds it)."""

    def __init__(self, data: dict[str, Any], *, before_first_read: Callable[[], None]) -> None:
        super().__init__(data)
        self.before_first_read = before_first_read
        self.throttle_reads = 0

    async def get(self, key: str, default: Any = None) -> Any:
        if key == THROTTLE:
            self.throttle_reads += 1
            if self.throttle_reads == 1:
                self.before_first_read()
            for _ in range(5):
                await asyncio.sleep(0)
        return await super().get(key, default)


def _s_and_other() -> SimpleNamespace:
    """S (design 0.10, no snapshot entry) and OTHER (design 0.10), both at
    their design sleeves, as a relaunch builds them."""
    return SimpleNamespace(slots={
        "S": SimpleNamespace(strategy=_S()), "OTHER": SimpleNamespace(strategy=_Other()),
    })


@pytest.mark.asyncio
async def test_a_task_queued_on_the_state_lock_sees_the_cuts_and_the_record_together(state_lock):
    """review 17 (THR-R16-1) — PAPER 50PCT, snapshot {OTHER: 0.10}. A task
    queues on THROTTLE_STATE_LOCK while the re-apply reads the state; when
    it gets the lock (the second hold) it finds S and OTHER cut to 0.05 AND
    S: 0.10 already in the tier's snapshot. The re-apply read the state once
    and wrote it once, both in the first hold. Round 16 released the lock
    after its read, so the queued task ran between the cuts and the record
    (S cut, snapshot {OTHER: 0.10}), and the record re-read and wrote the
    state in a third hold."""
    stored = _state_of("PAPER", T50, {"OTHER": 0.10})
    orch = _s_and_other()
    seen: dict[str, Any] = {}
    queued: list[asyncio.Task[Any]] = []

    async def _look() -> None:
        async with dt.THROTTLE_STATE_LOCK:
            seen["hold"] = state_lock.holds
            seen["S"] = orch.slots["S"].strategy.sleeve_pct
            seen["OTHER"] = orch.slots["OTHER"].strategy.sleeve_pct
            seen["snap"] = copy.deepcopy(repo.data[THROTTLE]["pre_throttle_sleeves"])

    repo = _YieldingRepo(
        {THROTTLE: copy.deepcopy(stored)},
        before_first_read=lambda: queued.append(asyncio.create_task(_look())),
    )

    cuts = await asyncio.wait_for(dt.reapply_active_tier(repo, orch, mode="PAPER"), 5)
    await asyncio.wait_for(queued[0], 5)

    assert cuts == {
        "S": (pytest.approx(0.10), pytest.approx(0.05)),
        "OTHER": (pytest.approx(0.10), pytest.approx(0.05)),
    }
    assert seen == {
        "hold": 2,
        "S": pytest.approx(0.05),
        "OTHER": pytest.approx(0.05),
        "snap": _approx_map({"OTHER": 0.10, "S": 0.10}),
    }
    assert repo.throttle_reads == 1
    assert repo.sets.get(THROTTLE) == 1
    assert repo.lock_log == [("get", True, 1), ("set", True, 1)]
    assert repo.data[THROTTLE] == {
        **stored, "pre_throttle_sleeves": _approx_map({"OTHER": 0.10, "S": 0.10}),
    }


_PAPER_36PCT = [_Row(100_000.0)] * 12 + [_Row(64_000.0)]  # PAPER 25PCT (35-50%)

# (stored recovery evaluations, equity rows, the queued run's decision, level
#  after, S after, OTHER after, snapshot after)
_RACES: dict[str, tuple[int, list[Any], str, str | None, float, float, dict[str, float]]] = {
    "escalation_to_25pct": (
        0, _PAPER_36PCT, "ENGAGE_LEVEL_N", T25, 0.025, 0.025, {"OTHER": 0.10, "S": 0.10},
    ),
    "last_recovery_evaluation": (4, _HEALTHY, "RECOVERY", None, 0.10, 0.10, {}),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_RACES))
async def test_a_throttle_run_queued_on_the_state_lock_runs_after_the_record(case):
    """review 17 (THR-R16-1) — the real DrawdownThrottle's run_once queues
    on THROTTLE_STATE_LOCK while the re-apply reads the PAPER 50PCT state
    (snapshot {OTHER: 0.10}). It now runs after S: 0.10 is recorded: at a 36%
    drawdown it escalates to 25PCT from the snapshot and S runs at 0.025 like
    OTHER; on the last recovery evaluation its RECOVERY restores S to 0.10
    with OTHER. Round 16's run went between the cuts and the record: the
    escalation stepped only OTHER (S stayed at 0.05, twice the 25PCT size),
    the recovery restored only OTHER (S stayed at 0.05 with no tier), and the
    record was skipped because the tier had moved."""
    evals, rows, kind, level, s_after, other_after, snap_after = _RACES[case]
    stored = {**_state_of("PAPER", T50, {"OTHER": 0.10}), "consecutive_recovery_evals": evals}
    orch = _s_and_other()
    state = SimpleNamespace(orchestrator=orch, sleeve_allocator=SleeveAllocator())
    queued: list[asyncio.Task[Any]] = []
    repo = _YieldingRepo(
        {THROTTLE: copy.deepcopy(stored)},
        before_first_read=lambda: queued.append(asyncio.create_task(thr.run_once())),
    )
    thr, eq, taudit = _throttle(repo, state, "PAPER")
    assert thr.recovery_evals_required == 5
    eq.rows = list(rows)

    await asyncio.wait_for(dt.reapply_active_tier(repo, orch, mode="PAPER"), 5)
    d = await asyncio.wait_for(queued[0], 5)

    assert d.kind == kind
    assert repo.data[THROTTLE]["active_level"] == level
    assert _sleeve(state, "S") == pytest.approx(s_after)
    assert _sleeve(state, "OTHER") == pytest.approx(other_after)
    assert _snap(repo) == _approx_map(snap_after)
    if kind == "RECOVERY":
        rec = taudit.payloads(RECOVERY)
        assert len(rec) == 1
        assert rec[0]["restored_sleeves"] == _approx_map({"OTHER": 0.10, "S": 0.10})


# ───────────── 2. R16-CLAIM-2/3 — a lock while the throttle state cannot be read ─────────────


def _refused_detail(running: float) -> str:
    """P.101 review 18 — now ends with how to cut the strategy's risk while
    the lock cannot be placed (round 17 ended at "try again.")."""
    return (
        "sleeve lock refused: the drawdown-throttle state could not be read, so "
        "whether a tier limits this strategy, and which sleeve an unlock should "
        f"restore, is unknown. The lock was not applied and TOM stays at "
        f"{running:.4f}; try again. To cut this strategy's risk now, disable it "
        "or pause trading."
    )


# (lock already held or None, TOM's saved pre-lock record or None)
_HELD: dict[str, tuple[float | None, float | None]] = {
    "first_lock": (None, None),
    "relock": (0.04, 0.08),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_HELD))
async def test_a_lock_is_refused_while_the_throttle_state_cannot_be_read(case):
    """review 17 (R16-CLAIM-2/3) — every read of the throttle state fails
    (a PAPER 50PCT tier is stored; TOM runs at its cut 0.04). A lock at 0.03
    is refused with HTTP 503 and the new detail, audited as
    SLEEVE_LOCK_REFUSED (reason throttle_state_unreadable), and nothing is
    written: no pre-lock record, no saved lock, the store unchanged; TOM
    stays at 0.04 and the allocator's lock set is as it was (no lock, or the
    held 0.04). Round 16 applied the lock at 0.03 with "a drawdown-throttle
    tier is active", and a first lock recorded the running cut 0.04 as the
    pre-lock sleeve (an unlock during the tier then wrote the cut into the
    tier's snapshot and RECOVERY restored the cut).

    P.101 review 18 — updated: the detail (`_refused_detail`, pinned whole)
    now ends "try again. To cut this strategy's risk now, disable it or
    pause trading."; round 17 ended at "try again.". Nothing else changed:
    still refused before any write."""
    lock, prelock = _HELD[case]
    data: dict[str, Any] = {
        THROTTLE: _state_of("PAPER", T50, {"TOM": 0.08, "OTHER": 0.10}),
        PK: {"OTHER": 0.10},
    }
    if lock is not None:
        data[LOCKS] = {"TOM": lock}
    if prelock is not None:
        data[PK]["TOM"] = prelock
    before = copy.deepcopy(data)
    repo = _CopyRepo(data)
    repo.fail_keys = {THROTTLE}
    tom, req = _tom_req(0.04, repo, "PAPER", lock=lock)

    with pytest.raises(HTTPException) as exc:
        await asyncio.wait_for(lock_sleeve("TOM", SleeveLockIn(sleeve_pct=0.03), req), 5)

    assert exc.value.status_code == 503
    assert exc.value.detail == _refused_detail(0.04)
    assert tom.sleeve_pct == pytest.approx(0.04)
    assert req.app.state.sleeve_allocator._operator_locks == (
        {} if lock is None else {"TOM": pytest.approx(lock)}
    )
    assert repo.sets == {}
    assert repo.data == before
    audit = req.app.state.audit_logger
    assert audit.payloads(LOCK_REFUSED) == [{
        "strategy_id": "TOM",
        "requested_pct": pytest.approx(0.03),
        "before_pct": pytest.approx(0.04),
        "reason": "throttle_state_unreadable",
    }]
    assert audit.payloads(LOCKED) == []


@pytest.mark.asyncio
async def test_after_a_refused_lock_the_retry_records_the_tiers_value_and_re_reads_the_tier_before_the_write():
    """review 17 (R16-CLAIM-2) — a LIVE 50PCT tier (snapshot TOM 0.08), TOM
    at its cut 0.04; only the FIRST read of the throttle state fails (a
    transient 'database is locked'). The lock at 0.06 is refused (503,
    nothing written); the retry reads the state once, records 0.08 (what
    the tier restores) as the pre-lock sleeve and runs TOM at the tier's
    0.04. Round 16 read the state twice per lock: the failed read recorded
    the cut 0.04 as the pre-lock sleeve and the lock applied.

    P.101 review 18 — updated (renamed from
    `test_after_a_refused_lock_the_retry_reads_the_state_once_and_records_the_tiers_value`):
    the lock now re-reads the tier right before the slot write (THR-R17-2),
    so the refused lock still stops at its one read (the 1st), and the retry
    reads the state twice: its first read (the 2nd) decides the pre-lock
    record 0.08, and the re-read (the 3rd) the cap 0.04 it runs at. Round 17
    read the state once per lock call (2 in all), so a tier that engaged or
    escalated during the lock's other reads was applied from the stale
    first read."""
    repo = _CopyRepo({THROTTLE: _state_of("LIVE", T50, {"TOM": 0.08})})
    repo.fail_nth[THROTTLE] = {1}
    tom, req = _tom_req(0.04, repo, "LIVE")

    with pytest.raises(HTTPException) as exc:
        await asyncio.wait_for(lock_sleeve("TOM", SleeveLockIn(sleeve_pct=0.06), req), 5)
    assert exc.value.status_code == 503
    assert repo.sets == {}
    assert req.app.state.sleeve_allocator._operator_locks == {}
    assert repo.gets[THROTTLE] == 1  # the refused lock stops at its one read

    out = await asyncio.wait_for(lock_sleeve("TOM", SleeveLockIn(sleeve_pct=0.06), req), 5)

    # The retry's decision read and its re-read right before the write.
    assert repo.gets[THROTTLE] == 3
    assert repo.data[PK] == {"TOM": pytest.approx(0.08)}
    assert repo.data[LOCKS] == {"TOM": pytest.approx(0.06)}
    assert out["applied_pct"] == pytest.approx(0.04)
    assert out["drawdown_tier_capped"] is True
    assert tom.sleeve_pct == pytest.approx(0.04)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stored",
    [None, _state_of("PAPER", None, {"TOM": 0.08}), _state_of("LIVE", T50, {"TOM": 0.08})],
    ids=["no_state", "inactive", "another_modes_tier"],
)
async def test_a_readable_state_with_no_tier_here_lets_the_lock_apply_control(stored):
    """control — the throttle state reads (none saved, inactive, or another
    mode's tier): the lock at 0.03 applies, records TOM's running 0.05 as
    the pre-lock sleeve, is saved, and nothing is refused."""
    repo = _CopyRepo({} if stored is None else {THROTTLE: copy.deepcopy(stored)})
    tom, req = _tom_req(0.05, repo, "PAPER")

    out = await asyncio.wait_for(lock_sleeve("TOM", SleeveLockIn(sleeve_pct=0.03), req), 5)

    assert out["applied_pct"] == pytest.approx(0.03)
    assert tom.sleeve_pct == pytest.approx(0.03)
    assert repo.data[PK] == {"TOM": pytest.approx(0.05)}
    assert repo.data[LOCKS] == {"TOM": pytest.approx(0.03)}
    assert req.app.state.audit_logger.payloads(LOCK_REFUSED) == []


# ───────────── 3. THR-R16-3 / R16-CLAIM-4 — the lock-during-a-tier note ─────────────


def _tier_note(lock: float, runs: float, entry: float) -> str:
    """P.101 review 19 — now says a relaunch while the tier is active runs
    the strategy at the tier's cut of the lock, and the lock applies in full
    once the tier has recovered (round 18: "the lock applies in full from
    the next relaunch, or if you lock it again then.").

    P.101 review 20 — takes the sleeve the tier recorded for the strategy
    (`entry`): a relaunch during the tier cuts from it, not from the lock
    (round 19: "runs it at the tier's cut of the lock", false unless the
    recorded sleeve equals the lock)."""
    return (
        f"lock recorded at {lock:.4f}; the strategy runs at {runs:.4f} because a "
        "drawdown-throttle tier is active. When the tier recovers the strategy "
        "returns to the sleeve the tier recorded before it engaged (no higher than "
        "the lock); a relaunch while a tier is active runs it at no more than that "
        f"tier's cut of the {entry:.4f} it recorded for it ({runs:.4f} at this "
        "tier; a less severe tier the throttle steps down to allows more)"
        + (", not of the lock" if abs(entry - lock) > 1e-9 else "")
        + ". The lock applies in full once the tier has recovered, from the next "
        "relaunch, or if you lock it again then."
    )


def _no_entry_note(lock: float, runs: float) -> str:
    """P.101 review 18 — the note when the tier recorded no sleeve for the
    strategy: its recovery leaves it where it runs (round 17 used
    `_tier_note`, whose recovery return the tier cannot give).

    P.101 review 19 — only if the tier recovers before the next relaunch; a
    relaunch while the tier is active runs it at the tier's cut of the lock
    and the tier's recovery then restores the lock (round 18: "so its
    recovery leaves it at ...; the lock applies in full from the next
    relaunch, or if you lock it again after the tier recovers.")."""
    return (
        f"lock recorded at {lock:.4f}; the strategy runs at {runs:.4f} because a "
        "drawdown-throttle tier is active. The tier recorded no sleeve for this "
        "strategy, so if it recovers before the next relaunch the strategy stays "
        f"at {runs:.4f}; a relaunch while the tier is active runs it at the tier's "
        "cut of the lock, and the tier's recovery then restores the lock. The "
        "lock applies in full from a relaunch after the tier has recovered, or "
        "if you lock it again then."
    )


# Round 18's wording, dropped in round 19: a relaunch while the tier is
# active re-applies the tier, so the lock does not apply in full there.
_R18_FULL_AT_RELAUNCH = "the lock applies in full from the next relaunch"


# (running mode, stored state, running, lock, runs at)
_CAPPED: dict[str, tuple[str, dict[str, Any], float, float, float]] = {
    "paper_50_lock_0.06": ("PAPER", _state_of("PAPER", T50, {"TOM": 0.08}), 0.04, 0.06, 0.04),
    "live_25_lock_0.06": ("LIVE", _state_of("LIVE", T25, {"TOM": 0.08}), 0.02, 0.06, 0.02),
    "no_entry_for_tom": ("PAPER", _state_of("PAPER", T50, {"OTHER": 0.08}), 0.04, 0.06, 0.04),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_CAPPED))
async def test_the_lock_during_a_tier_note_says_what_the_tiers_recovery_does(case):
    """review 17 (THR-R16-3 / R16-CLAIM-4) — a lock above what this mode's
    tier allows is recorded and capped (as in round 16); the note now says
    that at recovery the strategy returns to the sleeve the tier recorded
    (no higher than the lock) and the lock applies in full from the next
    relaunch or a re-lock. Round 16 said "(the lower of the two applies
    until the tier recovers)", which read as if the lock applied at
    recovery.

    P.101 review 18 — updated (the `no_entry_for_tom` case only): the tier
    recorded no sleeve for TOM, so the note is now `_no_entry_note` (pinned
    whole: its recovery leaves TOM at 0.04; the lock applies in full from
    the next relaunch, or a re-lock after the tier recovers). Round 17 gave
    `_tier_note`, whose "returns to the sleeve the tier recorded" the tier
    cannot do. Two of the note's claims are pinned here: the tier's RECOVERY
    before any relaunch leaves TOM at 0.04 with the 0.06 lock still held,
    and locking it again after the recovery applies 0.06. (A relaunch during
    the tier was not covered: it does not apply the lock in full; see P.101
    review 19.) The other cases are unchanged.

    P.101 review 19 — updated (every case; C18-5 / R18-PINSLV-NOTE-1): both
    notes (pinned whole) now say what a relaunch while the tier is active
    does: it runs the strategy at the tier's cut of the lock, so the lock
    applies in full only once the tier has recovered; with no entry for TOM,
    TOM stays at 0.04 only if the tier recovers before the next relaunch,
    and after a relaunch during the tier the tier's recovery restores the
    lock. Round 18's "the lock applies in full from the next relaunch" is
    asserted absent. The claims pinned here are unchanged (the recovery
    with no relaunch, then a re-lock); the relaunch-during-the-tier claims
    are pinned in test_p501_review18_sleeves.py
    (`test_a_lock_during_a_tier_with_no_entry_says_what_a_relaunch_and_a_recovery_do`
    and `test_a_lock_during_a_tier_with_an_entry_says_what_a_relaunch_and_a_recovery_do`)."""
    mode, stored, running, lock, runs = _CAPPED[case]
    repo = _CopyRepo({THROTTLE: copy.deepcopy(stored)})
    tom, req = _tom_req(running, repo, mode)

    out = await asyncio.wait_for(lock_sleeve("TOM", SleeveLockIn(sleeve_pct=lock), req), 5)

    assert out["drawdown_tier_capped"] is True
    assert out["applied_pct"] == pytest.approx(runs)
    assert tom.sleeve_pct == pytest.approx(runs)
    assert "the lower of the two applies until the tier recovers" not in out["note"]
    assert _R18_FULL_AT_RELAUNCH not in out["note"]
    if case != "no_entry_for_tom":
        assert out["note"] == _tier_note(lock, runs, stored["pre_throttle_sleeves"]["TOM"])
        return
    assert out["note"] == _no_entry_note(lock, runs)
    assert "returns to the sleeve the tier recorded" not in out["note"]
    assert "so its recovery leaves it at" not in out["note"]  # round 18

    thr, eq, _taudit = _throttle(repo, req.app.state, mode)
    await _recover(thr, eq)
    assert repo.data[THROTTLE]["active_level"] is None
    # It recovered before any relaunch: TOM stays where it ran.
    assert tom.sleeve_pct == pytest.approx(runs)
    assert req.app.state.sleeve_allocator._operator_locks == {"TOM": pytest.approx(lock)}

    again = await asyncio.wait_for(lock_sleeve("TOM", SleeveLockIn(sleeve_pct=lock), req), 5)
    assert again["applied_pct"] == pytest.approx(lock)
    assert "note" not in again
    assert tom.sleeve_pct == pytest.approx(lock)


@pytest.mark.asyncio
@pytest.mark.parametrize("then", ["relaunch", "lock_again", "relaunch_during_the_tier"])
async def test_what_the_note_says_happens_at_recovery_and_after(then):
    """review 17 (R16-CLAIM-4) — PAPER: TOM (design 0.08) ran at a weekly
    reallocator cut of 0.05 when a 50PCT tier engaged (snapshot TOM 0.05, it
    runs at 0.025). A lock at 0.08 runs at 0.025 with the new note. The
    tier's RECOVERY then restores 0.05, the sleeve it recorded, not the
    0.08 lock (still held); a relaunch, or locking it again, applies the
    0.08. The note (not the behaviour) is new: round 16 fails at the note.

    P.101 review 19 — updated (C18-5 / R18-PINSLV-NOTE-1): the note
    (`_tier_note`, pinned whole) now says "a relaunch while the tier is
    active runs it at the tier's cut of the lock. The lock applies in full
    once the tier has recovered, from the next relaunch, or if you lock it
    again then."; round 18's "the lock applies in full from the next
    relaunch" is asserted absent. The `relaunch` and `lock_again` cases
    (after the RECOVERY) are otherwise unchanged. The new
    `relaunch_during_the_tier` case relaunches BEFORE the recovery: the
    rewire applies the 0.08 lock and the re-applied tier cuts TOM to 0.025
    (its recorded 0.05 x 0.5, where the lock already ran; nothing is
    written to the tier's state, whose usable entry is kept), not the full
    0.08; the tier's RECOVERY then restores 0.05, and the lock holds. So the
    "tier's cut" a relaunch gives is the tier's cap from the sleeve it
    recorded, under the lock (0.025), not the lock x 0.5 (0.04). The note
    fails on the pre-round-19 code in every case; the sleeves do not."""
    stored = _state_of("PAPER", T50, {"TOM": 0.05})
    repo = _CopyRepo({THROTTLE: copy.deepcopy(stored), RK: {"targets": {"TOM": 0.05}}})
    tom, req = _tom_req(0.025, repo, "PAPER")

    out = await asyncio.wait_for(lock_sleeve("TOM", SleeveLockIn(sleeve_pct=0.08), req), 5)
    assert out["note"] == _tier_note(0.08, 0.025, 0.05)
    assert _R18_FULL_AT_RELAUNCH not in out["note"]
    assert repo.data[PK] == {"TOM": pytest.approx(0.05)}

    if then == "relaunch_during_the_tier":
        state = await _relaunch(repo, "PAPER", _Tom)
        assert _sleeve(state, "TOM") == pytest.approx(0.025)
        assert state.sleeve_allocator._operator_locks == {"TOM": pytest.approx(0.08)}
        assert repo.data[THROTTLE] == stored  # the entry is usable: nothing recorded
        assert THROTTLE not in repo.sets
        thr, eq, _taudit = _throttle(repo, state, "PAPER")
        await _recover(thr, eq)
        assert _sleeve(state, "TOM") == pytest.approx(0.05)
        assert repo.data[THROTTLE]["active_level"] is None
        return

    thr, eq, _taudit = _throttle(repo, req.app.state, "PAPER")
    await _recover(thr, eq)
    assert tom.sleeve_pct == pytest.approx(0.05)
    assert req.app.state.sleeve_allocator._operator_locks == {"TOM": pytest.approx(0.08)}
    assert repo.data[THROTTLE]["active_level"] is None

    if then == "relaunch":
        state = await _relaunch(repo, "PAPER", _Tom)
        assert _sleeve(state, "TOM") == pytest.approx(0.08)
    else:
        again = await asyncio.wait_for(
            lock_sleeve("TOM", SleeveLockIn(sleeve_pct=0.08), req), 5
        )
        assert again["applied_pct"] == pytest.approx(0.08)
        assert "note" not in again
        assert tom.sleeve_pct == pytest.approx(0.08)


# ───────────── 4. THR-R16-2 — an unlock during the tier re-cuts to the tier's cap ─────────────


def _recut_note(runs: float) -> str:
    return (
        f"lock released; a drawdown-throttle tier is active, so the strategy now "
        f"runs at {runs:.4f}, what the tier allows for its pre-lock value — its "
        "RECOVERY snapshot now carries the pre-lock value and restores it when "
        "the drawdown clears."
    )


@pytest.mark.asyncio
async def test_an_unlock_during_the_tier_cuts_the_strategy_to_what_the_tier_allows_for_its_prelock_value():
    """review 17 (THR-R16-2) — PAPER: TOM (design 0.08) under a reallocator
    cut of 0.02 was locked at 0.08 (pre-lock 0.02); a 50PCT tier engaged
    over the lock (snapshot TOM 0.08) and TOM runs at 0.04. The unlock
    rewrites the snapshot entry to 0.02 and now runs TOM at 0.01, what the
    tier allows for it (`tier_recut_pct` 0.01, the new note) — the sleeve a
    relaunch during the tier gives, and RECOVERY restores 0.02. Round 16
    left TOM at 0.04 (4x the tier's cap, 2x the reallocator's cut, no lock
    held) until the tier moved or a relaunch."""
    stored = _state_of("PAPER", T50, {"TOM": 0.08})
    repo = _CopyRepo({
        THROTTLE: copy.deepcopy(stored), LOCKS: {"TOM": 0.08}, PK: {"TOM": 0.02},
        RK: {"targets": {"TOM": 0.02}},
    })
    tom, req = _tom_req(0.04, repo, "PAPER", lock=0.08)

    out = await asyncio.wait_for(unlock_sleeve("TOM", req), 5)

    assert tom.sleeve_pct == pytest.approx(0.01)
    assert out["current_pct"] == pytest.approx(0.01)
    assert out["restored"] is False
    assert out["snapshot_rewritten"] is True
    assert out["note"] == _recut_note(0.01)
    assert repo.data[THROTTLE] == {**stored, "pre_throttle_sleeves": {"TOM": pytest.approx(0.02)}}
    assert repo.data[PK] == {}
    assert repo.data[LOCKS] == {}
    unlocked = req.app.state.audit_logger.payloads(UNLOCKED)
    assert len(unlocked) == 1
    assert unlocked[0]["tier_recut_pct"] == pytest.approx(0.01)
    assert unlocked[0]["current_pct"] == pytest.approx(0.01)
    assert unlocked[0]["snapshot_rewritten"] is True
    assert unlocked[0]["throttle_state_unreadable"] is False

    state = await _relaunch(repo, "PAPER", _Tom)
    assert _sleeve(state, "TOM") == pytest.approx(0.01)
    thr, eq, _taudit = _throttle(repo, state, "PAPER")
    await _recover(thr, eq)
    assert _sleeve(state, "TOM") == pytest.approx(0.02)


@pytest.mark.asyncio
@pytest.mark.parametrize("running", [0.02, 0.03], ids=["under_the_cap", "at_the_cap"])
async def test_an_unlock_during_the_tier_leaves_a_strategy_at_or_under_the_new_cap_control(running):
    """control — TOM (pre-lock 0.06) was locked during the PAPER 50PCT tier
    at or under what the tier allows (runs at 0.02 or 0.03); the unlock
    rewrites the snapshot entry to 0.06 (cap 0.03) and leaves TOM where it
    is, with the round-16 note (never a raise)."""
    stored = _state_of("PAPER", T50, {"TOM": 0.08})
    repo = _CopyRepo({THROTTLE: copy.deepcopy(stored), LOCKS: {"TOM": running},
                      PK: {"TOM": 0.06}})
    tom, req = _tom_req(running, repo, "PAPER", lock=running)

    out = await asyncio.wait_for(unlock_sleeve("TOM", req), 5)

    assert tom.sleeve_pct == pytest.approx(running)
    assert out["snapshot_rewritten"] is True
    assert out["note"] == _REWRITTEN_NOTE
    assert repo.data[THROTTLE] == {**stored, "pre_throttle_sleeves": {"TOM": pytest.approx(0.06)}}
    unlocked = req.app.state.audit_logger.payloads(UNLOCKED)
    assert unlocked[0].get("tier_recut_pct") is None


# ───────────── 5. R16-SLV-OTHERMODE-1 — another mode's entry, only when it holds the lock ─────────────


# (LIVE tier's TOM entry, lock held in PAPER or None, TOM's pre-lock record,
#  the sleeve the PAPER unlock restores) — P.101 review 18: the entry is at or
#  below the restore (an entry above it is lowered: see the next test).
_NOT_THE_LOCK: dict[str, tuple[float, float | None, float, float]] = {
    "entry_below_the_restore": (0.05, 0.03, 0.08, 0.08),
    "no_lock_held": (0.03, None, 0.08, 0.08),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_NOT_THE_LOCK))
async def test_an_unlock_leaves_another_modes_entry_that_is_not_the_released_lock(case):
    """review 17 (R16-SLV-OTHERMODE-1) — a LIVE 50PCT tier holds a TOM entry
    that is not the lock this PAPER unlock releases (0.05 against the 0.03
    lock), or the unlock releases no lock at all (entry 0.03). The unlock
    restores TOM in PAPER and never writes the LIVE state, so a LIVE
    relaunch cuts from the entry LIVE recorded. Round 16 rewrote the entry
    to the PAPER restore whenever one was present: it raised LIVE's
    recovery value (0.05 -> 0.08, 0.03 -> 0.08).

    P.101 review 18 — updated: an entry that is not the released lock is
    now left only when it is at or below the restored sleeve (it is never
    raised); one above it is lowered to it. So the `entry_above_the_restore`
    case (0.06 against a 0.02 restore) moved to
    `test_an_unlock_lowers_another_modes_entry_above_the_restored_sleeve`.
    The `no_lock_held` case is left because its 0.03 is below the 0.08
    restore, not because no lock was released: round 17 pinned the latter
    (R17-CRIT-3), and an unlock holding no lock now lowers an entry above
    the restore (the next test).

    P.101 review 19 (CRIT18-5) — this test is a control for rounds 18 and
    19: its two remaining cases pass on the pre-round-18 and pre-round-19
    code too (they fail only on the pre-round-17 code, which wrote the LIVE
    state). Round 18's update only moved the `entry_above_the_restore` case
    out of it; nothing it still asserts changed. It keeps its name because
    the module's `..._control` names mean "passes on the pre-round-17 code
    too", which this test does not."""
    entry, lock, prelock, restored = _NOT_THE_LOCK[case]
    stored = _state_of("LIVE", T50, {"TOM": entry, "OTHER": 0.05})
    data: dict[str, Any] = {THROTTLE: copy.deepcopy(stored), PK: {"TOM": prelock}}
    if lock is not None:
        data[LOCKS] = {"TOM": lock}
    repo = _CopyRepo(data)
    tom, req = _tom_req(0.03, repo, "PAPER", lock=lock)

    out = await asyncio.wait_for(unlock_sleeve("TOM", req), 5)

    assert out["restored"] is True
    assert tom.sleeve_pct == pytest.approx(restored)
    assert THROTTLE not in repo.sets
    assert repo.data[THROTTLE] == stored

    state = await _relaunch(repo, "LIVE", _Tom)
    assert _sleeve(state, "TOM") == pytest.approx(entry * 0.5)


# (LIVE tier's TOM entry, lock held in PAPER or None, TOM's pre-lock record,
#  the first unlock's pre-lock read fails) — every restore is 0.02.
_ABOVE_THE_RESTORE: dict[str, tuple[float, float | None, float, bool]] = {
    "entry_above_the_restore": (0.06, 0.03, 0.02, False),
    "no_lock_held_entry_is_the_lost_lock": (0.08, None, 0.02, False),
    "retried_unlock_entry_is_the_released_lock": (0.08, 0.08, 0.02, True),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_ABOVE_THE_RESTORE))
async def test_an_unlock_lowers_another_modes_entry_above_the_restored_sleeve(case):
    """review 18 (THR-R17-1 / R17-CRIT-3; updated pin) — a LIVE 50PCT tier's
    TOM entry is above the 0.02 a PAPER unlock restores (TOM's pre-lock
    sleeve): an entry of 0.06 that is not the 0.03 lock the unlock releases
    (moved here from the "leaves" test above, where round 17 pinned it left
    at 0.06); the 0.08 lock itself, with no lock held (a lock set lost at a
    restart); or the 0.08 lock after a first unlock released it but could
    not read the pre-lock record, so the retry its note asks for holds no
    lock (THR-R17-1). The unlock that restores 0.02 now lowers the LIVE
    entry to 0.02 (one write; OTHER, the level and the mode kept), so back
    in LIVE the relaunch cuts TOM to 0.01 and the tier's RECOVERY restores
    0.02. Round 17 rewrote only an entry equal to the lock this very unlock
    released: it left 0.06 or 0.08, so the LIVE relaunch ran TOM at 0.03 or
    0.04 and RECOVERY restored the 0.06 or the released 0.08 lock, 3-4x the
    restored sleeve, with no lock held."""
    entry, lock, prelock, first_read_fails = _ABOVE_THE_RESTORE[case]
    stored = _state_of("LIVE", T50, {"TOM": entry, "OTHER": 0.05})
    data: dict[str, Any] = {THROTTLE: copy.deepcopy(stored), PK: {"TOM": prelock}}
    if lock is not None:
        data[LOCKS] = {"TOM": lock}
    repo = _CopyRepo(data)
    tom, req = _tom_req(0.08 if lock is None else lock, repo, "PAPER", lock=lock)

    if first_read_fails:
        repo.fail_nth[PK] = {1}
        first = await asyncio.wait_for(unlock_sleeve("TOM", req), 5)
        assert first["restored"] is False
        assert first["note"].startswith(
            "lock released, but the pre-lock record could not be read"
        )
        assert req.app.state.sleeve_allocator._operator_locks == {}
        assert repo.data[LOCKS] == {}
        assert repo.data[PK] == {"TOM": prelock}
        assert THROTTLE not in repo.sets
        assert tom.sleeve_pct == pytest.approx(lock)

    out = await asyncio.wait_for(unlock_sleeve("TOM", req), 5)

    assert out["restored"] is True
    assert tom.sleeve_pct == pytest.approx(0.02)
    assert repo.sets.get(THROTTLE) == 1
    assert repo.data[THROTTLE] == {
        **stored, "pre_throttle_sleeves": {"TOM": pytest.approx(0.02), "OTHER": 0.05},
    }
    unlocked = req.app.state.audit_logger.payloads(UNLOCKED)
    assert unlocked[-1]["had_lock"] is (lock is not None and not first_read_fails)

    state = await _relaunch(repo, "LIVE", _Tom)
    assert _sleeve(state, "TOM") == pytest.approx(0.01)
    thr, eq, _taudit = _throttle(repo, state, "LIVE")
    await _recover(thr, eq)
    assert _sleeve(state, "TOM") == pytest.approx(0.02)


@pytest.mark.asyncio
async def test_an_unlock_rewrites_another_modes_entry_that_holds_the_released_lock_control():
    """control — the LIVE tier's TOM entry is the 0.03 lock this PAPER
    unlock releases: it is rewritten to the restored 0.08 (OTHER, the level
    and the mode unchanged), as in round 16."""
    stored = _state_of("LIVE", T50, {"TOM": 0.03, "OTHER": 0.05})
    repo = _CopyRepo({THROTTLE: copy.deepcopy(stored), LOCKS: {"TOM": 0.03}, PK: {"TOM": 0.08}})
    tom, req = _tom_req(0.03, repo, "PAPER", lock=0.03)

    out = await asyncio.wait_for(unlock_sleeve("TOM", req), 5)

    assert out["restored"] is True
    assert tom.sleeve_pct == pytest.approx(0.08)
    assert repo.sets.get(THROTTLE) == 1
    assert repo.data[THROTTLE] == {
        **stored, "pre_throttle_sleeves": {"TOM": pytest.approx(0.08), "OTHER": 0.05},
    }


# ───────────── 6. An unlock while the throttle state cannot be read ─────────────


_UNREADABLE_KEPT = (
    "lock released; the drawdown-throttle state could not be read, so the "
    "sleeve is left where it is. The pre-lock value is kept on record — call "
    "unlock again to restore it."
)
_UNREADABLE_NO_RECORD = (
    "lock released; the drawdown-throttle state could not be read, so the "
    "sleeve is left where it is — call unlock again to restore it."
)


@pytest.mark.asyncio
@pytest.mark.parametrize("record", [True, False], ids=["prelock_on_record", "no_prelock_record"])
async def test_an_unlock_says_the_throttle_state_could_not_be_read(record):
    """review 17 (R16-CLAIM-3) — TOM locked at 0.03 in PAPER, no tier stored
    as active, and every read of the throttle state fails. The unlock
    releases the lock, leaves TOM at 0.03 and says the state could not be
    read: with a pre-lock record (0.06, kept) "... The pre-lock value is
    kept on record — call unlock again to restore it." plus the
    owed-restore suffix; with none, "... left where it is — call unlock
    again to restore it.". The SLEEVE_UNLOCKED audit carries
    `throttle_state_unreadable` True. Round 16 said "a drawdown-throttle
    tier is active" (and to call unlock again after the throttle
    recovers).

    P.101 review 19 — updated (the `no_prelock_record` case only; THR-R18-1
    / C18-7): with no pre-lock record the note (pinned whole) now also ends
    with the owed-restore suffix ("Do this before re-locking this strategy:
    ..."), like the case with a record. Since round 18 an unlock that cannot
    read the throttle state keeps a correlation cut's marker of the released
    lock; where there is one, a lock placed before the retry records the
    running sleeve and its unlock halves it again under that marker (no cut
    is stored here: the suffix does not depend on one). Round 18's note said
    only "call unlock again to restore it". The `prelock_on_record` case is
    unchanged (it passes on the pre-round-19 code too)."""
    data: dict[str, Any] = {
        THROTTLE: _state_of("PAPER", None, {}), LOCKS: {"TOM": 0.03},
        PK: {"TOM": 0.06} if record else {},
    }
    repo = _CopyRepo(data)
    repo.fail_keys = {THROTTLE}
    tom, req = _tom_req(0.03, repo, "PAPER", lock=0.03)

    out = await asyncio.wait_for(unlock_sleeve("TOM", req), 5)

    assert out["restored"] is False
    assert out["snapshot_rewritten"] is False
    assert tom.sleeve_pct == pytest.approx(0.03)
    assert req.app.state.sleeve_allocator._operator_locks == {}
    assert repo.data[LOCKS] == {}
    if record:
        assert out["note"] == _UNREADABLE_KEPT + " " + _OWED
        assert repo.data[PK] == {"TOM": pytest.approx(0.06)}
    else:
        assert out["note"] == _UNREADABLE_NO_RECORD + " " + _OWED
        assert repo.data[PK] == {}
    assert "tier is active" not in out["note"]
    unlocked = req.app.state.audit_logger.payloads(UNLOCKED)
    assert len(unlocked) == 1
    assert unlocked[0]["throttle_state_unreadable"] is True
    assert unlocked[0]["throttle_active"] is True
    assert THROTTLE not in repo.sets


# ───────────── 7. R16-CLAIM-7 — a DEMO launch clears only its own tier ─────────────


def _stored_tier(stamp: str | None) -> dict[str, Any]:
    """An active tier as the throttle persists it; `stamp` None: an
    unstamped legacy record."""
    st: dict[str, Any] = {
        "active_level": T50,
        "engaged_at": "2026-09-21T14:00:00+00:00",
        "pre_throttle_sleeves": {"STRAT_A": 0.10, "STRAT_B": 0.08},
        "consecutive_recovery_evals": 1,
        "current_dd_pct": 0.06,
        "peak_combined_pnl": 10_500.0,
    }
    if stamp is not None:
        st["mode"] = stamp
    return st


async def _demo_launch(monkeypatch, tmp_path, stored: dict[str, Any]) -> tuple[Any, list[Any]]:
    """Boot the real lifespan in DEMO (the soft_restart suite's harness) over
    a store holding `stored` as the throttle state. Returns the state after
    the boot and the payloads of the DEMO stuck-kill sweep's audit rows."""
    from app.db.repos.engine_state_repo import EngineStateRepo
    from app.db.session import Database

    from tests.integration.test_soft_restart_full_suite import _mk_app

    app = await _mk_app(tmp_path, monkeypatch, mode="DEMO")
    db = await Database.connect(f"sqlite+aiosqlite:///{tmp_path / 'app.db'}")
    try:
        await EngineStateRepo(db).set(THROTTLE, copy.deepcopy(stored))
    finally:
        await db.close()

    from app.lifespan import lifespan as lifespan_cm

    async with lifespan_cm(app):
        after = await app.state.engine_state_repo.get(THROTTLE)
        rows = await app.state.audit_repo.recent(limit=500)
    swept = [(r.payload_json or {}).get("payload") for r in rows if r.action == DEMO_SWEPT]
    return after, swept


@pytest.mark.timeout(300)
@pytest.mark.asyncio
@pytest.mark.parametrize("stamp", ["LIVE", "PAPER"])
async def test_a_demo_launch_keeps_another_modes_active_tier(stamp, monkeypatch, tmp_path):
    """review 17 (R16-CLAIM-7) — a LIVE (or PAPER) 50PCT tier is stored when
    the app launches in DEMO. The stuck-kill sweep now leaves it exactly as
    stored and audits nothing, so switching back re-applies that mode's
    tier. Round 16 reset it to an unstamped inactive state (audited as
    DEMO_STUCK_KILL_CLEARED_ON_BOOT), and after switching back LIVE ignored
    the unstamped record and traded at full size until its throttle
    re-engaged."""
    stored = _stored_tier(stamp)

    after, swept = await _demo_launch(monkeypatch, tmp_path, stored)

    assert after == stored
    assert swept == []


@pytest.mark.timeout(300)
@pytest.mark.asyncio
@pytest.mark.parametrize("stamp", ["DEMO", None], ids=["demo_stamped", "unstamped"])
async def test_a_demo_launch_still_clears_its_own_or_an_unstamped_tier_control(
    stamp, monkeypatch, tmp_path,
):
    """control — a DEMO-stamped or unstamped (legacy) active tier is reset at
    a DEMO launch, as before: inactive, empty snapshot, the reset reason, and
    one DEMO_STUCK_KILL_CLEARED_ON_BOOT audit naming it with the prior
    state."""
    stored = _stored_tier(stamp)

    after, swept = await _demo_launch(monkeypatch, tmp_path, stored)

    assert after["active_level"] is None
    assert after["pre_throttle_sleeves"] == {}
    assert after["_reset_reason"] == DEMO_SWEPT
    assert len(swept) == 1
    assert swept[0]["cleared_keys"] == [THROTTLE]
    assert swept[0]["mode"] == "DEMO"
    assert swept[0]["drawdown_throttle_state_prior"] == stored
