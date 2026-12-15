"""P.101 review 19 — the sleeve lock and unlock wait for a throttle run that
has cut the slot but not saved its tier, the lock notes say what a relaunch
does while a cut or a tier still applies, an unlock that could not read the
throttle state asks for the retry before a re-lock, the unlock notes name a
correlation cut applied under the restore, and a boot sweep lifts only the
booting mode's own kill.

1. CRIT18-1. LIVE: the real throttle engages 50PCT and, holding
   THROTTLE_STATE_LOCK, cuts TOM (0.06 -> 0.03, or a 0.04 lock -> 0.02) and
   then awaits its state write (held open here, a slow store). A lock at
   0.08 placed in that window now waits for the write, then applies the new
   tier's cut (0.03 / 0.02, `drawdown_tier_capped`, the tier note) and, on a
   first lock, records the tier's snapshot 0.06 as the pre-lock sleeve. An
   unlock of a 0.02 lock (pre-lock 0.08) in the same window waits too: TOM
   stays at the tier's 0.01, the tier's snapshot entry is rewritten to 0.08
   and RECOVERY restores it. Round 18 read no tier (not saved yet): the lock
   wrote 0.08 over the 0.03 cut (and recorded the cut 0.03 as the pre-lock
   sleeve), the unlock restored 0.08 over the 0.01 cut, and the next
   throttle run STAYed there. The restore is decided under the lock: when
   that re-read fails the unlock restores nothing, keeps the record and asks
   for the retry before a re-lock (round 18 read once and restored).
2. CRIT18-2. The `running_capped` note now says the lock applies in full
   once nothing cuts it (a correlation cut or a tier still applies under it
   at a relaunch or a re-lock), and adds "(a drawdown-throttle tier may be
   active)" when the second throttle read failed. That is what happens: a
   correlation cut that landed during the lock keeps TOM at 0.03 through a
   relaunch and a re-lock, and once it is lifted the 0.08 lock applies; a
   tier hidden by the failed read keeps TOM at its 0.04 cut through a
   relaunch and a re-lock, and its RECOVERY restores the 0.06 lock. Round 18
   said "The lock applies in full from the next relaunch, or if you lock it
   again.", which neither did.
3. C18-5. The tier notes now say that a relaunch while the tier is active
   runs the strategy at the tier's cut of the lock (and, with no entry, that
   the tier's recovery then restores the lock). Pinned end to end: with no
   entry, RECOVERY before a relaunch leaves TOM at 0.04 (the lock applies
   from a relaunch or re-lock after it), a relaunch during the tier runs TOM
   at 0.03 (0.06 x 0.5) and RECOVERY then restores the 0.06 lock; with an
   entry equal to the lock, a relaunch runs TOM at 0.03 and RECOVERY
   restores 0.06. Round 18 said "its recovery leaves it at ...; the lock
   applies in full from the next relaunch". Not pinned: with an entry that
   is not the lock (0.08 or 0.04, lock 0.06) a relaunch runs TOM at the
   tier's cut of that entry (0.04 / 0.02, what it already runs at), not
   the lock's cut 0.03 the note names; reported as a suspected defect of
   the note rather than pinned as intended. P.101 review 20 confirmed it
   and fixed the note (test_p501_review20_sleeves.py): the entry note now
   names the tier's cut of the sleeve it recorded.
4. THR-R18-1 / C18-7. A legacy lock (no pre-lock record) under a
   correlation cut on the lock: an unlock that cannot read the throttle
   state keeps the cut's lock marker and its note now ends "Do this before
   re-locking this strategy: ..."; the retry it asks for gives the clean
   0.03. Round 18's note had no such warning, though a re-lock first
   records the cut 0.04 and its unlock halves it again. Control: with a
   pre-lock record the warning was already there.
5. The unlock notes for a restore a correlation cut brought lower name both
   the value restored and what it aimed at, "under the correlation cut that
   still applies to it" (a pre-lock record, the reallocator's cut, the
   design sleeve; a cut on the lock or a plain one). Round 18 called the cut
   value the pre-lock value / "the weekly reallocator's own cut" /
   "the design sleeve" (R18-SLV-LEGACY-NOTE-MISLABEL). Control: a restore
   no cut lowered keeps the round-18 notes.
6. THR-R18-2. Through the real lifespan: a DEMO launch over a DEMO-stamped
   kill with a PAPER throttle kill riding on it now promotes the PAPER kill
   to the row's stamp (PAPER's DRAWDOWN_KILL tier kept, so back in PAPER the
   kill still applies with its tier); round 18 wrote an unkilled row and
   PAPER's kill was gone. A DEMO launch over a PAPER-stamped kill with a
   DEMO kill riding on it pops only the DEMO rider (DEMO boots un-killed,
   PAPER's kill kept); round 18 kept the row and DEMO booted killed.
   `_auto_kill_clear_decision`: a DEMO boot clears a DEMO rider on another
   mode's row, and a PAPER boot no longer clears a DEMO-stamped auto kill
   (round 18: False / True). Controls: a PAPER boot never lifts a
   LIVE-stamped kill (review S04); the new `_boot_kill_row_after_clear`
   shapes (own kill only -> the unkilled row, a rider promoted or popped) —
   a control because the helper is new (the row it writes for an own-only
   kill is the one round 18 wrote).

Tests named `..._control` pass on the pre-round-19 code too (except the
helper-shape control of section 6, which is new code: it fails there only
because `_boot_kill_row_after_clear` does not exist); every other test fails
there and passes now, for the behavioural reason given in its docstring.
"""
from __future__ import annotations

import asyncio
import copy
from typing import Any

import app.api.strategies as strategies_mod
import app.lifespan as lifespan_mod
import app.modules.risk.drawdown_throttle as dt
import pytest
from app.api.settings import kill_row_applies_to_mode
from app.api.strategies import SleeveLockIn, lock_sleeve, unlock_sleeve
from app.lifespan import _auto_kill_clear_decision

from tests.unit.test_p501_review6_sleeves import _Tom
from tests.unit.test_p501_review13_sleeves import _CopyRepo
from tests.unit.test_p501_review15_sleeves import _tom_req
from tests.unit.test_p501_review16_sleeves import (
    _approx_map,
    _recover,
    _relaunch,
    _sleeve,
    _snap,
    _state_of,
    _throttle,
)
from tests.unit.test_p501_review18_sleeves import (
    _LIVE_6PCT,
    _demo_launch,
    _kill_tier,
    _legacy_lock_store,
)

