"""P.101 review 18 — another mode's tier entry is lowered to what an unlock
restores (never raised), the lock re-reads the drawdown tier right before it
writes the sleeve, a lock during a tier that recorded nothing for the
strategy says its recovery leaves it where it is, an unlock that could not
read the throttle state keeps the correlation cut's lock marker, the
refused-lock detail says how to cut the strategy's risk now, and a DEMO
launch keeps another mode's kill.

1. THR-R17-1 / THR-R17-3 / R17-SLV-RELOCK-OTHERMODE. A PAPER unlock over a
   LIVE tier (still active in the stored state). An entry above the restored
   value is now LOWERED to it: an earlier lock value (the tier recorded a
   lock at 0.06, a PAPER re-lock at 0.05 is released, 0.02 restored) and the
   released lock's correlation cut (0.04, re-derived to 0.03 by the unlock)
   become the restored value, so a LIVE relaunch cuts from it and LIVE's
   RECOVERY restores it (not the old lock, not above the correlation cut).
   So does an unusable entry. A RETRIED unlock (the first one could not read
   the pre-lock store, the correlation-cut store or the throttle state, so
   the retry holds no lock and no released value is known), and an unlock
   whose lock set was lost at a restart, lower an entry holding the released
   lock 0.08 to the restored 0.02. Round 17 rewrote only an entry equal to
   the released lock (and nothing when no lock was released), so LIVE kept
   0.06 / 0.04 / 0.08 and its RECOVERY restored them with no lock held.
   Controls: an entry equal to the released lock is set to the restored
   value (raised or lowered), an entry at or below the restored value and a
   tier with no entry are untouched (as in round 17).
2. THR-R17-2. The lock re-reads the tier right before the slot write. A
   LIVE throttle run that engages 50PCT during the lock's pre-lock read (a
   first lock) or its correlation-cut read (a re-lock), or escalates 50PCT
   to 25PCT during the pre-lock read, cut TOM to 0.02: the lock now applies
   0.02 (the new tier's cap, `drawdown_tier_capped`). Round 17 applied the
   cap it had read before those awaits (0.08 with no tier, 0.04 at 50PCT).
   A running sleeve cut during the lock with no tier (0.06 -> 0.03) caps the
   lock at 0.03 with `running_capped` "its sleeve was cut while the lock was
   being applied" and the new note; a throttle state that cannot be read at
   the second read caps it at the running sleeve with `running_capped` "the
   drawdown-throttle state could not be read". Round 17 applied 0.08.
   Control: a lock at or under the running sleeve applies as requested when
   the second read fails.
3. R17-SLV-NOTE-NOENTRY. A PAPER 50PCT tier with snapshot {OTHER: 0.08},
   TOM at 0.04, lock 0.06: applied 0.04 with the new note ("The tier
   recorded no sleeve for this strategy, so its recovery leaves it at
   0.0400; ... or if you lock it again after the tier recovers."). Round 18
   pinned what happens when the tier recovers before any relaunch: RECOVERY
   leaves TOM at 0.04 with the lock held, a relaunch or a re-lock after it
   applies 0.06. (It did not cover a relaunch while the tier is active, for
   which that note was false; see P.101 review 19 below.) Round 17 said
   the strategy returns to the sleeve the tier recorded. Control: with
   {TOM: 0.08} the round-17 note (no longer a control after review 19).
4. THR-R17-5. A legacy lock (no pre-lock record) at 0.08 over a
   reallocator cut of 0.06, with a correlation cut on the lock (level 0.04,
   on_lock 0.08). An unlock that cannot read the throttle state restores
   nothing and now keeps the cut's lock marker, so the retry re-derives the
   cut from the reallocator's 0.06 (0.03), the sleeve a clean unlock gives.
   Round 17 cleared the marker and the retry restored 0.04.
5. R17-SLV-LOCK-REFUSAL-RISK-REDUCING. The 503 detail of a lock refused
   over an unreadable throttle state ends "try again. To cut this
   strategy's risk now, disable it or pause trading." (round 17: "try
   again.").
6. THR-R17-4. `_auto_kill_clear_decision` at a DEMO boot keeps a
   PAPER-stamped kill (a throttle kill or an operator kill); through the
   real lifespan a DEMO launch keeps a PAPER throttle kill together with
   PAPER's DRAWDOWN_KILL tier and audits nothing. Round 17 cleared the PAPER
   kill while keeping the tier, so back in PAPER the throttle STAYed at the
   kill tier with no kill. Controls: a LIVE-stamped kill is kept, a
   DEMO-stamped or unstamped one is cleared (a DEMO launch clears a DEMO
   kill and tier together).

Tests named `..._control` pass on the pre-round-18 code too; every other
test fails there and passes now, for the behavioural reason given in its
docstring.

P.101 review 19 — updated pins (each test says what changed; each updated
test, new cases included, fails on the pre-round-19 code and passes now):
- Section 2 (CRIT18-1). The lock's reads and its slot write now run under
  THROTTLE_STATE_LOCK, so a throttle run started during the lock's read
  waits for the lock's write and then cuts from the locked sleeve (an
  engage records TOM 0.08, the lock, and cuts it to 0.04; an escalation of
  the 50PCT tier the lock read steps TOM from 0.04 to 0.02). Round 18 let
  the run finish inside the lock's read. The race test is renamed
  `test_a_throttle_run_started_during_the_lock_waits_for_its_write_then_cuts_to_the_new_tier`,
  and `_InterleaveRepo` records whether the run had finished and whether
  the state lock was held as that read returned. The running-sleeve note
  now says the lock applies in full once nothing cuts it (a correlation
  cut or a drawdown-throttle tier still applies under it at a relaunch or
  a re-lock) and, when the second read failed, that a drawdown-throttle
  tier may be active (CRIT18-2).
- Section 3 (C18-5, CRIT18-4). Both lock-during-a-tier notes now say what
  a relaunch while the tier is active does. The no-entry note's claims are
  all pinned here; so are the entry note's recovery and relaunch-during-
  the-tier claims (its relaunch or re-lock after the recovery are pinned in
  test_p501_review17_sleeves.py). A new `relaunch_during_the_tier` case:
  with no entry for TOM the relaunch runs it at 0.03 (the 0.06 lock x 0.5),
  records TOM 0.06, and RECOVERY then restores 0.06; with an entry of 0.08
  it runs at 0.04 (the tier's cap from that entry, where the lock already
  ran; not the lock x 0.5) and RECOVERY restores 0.06. The two tests are
  renamed
  `test_a_lock_during_a_tier_with_no_entry_says_what_a_relaunch_and_a_recovery_do`
  and `test_a_lock_during_a_tier_with_an_entry_says_what_a_relaunch_and_a_recovery_do`
  (the latter was `..._keeps_the_round_17_note_control`; its note changed,
  so it is no longer a control).
"""
from __future__ import annotations