THROTTLE = "drawdown_throttle_state"
LOCKS = "sleeve_operator_locks"
PK = "sleeve_operator_prelock"
RK = "sleeve_realloc_applied"
CUTS = "correlation_cuts_applied"
LEVELS = "correlation_cut_levels"
KILL = "kill_paused"
LOCKED = "SLEEVE_LOCKED"
UNLOCKED = "SLEEVE_UNLOCKED"
DEMO_SWEPT = "DEMO_STUCK_KILL_CLEARED_ON_BOOT"
PAPER_SWEPT = "STUCK_AUTO_KILL_CLEARED_ON_BOOT"

T50 = "DRAWDOWN_THROTTLE_50PCT"


@pytest.fixture(autouse=True)
def fresh_locks(monkeypatch) -> asyncio.Lock:
    """A new THROTTLE_STATE_LOCK (and sleeve-op lock) for each test: a
    module-level asyncio.Lock binds to the first event loop that waits on
    it, and each test runs on its own loop. The code reads both module
    globals at call time."""
    lock = asyncio.Lock()
    monkeypatch.setattr(dt, "THROTTLE_STATE_LOCK", lock, raising=True)
    monkeypatch.setattr(strategies_mod, "_SLEEVE_OP_LOCK", asyncio.Lock(), raising=True)
    return lock


async def _lock(req: Any, pct: float) -> dict[str, Any]:
    return await asyncio.wait_for(lock_sleeve("TOM", SleeveLockIn(sleeve_pct=pct), req), 5)


async def _unlock(req: Any) -> dict[str, Any]:
    return await asyncio.wait_for(unlock_sleeve("TOM", req), 5)


async def _spin(n: int = 200) -> None:
    for _ in range(n):
        await asyncio.sleep(0)


# ─────────────────────────────── notes ───────────────────────────────


def _entry_tier_note(lock: float, runs: float, entry: float) -> str:
    """P.101 review 20 — takes the sleeve the tier recorded for the strategy
    (`entry`): a relaunch during the tier cuts from it, not from the lock."""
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
    return (
        f"lock recorded at {lock:.4f}; the strategy runs at {runs:.4f} because a "
        "drawdown-throttle tier is active. The tier recorded no sleeve for this "
        f"strategy, so if it recovers before the next relaunch the strategy stays "
        f"at {runs:.4f}; a relaunch while the tier is active runs it at the tier's "
        "cut of the lock, and the tier's recovery then restores the lock. The lock "
        "applies in full from a relaunch after the tier has recovered, or if you "
        "lock it again then."
    )


_CUT_DURING = "its sleeve was cut while the lock was being applied"
_UNREADABLE = "the drawdown-throttle state could not be read"


def _running_note(lock: float, runs: float, why: str, *, maybe_tier: bool) -> str:
    return (
        f"lock recorded at {lock:.4f}; the strategy runs at {runs:.4f}, no higher "
        f"than it ran, because {why}"
        + (" (a drawdown-throttle tier may be active)" if maybe_tier else "")
        + ". The lock applies in full once nothing cuts it: a correlation cut or a "
        "drawdown-throttle tier still applies under it at a relaunch or a re-lock."
    )


def _cut_note(lock: float, runs: float) -> str:
    return (
        f"lock recorded at {lock:.4f}; the strategy runs at {runs:.4f} because a "
        "correlation cut on it is still in place (the lower of the two applies)."
    )


_TIER_REWRITTEN = (
    "lock released; a drawdown-throttle tier is active, so the sleeve is left "
    "where it is — its RECOVERY snapshot now carries the pre-lock value and "
    "restores it when the drawdown clears."
)
_UNREADABLE_NO_RECORD = (
    "lock released; the drawdown-throttle state could not be read, so the sleeve "
    "is left where it is — call unlock again to restore it."
)
_UNREADABLE_RECORD = (
    "lock released; the drawdown-throttle state could not be read, so the sleeve "
    "is left where it is. The pre-lock value is kept on record — call unlock "
    "again to restore it."
)
_RETRY_FIRST = (
    " Do this before re-locking this strategy: a lock placed first can record "
    "the sleeve it runs at now in place of what this unlock owes, and its unlock "
    "would then restore less."
)


# ───────────── 1. CRIT18-1 — a throttle run that cut the slot but has not saved ─────────────


class _HeldWriteRepo(_CopyRepo):
    """The throttle-state write waits for `release` (a slow store): the
    throttle run holding THROTTLE_STATE_LOCK has cut the slot and not yet
    saved its tier."""

    def __init__(self, data: dict[str, Any]) -> None:
        super().__init__(data)
        self.release = asyncio.Event()
        self.write_waiting = asyncio.Event()

    async def set(self, key: str, value: Any) -> None:
        if key == THROTTLE and not self.release.is_set():
            self.write_waiting.set()
            await self.release.wait()
        await super().set(key, value)


async def _engage_pending(repo: _HeldWriteRepo, req: Any) -> tuple[asyncio.Task, Any, Any]:
    """Start the real LIVE throttle's run at a 6% drawdown (ENGAGE 50PCT) and
    return once it has cut the slots and is waiting on its state write."""
    thr, eq, _taudit = _throttle(repo, req.app.state, "LIVE")
    eq.rows = list(_LIVE_6PCT)
    run = asyncio.create_task(thr.run_once())
    await asyncio.wait_for(repo.write_waiting.wait(), 5)
    assert dt.THROTTLE_STATE_LOCK.locked()
    assert THROTTLE not in repo.data
    return run, thr, eq


# (TOM running, lock held or None, the pre-lock record stored or None, the
#  tier's cut of TOM, TOM's snapshot entry, the pre-lock record after the lock)
_LOCK_DURING: dict[str, tuple[float, float | None, float | None, float, float, float]] = {
    "first_lock": (0.06, None, None, 0.03, 0.06, 0.06),
    "relock": (0.04, 0.04, 0.06, 0.02, 0.04, 0.06),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_LOCK_DURING))
async def test_a_lock_waits_for_a_throttle_run_that_cut_the_slot_and_applies_the_new_tiers_cut(case):
    """review 19 (CRIT18-1) — LIVE, TOM (design 0.08) at 0.06 (or locked at
    0.04, pre-lock 0.06). The real throttle engages 50PCT: holding
    THROTTLE_STATE_LOCK it cuts TOM to 0.03 (0.02) and awaits its state
    write, held open. A lock at 0.08 placed now waits: while the write is
    pending nothing is applied or saved (TOM stays at the cut). Once the
    tier is saved the lock sees it: TOM runs at the tier's cut 0.03 (0.02),
    `drawdown_tier_capped`, the round-19 tier note; lock 0.08 saved; a first
    lock records the tier's snapshot 0.06 (what its RECOVERY restores) as
    the pre-lock sleeve. The throttle's next run STAYs at that cut. Round 18
    read the tier as not active (not saved yet), wrote 0.08 over the cut
    while the write was pending (2.7x / 4x the new tier's cap), recorded the
    cut 0.03 as the pre-lock sleeve, and the next run STAYed at 0.08."""
    running, held, prelock, cut, entry, prelock_after = _LOCK_DURING[case]
    data: dict[str, Any] = {}
    if held is not None:
        data[LOCKS] = {"TOM": held}
        data[PK] = {"TOM": prelock}
    repo = _HeldWriteRepo(data)
    tom, req = _tom_req(running, repo, "LIVE", lock=held)
    run, thr, _eq = await _engage_pending(repo, req)
    assert tom.sleeve_pct == pytest.approx(cut)

    locking = asyncio.create_task(_lock(req, 0.08))
    await _spin()

    assert not locking.done()
    assert tom.sleeve_pct == pytest.approx(cut)
    assert repo.data.get(LOCKS) == data.get(LOCKS)
    assert repo.data.get(PK) == data.get(PK)

    repo.release.set()
    decision = await asyncio.wait_for(run, 5)
    out = await asyncio.wait_for(locking, 5)

    assert decision.kind == "ENGAGE_LEVEL_N"
    assert repo.data[THROTTLE]["active_level"] == T50
    assert _snap(repo) == _approx_map({"TOM": entry})
    assert out["applied_pct"] == pytest.approx(cut)
    assert out["drawdown_tier_capped"] is True
    assert "running_capped" not in out
    assert out["note"] == _entry_tier_note(0.08, cut, entry)
    assert tom.sleeve_pct == pytest.approx(cut)
    assert repo.data[LOCKS] == {"TOM": pytest.approx(0.08)}
    assert repo.data[PK] == {"TOM": pytest.approx(prelock_after)}
    locked = req.app.state.audit_logger.payloads(LOCKED)
    assert len(locked) == 1
    assert locked[0]["applied_pct"] == pytest.approx(cut)
    assert locked[0]["before_pct"] == pytest.approx(cut)
    assert locked[0]["drawdown_tier_capped"] is True

    again = await asyncio.wait_for(thr.run_once(), 5)
    assert again.kind == "STAY"
    assert tom.sleeve_pct == pytest.approx(cut)


@pytest.mark.asyncio
async def test_an_unlock_waits_for_a_throttle_run_that_cut_the_slot_and_leaves_the_tiers_cut():
    """review 19 (CRIT18-1) — LIVE, TOM (design 0.08) locked at 0.02 with
    pre-lock 0.08. The real throttle engages 50PCT, cuts TOM to 0.01 and
    awaits its state write (held open). An unlock now waits for it (TOM
    stays at 0.01 while the write is pending); once the tier is saved it
    takes the tier path: TOM stays at the tier's 0.01 (no higher than the
    0.04 the tier allows for 0.08), the tier's snapshot entry is rewritten
    from the lock 0.02 to 0.08 (`snapshot_rewritten`, the tier note), the
    pre-lock record is used up, the next throttle run STAYs at 0.01 and
    RECOVERY restores 0.08. Round 18 read no tier and restored 0.08 over
    the 0.01 cut while the write was pending (8x the tier's cut), and the
    next run STAYed there."""
    repo = _HeldWriteRepo({LOCKS: {"TOM": 0.02}, PK: {"TOM": 0.08}})
    tom, req = _tom_req(0.02, repo, "LIVE", lock=0.02)
    run, thr, eq = await _engage_pending(repo, req)
    assert tom.sleeve_pct == pytest.approx(0.01)

    unlocking = asyncio.create_task(_unlock(req))
    await _spin()

    assert not unlocking.done()
    assert tom.sleeve_pct == pytest.approx(0.01)

    repo.release.set()
    decision = await asyncio.wait_for(run, 5)
    out = await asyncio.wait_for(unlocking, 5)

    assert decision.kind == "ENGAGE_LEVEL_N"
    assert out["restored"] is False
    assert out["snapshot_rewritten"] is True
    assert out["note"] == _TIER_REWRITTEN
    assert tom.sleeve_pct == pytest.approx(0.01)
    assert repo.data[THROTTLE]["active_level"] == T50
    assert _snap(repo) == _approx_map({"TOM": 0.08})
    assert repo.data[PK] == {}
    unlocked = req.app.state.audit_logger.payloads(UNLOCKED)
    assert len(unlocked) == 1
    assert unlocked[0]["restored"] is False
    assert unlocked[0]["throttle_active"] is True

    again = await asyncio.wait_for(thr.run_once(), 5)
    assert again.kind == "STAY"
    assert tom.sleeve_pct == pytest.approx(0.01)
    await _recover(thr, eq)
    assert tom.sleeve_pct == pytest.approx(0.08)


@pytest.mark.asyncio
async def test_an_unlock_whose_reread_under_the_state_lock_fails_restores_nothing():
    """review 19 (CRIT18-1) — PAPER, no tier: TOM (design 0.08) locked at
    0.03, pre-lock 0.06. The unlock's first read of the throttle state
    succeeds (no tier); its re-read under THROTTLE_STATE_LOCK, which now
    decides the restore, fails. Nothing is restored (TOM stays at 0.03), the
    pre-lock record 0.06 is kept, the audit says the state was unreadable,
    and the note asks for the retry, before any re-lock. The retry restores
    0.06. Round 18 decided on the first read alone and restored 0.06 with
    whatever tier the state then held unread."""
    repo = _CopyRepo({LOCKS: {"TOM": 0.03}, PK: {"TOM": 0.06}})
    repo.fail_nth = {THROTTLE: {2}}
    tom, req = _tom_req(0.03, repo, "PAPER", lock=0.03)

    out = await _unlock(req)

    assert out["restored"] is False
    assert out["note"] == _UNREADABLE_RECORD + _RETRY_FIRST
    assert tom.sleeve_pct == pytest.approx(0.03)
    assert repo.data[PK] == {"TOM": pytest.approx(0.06)}
    unlocked = req.app.state.audit_logger.payloads(UNLOCKED)
    assert unlocked[-1]["restored"] is False
    assert unlocked[-1]["throttle_state_unreadable"] is True

    retry = await _unlock(req)

    assert retry["restored"] is True
    assert tom.sleeve_pct == pytest.approx(0.06)
    assert repo.data[PK] == {}