import asyncio
import copy
import math
from collections.abc import Awaitable, Callable
from typing import Any

import app.modules.risk.drawdown_throttle as dt
import pytest
from app.api.strategies import SleeveLockIn, lock_sleeve, unlock_sleeve
from app.lifespan import _auto_kill_clear_decision
from fastapi import HTTPException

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
RK = "sleeve_realloc_applied"
CUTS = "correlation_cuts_applied"
LEVELS = "correlation_cut_levels"
KILL = "kill_paused"
LOCKED = "SLEEVE_LOCKED"
LOCK_REFUSED = "SLEEVE_LOCK_REFUSED"
UNLOCKED = "SLEEVE_UNLOCKED"
DEMO_SWEPT = "DEMO_STUCK_KILL_CLEARED_ON_BOOT"

T50 = "DRAWDOWN_THROTTLE_50PCT"
T25 = "DRAWDOWN_THROTTLE_25PCT"
TKILL = "DRAWDOWN_KILL"

_LIVE_6PCT = [_Row(100_000.0)] * 12 + [_Row(94_000.0)]  # LIVE 50PCT
_LIVE_9PCT = [_Row(100_000.0)] * 12 + [_Row(91_000.0)]  # LIVE 25PCT (8-10%)


@pytest.fixture(autouse=True)
def fresh_state_lock(monkeypatch) -> asyncio.Lock:
    """A new THROTTLE_STATE_LOCK for each test: a module-level asyncio.Lock
    binds to the first event loop that waits on it, each test runs on its
    own loop, and the throttle runs and snapshot rewrites below take it. The
    code reads the module global at call time."""
    lock = asyncio.Lock()
    monkeypatch.setattr(dt, "THROTTLE_STATE_LOCK", lock, raising=True)
    return lock


async def _unlock(req: Any) -> dict[str, Any]:
    return await asyncio.wait_for(unlock_sleeve("TOM", req), 5)


async def _lock(req: Any, pct: float) -> dict[str, Any]:
    return await asyncio.wait_for(lock_sleeve("TOM", SleeveLockIn(sleeve_pct=pct), req), 5)


async def _live_after(repo: Any) -> tuple[float, float]:
    """Back in LIVE: TOM after a relaunch (the tier re-applied from its
    snapshot), then after that tier's RECOVERY."""
    state = await _relaunch(repo, "LIVE", _Tom)
    relaunched = _sleeve(state, "TOM")
    thr, eq, _taudit = _throttle(repo, state, "LIVE")
    await _recover(thr, eq)
    return relaunched, _sleeve(state, "TOM")


# ───────────── 1. THR-R17-1 / THR-R17-3 / R17-SLV-RELOCK-OTHERMODE ─────────────


@pytest.mark.asyncio
async def test_an_unlock_lowers_another_modes_entry_holding_an_earlier_lock_value():
    """review 18 (R17-SLV-RELOCK-OTHERMODE) — a LIVE 50PCT tier recorded
    TOM's lock 0.06 (pre-lock 0.02). In PAPER the operator re-locks TOM at
    0.05 (the pre-lock record is kept) and unlocks: 0.02 is restored and
    the LIVE entry, an earlier lock value above it, is lowered to 0.02 (OTHER,
    the level and the stamp unchanged). Back in LIVE the relaunch cuts TOM
    from 0.02 (0.01) and RECOVERY restores 0.02. Round 17 left the entry at
    0.06 (not the released 0.05): the relaunch ran TOM at 0.03 and RECOVERY
    restored the old lock 0.06 with no lock held."""
    stored = _state_of("LIVE", T50, {"TOM": 0.06, "OTHER": 0.05})
    repo = _CopyRepo({THROTTLE: copy.deepcopy(stored), LOCKS: {"TOM": 0.06}, PK: {"TOM": 0.02}})
    tom, req = _tom_req(0.06, repo, "PAPER", lock=0.06)

    relock = await _lock(req, 0.05)
    assert relock["applied_pct"] == pytest.approx(0.05)
    assert repo.data[PK] == {"TOM": pytest.approx(0.02)}
    assert THROTTLE not in repo.sets

    out = await _unlock(req)

    assert out["restored"] is True
    assert tom.sleeve_pct == pytest.approx(0.02)
    assert repo.sets.get(THROTTLE) == 1
    assert repo.data[THROTTLE] == {
        **stored, "pre_throttle_sleeves": {"TOM": pytest.approx(0.02), "OTHER": 0.05},
    }
    relaunched, recovered = await _live_after(repo)
    assert relaunched == pytest.approx(0.01)
    assert recovered == pytest.approx(0.02)


@pytest.mark.asyncio
async def test_an_unlock_lowers_another_modes_entry_holding_the_released_locks_correlation_cut():
    """review 18 (THR-R17-3) — TOM (design 0.08, pre-lock 0.06) locked at
    0.08 under a correlation cut on the lock (level 0.04, on_lock 0.08); a
    LIVE 50PCT tier recorded the cut, 0.04. A PAPER unlock re-derives the cut
    from 0.06 (0.03) and restores 0.03; the LIVE entry 0.04 is lowered to
    0.03. Back in LIVE the relaunch runs TOM at 0.015 and RECOVERY restores
    0.03, no higher than the cut's level. Round 17 kept 0.04 (not the
    released 0.08): 0.02 during the tier and 0.04 after RECOVERY, above the
    0.03 cut."""
    stored = _state_of("LIVE", T50, {"TOM": 0.04, "OTHER": 0.05})
    repo = _CopyRepo({
        THROTTLE: copy.deepcopy(stored), LOCKS: {"TOM": 0.08}, PK: {"TOM": 0.06},
        CUTS: ["TOM"], LEVELS: {"TOM": {"level": 0.04, "design": 0.08, "on_lock": 0.08}},
    })
    tom, req = _tom_req(0.04, repo, "PAPER", lock=0.08)

    out = await _unlock(req)

    assert out["restored"] is True
    assert tom.sleeve_pct == pytest.approx(0.03)
    assert repo.data[LEVELS]["TOM"]["level"] == pytest.approx(0.03)
    assert repo.data[LEVELS]["TOM"]["on_lock"] is None
    assert repo.data[THROTTLE] == {
        **stored, "pre_throttle_sleeves": {"TOM": pytest.approx(0.03), "OTHER": 0.05},
    }
    relaunched, recovered = await _live_after(repo)
    assert relaunched == pytest.approx(0.015)
    assert recovered == pytest.approx(0.03)
    assert recovered <= repo.data[LEVELS]["TOM"]["level"] + 1e-9