# ───────────── 2. CRIT18-2 — the running_capped note ─────────────


class _HookRepo(_CopyRepo):
    """Runs `hook` once, right before the `nth` read of `key` returns."""

    def __init__(self, data: dict[str, Any], *, key: str, nth: int) -> None:
        super().__init__(data)
        self.key, self.nth, self._n = key, nth, 0
        self.hook: Any = None

    async def get(self, key: str, default: Any = None) -> Any:
        if key == self.key:
            self._n += 1
            if self._n == self.nth and self.hook is not None:
                hook, self.hook = self.hook, None
                hook()
        return await super().get(key, default)


@pytest.mark.asyncio
async def test_a_correlation_cut_during_the_lock_says_the_lock_applies_once_nothing_cuts_it():
    """review 19 (CRIT18-2) — PAPER, no tier: TOM (design 0.08) at 0.06 is
    locked at 0.08. After the lock read the cut store, a correlation cut
    lands (TOM listed at level 0.03, the slot cut to 0.03), before the
    second throttle read. The lock applies 0.03 with `running_capped` "its
    sleeve was cut while the lock was being applied" and the note now says
    the lock applies in full once nothing cuts it (a correlation cut or a
    tier still applies under it at a relaunch or a re-lock); it no longer
    says a relaunch alone applies it. That is what happens: a relaunch runs
    TOM at 0.03 and a re-lock applies 0.03 (the correlation-cut note); once
    the cut is lifted a relaunch and a re-lock apply the 0.08 lock. Round
    18's note said "The lock applies in full from the next relaunch, or if
    you lock it again."."""
    repo = _HookRepo({}, key=THROTTLE, nth=2)
    tom, req = _tom_req(0.06, repo, "PAPER")

    def _cut() -> None:
        repo.data[CUTS] = ["TOM"]
        repo.data[LEVELS] = {"TOM": {"level": 0.03, "design": 0.08}}
        tom.sleeve_pct = 0.03

    repo.hook = _cut

    out = await _lock(req, 0.08)

    assert out["applied_pct"] == pytest.approx(0.03)
    assert out["running_capped"] == _CUT_DURING
    assert out["note"] == _running_note(0.08, 0.03, _CUT_DURING, maybe_tier=False)
    assert "from the next relaunch" not in out["note"]
    assert tom.sleeve_pct == pytest.approx(0.03)
    assert repo.data[LOCKS] == {"TOM": pytest.approx(0.08)}
    assert repo.data[PK] == {"TOM": pytest.approx(0.06)}

    state = await _relaunch(repo, "PAPER", _Tom)
    assert _sleeve(state, "TOM") == pytest.approx(0.03)
    relock = await _lock(req, 0.08)
    assert relock["applied_pct"] == pytest.approx(0.03)
    assert relock["note"] == _cut_note(0.08, 0.03)

    repo.data[CUTS] = []
    repo.data[LEVELS] = {}
    state = await _relaunch(repo, "PAPER", _Tom)
    assert _sleeve(state, "TOM") == pytest.approx(0.08)
    relock = await _lock(req, 0.08)
    assert relock["applied_pct"] == pytest.approx(0.08)
    assert "note" not in relock
    assert tom.sleeve_pct == pytest.approx(0.08)


@pytest.mark.asyncio
async def test_a_failed_second_read_during_a_tier_says_a_tier_may_be_active():
    """review 19 (CRIT18-2) — a PAPER 50PCT tier with snapshot {TOM: 0.08};
    TOM runs at its 0.04 cut and is locked at 0.06. The first throttle read
    succeeds, the second (right before the write) fails: the lock applies
    0.04 with `running_capped` "the drawdown-throttle state could not be
    read", and the note now adds "(a drawdown-throttle tier may be active)"
    and says the lock applies in full once nothing cuts it. That is what
    happens: a re-lock is capped at the tier's 0.04, a relaunch during the
    tier runs TOM at 0.04, and the tier's RECOVERY then restores the 0.06
    lock. Round 18's note named no tier and said the lock applies in full
    from the next relaunch or a re-lock (both left TOM at 0.04)."""
    stored = _state_of("PAPER", T50, {"TOM": 0.08})
    repo = _CopyRepo({THROTTLE: copy.deepcopy(stored)})
    repo.fail_nth = {THROTTLE: {2}}
    tom, req = _tom_req(0.04, repo, "PAPER")

    out = await _lock(req, 0.06)

    assert out["applied_pct"] == pytest.approx(0.04)
    assert out["running_capped"] == _UNREADABLE
    assert "drawdown_tier_capped" not in out
    assert out["note"] == _running_note(0.06, 0.04, _UNREADABLE, maybe_tier=True)
    assert "from the next relaunch" not in out["note"]
    assert tom.sleeve_pct == pytest.approx(0.04)
    assert repo.data[LOCKS] == {"TOM": pytest.approx(0.06)}

    relock = await _lock(req, 0.06)
    assert relock["applied_pct"] == pytest.approx(0.04)
    assert relock["drawdown_tier_capped"] is True

    state = await _relaunch(repo, "PAPER", _Tom)
    assert _sleeve(state, "TOM") == pytest.approx(0.04)
    thr, eq, _taudit = _throttle(repo, state, "PAPER")
    await _recover(thr, eq)
    assert repo.data[THROTTLE]["active_level"] is None
    assert _sleeve(state, "TOM") == pytest.approx(0.06)


@pytest.mark.asyncio
@pytest.mark.parametrize("held", [None, 0.04], ids=["first_lock", "relock"])
async def test_a_failed_second_read_with_no_tier_applies_the_lock_once_nothing_cuts_it(held):
    """review 19 (CRIT18-2) — PAPER, no tier stored: TOM (design 0.08) at
    0.04 is locked at 0.08 and the second throttle read fails. It runs at
    0.04 with the new note ("... could not be read (a drawdown-throttle tier
    may be active). The lock applies in full once nothing cuts it: ...");
    with nothing cutting it, a relaunch and a re-lock apply 0.08. Round 18's
    note said "The lock applies in full from the next relaunch, or if you
    lock it again."."""
    data: dict[str, Any] = {}
    if held is not None:
        data[LOCKS] = {"TOM": held}
        data[PK] = {"TOM": 0.06}
    repo = _CopyRepo(data)
    repo.fail_nth = {THROTTLE: {2}}
    tom, req = _tom_req(0.04, repo, "PAPER", lock=held)

    out = await _lock(req, 0.08)

    assert out["applied_pct"] == pytest.approx(0.04)
    assert out["running_capped"] == _UNREADABLE
    assert out["note"] == _running_note(0.08, 0.04, _UNREADABLE, maybe_tier=True)
    assert tom.sleeve_pct == pytest.approx(0.04)

    state = await _relaunch(repo, "PAPER", _Tom)
    assert _sleeve(state, "TOM") == pytest.approx(0.08)
    relock = await _lock(req, 0.08)
    assert relock["applied_pct"] == pytest.approx(0.08)
    assert tom.sleeve_pct == pytest.approx(0.08)


# ───────────── 3. C18-5 — the tier notes and what a relaunch does ─────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("then", ["relaunch", "lock_again"])
async def test_a_no_entry_tier_that_recovers_before_a_relaunch_leaves_the_strategy_there(then):
    """review 19 (C18-5) — a PAPER 50PCT tier whose snapshot is {OTHER:
    0.08}; TOM runs at 0.04 and is locked at 0.06: it runs at 0.04 with the
    new note ("... so if it recovers before the next relaunch the strategy
    stays at 0.0400; a relaunch while the tier is active runs it at the
    tier's cut of the lock, and the tier's recovery then restores the lock.
    The lock applies in full from a relaunch after the tier has recovered,
    or if you lock it again then."). RECOVERY before any relaunch leaves TOM
    at 0.04 (the 0.06 lock held); a relaunch or a re-lock after it applies
    0.06. Round 18 said "its recovery leaves it at 0.0400; the lock applies
    in full from the next relaunch", true only when no relaunch comes during
    the tier."""
    stored = _state_of("PAPER", T50, {"OTHER": 0.08})
    repo = _CopyRepo({THROTTLE: copy.deepcopy(stored)})
    tom, req = _tom_req(0.04, repo, "PAPER")

    out = await _lock(req, 0.06)

    assert out["applied_pct"] == pytest.approx(0.04)
    assert out["drawdown_tier_capped"] is True
    assert out["note"] == _no_entry_note(0.06, 0.04)

    thr, eq, _taudit = _throttle(repo, req.app.state, "PAPER")
    await _recover(thr, eq)
    assert repo.data[THROTTLE]["active_level"] is None
    assert tom.sleeve_pct == pytest.approx(0.04)

    if then == "relaunch":
        state = await _relaunch(repo, "PAPER", _Tom)
        assert _sleeve(state, "TOM") == pytest.approx(0.06)
    else:
        again = await _lock(req, 0.06)
        assert again["applied_pct"] == pytest.approx(0.06)
        assert tom.sleeve_pct == pytest.approx(0.06)


@pytest.mark.asyncio
async def test_a_relaunch_during_a_no_entry_tier_runs_the_tiers_cut_of_the_lock_and_recovery_restores_it():
    """review 19 (C18-5) — the same lock (tier snapshot {OTHER: 0.08}, TOM at
    0.04, lock 0.06, the new no-entry note). The 2 h keep-alive relaunch
    comes while the tier is still active: TOM runs at 0.03, the tier's cut
    of the lock (0.06 x 0.5), and the tier's snapshot records TOM 0.06; its
    RECOVERY then restores the 0.06 lock, as the note now says. Round 18's
    note said the recovery leaves TOM at 0.04 and the lock applies in full
    from the next relaunch (it ran at 0.03)."""
    stored = _state_of("PAPER", T50, {"OTHER": 0.08})
    repo = _CopyRepo({THROTTLE: copy.deepcopy(stored)})
    _tom, req = _tom_req(0.04, repo, "PAPER")

    out = await _lock(req, 0.06)
    assert out["note"] == _no_entry_note(0.06, 0.04)

    state = await _relaunch(repo, "PAPER", _Tom)
    assert _sleeve(state, "TOM") == pytest.approx(0.03)
    assert _snap(repo) == _approx_map({"OTHER": 0.08, "TOM": 0.06})
    thr, eq, _taudit = _throttle(repo, state, "PAPER")
    await _recover(thr, eq)
    assert _sleeve(state, "TOM") == pytest.approx(0.06)


@pytest.mark.asyncio
@pytest.mark.parametrize("then", ["recovery", "relaunch_then_recovery"])
async def test_the_entry_tier_note_says_a_relaunch_runs_the_tiers_cut_of_the_lock(then):
    """review 19 (C18-5) — a PAPER 50PCT tier with snapshot {TOM: 0.06}
    (TOM ran at the value it is now locked at); TOM runs at 0.03 and is
    locked at 0.06: it runs at 0.03 with the new note ("... (no higher than
    the lock); a relaunch while the tier is active runs it at the tier's cut
    of the lock. The lock applies in full once the tier has recovered, from
    the next relaunch, or if you lock it again then."). RECOVERY restores
    0.06; a relaunch during the tier runs TOM at 0.03 (0.06 x 0.5) and the
    RECOVERY after it restores 0.06. Round 18's note said only that the lock
    applies in full from the next relaunch."""
    stored = _state_of("PAPER", T50, {"TOM": 0.06})
    repo = _CopyRepo({THROTTLE: copy.deepcopy(stored)})
    tom, req = _tom_req(0.03, repo, "PAPER")

    out = await _lock(req, 0.06)

    assert out["applied_pct"] == pytest.approx(0.03)
    assert out["drawdown_tier_capped"] is True
    assert out["note"] == _entry_tier_note(0.06, 0.03, 0.06)
    assert repo.data[PK] == {"TOM": pytest.approx(0.06)}

    if then == "recovery":
        thr, eq, _taudit = _throttle(repo, req.app.state, "PAPER")
        await _recover(thr, eq)
        assert tom.sleeve_pct == pytest.approx(0.06)
    else:
        state = await _relaunch(repo, "PAPER", _Tom)
        assert _sleeve(state, "TOM") == pytest.approx(0.03)
        thr, eq, _taudit = _throttle(repo, state, "PAPER")
        await _recover(thr, eq)
        assert _sleeve(state, "TOM") == pytest.approx(0.06)


# ───────────── 4. THR-R18-1 / C18-7 — an unreadable-state unlock asks for the retry first ─────────────