# (the key whose FIRST read fails on the first unlock, or None: no first
#  unlock, the lock set was lost at a restart and no lock is held)
_RETRIES: dict[str, str | None] = {
    "prelock_store_unreadable": PK,
    "cut_store_unreadable": CUTS,
    "throttle_state_unreadable": THROTTLE,
    "lock_lost_at_a_restart": None,
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_RETRIES))
async def test_an_unlock_holding_no_lock_lowers_another_modes_entry_above_the_restore(case):
    """review 18 (THR-R17-1) — a LIVE 50PCT tier recorded TOM's 0.08 lock
    (entry 0.08, OTHER 0.05); TOM's pre-lock sleeve is 0.02. In PAPER the
    first unlock cannot read one store: it releases the lock, restores
    nothing and leaves the LIVE state alone. The retry it asks for holds no
    lock (`had_lock` False, no released value known), restores 0.02 and now
    lowers the LIVE entry to 0.02; so does the only unlock when the lock set
    was lost at a restart. Back in LIVE the relaunch runs TOM at 0.01 and
    RECOVERY restores 0.02. Round 17 rewrote nothing without a released
    lock: LIVE kept 0.08, the relaunch ran TOM at 0.04 and RECOVERY restored
    the released 0.08 lock (4x the pre-lock sleeve) with no lock held."""
    fail = _RETRIES[case]
    stored = _state_of("LIVE", T50, {"TOM": 0.08, "OTHER": 0.05})
    data: dict[str, Any] = {THROTTLE: copy.deepcopy(stored), PK: {"TOM": 0.02}}
    if fail is not None:
        data[LOCKS] = {"TOM": 0.08}
    repo = _CopyRepo(data)
    tom, req = _tom_req(0.08, repo, "PAPER", lock=0.08 if fail is not None else None)
    audit = req.app.state.audit_logger

    if fail is not None:
        repo.fail_nth = {fail: {1}}
        first = await _unlock(req)
        assert first["restored"] is False
        assert tom.sleeve_pct == pytest.approx(0.08)
        assert req.app.state.sleeve_allocator._operator_locks == {}
        assert THROTTLE not in repo.sets
        assert repo.data[PK] == {"TOM": pytest.approx(0.02)}

    out = await _unlock(req)

    assert out["restored"] is True
    assert tom.sleeve_pct == pytest.approx(0.02)
    assert audit.payloads(UNLOCKED)[-1]["had_lock"] is False
    assert repo.sets.get(THROTTLE) == 1
    assert repo.data[THROTTLE] == {
        **stored, "pre_throttle_sleeves": {"TOM": pytest.approx(0.02), "OTHER": 0.05},
    }
    relaunched, recovered = await _live_after(repo)
    assert relaunched == pytest.approx(0.01)
    assert recovered == pytest.approx(0.02)


_UNUSABLE = [math.nan, -0.5, "abc", None, True]


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", _UNUSABLE, ids=["nan", "negative", "text", "none", "bool"])
async def test_an_unlock_replaces_another_modes_unusable_entry_with_the_restore(entry):
    """review 18 — the LIVE 50PCT tier's TOM entry is not a usable sleeve
    (NaN, negative, text, None, a bool). A PAPER unlock releasing TOM's 0.03
    lock restores 0.06 and now writes 0.06 over that entry (OTHER, the level
    and the stamp unchanged), so the tier holds a sleeve for TOM that is no
    higher than what TOM is restored to. Round 17 skipped any entry that did
    not equal the released lock, leaving the unusable one."""
    stored = _state_of("LIVE", T50, {"TOM": entry, "OTHER": 0.05})
    repo = _CopyRepo({THROTTLE: copy.deepcopy(stored), LOCKS: {"TOM": 0.03}, PK: {"TOM": 0.06}})
    tom, req = _tom_req(0.03, repo, "PAPER", lock=0.03)

    out = await _unlock(req)

    assert out["restored"] is True
    assert tom.sleeve_pct == pytest.approx(0.06)
    assert repo.sets.get(THROTTLE) == 1
    st = repo.data[THROTTLE]
    assert {k: v for k, v in st.items() if k != "pre_throttle_sleeves"} == {
        k: v for k, v in stored.items() if k != "pre_throttle_sleeves"
    }
    assert st["pre_throttle_sleeves"] == {"TOM": pytest.approx(0.06), "OTHER": 0.05}


# (LIVE tier's snapshot, lock held in PAPER or None, TOM's pre-lock record,
#  the restored sleeve, the LIVE snapshot after the unlock or None: untouched)
_KEPT_RULES: dict[str, tuple[dict[str, Any], float | None, float, float, dict[str, float] | None]] = {
    "holds_the_released_lock_raised": (
        {"TOM": 0.03, "OTHER": 0.05}, 0.03, 0.08, 0.08, {"TOM": 0.08, "OTHER": 0.05},
    ),
    "holds_the_released_lock_lowered": (
        {"TOM": 0.06, "OTHER": 0.05}, 0.06, 0.02, 0.02, {"TOM": 0.02, "OTHER": 0.05},
    ),
    "below_the_restore": ({"TOM": 0.05, "OTHER": 0.05}, 0.03, 0.08, 0.08, None),
    "at_the_restore": ({"TOM": 0.08, "OTHER": 0.05}, 0.03, 0.08, 0.08, None),
    "below_the_restore_no_lock_held": ({"TOM": 0.03, "OTHER": 0.05}, None, 0.08, 0.08, None),
    "no_entry": ({"OTHER": 0.05}, 0.03, 0.02, 0.02, None),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_KEPT_RULES))
async def test_another_modes_entry_holding_the_lock_is_set_and_one_at_or_below_is_kept_control(case):
    """control — a LIVE 50PCT tier's TOM entry equal to the lock this PAPER
    unlock releases is set to the restored value (raised 0.03 -> 0.08, or
    lowered 0.06 -> 0.02); an entry below or at the restored value (with or
    without a lock held), and a tier with no TOM entry, are left untouched
    (never written), as in round 17."""
    snap, lock, prelock, restored, after = _KEPT_RULES[case]
    stored = _state_of("LIVE", T50, snap)
    data: dict[str, Any] = {THROTTLE: copy.deepcopy(stored), PK: {"TOM": prelock}}
    if lock is not None:
        data[LOCKS] = {"TOM": lock}
    repo = _CopyRepo(data)
    tom, req = _tom_req(0.03 if lock is None else lock, repo, "PAPER", lock=lock)

    out = await _unlock(req)

    assert out["restored"] is True
    assert tom.sleeve_pct == pytest.approx(restored)
    if after is None:
        assert THROTTLE not in repo.sets
        assert repo.data[THROTTLE] == stored
    else:
        assert repo.sets.get(THROTTLE) == 1
        assert repo.data[THROTTLE] == {**stored, "pre_throttle_sleeves": _approx_map(after)}


# ───────────── 2. THR-R17-2 — the lock re-reads the tier before it writes ─────────────