@pytest.mark.asyncio
async def test_an_unreadable_state_unlock_with_no_record_asks_for_the_retry_before_a_relock():
    """review 19 (THR-R18-1 / C18-7) — TOM (design 0.08) holds a legacy lock
    at 0.08 with no pre-lock record, a reallocator cut 0.06 and a correlation
    cut on the lock (level 0.04, on_lock 0.08); it runs at 0.04. An unlock
    whose throttle read fails restores nothing, keeps the cut's lock marker
    (nothing written to the cut record) and its note now ends "Do this
    before re-locking this strategy: ...". The retry gives the clean
    unlock's 0.03 and clears the marker. Round 18's note ended "call unlock
    again to restore it." with no warning, though a re-lock first records
    the running 0.04 and its unlock halves it again under the kept
    marker."""
    repo = _CopyRepo(_legacy_lock_store())
    repo.fail_nth = {THROTTLE: {1}}
    tom, req = _tom_req(0.04, repo, "PAPER", lock=0.08)

    first = await _unlock(req)

    assert first["restored"] is False
    assert first["note"] == _UNREADABLE_NO_RECORD + _RETRY_FIRST
    assert tom.sleeve_pct == pytest.approx(0.04)
    assert repo.data[LEVELS] == {"TOM": {"level": 0.04, "design": 0.08, "on_lock": 0.08}}
    assert LEVELS not in repo.sets

    retry = await _unlock(req)

    assert retry["restored"] is True
    assert tom.sleeve_pct == pytest.approx(0.03)
    assert repo.data[LEVELS]["TOM"]["level"] == pytest.approx(0.03)
    assert repo.data[LEVELS]["TOM"]["on_lock"] is None


@pytest.mark.asyncio
async def test_an_unreadable_state_unlock_with_a_record_asks_for_the_retry_before_a_relock_control():
    """control — the same store with a pre-lock record 0.06: the unlock
    whose throttle read fails restores nothing and keeps the record, and its
    note already ended with the retry-first warning in round 18; the retry
    restores 0.03 (0.06 halved)."""
    data = _legacy_lock_store()
    data[PK] = {"TOM": 0.06}
    repo = _CopyRepo(data)
    repo.fail_nth = {THROTTLE: {1}}
    tom, req = _tom_req(0.04, repo, "PAPER", lock=0.08)

    first = await _unlock(req)

    assert first["restored"] is False
    assert first["note"] == _UNREADABLE_RECORD + _RETRY_FIRST
    assert tom.sleeve_pct == pytest.approx(0.04)
    assert repo.data[PK] == {"TOM": pytest.approx(0.06)}

    retry = await _unlock(req)

    assert retry["restored"] is True
    assert tom.sleeve_pct == pytest.approx(0.03)


# ───────────── 5. R18-SLV-LEGACY-NOTE-MISLABEL — the unlock notes under a cut ─────────────


def _under_cut_note(kind: str, cur: float, ref: float) -> str:
    if kind == "prelock":
        return (
            f"lock released; sleeve restored to {cur:.4f}: its pre-lock value "
            f"{ref:.4f} (clamped to design), under the correlation cut that still "
            "applies to it."
        )
    what = {
        "reallocator_cut": "the weekly reallocator's own cut",
        "design": "the design sleeve",
    }[kind]
    return (
        "lock released; no pre-lock sleeve was recorded (lock placed before this "
        f"build) — restored to {cur:.4f}: {what} {ref:.4f}, under the correlation "
        "cut that still applies to it."
    )


def _on_lock_cut(level: float) -> dict[str, Any]:
    return {CUTS: ["TOM"], LEVELS: {"TOM": {"level": level, "design": 0.08, "on_lock": 0.08}}}


def _plain_cut(level: float) -> dict[str, Any]:
    return {CUTS: ["TOM"], LEVELS: {"TOM": {"level": level, "design": 0.08, "on_lock": None}}}


# (store, lock, running, the note's kind, restored, what the restore aimed at)
_UNDER_CUT: dict[str, tuple[dict[str, Any], float, float, str, float, float]] = {
    "prelock_cut_on_the_lock": (
        {PK: {"TOM": 0.06}, **_on_lock_cut(0.04)}, 0.08, 0.04, "prelock", 0.03, 0.06,
    ),
    "prelock_plain_cut": (
        {PK: {"TOM": 0.06}, **_plain_cut(0.04)}, 0.03, 0.03, "prelock", 0.04, 0.06,
    ),
    "reallocator_cut_on_the_lock": (
        {PK: {}, RK: {"targets": {"TOM": 0.06}}, **_on_lock_cut(0.04)}, 0.08, 0.04,
        "reallocator_cut", 0.03, 0.06,
    ),
    "design_cut_on_the_lock": (
        {PK: {}, **_on_lock_cut(0.04)}, 0.08, 0.04, "design", 0.04, 0.08,
    ),
    "design_plain_cut": (
        {PK: {}, **_plain_cut(0.05)}, 0.03, 0.03, "design", 0.05, 0.08,
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_UNDER_CUT))
async def test_an_unlock_restored_under_a_correlation_cut_names_the_cut(case):
    """review 19 (R18-SLV-LEGACY-NOTE-MISLABEL) — PAPER, no tier: TOM
    (design 0.08) is unlocked and the restore it aims at (a pre-lock record
    0.06, the weekly reallocator's cut 0.06 or the design sleeve 0.08 for a
    legacy lock) is brought lower by a correlation cut (one on the lock,
    re-derived from that value, or a plain cut's level). The note now names
    the value restored, what it aimed at and "under the correlation cut that
    still applies to it". Round 18 called the cut value the pre-lock value,
    "the weekly reallocator's own cut ..., which it re-derives from
    evidence" or "the design sleeve"."""
    store, lock, running, kind, restored, ref = _UNDER_CUT[case]
    repo = _CopyRepo({LOCKS: {"TOM": lock}, **copy.deepcopy(store)})
    tom, req = _tom_req(running, repo, "PAPER", lock=lock)

    out = await _unlock(req)

    assert out["restored"] is True
    assert out["prelock_synthesized"] == (None if kind == "prelock" else kind)
    assert tom.sleeve_pct == pytest.approx(restored)
    assert out["note"] == _under_cut_note(kind, restored, ref)


# (store, lock, running, restored, the round-18 note)
_NOT_UNDER_CUT: dict[str, tuple[dict[str, Any], float, float, float, str]] = {
    "prelock": (
        {PK: {"TOM": 0.06}}, 0.03, 0.03, 0.06,
        "lock released; sleeve restored to its pre-lock value 0.0600 (clamped to design).",
    ),
    "prelock_clamped_to_design": (
        {PK: {"TOM": 0.10}}, 0.03, 0.03, 0.08,
        "lock released; sleeve restored to its pre-lock value 0.0800 (clamped to design).",
    ),
    "prelock_at_a_plain_cuts_level": (
        {PK: {"TOM": 0.04}, **_plain_cut(0.05)}, 0.03, 0.03, 0.04,
        "lock released; sleeve restored to its pre-lock value 0.0400 (clamped to design).",
    ),
    "reallocator_cut": (
        {PK: {}, RK: {"targets": {"TOM": 0.06}}}, 0.03, 0.03, 0.06,
        "lock released; no pre-lock sleeve was recorded (lock placed before this build) "
        "— restored to the weekly reallocator's own cut 0.0600, which it re-derives "
        "from evidence.",
    ),
    "design": (
        {PK: {}}, 0.03, 0.03, 0.08,
        "lock released; no pre-lock sleeve was recorded (lock placed before this build) "
        "— restored to the design sleeve 0.0800.",
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_NOT_UNDER_CUT))
async def test_an_unlock_no_cut_lowered_keeps_the_round_18_notes_control(case):
    """control — a restore no correlation cut brought lower (no cut, a
    pre-lock value above design clamped to it, a plain cut above the
    restore) keeps the round-18 notes."""
    store, lock, running, restored, note = _NOT_UNDER_CUT[case]
    repo = _CopyRepo({LOCKS: {"TOM": lock}, **copy.deepcopy(store)})
    tom, req = _tom_req(running, repo, "PAPER", lock=lock)

    out = await _unlock(req)

    assert out["restored"] is True
    assert tom.sleeve_pct == pytest.approx(restored)
    assert out["note"] == note


# ───────────── 6. THR-R18-2 — a boot sweep lifts only its own mode's kill ─────────────


_PAPER_RIDER = {"killed": True, "reason": "drawdown_kill: 0.550", "ts": "2026-09-21T14:00:00+00:00"}
_DEMO_RIDER = {"killed": True, "reason": "manual", "ts": "2026-09-21T15:00:00+00:00"}

# DEMO killed last over a row PAPER's rider rides on (a LIVE Start promoted
# DEMO, the newest rider, to the stamp).
_DEMO_ROW_PAPER_RIDER: dict[str, Any] = {
    "killed": True, "reason": "manual", "ts": "2026-09-21T15:00:00+00:00", "mode": "DEMO",
    "other_modes": {"PAPER": dict(_PAPER_RIDER)},
}
# PAPER's throttle kill stamped, with DEMO's kill riding on it.
_PAPER_ROW_DEMO_RIDER: dict[str, Any] = {
    "killed": True, "reason": "drawdown_kill: 0.550", "ts": "2026-09-21T14:00:00+00:00",
    "mode": "PAPER", "engaged_by": "throttle",
    "other_modes": {"DEMO": dict(_DEMO_RIDER)},
}


@pytest.mark.timeout(300)
@pytest.mark.asyncio
async def test_a_demo_launch_promotes_a_paper_kill_riding_on_a_demo_row(monkeypatch, tmp_path):
    """review 19 (THR-R18-2) — the row is DEMO-stamped (DEMO killed last)
    with PAPER's throttle kill riding on it, and PAPER's DRAWDOWN_KILL tier
    is stored. The real lifespan's DEMO launch clears only DEMO's kill: the
    PAPER rider is promoted to the row's stamp ({killed, PAPER's reason and
    ts, mode PAPER}), PAPER's tier is kept, the DEMO engine is not killed,
    and the sweep audits cleared_keys ["kill_paused"] with the prior row. So
    back in PAPER the kill still applies, with its tier. Round 18 wrote an
    unkilled row: PAPER's kill was gone while its DRAWDOWN_KILL tier stayed
    (the THR-R17-4 end state)."""
    tier = _kill_tier("PAPER")

    kill_after, tier_after, killed, swept = await _demo_launch(
        monkeypatch, tmp_path, kill=_DEMO_ROW_PAPER_RIDER, tier=tier,
    )

    assert kill_after == {**_PAPER_RIDER, "mode": "PAPER"}
    assert kill_row_applies_to_mode(kill_after, "PAPER") is True
    assert kill_row_applies_to_mode(kill_after, "DEMO") is False
    assert tier_after == tier
    assert killed is False
    assert len(swept) == 1
    assert swept[0]["cleared_keys"] == [KILL]
    assert swept[0]["kill_paused_prior"] == _DEMO_ROW_PAPER_RIDER


@pytest.mark.timeout(300)
@pytest.mark.asyncio
async def test_a_demo_launch_pops_its_own_rider_from_a_paper_row(monkeypatch, tmp_path):
    """review 19 (THR-R18-2) — the row is PAPER's throttle kill with DEMO's
    kill riding on it, and PAPER's DRAWDOWN_KILL tier is stored. The real
    lifespan's DEMO launch now pops only the DEMO rider: the row is PAPER's
    kill exactly as stored minus `other_modes`, PAPER's tier is kept, the
    DEMO engine boots un-killed and the sweep audits cleared_keys
    ["kill_paused"]. Round 18 kept the row as it was (the stamp is not
    DEMO), so DEMO booted killed through its rider, and pressing Start in
    DEMO then risked PAPER's kill."""
    tier = _kill_tier("PAPER")

    kill_after, tier_after, killed, swept = await _demo_launch(
        monkeypatch, tmp_path, kill=_PAPER_ROW_DEMO_RIDER, tier=tier,
    )

    assert kill_after == {
        k: v for k, v in _PAPER_ROW_DEMO_RIDER.items() if k != "other_modes"
    }
    assert kill_row_applies_to_mode(kill_after, "PAPER") is True
    assert kill_row_applies_to_mode(kill_after, "DEMO") is False
    assert tier_after == tier
    assert killed is False
    assert len(swept) == 1
    assert swept[0]["cleared_keys"] == [KILL]
    assert swept[0]["kill_paused_prior"] == _PAPER_ROW_DEMO_RIDER