class _InterleaveRepo(_CopyRepo):
    """On the first read of `key`, starts `other()` as a task (kept in
    `task`) and yields to the loop until it has finished, or 100 times,
    before the read returns: the real store's await lets the event loop run
    another task there (a throttle run, a reallocator cut). `seen` records,
    as that read returns, whether the task had finished and whether
    THROTTLE_STATE_LOCK was held.

    P.101 review 19 — it no longer requires the task to finish inside the
    read: the lock now holds THROTTLE_STATE_LOCK across its reads and its
    slot write, so a throttle run started there waits on it (round 18's
    harness asserted it finished, and that assertion, raised inside the
    store read, now turned the read into an unreadable store)."""

    def __init__(self, data: dict[str, Any], *, key: str) -> None:
        super().__init__(data)
        self.key = key
        self.other: Callable[[], Awaitable[Any]] | None = None
        self.task: asyncio.Task[Any] | None = None
        self.seen: tuple[bool, bool] | None = None

    async def get(self, key: str, default: Any = None) -> Any:
        if key == self.key and self.other is not None:
            other, self.other = self.other, None
            self.task = asyncio.create_task(other())
            for _ in range(100):
                if self.task.done():
                    break
                await asyncio.sleep(0)
            self.seen = (self.task.done(), dt.THROTTLE_STATE_LOCK.locked())
        return await super().get(key, default)