def test_a_demo_boot_clears_its_rider_on_another_modes_row():
    """review 19 (THR-R18-2) — `_auto_kill_clear_decision` at a DEMO boot
    on a PAPER-stamped kill carrying a DEMO rider now returns (True, the
    DEMO label): the sweep pops the rider. Without a DEMO rider (or with
    only another mode's) it stays False. Round 18 returned False for any
    other-mode stamp, so DEMO's own kill was never swept."""
    assert _auto_kill_clear_decision("DEMO", copy.deepcopy(_PAPER_ROW_DEMO_RIDER)) == (
        True, DEMO_SWEPT,
    )
    no_demo = {k: v for k, v in _PAPER_ROW_DEMO_RIDER.items() if k != "other_modes"}
    assert _auto_kill_clear_decision("DEMO", no_demo) == (False, DEMO_SWEPT)


@pytest.mark.parametrize(
    "row",
    [
        {"killed": True, "mode": "DEMO", "reason": "drawdown_kill: 0.6", "engaged_by": "throttle"},
        {"killed": True, "mode": "DEMO", "reason": "DAILY_LOSS_10PCT", "engaged_by": "breaker"},
        {
            "killed": True, "mode": "DEMO", "reason": "drawdown_kill: 0.6",
            "other_modes": {"PAPER": dict(_PAPER_RIDER)},
        },
    ],
    ids=["demo_throttle_kill", "demo_breaker_kill", "demo_kill_with_a_paper_rider"],
)
def test_a_paper_boot_never_lifts_a_demo_stamped_kill(row):
    """review 19 (THR-R18-2) — at a PAPER boot a DEMO-stamped auto kill (a
    throttle or breaker kill, with or without a PAPER rider) is not
    cleared: (False, the PAPER label). Round 18 judged only the reason and
    engaged_by, so a PAPER boot wrote an unkilled row over DEMO's kill (and
    over a PAPER rider on it)."""
    assert _auto_kill_clear_decision("PAPER", copy.deepcopy(row)) == (False, PAPER_SWEPT)


@pytest.mark.parametrize(
    "row",
    [
        {"killed": True, "mode": "LIVE", "reason": "drawdown_kill: 0.6", "engaged_by": "throttle"},
        {
            "killed": True, "mode": "LIVE", "reason": "DAILY_LOSS_10PCT", "engaged_by": "breaker",
            "other_modes": {"PAPER": dict(_PAPER_RIDER)},
        },
        {"killed": True, "mode": "live", "reason": "manual", "engaged_by": "operator"},
    ],
    ids=["live_throttle_kill", "live_breaker_kill_with_a_paper_rider", "live_lowercase_manual"],
)
def test_a_paper_boot_never_lifts_a_live_stamped_kill_control(row):
    """control — a PAPER boot never lifts a LIVE-stamped kill (review S04),
    an auto kill or one carrying PAPER's own rider included."""
    assert _auto_kill_clear_decision("PAPER", copy.deepcopy(row)) == (False, PAPER_SWEPT)


_NOW = "2026-09-21T16:00:00+00:00"

# (booting mode, the row, the label, the row the sweep writes)
_ROWS_AFTER: dict[str, tuple[str, dict[str, Any], str, dict[str, Any]]] = {
    "demo_own_kill_only": (
        "DEMO", {"killed": True, "mode": "DEMO", "reason": "manual", "ts": "t0"}, DEMO_SWEPT,
        {"killed": False, "reason": DEMO_SWEPT, "ts": _NOW, "prior_reason": "manual"},
    ),
    "paper_own_kill_only": (
        "PAPER",
        {"killed": True, "mode": "PAPER", "reason": "drawdown_kill: 0.6", "engaged_by": "throttle"},
        PAPER_SWEPT,
        {"killed": False, "reason": PAPER_SWEPT, "ts": _NOW, "prior_reason": "drawdown_kill: 0.6"},
    ),
    "unstamped_own_kill": (
        "DEMO", {"killed": True, "reason": "x"}, DEMO_SWEPT,
        {"killed": False, "reason": DEMO_SWEPT, "ts": _NOW, "prior_reason": "x"},
    ),
    "demo_row_paper_rider_promoted": (
        "DEMO", _DEMO_ROW_PAPER_RIDER, DEMO_SWEPT, {**_PAPER_RIDER, "mode": "PAPER"},
    ),
    "demo_row_newest_rider_promoted_rest_kept": (
        "DEMO",
        {
            "killed": True, "mode": "DEMO", "reason": "manual", "ts": "t3",
            "other_modes": {
                "PAPER": {"killed": True, "reason": "p", "ts": "t1"},
                "LIVE": {"killed": True, "reason": "l", "ts": "t2"},
            },
        },
        DEMO_SWEPT,
        {
            "killed": True, "reason": "l", "ts": "t2", "mode": "LIVE",
            "other_modes": {"PAPER": {"killed": True, "reason": "p", "ts": "t1"}},
        },
    ),
    "unstamped_row_paper_rider_promoted": (
        "DEMO",
        {"killed": True, "reason": "x", "other_modes": {"PAPER": dict(_PAPER_RIDER)}},
        DEMO_SWEPT, {**_PAPER_RIDER, "mode": "PAPER"},
    ),
    "paper_row_demo_rider_popped": (
        "DEMO", _PAPER_ROW_DEMO_RIDER, DEMO_SWEPT,
        {k: v for k, v in _PAPER_ROW_DEMO_RIDER.items() if k != "other_modes"},
    ),
    "paper_boot_demo_rider_promoted": (
        "PAPER",
        {
            "killed": True, "mode": "PAPER", "reason": "drawdown_kill: 0.6",
            "engaged_by": "throttle", "other_modes": {"DEMO": dict(_DEMO_RIDER)},
        },
        PAPER_SWEPT, {**_DEMO_RIDER, "mode": "DEMO"},
    ),
}


@pytest.mark.parametrize("case", list(_ROWS_AFTER))
def test_the_row_a_boot_sweep_writes_control(case):
    """control (new helper: fails on the pre-round-19 code only because
    `_boot_kill_row_after_clear` does not exist; the own-kill-only rows are
    the unkilled row round 18 wrote) — the row a boot sweep writes when it
    clears the booting mode's kill: an own (or unstamped) kill alone -> the
    unkilled row with the sweep's reason and the prior reason; another
    mode's kill riding on it -> the newest rider promoted to the stamp, the
    rest kept as riders; the booting mode's rider on another mode's row ->
    popped, the row otherwise as stored. The input row is not changed."""
    mode, row, label, want = _ROWS_AFTER[case]
    before = copy.deepcopy(row)

    got = lifespan_mod._boot_kill_row_after_clear(row, mode, label, now_iso=_NOW)

    assert got == want
    assert row == before