def _tier_note(lock: float, runs: float, entry: float) -> str:
    """P.101 review 19 — now says a relaunch while the tier is active runs
    the strategy at the tier's cut of the lock and the lock applies in full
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
    """P.101 review 19 — the strategy stays where it runs only if the tier
    recovers before the next relaunch; a relaunch during the tier runs it
    at the tier's cut of the lock and the tier's recovery then restores the
    lock (round 18: "so its recovery leaves it at ...; the lock applies in
    full from the next relaunch, or if you lock it again after the tier
    recovers.")."""
    return (
        f"lock recorded at {lock:.4f}; the strategy runs at {runs:.4f} because a "
        "drawdown-throttle tier is active. The tier recorded no sleeve for this "
        "strategy, so if it recovers before the next relaunch the strategy stays "
        f"at {runs:.4f}; a relaunch while the tier is active runs it at the tier's "
        "cut of the lock, and the tier's recovery then restores the lock. The "
        "lock applies in full from a relaunch after the tier has recovered, or "
        "if you lock it again then."
    )


def _running_note(lock: float, runs: float, why: str) -> str:
    """P.101 review 19 (CRIT18-2) — the lock applies in full only once
    nothing cuts it, and an unreadable state may hide an active tier (round
    18: "The lock applies in full from the next relaunch, or if you lock it
    again.")."""
    maybe = " (a drawdown-throttle tier may be active)" if why == _UNREADABLE else ""
    return (
        f"lock recorded at {lock:.4f}; the strategy runs at {runs:.4f}, no higher "
        f"than it ran, because {why}{maybe}. The lock applies in full once nothing "
        "cuts it: a correlation cut or a drawdown-throttle tier still applies "
        "under it at a relaunch or a re-lock."
    )


_CUT_DURING = "its sleeve was cut while the lock was being applied"
_UNREADABLE = "the drawdown-throttle state could not be read"
# Round 18's wording, dropped in round 19 from the tier notes and the
# running-sleeve note (a relaunch during a tier, or under a cut, re-applies it).
_R18_FULL_AT_RELAUNCH = "applies in full from the next relaunch"

# (stored state, lock held or None, the key whose first read the throttle
#  run is started in, equity rows, the run's decision, the level it leaves,
#  its snapshot, TOM's saved pre-lock record after the lock, what the lock
#  applies (and whether a tier capped it), TOM after the run)
_TIER_DURING: dict[str, tuple[dict[str, Any] | None, float | None, str, list[Any], str, str,
                              dict[str, float], float, float, bool, float]] = {
    "engage_during_a_first_lock": (
        None, None, PK, _LIVE_6PCT, "ENGAGE_LEVEL_N", T50, {"TOM": 0.08}, 0.04,
        0.08, False, 0.04,
    ),
    "engage_during_a_relock": (
        None, 0.04, CUTS, _LIVE_6PCT, "ENGAGE_LEVEL_N", T50, {"TOM": 0.08}, 0.06,
        0.08, False, 0.04,
    ),
    "escalation_during_a_first_lock": (
        {**_state_of("LIVE", T50, {"TOM": 0.08}), "current_dd_pct": 0.06}, None, PK,
        _LIVE_9PCT, "ENGAGE_LEVEL_N", T25, {"TOM": 0.08}, 0.08,
        0.04, True, 0.02,
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_TIER_DURING))
async def test_a_throttle_run_started_during_the_lock_waits_for_its_write_then_cuts_to_the_new_tier(case):
    """review 18 (THR-R17-2) — LIVE: TOM (design 0.08) runs at 0.04 and is
    locked at 0.08. While the lock awaits its pre-lock read (a first lock) or
    its correlation-cut read (a re-lock of a 0.04 lock), the real LIVE
    throttle runs: it engages 50PCT at a 6% drawdown (snapshot TOM 0.04), or
    escalates the active 50PCT tier (snapshot TOM 0.08) to 25PCT at 9%, and
    cuts TOM to 0.02. The lock re-reads the tier before the write and applies
    0.02, the new tier's cap (`drawdown_tier_capped`, the tier note; no
    `running_capped`): lock 0.08 recorded and saved. Round 17 applied the cap
    it read before those awaits: 0.08 (no tier then) or 0.04 (the 50PCT cap),
    2-4x what the tier now allows, until the tier moved or a relaunch.

    P.101 review 19 — updated (CRIT18-1; renamed from
    `test_a_tier_engaged_during_the_lock_caps_it_at_the_new_tiers_cut`): the
    lock's reads and its slot write now run under THROTTLE_STATE_LOCK, which
    the throttle's run holds from its state read through its cuts and its
    state write. So the run started during the lock's read no longer runs
    there: as that read returns it has not finished and the state lock is
    held (`seen` (False, True); round 18: (True, False), the run had
    finished). The lock completes first on the state it read: with no tier,
    0.08 applied and no note (TOM's pre-lock record 0.04, or the re-lock's
    kept 0.06); under the 50PCT tier, 0.04 (its cap) with the tier note and
    pre-lock record 0.08. The waiting run then works from the locked
    sleeve: it engages 50PCT with snapshot TOM 0.08 (the lock it read) and
    cuts TOM to 0.04, or escalates to 25PCT and steps TOM to 0.02. TOM ends
    at the new tier's cut in every case, as in round 18, but round 18 got
    there by letting the run cut the slot in the middle of the lock (the
    lock's re-read then applied 0.02 over the engage's snapshot TOM 0.04).
    Why round 19 serializes them (CRIT18-1, not staged here): a run that
    had cut the slot but not yet saved its tier was invisible to both of
    the lock's reads, and the lock wrote 0.08 over the tier's cut."""
    (stored, held, key, rows, kind, level, snap, prelock, applied, capped,
     after) = _TIER_DURING[case]
    data: dict[str, Any] = {} if stored is None else {THROTTLE: copy.deepcopy(stored)}
    if held is not None:
        data[LOCKS] = {"TOM": held}
        data[PK] = {"TOM": 0.06}
    repo = _InterleaveRepo(data, key=key)
    tom, req = _tom_req(0.04, repo, "LIVE", lock=held)
    thr, eq, _taudit = _throttle(repo, req.app.state, "LIVE")
    eq.rows = list(rows)
    repo.other = thr.run_once

    out = await _lock(req, 0.08)

    # The run started inside the lock's read was waiting on the state lock.
    assert repo.seen == (False, True)
    assert repo.task is not None
    decision = await asyncio.wait_for(repo.task, 5)

    assert out["applied_pct"] == pytest.approx(applied)
    assert "running_capped" not in out
    if capped:
        assert out["drawdown_tier_capped"] is True
        assert out["note"] == _tier_note(0.08, applied, stored["pre_throttle_sleeves"]["TOM"])
    else:
        assert "drawdown_tier_capped" not in out
        assert "note" not in out
    assert repo.data[LOCKS] == {"TOM": pytest.approx(0.08)}
    assert repo.data[PK] == {"TOM": pytest.approx(prelock)}
    locked = req.app.state.audit_logger.payloads(LOCKED)
    assert len(locked) == 1
    assert locked[0]["applied_pct"] == pytest.approx(applied)
    assert locked[0]["before_pct"] == pytest.approx(0.04)
    assert locked[0]["drawdown_tier_capped"] is capped
    assert locked[0]["running_capped"] is None

    # Then the run, from the sleeve the lock wrote.
    assert decision.kind == kind
    assert repo.data[THROTTLE]["mode"] == "LIVE"
    assert repo.data[THROTTLE]["active_level"] == level
    assert _snap(repo) == _approx_map(snap)
    assert tom.sleeve_pct == pytest.approx(after)
    assert req.app.state.sleeve_allocator._operator_locks == {"TOM": pytest.approx(0.08)}


@pytest.mark.asyncio
async def test_a_sleeve_cut_during_the_lock_caps_it_at_the_running_sleeve():
    """review 18 (THR-R17-2) — PAPER, no tier: TOM (design 0.08) runs at
    0.06 and is locked at 0.08. While the lock awaits its pre-lock read,
    another task cuts TOM to 0.03 (as the weekly reallocator's cut does). The
    lock now applies 0.03, no higher than the strategy runs, with
    `running_capped` "its sleeve was cut while the lock was being applied"
    (in the response and the SLEEVE_LOCKED audit) and the note saying so;
    the 0.08 lock and the 0.06 pre-lock record are saved. Round 17 applied
    0.08 over the cut.

    P.101 review 19 — updated (CRIT18-2): the note (`_running_note`, pinned
    whole) now ends "The lock applies in full once nothing cuts it: a
    correlation cut or a drawdown-throttle tier still applies under it at a
    relaunch or a re-lock."; round 18's "The lock applies in full from the
    next relaunch, or if you lock it again." is asserted absent (the
    critic's case, not staged here: a correlation cut made during the lock
    is re-applied under it at a relaunch or a re-lock; the cut here is a
    bare write of the sleeve). The cut still lands inside the lock's pre-lock
    read, which now runs under THROTTLE_STATE_LOCK (`seen` (True, True):
    the cut takes no lock and finished, the state lock held); the values,
    the saved lock and the audit are unchanged."""
    repo = _InterleaveRepo({}, key=PK)
    tom, req = _tom_req(0.06, repo, "PAPER")

    async def _cut() -> float:
        tom.sleeve_pct = 0.03
        return tom.sleeve_pct

    repo.other = _cut

    out = await _lock(req, 0.08)

    assert repo.seen == (True, True)
    assert repo.task is not None
    assert repo.task.result() == pytest.approx(0.03)
    assert out["applied_pct"] == pytest.approx(0.03)
    assert out["running_capped"] == _CUT_DURING
    assert "drawdown_tier_capped" not in out
    assert out["note"] == _running_note(0.08, 0.03, _CUT_DURING)
    assert _R18_FULL_AT_RELAUNCH not in out["note"]
    assert tom.sleeve_pct == pytest.approx(0.03)
    assert repo.data[LOCKS] == {"TOM": pytest.approx(0.08)}
    assert repo.data[PK] == {"TOM": pytest.approx(0.06)}
    locked = req.app.state.audit_logger.payloads(LOCKED)
    assert len(locked) == 1
    assert locked[0]["applied_pct"] == pytest.approx(0.03)
    assert locked[0]["before_pct"] == pytest.approx(0.06)
    assert locked[0]["running_capped"] == _CUT_DURING
    assert locked[0]["drawdown_tier_capped"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("held", [None, 0.04], ids=["first_lock", "relock"])
async def test_a_throttle_state_unreadable_at_the_second_read_caps_the_lock_at_the_running_sleeve(held):
    """review 18 (THR-R17-2) — PAPER, no tier stored: TOM (design 0.08) runs
    at 0.04 and is locked at 0.08. The lock's first read of the throttle
    state succeeds, the second (right before the write) fails. The lock
    applies 0.04, where TOM runs, with `running_capped` "the
    drawdown-throttle state could not be read" and the note saying so; the
    0.08 lock is saved. Round 17 read the state once and applied 0.08.

    P.101 review 19 — updated (CRIT18-2): the note (`_running_note`, pinned
    whole) now says "... because the drawdown-throttle state could not be
    read (a drawdown-throttle tier may be active). The lock applies in full
    once nothing cuts it: a correlation cut or a drawdown-throttle tier
    still applies under it at a relaunch or a re-lock."; round 18 did not
    mention that a tier may be active and said "The lock applies in full
    from the next relaunch, or if you lock it again." (asserted absent).
    The cap, the reads and the saved values are unchanged."""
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
    assert "drawdown_tier_capped" not in out
    assert out["note"] == _running_note(0.08, 0.04, _UNREADABLE)
    assert _R18_FULL_AT_RELAUNCH not in out["note"]
    assert tom.sleeve_pct == pytest.approx(0.04)
    assert repo.gets[THROTTLE] == 2  # one read, then the re-read before the write
    assert repo.data[LOCKS] == {"TOM": pytest.approx(0.08)}
    assert repo.data[PK] == {"TOM": pytest.approx(0.04 if held is None else 0.06)}
    locked = req.app.state.audit_logger.payloads(LOCKED)
    assert len(locked) == 1
    assert locked[0]["running_capped"] == _UNREADABLE
    assert req.app.state.audit_logger.payloads(LOCK_REFUSED) == []


@pytest.mark.asyncio
async def test_a_lock_under_the_running_sleeve_applies_when_the_second_read_fails_control():
    """control — the same failed second read, but the lock (0.03) is under
    where TOM runs (0.04): it applies as requested, with no cap and no note."""
    repo = _CopyRepo({})
    repo.fail_nth = {THROTTLE: {2}}
    tom, req = _tom_req(0.04, repo, "PAPER")

    out = await _lock(req, 0.03)

    assert out["applied_pct"] == pytest.approx(0.03)
    assert tom.sleeve_pct == pytest.approx(0.03)
    assert "note" not in out
    assert not out.get("running_capped")
    assert "drawdown_tier_capped" not in out


# ───────────── 3. R17-SLV-NOTE-NOENTRY — a tier with no entry for the strategy ─────────────


_THEN = ["relaunch", "lock_again", "relaunch_during_the_tier"]


@pytest.mark.asyncio
@pytest.mark.parametrize("then", _THEN)
async def test_a_lock_during_a_tier_with_no_entry_says_what_a_relaunch_and_a_recovery_do(then):
    """review 18 (R17-SLV-NOTE-NOENTRY) — a PAPER 50PCT tier whose snapshot
    is {OTHER: 0.08}; TOM runs at 0.04 and is locked at 0.06. It runs at 0.04
    with the new note: "... The tier recorded no sleeve for this strategy, so
    its recovery leaves it at 0.0400; the lock applies in full from the next
    relaunch, or if you lock it again after the tier recovers.". Round 17
    said the strategy returns to the sleeve the tier recorded before it
    engaged, which the tier cannot do for TOM. (Round 18's docstring said
    "That is what happens"; its cases relaunched only after the RECOVERY,
    and for a relaunch during the tier the note was false: CRIT18-4 /
    C18-5.)

    P.101 review 19 — updated (renamed from
    `test_a_lock_during_a_tier_with_no_entry_says_its_recovery_leaves_the_strategy_there`;
    C18-5, CRIT18-4): the note (`_no_entry_note`, pinned whole) is now
    "... The tier recorded no sleeve for this strategy, so if it recovers
    before the next relaunch the strategy stays at 0.0400; a relaunch while
    the tier is active runs it at the tier's cut of the lock, and the tier's
    recovery then restores the lock. The lock applies in full from a
    relaunch after the tier has recovered, or if you lock it again then."
    (round 18's "so its recovery leaves it at" and "the lock applies in full
    from the next relaunch" are asserted absent). Each claim is pinned:
    - `relaunch` / `lock_again`: the tier's RECOVERY comes before any
      relaunch and leaves TOM at 0.04 (the 0.06 lock held); a relaunch
      after it, or locking it again then, applies 0.06.
    - `relaunch_during_the_tier` (new): a relaunch while the tier is active
      applies the 0.06 lock and the re-applied tier cuts it to 0.03 (the
      lock x 0.5, below the 0.04 TOM ran at), recording TOM 0.06 in the
      tier's snapshot; the tier's RECOVERY then restores 0.06, the lock.
    Only the note differs on the pre-round-19 code; the sleeves do not."""
    stored = _state_of("PAPER", T50, {"OTHER": 0.08})
    repo = _CopyRepo({THROTTLE: copy.deepcopy(stored)})
    tom, req = _tom_req(0.04, repo, "PAPER")

    out = await _lock(req, 0.06)

    assert out["applied_pct"] == pytest.approx(0.04)
    assert out["drawdown_tier_capped"] is True
    assert "running_capped" not in out
    assert out["note"] == _no_entry_note(0.06, 0.04)
    assert "returns to the sleeve the tier recorded" not in out["note"]
    assert "so its recovery leaves it at" not in out["note"]  # round 18
    assert _R18_FULL_AT_RELAUNCH not in out["note"]
    assert repo.data[PK] == {"TOM": pytest.approx(0.04)}

    if then == "relaunch_during_the_tier":
        state = await _relaunch(repo, "PAPER", _Tom)
        assert _sleeve(state, "TOM") == pytest.approx(0.03)  # the tier's cut of the lock
        assert state.sleeve_allocator._operator_locks == {"TOM": pytest.approx(0.06)}
        assert repo.data[THROTTLE]["active_level"] == T50
        assert _snap(repo) == _approx_map({"OTHER": 0.08, "TOM": 0.06})
        thr, eq, _taudit = _throttle(repo, state, "PAPER")
        await _recover(thr, eq)
        assert repo.data[THROTTLE]["active_level"] is None
        assert _sleeve(state, "TOM") == pytest.approx(0.06)  # the recovery restores the lock
        return

    thr, eq, _taudit = _throttle(repo, req.app.state, "PAPER")
    await _recover(thr, eq)
    assert repo.data[THROTTLE]["active_level"] is None
    assert tom.sleeve_pct == pytest.approx(0.04)  # recovered before a relaunch: stays
    assert req.app.state.sleeve_allocator._operator_locks == {"TOM": pytest.approx(0.06)}

    if then == "relaunch":
        state = await _relaunch(repo, "PAPER", _Tom)
        assert _sleeve(state, "TOM") == pytest.approx(0.06)
    else:
        again = await _lock(req, 0.06)
        assert again["applied_pct"] == pytest.approx(0.06)
        assert "note" not in again
        assert tom.sleeve_pct == pytest.approx(0.06)


@pytest.mark.asyncio
@pytest.mark.parametrize("then", ["recovery", "relaunch_during_the_tier"])
async def test_a_lock_during_a_tier_with_an_entry_says_what_a_relaunch_and_a_recovery_do(then):
    """review 18 — the same tier with an entry for TOM ({TOM: 0.08}): TOM
    runs at the tier's 0.04 with the round-17 note, and RECOVERY restores
    min(0.08, the 0.06 lock) = 0.06, as it says (round 18 named this a
    control: nothing about it changed in round 18).

    P.101 review 19 — updated (renamed from
    `test_a_lock_during_a_tier_with_an_entry_keeps_the_round_17_note_control`;
    no longer a control: it fails on the pre-round-19 code at the note;
    C18-5 / R18-PINSLV-NOTE-1): the note (`_tier_note`, pinned whole) now
    says "a relaunch while the tier is active runs it at the tier's cut of
    the lock. The lock applies in full once the tier has recovered, from the
    next relaunch, or if you lock it again then." (round 18's "the lock
    applies in full from the next relaunch" is asserted absent).
    - `recovery`: the tier's RECOVERY restores 0.06, as before.
    - `relaunch_during_the_tier` (new): a relaunch while the tier is active
      applies the 0.06 lock and the re-applied tier cuts it to 0.04 (the
      tier's cap from its recorded 0.08, where the lock already ran; the
      entry is usable, so nothing is written to the tier's state), not the
      full 0.06; the tier's RECOVERY then restores 0.06. So the "tier's
      cut" a relaunch gives here is min(the lock, the tier's cap from what
      it recorded), 0.04, not the lock x 0.5 (0.03).
    Only the note differs on the pre-round-19 code; the sleeves do not."""
    stored = _state_of("PAPER", T50, {"TOM": 0.08})
    repo = _CopyRepo({THROTTLE: copy.deepcopy(stored)})
    tom, req = _tom_req(0.04, repo, "PAPER")

    out = await _lock(req, 0.06)

    assert out["applied_pct"] == pytest.approx(0.04)
    assert out["drawdown_tier_capped"] is True
    assert out["note"] == _tier_note(0.06, 0.04, 0.08)
    assert _R18_FULL_AT_RELAUNCH not in out["note"]
    assert repo.data[PK] == {"TOM": pytest.approx(0.08)}

    if then == "relaunch_during_the_tier":
        state = await _relaunch(repo, "PAPER", _Tom)
        assert _sleeve(state, "TOM") == pytest.approx(0.04)
        assert state.sleeve_allocator._operator_locks == {"TOM": pytest.approx(0.06)}
        assert repo.data[THROTTLE] == stored  # usable entry: nothing recorded
        assert THROTTLE not in repo.sets
        thr, eq, _taudit = _throttle(repo, state, "PAPER")
        await _recover(thr, eq)
        assert repo.data[THROTTLE]["active_level"] is None
        assert _sleeve(state, "TOM") == pytest.approx(0.06)
        return

    thr, eq, _taudit = _throttle(repo, req.app.state, "PAPER")
    await _recover(thr, eq)
    assert tom.sleeve_pct == pytest.approx(0.06)


# ───────────── 4. THR-R17-5 — an unreadable-state unlock keeps the cut's lock marker ─────────────


def _legacy_lock_store() -> dict[str, Any]:
    """TOM (design 0.08) locked at 0.08 with no pre-lock record (a legacy
    lock), a weekly reallocator cut of 0.06, and a correlation cut on the
    lock (level 0.04, on_lock 0.08). No tier stored."""
    return {
        LOCKS: {"TOM": 0.08}, PK: {}, RK: {"targets": {"TOM": 0.06}},
        CUTS: ["TOM"], LEVELS: {"TOM": {"level": 0.04, "design": 0.08, "on_lock": 0.08}},
    }


@pytest.mark.asyncio
async def test_an_unlock_that_cannot_read_the_throttle_state_keeps_the_cuts_lock_marker():
    """review 18 (THR-R17-5) — a clean unlock of the legacy lock restores
    the reallocator's 0.06 re-derived under the cut: 0.03. When the first
    read of the throttle state fails, the unlock restores nothing (TOM stays
    at 0.04), and now leaves the cut record's lock marker in place (level
    0.04, on_lock 0.08; nothing written to it). The retry its note asks for
    re-derives the cut from 0.06 and lands on the clean unlock's 0.03 (cut
    level 0.03, marker cleared). Round 17 cleared the marker on the failed
    unlock, and the retry capped 0.06 at the old level: 0.04, 33% above the
    clean unlock."""
    clean_repo = _CopyRepo(_legacy_lock_store())
    clean_tom, clean_req = _tom_req(0.04, clean_repo, "PAPER", lock=0.08)
    await _unlock(clean_req)
    assert clean_tom.sleeve_pct == pytest.approx(0.03)

    repo = _CopyRepo(_legacy_lock_store())
    repo.fail_nth = {THROTTLE: {1}}
    tom, req = _tom_req(0.04, repo, "PAPER", lock=0.08)

    first = await _unlock(req)

    assert first["restored"] is False
    assert tom.sleeve_pct == pytest.approx(0.04)
    assert repo.data[LEVELS] == {"TOM": {"level": 0.04, "design": 0.08, "on_lock": 0.08}}
    assert LEVELS not in repo.sets
    first_audit = req.app.state.audit_logger.payloads(UNLOCKED)[0]
    assert first_audit["throttle_state_unreadable"] is True
    assert first_audit["correlation_cut_lock_marker_uncleared"] is False

    retry = await _unlock(req)

    assert retry["restored"] is True
    assert tom.sleeve_pct == pytest.approx(clean_tom.sleeve_pct)
    assert tom.sleeve_pct == pytest.approx(0.03)
    assert repo.data[LEVELS]["TOM"]["level"] == pytest.approx(0.03)
    assert repo.data[LEVELS]["TOM"]["on_lock"] is None


# ───────────── 5. R17-SLV-LOCK-REFUSAL-RISK-REDUCING — the refused-lock detail ─────────────


def _refused_detail(running: float) -> str:
    return (
        "sleeve lock refused: the drawdown-throttle state could not be read, so "
        "whether a tier limits this strategy, and which sleeve an unlock should "
        f"restore, is unknown. The lock was not applied and TOM stays at "
        f"{running:.4f}; try again. To cut this strategy's risk now, disable it "
        "or pause trading."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("held", [None, 0.04], ids=["first_lock", "relock"])
async def test_a_lock_refused_over_an_unreadable_throttle_state_says_how_to_cut_risk_now(held):
    """review 18 (R17-SLV-LOCK-REFUSAL-RISK-REDUCING) — every read of the
    throttle state fails; a lock at 0.03 (below TOM's running 0.04) is
    refused with HTTP 503 whose detail now ends "try again. To cut this
    strategy's risk now, disable it or pause trading.", like the pre-lock
    store refusal next to it. Nothing is written and TOM stays at 0.04.
    Round 17's detail ended "try again." and named no way to cut the risk
    while the lock is refused."""
    data: dict[str, Any] = {} if held is None else {LOCKS: {"TOM": held}, PK: {"TOM": 0.06}}
    repo = _CopyRepo(data)
    repo.fail_keys = {THROTTLE}
    tom, req = _tom_req(0.04, repo, "PAPER", lock=held)

    with pytest.raises(HTTPException) as exc:
        await _lock(req, 0.03)

    assert exc.value.status_code == 503
    assert exc.value.detail == _refused_detail(0.04)
    assert exc.value.detail.endswith(
        "try again. To cut this strategy's risk now, disable it or pause trading."
    )
    assert tom.sleeve_pct == pytest.approx(0.04)
    assert repo.sets == {}


# ───────────── 6. THR-R17-4 — a DEMO launch keeps another mode's kill ─────────────


_PAPER_THROTTLE_KILL = {
    "killed": True, "mode": "PAPER", "reason": "drawdown_kill: 0.550",
    "engaged_by": "throttle", "ts": "2026-09-21T14:00:00+00:00",
}

_KEPT_KILLS: dict[str, dict[str, Any]] = {
    "paper_throttle_kill": _PAPER_THROTTLE_KILL,
    "paper_operator_kill": {
        "killed": True, "mode": "PAPER", "reason": "manual", "engaged_by": "operator",
    },
    "paper_stamp_lowercase": {"killed": True, "mode": "paper", "reason": "drawdown_kill: 0.6"},
}


@pytest.mark.parametrize("case", list(_KEPT_KILLS))
def test_a_demo_boot_keeps_a_paper_stamped_kill(case):
    """review 18 (THR-R17-4) — at a DEMO boot `_auto_kill_clear_decision`
    no longer clears a kill stamped PAPER (a throttle kill, an operator
    kill, a lower-case stamp): (False, the DEMO label). Round 17 cleared any
    non-LIVE kill in DEMO while the sweep kept PAPER's drawdown tier."""
    clear, label = _auto_kill_clear_decision("DEMO", copy.deepcopy(_KEPT_KILLS[case]))

    assert clear is False
    assert label == DEMO_SWEPT


@pytest.mark.parametrize(
    ("row", "clear"),
    [
        ({"killed": True, "mode": "LIVE", "reason": "drawdown_kill: 0.5"}, False),
        ({"killed": True, "mode": "DEMO", "reason": "drawdown_kill: 0.5"}, True),
        ({"killed": True, "mode": "demo", "engaged_by": "operator", "reason": "manual"}, True),
        ({"killed": True, "reason": "drawdown_kill: 0.5"}, True),
        ({"killed": True, "mode": "", "reason": "x"}, True),
        ({"killed": False, "mode": "DEMO"}, False),
    ],
    ids=["live_stamped", "demo_stamped", "demo_lowercase_manual", "unstamped", "empty_stamp",
         "not_killed"],
)
def test_a_demo_boot_keeps_a_live_kill_and_clears_its_own_or_an_unstamped_one_control(row, clear):
    """control — at a DEMO boot a LIVE-stamped kill is kept (review S04), a
    DEMO-stamped (any case, even an operator kill) or unstamped kill is
    cleared, and a row that is not killed is left, as in round 17."""
    got, label = _auto_kill_clear_decision("DEMO", copy.deepcopy(row))

    assert got is clear
    assert label == DEMO_SWEPT


def _kill_tier(stamp: str) -> dict[str, Any]:
    """A DRAWDOWN_KILL tier as the throttle persists it, stamped `stamp`."""
    return {
        "mode": stamp,
        "active_level": TKILL,
        "engaged_at": "2026-09-21T14:00:00+00:00",
        "pre_throttle_sleeves": {"STRAT_A": 0.10, "STRAT_B": 0.08},
        "consecutive_recovery_evals": 0,
        "current_dd_pct": 0.55,
        "peak_combined_pnl": 10_500.0,
    }


async def _demo_launch(
    monkeypatch, tmp_path, *, kill: dict[str, Any], tier: dict[str, Any],
) -> tuple[Any, Any, bool, list[Any]]:
    """Boot the real lifespan in DEMO (the soft_restart suite's harness)
    over a store holding `kill` as kill_paused and `tier` as the throttle
    state. Returns kill_paused and the throttle state after the boot, whether
    the DEMO engine's kill switch is engaged, and the payloads of the DEMO
    stuck-kill sweep's audit rows."""
    from app.db.repos.engine_state_repo import EngineStateRepo
    from app.db.session import Database

    from tests.integration.test_soft_restart_full_suite import _mk_app

    app = await _mk_app(tmp_path, monkeypatch, mode="DEMO")
    db = await Database.connect(f"sqlite+aiosqlite:///{tmp_path / 'app.db'}")
    try:
        repo = EngineStateRepo(db)
        await repo.set(KILL, copy.deepcopy(kill))
        await repo.set(THROTTLE, copy.deepcopy(tier))
    finally:
        await db.close()

    from app.lifespan import lifespan as lifespan_cm

    async with lifespan_cm(app):
        kill_after = await app.state.engine_state_repo.get(KILL)
        tier_after = await app.state.engine_state_repo.get(THROTTLE)
        killed = bool(getattr(app.state.kill_switch, "killed", False))
        rows = await app.state.audit_repo.recent(limit=500)
    swept = [(r.payload_json or {}).get("payload") for r in rows if r.action == DEMO_SWEPT]
    return kill_after, tier_after, killed, swept


@pytest.mark.timeout(300)
@pytest.mark.asyncio
async def test_a_demo_launch_keeps_a_paper_throttle_kill_with_its_kill_tier(monkeypatch, tmp_path):
    """review 18 (THR-R17-4) — PAPER's throttle engaged DRAWDOWN_KILL (a
    PAPER-stamped kill_paused row, engaged_by throttle, and a PAPER-stamped
    DRAWDOWN_KILL tier) and the app then launches in DEMO. The real
    lifespan's stuck-kill sweep now leaves both exactly as stored and audits
    nothing (the DEMO engine itself is not killed: the row is PAPER's), so
    back in PAPER the kill is still engaged with its tier. Round 17 cleared
    the PAPER kill (audited with cleared_keys ["kill_paused"]) and kept the
    tier, so PAPER's throttle then STAYed at the kill tier with no kill."""
    tier = _kill_tier("PAPER")

    kill_after, tier_after, killed, swept = await _demo_launch(
        monkeypatch, tmp_path, kill=_PAPER_THROTTLE_KILL, tier=tier,
    )

    assert kill_after == _PAPER_THROTTLE_KILL
    assert tier_after == tier
    assert killed is False
    assert swept == []


@pytest.mark.timeout(300)
@pytest.mark.asyncio
async def test_a_demo_launch_still_clears_a_demo_kill_and_its_tier_control(monkeypatch, tmp_path):
    """control — a DEMO-stamped throttle kill and DEMO DRAWDOWN_KILL tier
    are cleared at a DEMO launch, as before: kill_paused unkilled with the
    sweep's reason, the tier reset, one DEMO_STUCK_KILL_CLEARED_ON_BOOT audit
    naming both keys and the prior rows."""
    kill = {**_PAPER_THROTTLE_KILL, "mode": "DEMO"}
    tier = _kill_tier("DEMO")

    kill_after, tier_after, killed, swept = await _demo_launch(
        monkeypatch, tmp_path, kill=kill, tier=tier,
    )

    assert kill_after["killed"] is False
    assert kill_after["reason"] == DEMO_SWEPT
    assert kill_after["prior_reason"] == kill["reason"]
    assert tier_after["active_level"] is None
    assert tier_after["pre_throttle_sleeves"] == {}
    assert killed is False
    assert len(swept) == 1
    assert swept[0]["cleared_keys"] == [KILL, THROTTLE]
    assert swept[0]["kill_paused_prior"] == kill
    assert swept[0]["drawdown_throttle_state_prior"] == tier
