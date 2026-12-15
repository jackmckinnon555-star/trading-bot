"""P.101 review 13 — unlock over an unusable saved pre-lock sleeve is refused,
soft_restart keeps only retired reconcilers, and the new sleeve-hold notes.

1. Unlock of a registered, locked strategy whose saved pre-lock sleeve is not
   a usable number (NaN, negative, a bool, text, inf) is REFUSED: HTTP 409,
   the lock stays held (in the allocator and in the persisted locks), and the
   record is replaced with the sleeve the strategy runs at now, clamped to
   its design sleeve and lowered to the weekly reallocator's own cut when
   that cut is readable, usable and lower. The refusal is audited
   (SLEEVE_UNLOCK_REFUSED: reason, raw, repaired_to, record_saved); other
   strategies' raw unusable records are kept exactly. The next unlock is an
   ordinary restore of the repaired value (round 12 released the lock and
   restored nothing, so a retried unlock rebuilt the full design sleeve).
   Mid-throttle, that next unlock rewrites the throttle's recovery snapshot
   to the repaired value, so the recovery cannot raise the strategy above
   it. When the repaired record cannot be saved: HTTP 503, the lock is kept
   and nothing is written.
   Controls: an unregistered strategy's unusable record is simply dropped by
   the normal unlock, and another strategy's unusable record never refuses
   an unlock.
2. soft_restart records only the reconcilers it tears down (the others'
   second stop at shutdown did no useful work), the newest five, by
   identity. The loop is cut out of app/api/settings.py between `_SR_START`
   and `_SR_END` (both present before and after round 13) and run on its
   own; the real `_soft_restart_inner` is also run through its teardown and
   followed by the real lifespan shutdown block.
3. The relaunch rewire's audit notes for SLEEVE_LOCK_UNUSABLE_ON_REWIRE and
   SLEEVE_REALLOC_TARGET_UNUSABLE_ON_REWIRE say how the hold actually ends
   (the Strategy Lab slider saves a new lock; the next weekly reallocation
   re-derives or drops the cut, and a throttle recovery can change it).

Tests named `..._control` pass on the pre-round-13 code too; every other test
fails there and passes now.

P.101 review 14 — updated pins (each test says what changed):
- The repair source is the sleeve the strategy is LOCKED at when a lock is
  held (a usable value, at most 1.0), else the sleeve an ACTIVE drawdown-
  throttle tier will restore it to (its ENGAGE snapshot, when usable and at
  most 1.0), else the running sleeve; then no higher than the design sleeve
  or a usable, readable reallocator cut. Round 13 always used the running
  sleeve, which carries temporary cuts. SLEEVE_UNLOCK_REFUSED gains
  `repaired_from` ("lock" | "throttle" | "running") and `had_lock`.
- With no lock held the refusal no longer says a lock was not released: the
  409/503 detail begins "TOM holds no lock, and its saved pre-lock sleeve",
  and the 409 names the source and ends "Unlock again to return the
  strategy to that sleeve."
- The running-sleeve repair table now runs with NO lock held (the running
  sleeve is still the source then) and has a locked counterpart; the
  mid-throttle test covers the lock, the throttle snapshot and the running
  fallback; the 503 test runs locked and unlocked.
- Section 3's notes: a held lock also ends when the strategy is unlocked;
  the next weekly reallocation re-derives a held cut when it sizes the
  strategy, and one it no longer sizes stays at 0 until the next relaunch.
  The lock-note test also ends the hold both ways the note names (the
  slider's new lock, and an unlock) on the booted state.
Every updated test fails on the pre-round-14 code and passes now.

P.101 review 15 — updated pins (each test says what changed):
- The 409 detail (`_detail_409`, pinned whole by every refusal test of
  section 1) now says the repair is "capped at its design sleeve and, when
  it can be read, the weekly reallocator's cut" (round 14: "no higher than
  its design sleeve or the weekly reallocator's cut", which read as if an
  unreadable cut applied too) and ends "... that sleeve (while a drawdown-
  throttle tier is active, it returns to that sleeve when the tier
  recovers)." (mid-throttle the next unlock leaves the sleeve to the
  throttle, whose recovery restores the repair). No refusal behaviour
  changed; the 503 detail is unchanged.
- Section 3's notes: an unusable saved lock is held at 0 "until its sleeve
  is set again (the Strategy Lab slider saves a new lock); an unlock
  through the API can also end the hold, depending on the saved pre-lock
  sleeve" (the app has no unlock control, and an unlock over an unusable
  saved pre-lock sleeve is refused, which keeps the hold; the lock-note
  test now runs that case too); an unusable reallocator cut is held at 0
  "until a weekly reallocation that sizes it re-derives the cut (one the
  reallocator stops sizing returns to its design sleeve at the next
  relaunch, unless LIVE's long-only posture excluded it, which keeps the
  0); a drawdown-throttle recovery can also change it".
Every updated test fails on the pre-round-15 code and passes now.

P.101 review 16 — updated pin: round 16 rewords the unlock's three
throttle-branch notes, so the mid-throttle second unlock's note now says
the sleeve "is left where it is" (round 15: "left where the throttle set
it"). The behaviour that test pins is unchanged. It fails on the
pre-round-16 code and passes now.

P.101 review 17 — updated pin: after the mid-throttle second unlock rewrites
the tier's snapshot entry to the repair, it now cuts the running sleeve to
what the tier allows for that value when the strategy runs above it (never
a raise), with a note that names the new sleeve and `tier_recut_pct` in the
SLEEVE_UNLOCKED audit (THR-R16-2). A repair of 0.02 now leaves TOM at 0.01
and a repair of the running 0.03 at 0.015 (round 16: 0.03 in both); the
other cases stay at 0.03 with `tier_recut_pct` None. The re-cut cases fail
on the pre-round-17 code for that reason (the sleeve, the note), the others
on the audit, which had no `tier_recut_pct`; all pass now.
"""
from __future__ import annotations

import ast
import asyncio
import copy
import importlib
import math
import textwrap
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from app.api.strategies import SleeveLockIn, lock_sleeve, unlock_sleeve
from app.modules.strategies.sleeve_allocator import SleeveAllocator
from fastapi import HTTPException
from starlette.datastructures import State

from tests.unit.test_p501_review6_sleeves import (
    _Audit,
    _ReallocA,
    _ReallocB,
    _Repo,
    _request,
    _Tom,
)

LOCKS = "sleeve_operator_locks"
RK = "sleeve_realloc_applied"
PK = "sleeve_operator_prelock"
THROTTLE = "drawdown_throttle_state"
REFUSED = "SLEEVE_UNLOCK_REFUSED"
UNLOCKED = "SLEEVE_UNLOCKED"
LOCK_AUDIT = "SLEEVE_LOCK_UNUSABLE_ON_REWIRE"
TARGET_AUDIT = "SLEEVE_REALLOC_TARGET_UNUSABLE_ON_REWIRE"

_BAD_PRE = [math.nan, -0.5, True, "garbage", math.inf]
_OTHER_RAW = [math.nan, "garbage"]


def _ids(vals: list[Any]) -> list[str]:
    return [repr(v) for v in vals]


class _CopyRepo(_Repo):
    """engine_state double that reads and writes copies, like the real store
    (JSON in a row): changing a value read from it is not a save."""

    async def get(self, key: str, default: Any = None) -> Any:
        return copy.deepcopy(await super().get(key, default))

    async def set(self, key: str, value: Any) -> None:
        await super().set(key, copy.deepcopy(value))


def _same_raw(got: Any, want: Any) -> bool:
    """Exactly the value that was stored (NaN included), not a re-parse of it."""
    return type(got) is type(want) and repr(got) == repr(want)


def _locked_tom(
    prelock: dict[str, Any],
    *,
    running: float = 0.06,
    lock: float | None = 0.06,
    extra: dict[str, Any] | None = None,
):
    """TOM (design 0.08) registered and locked at `lock`, running at
    `running`, with the lock persisted and `prelock` as the saved pre-lock
    map (a damaged store: the app never saves such values itself).

    P.101 review 14 — `lock=None`: TOM holds no lock (none in the allocator,
    no saved lock set)."""
    tom = _Tom("TOM")
    tom.sleeve_pct = running
    data: dict[str, Any] = {PK: prelock}
    if lock is not None:
        data[LOCKS] = {"TOM": lock}
    data.update(extra or {})
    repo = _CopyRepo(data)
    req = _request(slots={"TOM": SimpleNamespace(strategy=tom)}, repo=repo)
    if lock is not None:
        req.app.state.sleeve_allocator.lock("TOM", lock)
    return tom, repo, req


async def _unlock(req, sid: str) -> dict[str, Any]:
    return await asyncio.wait_for(unlock_sleeve(sid, req), 5)


async def _refused(req, sid: str, status: int) -> HTTPException:
    with pytest.raises(HTTPException) as ei:
        await _unlock(req, sid)
    assert ei.value.status_code == status
    return ei.value


def _refusals(req) -> list[dict[str, Any]]:
    return [c for c in req.app.state.audit_logger.calls if c.get("action") == REFUSED]


def _assert_lock_held(req, repo, lock: float = 0.06) -> None:
    assert req.app.state.sleeve_allocator._operator_locks == {"TOM": pytest.approx(lock)}
    assert repo.data[LOCKS] == {"TOM": lock}
    assert repo.sets.get(LOCKS, 0) == 0  # the persisted locks were not rewritten


def _assert_no_lock_written(req, repo) -> None:
    """P.101 review 14 — TOM held no lock, and the refusal saved no lock set."""
    assert req.app.state.sleeve_allocator._operator_locks == {}
    assert LOCKS not in repo.data
    assert repo.sets.get(LOCKS, 0) == 0


# P.101 review 14 — what the 409 names as the repair's source.
_WHAT = {
    "lock": "the sleeve it is locked at",
    "throttle": "the sleeve the drawdown throttle will restore it to",
    "running": "the sleeve it runs at now",
}


def _detail_409(raw: str, repaired: float, source: str, *, locked: bool) -> str:
    """P.101 review 14 — the whole 409 detail, with and without a lock held.

    P.101 review 15 — in its new wording: "(capped at its design sleeve and,
    when it can be read, the weekly reallocator's cut)" (round 14: "(no
    higher than its design sleeve or the weekly reallocator's cut)"), and
    the closing sentence gains "(while a drawdown-throttle tier is active,
    it returns to that sleeve when the tier recovers)"."""
    if locked:
        return (
            f"The lock on TOM was not released: its saved pre-lock sleeve ({raw}) "
            f"is not a usable number, so it was replaced with {repaired:.4f}, "
            f"{_WHAT[source]} (capped at its design sleeve and, when it can be "
            "read, the weekly reallocator's cut). Unlock again to release the "
            "lock and return the strategy to that sleeve (while a drawdown-"
            "throttle tier is active, it returns to that sleeve when the tier "
            "recovers)."
        )
    return (
        f"TOM holds no lock, and its saved pre-lock sleeve ({raw}) is not a "
        f"usable number, so it was replaced with {repaired:.4f}, {_WHAT[source]} "
        "(capped at its design sleeve and, when it can be read, the weekly "
        "reallocator's cut). Unlock again to return the strategy to that sleeve "
        "(while a drawdown-throttle tier is active, it returns to that sleeve "
        "when the tier recovers)."
    )


# ───────────── 1. unlock over an unusable pre-lock record is refused ─────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("other_raw", _OTHER_RAW, ids=_ids(_OTHER_RAW))
@pytest.mark.parametrize("bad", _BAD_PRE, ids=_ids(_BAD_PRE))
async def test_unlock_over_an_unusable_prelock_is_refused_and_the_record_repaired(bad, other_raw):
    """review 13 — round 12 released the lock and restored nothing; a retried
    unlock (no record left) then rebuilt the design sleeve. Now: 409, the lock
    stays, TOM's record becomes the sleeve it runs at (0.06), the refusal is
    audited, and other strategies' records are kept exactly as they were.

    P.101 review 14 — updated: TOM is locked at 0.06, so the record becomes
    the sleeve it is LOCKED at (0.06, equal to the running sleeve here); the
    whole 409 detail is pinned (it names "the sleeve it is locked at", no
    higher than design or the reallocator's cut) and the audit row gains
    `repaired_from: "lock"` and `had_lock: True`.

    P.101 review 15 — updated: the whole 409 detail is pinned in its new
    wording (`_detail_409`: "capped at its design sleeve and, when it can be
    read, the weekly reallocator's cut", ending with the throttle-recovery
    sentence); round 14's "no higher than" wording is asserted absent. The
    refusal is otherwise unchanged."""
    tom, repo, req = _locked_tom({"TOM": bad, "OTHER": other_raw, "THIRD": 0.05})

    exc = await _refused(req, "TOM", 409)
    assert exc.detail == _detail_409(repr(bad)[:40], 0.06, "lock", locked=True)
    assert "no higher than" not in exc.detail

    _assert_lock_held(req, repo)
    assert tom.sleeve_pct == pytest.approx(0.06)  # nothing restored or changed

    saved = repo.data[PK]
    assert set(saved) == {"TOM", "OTHER", "THIRD"}
    assert type(saved["TOM"]) is float
    assert saved["TOM"] == pytest.approx(0.06)
    assert _same_raw(saved["OTHER"], other_raw)
    assert saved["THIRD"] == pytest.approx(0.05)
    assert repo.sets == {PK: 1}  # the one save: the repaired record

    rows = _refusals(req)
    assert len(rows) == 1
    assert rows[0]["user"] == "operator"
    assert rows[0]["payload"] == {
        "strategy_id": "TOM",
        "reason": "prelock_unusable",
        "raw": repr(bad)[:40],
        "repaired_to": pytest.approx(0.06),
        "repaired_from": "lock",
        "had_lock": True,
        "record_saved": True,
    }
    assert req.app.state.audit_logger.payloads(UNLOCKED) == []


# (running sleeve, the reallocator's saved cut map or a store-failure marker,
#  other saved engine state, repaired). P.101 review 14 — run with NO lock held.
_REPAIR_CASES = {
    "running": (0.06, None, None, 0.06),
    "realloc_cut_lower": (0.06, {"targets": {"TOM": 0.02}}, None, 0.02),
    "realloc_cut_higher": (0.06, {"targets": {"TOM": 0.07}}, None, 0.06),
    "realloc_cut_other_strategy": (0.06, {"targets": {"OTHER": 0.01}}, None, 0.06),
    "realloc_cut_unusable": (0.06, {"targets": {"TOM": math.nan}}, None, 0.06),
    "realloc_store_unreadable": (0.06, "FAIL", None, 0.06),
    "running_above_design": (0.12, None, None, 0.08),
    "running_not_finite": (math.nan, None, None, 0.0),
    # An inactive throttle's snapshot is not a source (P.101 review 14).
    "inactive_throttle_snapshot_ignored": (
        0.06, None,
        {THROTTLE: {"active_level": None, "pre_throttle_sleeves": {"TOM": 0.02}}},
        0.06,
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_REPAIR_CASES))
async def test_with_no_lock_held_the_repair_is_the_lowest_of_running_design_and_a_usable_realloc_cut(
    case,
):
    """review 13 — the repaired record is min(running sleeve, design), lowered
    to the weekly reallocator's own cut only when that cut is readable, usable
    and lower (e.g. a lock at 0.06 over a cut at 0.02 is repaired to 0.02); a
    running sleeve that is not a finite number repairs to 0. The next unlock
    restores exactly that value.

    P.101 review 14 — updated (was `test_the_repair_is_the_lowest_of_running_
    design_and_a_usable_realloc_cut`, run with a 0.06 lock held): with a lock
    held the source is now the lock, so this table, which pins the RUNNING
    sleeve as the source, runs with NO lock held and no active throttle —
    the running sleeve is still the source then. The whole 409 detail is
    pinned: it begins "TOM holds no lock, and its saved pre-lock sleeve"
    (round 13 said "The lock on TOM was not released" though none was
    held), names "the sleeve it runs at now" and ends "Unlock again to
    return the strategy to that sleeve."; SLEEVE_UNLOCK_REFUSED records
    `repaired_from: "running"`, `had_lock: False`. No lock set is saved by
    the refusal. A saved throttle state whose tier is not active is not a
    source (its 0.02 snapshot is ignored). The locked counterpart is the
    next test.

    P.101 review 15 — updated: the whole 409 detail is pinned in its new
    wording (`_detail_409`): the repair is "capped at its design sleeve
    and, when it can be read, the weekly reallocator's cut" — the
    `realloc_store_unreadable` and `realloc_cut_unusable` cases are the
    ones the cut does not apply to — and it ends "Unlock again to return
    the strategy to that sleeve (while a drawdown-throttle tier is active,
    it returns to that sleeve when the tier recovers)." The repair itself
    is unchanged."""
    running, realloc, other_state, want = _REPAIR_CASES[case]
    extra: dict[str, Any] = copy.deepcopy(other_state or {})
    if isinstance(realloc, dict):
        extra[RK] = copy.deepcopy(realloc)
    tom, repo, req = _locked_tom(
        {"TOM": "garbage"}, running=running, lock=None, extra=extra,
    )
    if realloc == "FAIL":
        repo.fail_keys = {RK}

    exc = await _refused(req, "TOM", 409)
    assert exc.detail == _detail_409("'garbage'", want, "running", locked=False)
    _assert_no_lock_written(req, repo)
    assert repo.data[PK] == {"TOM": pytest.approx(want)}
    assert [r["payload"] for r in _refusals(req)] == [{
        "strategy_id": "TOM",
        "reason": "prelock_unusable",
        "raw": "'garbage'",
        "repaired_to": pytest.approx(want),
        "repaired_from": "running",
        "had_lock": False,
        "record_saved": True,
    }]
    if isinstance(realloc, dict):
        assert repr(repo.data[RK]) == repr(realloc)  # the saved cut is untouched
    assert RK not in repo.sets
    assert THROTTLE not in repo.sets

    out = await _unlock(req, "TOM")
    assert out["restored"] is True
    assert out["prelock_synthesized"] is None
    assert tom.sleeve_pct == pytest.approx(want)
    assert req.app.state.sleeve_allocator._operator_locks == {}
    assert repo.data[LOCKS] == {}
    assert repo.data[PK] == {}


# P.101 review 14 — (lock, running sleeve, the reallocator's saved cut map or a
# store-failure marker, repaired). The running sleeve (0.03: a temporary cut
# below the lock) is never the source while a usable lock is held; each
# repaired value differs from round 13's min(running, design, cut).
_LOCKED_REPAIR_CASES = {
    "lock": (0.06, 0.03, None, 0.06),
    "realloc_cut_lower": (0.06, 0.03, {"targets": {"TOM": 0.04}}, 0.04),
    "realloc_cut_higher": (0.06, 0.03, {"targets": {"TOM": 0.07}}, 0.06),
    "realloc_cut_other_strategy": (0.06, 0.03, {"targets": {"OTHER": 0.01}}, 0.06),
    "realloc_cut_unusable": (0.06, 0.03, {"targets": {"TOM": math.nan}}, 0.06),
    "realloc_store_unreadable": (0.06, 0.03, "FAIL", 0.06),
    "lock_above_design": (0.12, 0.03, None, 0.08),
    "lock_below_running": (0.02, 0.06, None, 0.02),
    "lock_zero": (0.0, 0.03, None, 0.0),
    "running_not_finite": (0.06, math.nan, None, 0.06),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_LOCKED_REPAIR_CASES))
async def test_with_a_lock_held_the_repair_is_the_lowest_of_the_lock_design_and_a_usable_realloc_cut(
    case,
):
    """P.101 review 14 — the locked counterpart of the table above (new).
    Round 13 repaired from the running sleeve, which carries temporary cuts
    (a correlation cut that sat on the lock was applied again by the next
    unlock). Now, with a lock held, the record is repaired to
    min(the lock, design 0.08), lowered to the reallocator's own cut only
    when that cut is readable, usable and lower: 0.06 whatever the running
    sleeve (0.03, or not a finite number), 0.04 under a 0.04 cut, 0.08 for a
    0.12 lock, 0.02 for a 0.02 lock under a 0.06 running sleeve, and 0.0 for
    a 0.0 lock (a real value, not "no lock"). The 409 names "the sleeve it is
    locked at", the audit row records `repaired_from: "lock"` and
    `had_lock: True`, the lock and the running sleeve are left as they
    were, and the next unlock releases the lock and restores exactly the
    repaired value.

    P.101 review 15 — updated: the whole 409 detail is pinned in its new
    wording (`_detail_409`: "capped at its design sleeve and, when it can be
    read, the weekly reallocator's cut", ending with the throttle-recovery
    sentence). The repair itself is unchanged."""
    lock, running, realloc, want = _LOCKED_REPAIR_CASES[case]
    extra: dict[str, Any] = {}
    if isinstance(realloc, dict):
        extra[RK] = copy.deepcopy(realloc)
    tom, repo, req = _locked_tom(
        {"TOM": "garbage"}, running=running, lock=lock, extra=extra,
    )
    if realloc == "FAIL":
        repo.fail_keys = {RK}

    exc = await _refused(req, "TOM", 409)
    assert exc.detail == _detail_409("'garbage'", want, "lock", locked=True)
    _assert_lock_held(req, repo, lock)
    assert repr(tom.sleeve_pct) == repr(running)  # nothing restored or changed
    assert repo.data[PK] == {"TOM": pytest.approx(want)}
    assert type(repo.data[PK]["TOM"]) is float
    assert [r["payload"] for r in _refusals(req)] == [{
        "strategy_id": "TOM",
        "reason": "prelock_unusable",
        "raw": "'garbage'",
        "repaired_to": pytest.approx(want),
        "repaired_from": "lock",
        "had_lock": True,
        "record_saved": True,
    }]
    if isinstance(realloc, dict):
        assert repr(repo.data[RK]) == repr(realloc)  # the saved cut is untouched
    assert RK not in repo.sets
    assert repo.sets == {PK: 1}

    out = await _unlock(req, "TOM")
    assert out["restored"] is True
    assert out["prelock_synthesized"] is None
    assert tom.sleeve_pct == pytest.approx(want)
    assert req.app.state.sleeve_allocator._operator_locks == {}
    assert repo.data[LOCKS] == {}
    assert repo.data[PK] == {}
    unlocked = req.app.state.audit_logger.payloads(UNLOCKED)
    assert len(unlocked) == 1
    assert unlocked[0]["pre_lock_pct"] == pytest.approx(want)


@pytest.mark.asyncio
@pytest.mark.parametrize("throttled", [False, True], ids=["no_throttle", "active_throttle"])
@pytest.mark.parametrize("held", [1.5, math.nan], ids=["above_one", "nan"])
async def test_a_held_lock_value_that_is_not_usable_is_not_the_repair_source(held, throttled):
    """P.101 review 14 — (new) only a usable lock value, at most 1.0, is the
    source. A held value above 1.0 or NaN (the allocator refuses both, so it
    is put in place directly) falls through to an active throttle's
    snapshot for TOM (0.05), else the running sleeve (0.03): the 409 keeps
    the "The lock on TOM was not released" lead (a lock IS held) and names
    that source; the audit row says `had_lock: True` with
    `repaired_from` "throttle" / "running". Nothing else changes.

    P.101 review 15 — updated: the whole 409 detail is pinned in its new
    wording (`_detail_409`: "capped at its design sleeve and, when it can be
    read, the weekly reallocator's cut", ending with the throttle-recovery
    sentence). The throttle state here is stamped PAPER and the request
    configures no mode, so round 15's scoping of the throttle read to the
    running mode reads it as before. The repair itself is unchanged."""
    extra: dict[str, Any] = {}
    if throttled:
        extra[THROTTLE] = {
            "mode": "PAPER",
            "active_level": "DRAWDOWN_THROTTLE_50PCT",
            "pre_throttle_sleeves": {"TOM": 0.05, "OTHER": 0.05},
        }
    tom, repo, req = _locked_tom({"TOM": "garbage"}, running=0.03, lock=0.06, extra=extra)
    req.app.state.sleeve_allocator._operator_locks["TOM"] = held
    want, source = (0.05, "throttle") if throttled else (0.03, "running")

    exc = await _refused(req, "TOM", 409)
    assert exc.detail == _detail_409("'garbage'", want, source, locked=True)
    assert repr(req.app.state.sleeve_allocator._operator_locks) == repr({"TOM": held})
    assert repo.data[LOCKS] == {"TOM": 0.06}
    assert repo.sets == {PK: 1}
    assert tom.sleeve_pct == pytest.approx(0.03)
    assert repo.data[PK] == {"TOM": pytest.approx(want)}
    assert [r["payload"] for r in _refusals(req)] == [{
        "strategy_id": "TOM",
        "reason": "prelock_unusable",
        "raw": "'garbage'",
        "repaired_to": pytest.approx(want),
        "repaired_from": source,
        "had_lock": True,
        "record_saved": True,
    }]


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", _BAD_PRE, ids=_ids(_BAD_PRE))
async def test_the_second_unlock_restores_the_repaired_sleeve_and_not_the_design_sleeve(bad):
    """review 13 — lock at 0.06 over a reallocator cut of 0.02: the refusal
    repairs the record to 0.02 and the second unlock restores it as an
    ordinary pre-lock restore (restored, nothing synthesized). Round 12's
    first unlock released the lock at 0.06 with no restore, and the design
    sleeve (0.08) was rebuilt when no cut was saved."""
    tom, repo, req = _locked_tom(
        {"TOM": bad, "OTHER": "garbage"},
        running=0.06,
        extra={RK: {"targets": {"TOM": 0.02}}},
    )
    await _refused(req, "TOM", 409)
    _assert_lock_held(req, repo)
    assert tom.sleeve_pct == pytest.approx(0.06)

    out = await _unlock(req, "TOM")
    assert out["ok"] is True
    assert out["restored"] is True
    assert out["prelock_synthesized"] is None
    assert tom.sleeve_pct == pytest.approx(0.02)
    assert tom.sleeve_pct != pytest.approx(0.08)
    assert "TOM" not in req.app.state.sleeve_allocator._operator_locks
    assert repo.data[LOCKS] == {}

    saved = repo.data[PK]
    assert set(saved) == {"OTHER"}  # the restored record is consumed
    assert _same_raw(saved["OTHER"], "garbage")

    unlocked = req.app.state.audit_logger.payloads(UNLOCKED)
    assert len(unlocked) == 1
    assert unlocked[0]["restored"] is True
    assert unlocked[0]["pre_lock_pct"] == pytest.approx(0.02)
    assert unlocked[0]["prelock_synthesized"] is None
    assert len(_refusals(req)) == 1


@pytest.mark.asyncio
async def test_without_a_realloc_cut_the_second_unlock_keeps_the_running_sleeve_not_design():
    """review 13 — no saved cut: round 12's retried unlock found no record and
    rebuilt the design sleeve (0.04 -> 0.08). Now the repaired record (0.04)
    is restored."""
    tom, repo, req = _locked_tom({"TOM": math.nan}, running=0.04, lock=0.04)
    await _refused(req, "TOM", 409)
    out = await _unlock(req, "TOM")
    assert out["restored"] is True
    assert out["prelock_synthesized"] is None
    assert tom.sleeve_pct == pytest.approx(0.04)
    assert repo.data[PK] == {}
    # A third unlock (no lock, no record) is not a refusal.
    await _unlock(req, "TOM")
    assert len(_refusals(req)) == 1


def _active_throttle(tom_snapshot: Any) -> dict[str, Any]:
    """An ACTIVE drawdown-throttle tier whose ENGAGE snapshot holds
    `tom_snapshot` for TOM (P.101 review 14: per case)."""
    return {
        "mode": "PAPER",
        "active_level": "DRAWDOWN_THROTTLE_50PCT",
        "pre_throttle_sleeves": {"TOM": tom_snapshot, "OTHER": 0.05},
    }


# P.101 review 14 — (bad pre-lock record, lock held or None, TOM's throttle
# snapshot, the reallocator's saved cut map, repaired, repaired_from). TOM
# runs at 0.03 (the throttle's cut) in every case.
_MID_THROTTLE_CASES = {
    # A lock is held (the throttle halved the 0.06 lock; its snapshot holds it).
    "locked_nan": (math.nan, 0.06, 0.06, None, 0.06, "lock"),
    "locked_garbage": ("garbage", 0.06, 0.06, None, 0.06, "lock"),
    "locked_neg_with_lower_realloc_cut": (
        -0.5, 0.06, 0.06, {"targets": {"TOM": 0.02}}, 0.02, "lock",
    ),
    "locked_over_a_different_snapshot": (math.nan, 0.06, 0.05, None, 0.06, "lock"),
    # No lock held: the active tier's snapshot for TOM is the source.
    "unlocked_snapshot": (math.nan, None, 0.06, None, 0.06, "throttle"),
    "unlocked_snapshot_with_lower_realloc_cut": (
        -0.5, None, 0.06, {"targets": {"TOM": 0.02}}, 0.02, "throttle",
    ),
    "unlocked_snapshot_above_design": ("garbage", None, 0.12, None, 0.08, "throttle"),
    # No lock and no usable snapshot value for TOM: the running sleeve.
    "unlocked_snapshot_unusable": ("garbage", None, math.nan, None, 0.03, "running"),
    "unlocked_snapshot_above_one": (math.nan, None, 1.5, None, 0.03, "running"),
}

# P.101 review 17 — the sleeve TOM runs at after the second unlock: what the
# 50PCT tier allows for the value that unlock wrote into its snapshot (the
# repair x 0.5) when that is below the throttled 0.03, else 0.03 (the re-cut
# never raises a sleeve).
_MID_THROTTLE_RUNS_AFTER = {
    "locked_nan": 0.03,
    "locked_garbage": 0.03,
    "locked_neg_with_lower_realloc_cut": 0.01,
    "locked_over_a_different_snapshot": 0.03,
    "unlocked_snapshot": 0.03,
    "unlocked_snapshot_with_lower_realloc_cut": 0.01,
    "unlocked_snapshot_above_design": 0.03,
    "unlocked_snapshot_unusable": 0.015,
    "unlocked_snapshot_above_one": 0.015,
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_MID_THROTTLE_CASES))
async def test_mid_throttle_the_second_unlock_rewrites_the_recovery_snapshot_to_the_repair(
    case,
):
    """review 13 — the throttle halved TOM's 0.06 lock to 0.03 and its
    snapshot holds the lock (0.06). The refusal repairs the record and
    leaves the snapshot; the second unlock rewrites TOM's snapshot entry to
    the repaired value, so the recovery restores exactly that. Round 12
    released the lock with the snapshot untouched.

    P.101 review 14 — updated: round 13 repaired to the RUNNING 0.03 (or a
    lower reallocator cut), so the throttle's own temporary cut became the
    value its recovery restored. Now the repair is the sleeve TOM is LOCKED
    at when a lock is held (0.06, also over a snapshot of 0.05: the lock
    comes first), else the sleeve the ACTIVE tier will restore it to (its
    snapshot for TOM: 0.06, clamped to design 0.08 for a 0.12 snapshot),
    else the running 0.03 (a snapshot value that is NaN or above 1.0 is not
    a source); always lowered to a readable, lower reallocator cut (0.02).
    The whole 409 detail is pinned (its lead depends on whether a lock is
    held; it names the source), the audit row records `repaired_from` and
    `had_lock`, and nothing else is written by the refusal (the snapshot
    included). The second unlock leaves TOM at 0.03, rewrites its snapshot
    entry to the repaired value (OTHER's kept), consumes the record, and
    audits SLEEVE_UNLOCKED with that value as `pre_lock_pct`.

    P.101 review 15 — updated: the whole 409 detail is pinned in its new
    wording (`_detail_409`). Its new closing words, "(while a drawdown-
    throttle tier is active, it returns to that sleeve when the tier
    recovers)", are what this test shows: mid-throttle the second unlock
    does not restore the repair (TOM stays at the throttle's 0.03); it
    writes it into the tier's recovery snapshot. Round 14's detail said
    only "Unlock again to ... return the strategy to that sleeve." The
    throttle state is stamped PAPER and the request configures no mode, so
    round 15's scoping of the throttle reads to the running mode reads it
    as before. The behaviour is unchanged.

    P.101 review 16 — updated: the second unlock's note says the sleeve "is
    left where it is" (round 15: "is left where the throttle set it"),
    pinned whole; the old wording is asserted absent. The behaviour is
    unchanged (TOM's snapshot entry exists, so nothing is added to it).

    P.101 review 17 — updated: after the second unlock rewrites TOM's
    snapshot entry to the repair, it re-reads the tier and cuts the running
    sleeve to what the tier allows for that value (the repair x 0.5) when
    the strategy runs above it (THR-R16-2); it never raises it
    (`_MID_THROTTLE_RUNS_AFTER`). Where the repair is 0.02 (a lower
    reallocator cut) TOM now runs at 0.01, and where it is the running 0.03
    (no usable snapshot value) at 0.015; the note then says "the strategy
    now runs at X, what the tier allows for its pre-lock value" and the
    SLEEVE_UNLOCKED audit records `tier_recut_pct` X. Round 16 left TOM at
    the released lock's tier cut 0.03 (above the reallocator cut under it)
    until the tier moved or a relaunch. Where the repair's cap is not below
    0.03 (0.06 x 0.5, or design 0.08 x 0.5 = 0.04) TOM stays at 0.03, the
    note is unchanged and `tier_recut_pct` is None. The snapshot, the saved
    records and the one throttle-state write are unchanged (the re-cut
    writes no state); the response's and the audit's `current_pct` are the
    sleeve after the re-cut."""
    bad, lock, tom_snap, realloc, want, source = _MID_THROTTLE_CASES[case]
    runs_after = _MID_THROTTLE_RUNS_AFTER[case]
    assert runs_after == pytest.approx(min(0.03, want * 0.5))
    recut = runs_after if runs_after < 0.03 - 1e-9 else None
    throttle = _active_throttle(tom_snap)
    extra: dict[str, Any] = {THROTTLE: copy.deepcopy(throttle)}
    if realloc is not None:
        extra[RK] = copy.deepcopy(realloc)
    tom, repo, req = _locked_tom({"TOM": bad}, running=0.03, lock=lock, extra=extra)

    exc = await _refused(req, "TOM", 409)
    assert exc.detail == _detail_409(
        repr(bad)[:40], want, source, locked=lock is not None,
    )
    if lock is not None:
        _assert_lock_held(req, repo, lock)
    else:
        _assert_no_lock_written(req, repo)
    assert tom.sleeve_pct == pytest.approx(0.03)
    assert repo.data[PK] == {"TOM": pytest.approx(want)}
    assert type(repo.data[PK]["TOM"]) is float
    assert repr(repo.data[THROTTLE]) == repr(throttle)  # the snapshot is left as it was
    assert repo.sets == {PK: 1}
    assert [r["payload"] for r in _refusals(req)] == [{
        "strategy_id": "TOM",
        "reason": "prelock_unusable",
        "raw": repr(bad)[:40],
        "repaired_to": pytest.approx(want),
        "repaired_from": source,
        "had_lock": lock is not None,
        "record_saved": True,
    }]
    assert req.app.state.audit_logger.payloads(UNLOCKED) == []

    out = await _unlock(req, "TOM")
    assert out["restored"] is False  # the throttle governs the running sleeve
    assert out["snapshot_rewritten"] is True
    if recut is None:
        assert out["note"] == (
            "lock released; a drawdown-throttle tier is active, so the sleeve is "
            "left where it is — its RECOVERY snapshot now carries the pre-lock "
            "value and restores it when the drawdown clears."
        )
    else:
        assert out["note"] == (
            "lock released; a drawdown-throttle tier is active, so the strategy "
            f"now runs at {recut:.4f}, what the tier allows for its pre-lock "
            "value — its RECOVERY snapshot now carries the pre-lock value and "
            "restores it when the drawdown clears."
        )
    assert "where the throttle set it" not in out["note"]  # round 15's wording
    assert tom.sleeve_pct == pytest.approx(runs_after)
    assert out["current_pct"] == pytest.approx(runs_after)
    snap = repo.data[THROTTLE]["pre_throttle_sleeves"]
    assert snap == {"TOM": pytest.approx(want), "OTHER": pytest.approx(0.05)}
    assert type(snap["TOM"]) is float
    assert repo.data[THROTTLE]["active_level"] == "DRAWDOWN_THROTTLE_50PCT"
    assert repo.sets[THROTTLE] == 1
    assert repo.data[PK] == {}  # carried by the snapshot now
    assert repo.data[LOCKS] == {}
    assert "TOM" not in req.app.state.sleeve_allocator._operator_locks
    unlocked = req.app.state.audit_logger.payloads(UNLOCKED)
    assert len(unlocked) == 1
    assert unlocked[0]["had_lock"] is (lock is not None)  # the refusal kept any lock
    assert unlocked[0]["pre_lock_pct"] == pytest.approx(want)
    assert unlocked[0]["snapshot_rewritten"] is True
    assert unlocked[0]["current_pct"] == pytest.approx(runs_after)
    assert unlocked[0]["tier_recut_pct"] == (None if recut is None else pytest.approx(recut))
    assert unlocked[0]["throttle_state_unreadable"] is False
    assert len(_refusals(req)) == 1


def _detail_503(*, locked: bool) -> str:
    """P.101 review 14 — the whole 503 detail, with and without a lock held."""
    lead = (
        "The lock on TOM was not released: its" if locked else "TOM holds no lock, and its"
    )
    return (
        f"{lead} saved pre-lock sleeve is not a usable number and could not be "
        "replaced. Try again."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("locked", [True, False], ids=["locked", "no_lock"])
@pytest.mark.parametrize("bad", _BAD_PRE, ids=_ids(_BAD_PRE))
async def test_a_repair_that_cannot_be_saved_refuses_with_503_and_writes_nothing(bad, locked):
    """review 13 — the repaired record could not be saved: 503, the lock is
    kept, the sleeve and every saved value are unchanged (the only write was
    the refused one), and the refusal is audited with record_saved False and
    no repaired value. Once the store takes writes again, the retry is the
    ordinary 409 refusal that saves the repair.

    P.101 review 14 — updated: run with TOM locked at 0.06 and with no lock
    held, both running at 0.03 (was: locked at 0.06, running at 0.06, so
    the retry could not tell the lock from the running sleeve). The whole
    503 detail is pinned: locked, it still begins "The lock on TOM was not
    released"; with no lock held it begins "TOM holds no lock, and its
    saved pre-lock sleeve" (round 13 said a lock was not released). The
    audit row gains `repaired_from` ("lock" / "running") and `had_lock`.
    The retry's 409 repairs to the lock (0.06) when one is held, else the
    running 0.03 (round 13: 0.03 in both), and says so.

    P.101 review 15 — updated: the retry's whole 409 detail is pinned in
    its new wording (`_detail_409`: "capped at its design sleeve and, when
    it can be read, the weekly reallocator's cut", ending with the
    throttle-recovery sentence). The 503 detail and everything else are
    unchanged."""
    lock = 0.06 if locked else None
    want, source = (0.06, "lock") if locked else (0.03, "running")
    tom, repo, req = _locked_tom(
        {"TOM": bad, "OTHER": "garbage", "THIRD": 0.05}, running=0.03, lock=lock,
    )
    repo.set_fail_keys = {PK}

    exc = await _refused(req, "TOM", 503)
    assert exc.detail == _detail_503(locked=locked)
    if locked:
        _assert_lock_held(req, repo)
    else:
        _assert_no_lock_written(req, repo)
    assert tom.sleeve_pct == pytest.approx(0.03)
    assert repo.sets == {PK: 1}  # attempted once, refused by the store
    saved = repo.data[PK]
    assert set(saved) == {"TOM", "OTHER", "THIRD"}
    assert _same_raw(saved["TOM"], bad)
    assert _same_raw(saved["OTHER"], "garbage")
    assert _same_raw(saved["THIRD"], 0.05)

    rows = _refusals(req)
    assert [r["payload"] for r in rows] == [{
        "strategy_id": "TOM",
        "reason": "prelock_unusable",
        "raw": repr(bad)[:40],
        "repaired_to": None,
        "repaired_from": source,
        "had_lock": locked,
        "record_saved": False,
    }]
    assert req.app.state.audit_logger.payloads(UNLOCKED) == []

    repo.set_fail_keys = set()
    exc = await _refused(req, "TOM", 409)
    assert exc.detail == _detail_409(repr(bad)[:40], want, source, locked=locked)
    if locked:
        _assert_lock_held(req, repo)
    else:
        _assert_no_lock_written(req, repo)
    assert tom.sleeve_pct == pytest.approx(0.03)
    assert repo.data[PK]["TOM"] == pytest.approx(want)
    assert _same_raw(repo.data[PK]["OTHER"], "garbage")
    assert _same_raw(repo.data[PK]["THIRD"], 0.05)
    assert [r["payload"]["record_saved"] for r in _refusals(req)] == [False, True]
    assert _refusals(req)[1]["payload"]["repaired_to"] == pytest.approx(want)
    assert _refusals(req)[1]["payload"]["repaired_from"] == source


@pytest.mark.asyncio
@pytest.mark.parametrize("other_raw", _OTHER_RAW, ids=_ids(_OTHER_RAW))
@pytest.mark.parametrize("bad", _BAD_PRE, ids=_ids(_BAD_PRE))
async def test_an_unregistered_strategys_unusable_record_is_dropped_by_a_normal_unlock_control(
    bad, other_raw,
):
    """control — a strategy that is not registered in the running engine is not
    refused: the lock is released and only its own unusable record is dropped;
    the other records are kept exactly."""
    repo = _CopyRepo({
        PK: {"GHOST": bad, "OTHER": other_raw, "THIRD": 0.05},
        LOCKS: {"GHOST": 0.02},
    })
    req = _request(slots={}, repo=repo)
    req.app.state.sleeve_allocator.lock("GHOST", 0.02)

    out = await _unlock(req, "GHOST")
    assert out["ok"] is True
    assert out["applied_to_slot"] is False
    assert out["restored"] is False
    assert "GHOST" not in req.app.state.sleeve_allocator._operator_locks
    assert repo.data[LOCKS] == {}
    saved = repo.data[PK]
    assert set(saved) == {"OTHER", "THIRD"}
    assert _same_raw(saved["OTHER"], other_raw)
    assert saved["THIRD"] == pytest.approx(0.05)
    assert _refusals(req) == []
    assert len(req.app.state.audit_logger.payloads(UNLOCKED)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("other_raw", _OTHER_RAW, ids=_ids(_OTHER_RAW))
async def test_another_strategys_unusable_record_does_not_refuse_the_unlock_control(other_raw):
    """control — TOM's own record is usable (0.04): the unlock restores it; the
    other strategy's unusable record is kept exactly and nothing is refused."""
    tom, repo, req = _locked_tom({"TOM": 0.04, "OTHER": other_raw}, running=0.02, lock=0.02)
    out = await _unlock(req, "TOM")
    assert out["restored"] is True
    assert tom.sleeve_pct == pytest.approx(0.04)
    assert "TOM" not in req.app.state.sleeve_allocator._operator_locks
    assert repo.data[LOCKS] == {}
    saved = repo.data[PK]
    assert set(saved) == {"OTHER"}
    assert _same_raw(saved["OTHER"], other_raw)
    assert _refusals(req) == []


# ───────────── 2. soft_restart keeps only retired reconcilers, the newest five ─────────────

_NAMES = ("orchestrator", "reconciler", "market_data")
# app/api/settings.py (_soft_restart_inner) — the record of retired objects.
# Both markers hold before and after round 13 (the loop's tuple changed).
_SR_START = "    for _n in ("
_SR_END = "    # Stop existing components (idempotent)."
# app/lifespan.py — the shutdown stops (unchanged in round 13).
_LS_START = "        for _name, _boot in ("
_LS_END = "        # Persist adaptive state on the way out"


def _extract(module_name: str, start: str, end: str) -> str:
    """The dedented source from the one line starting with `start` up to (not
    including) the next line starting with `end`, read from the module's own
    file. Move a marker with its block; never loosen it."""
    mod = importlib.import_module(module_name)
    path = Path(mod.__file__)
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    starts = [i for i, ln in enumerate(lines) if ln.startswith(start)]
    assert len(starts) == 1, (
        f"extraction start marker {start!r} matches {len(starts)} lines of "
        f"{path.name} (expected 1): update the marker together with the block"
    )
    s = starts[0]
    ends = [j for j in range(s + 1, len(lines)) if lines[j].startswith(end)]
    assert ends, (
        f"extraction end marker {end!r} not found after {start!r} in "
        f"{path.name}: update the marker together with the block"
    )
    block = textwrap.dedent("".join(lines[s : ends[0]]))
    ast.parse(block)
    return block


def _compile(module_name: str, block: str, signature: str, fn_name: str):
    mod = importlib.import_module(module_name)
    src = signature + "\n" + textwrap.indent(block, "    ")
    ns = dict(vars(mod))
    exec(compile(src, f"<{module_name} extract>", "exec"), ns)  # noqa: S102
    return ns[fn_name]


def _retire_fn():
    block = _extract("app.api.settings", _SR_START, _SR_END)
    body = ast.parse(block).body
    assert len(body) == 1, "the soft_restart markers no longer hold one statement"
    assert isinstance(body[0], ast.For), (
        "the block between the soft_restart markers is no longer a for-loop"
    )
    return _compile("app.api.settings", block, "def _r13_retire(state):", "_r13_retire")


def _shutdown_fn():
    block = _extract("app.lifespan", _LS_START, _LS_END)
    return _compile(
        "app.lifespan",
        block,
        "async def _r13_shutdown(app, orchestrator, reconciler, market_data, "
        "finnhub, log):",
        "_r13_shutdown",
    )


class _EqualToAll:
    """Compares equal to anything: the record must go by identity."""

    def __eq__(self, other):
        return True

    __hash__ = object.__hash__


def test_the_retire_loop_records_only_the_reconciler():
    """review 13 — the orchestrator and market data were recorded too (and
    stopped a second time at shutdown, holding their memory until then)."""
    retire = _retire_fn()
    orch, rec, md = object(), object(), object()
    state = State()
    state.orchestrator = orch
    state.reconciler = rec
    state.market_data = md
    retire(state)
    assert state._retired_reconciler == [rec]
    assert state._retired_reconciler[0] is rec
    assert not hasattr(state, "_retired_orchestrator")
    assert not hasattr(state, "_retired_market_data")


def test_the_retire_loop_keeps_the_newest_five_reconcilers_by_identity():
    """review 13 — seven switches, each retried once on the same object: the
    five newest, oldest first, each once, in the same list object, compared
    by identity (every object here compares equal to every other). Round 12
    kept three."""
    retire = _retire_fn()
    objs = [_EqualToAll() for _ in range(7)]
    state = State()
    state.reconciler = objs[0]
    retire(state)
    lst = state._retired_reconciler
    retire(state)  # a retried switch on the same object
    assert len(lst) == 1
    for o in objs[1:]:
        state.reconciler = o
        retire(state)
        retire(state)
    assert state._retired_reconciler is lst
    assert len(lst) == 5
    assert all(x is y for x, y in zip(lst, objs[2:], strict=True))


def test_the_retire_loop_keeps_all_of_up_to_five_reconcilers():
    """review 13 — five distinct reconcilers are all kept (round 12 dropped the
    two oldest)."""
    retire = _retire_fn()
    objs = [object() for _ in range(5)]
    state = State()
    for o in objs:
        state.reconciler = o
        retire(state)
    assert len(state._retired_reconciler) == 5
    assert all(x is y for x, y in zip(state._retired_reconciler, objs, strict=True))


def test_the_retire_loop_skips_a_missing_reconciler_and_replaces_a_non_list_control():
    """control — no reconciler records nothing; a `_retired_reconciler` that is
    not a list is replaced by a list holding the torn-down reconciler."""
    retire = _retire_fn()
    state = State()
    state.reconciler = None
    retire(state)
    assert not hasattr(state, "_retired_reconciler")
    rec = object()
    state.reconciler = rec
    state._retired_reconciler = ("junk",)
    retire(state)
    assert state._retired_reconciler == [rec]


class _Log:
    def __init__(self):
        self.events: list[tuple[str, str, dict]] = []

    def _add(self, level, event, **kw):
        self.events.append((level, event, kw))

    def warning(self, event, **kw):
        self._add("warning", event, **kw)

    def error(self, event, **kw):
        self._add("error", event, **kw)

    def info(self, event, **kw):
        self._add("info", event, **kw)

    def debug(self, event, **kw):
        self._add("debug", event, **kw)

    def exception(self, event, **kw):
        self._add("exception", event, **kw)


class _Part:
    """An orchestrator / reconciler / market_data that records each stop()."""

    def __init__(self, label, calls):
        self.label = label
        self.calls = calls

    async def stop(self):
        self.calls.append(("stop", self.label))

    def __repr__(self):
        return f"<{self.label}>"


def _gen(tag, calls):
    return {n: _Part(f"{n}.{tag}", calls) for n in _NAMES}


def _install(state, gen):
    for n in _NAMES:
        setattr(state, n, gen[n])


class _Halt(BaseException):
    """Raised by `_HaltingSettings.mode`, which `_soft_restart_inner` first
    reads right after its teardown: the call ends before the rebuild. A
    BaseException, so no `suppress(Exception)` guard swallows it."""


class _HaltingSettings:
    @property
    def mode(self):
        raise _Halt()


async def _switch_mode(state, monkeypatch):
    """The real `_soft_restart_inner`, through its teardown. Credentials are
    stubbed (never the keychain)."""
    lifespan_mod = importlib.import_module("app.lifespan")
    settings_mod = importlib.import_module("app.api.settings")
    monkeypatch.setattr(lifespan_mod, "_effective_credentials", lambda _s: {})
    request = SimpleNamespace(app=SimpleNamespace(state=state))
    with pytest.raises(_Halt):
        await settings_mod._soft_restart_inner(request, state, _HaltingSettings())


@pytest.mark.asyncio
async def test_seven_mode_switches_record_five_reconcilers_and_shutdown_stops_them_only(monkeypatch):
    """review 13 — seven real soft_restart teardowns (g0 .. g7): only the
    reconcilers are recorded, the five newest retired ones (g2 .. g6). The
    real shutdown block then stops, per component: the running g7, the
    retired reconcilers newest first, then the boot g0. Round 12 recorded all
    three components (three each), so shutdown stopped the retired
    orchestrators and market data a second time and only three reconcilers."""
    calls: list = []
    gens = [_gen(f"g{i}", calls) for i in range(8)]
    state = State()
    _install(state, gens[0])
    for g in gens[1:]:
        await _switch_mode(state, monkeypatch)
        _install(state, g)
    # Each teardown stopped the generation it replaced, once.
    assert calls == [("stop", f"{n}.g{i}") for i in range(7) for n in _NAMES]
    assert not hasattr(state, "_retired_orchestrator")
    assert not hasattr(state, "_retired_market_data")
    retired = state._retired_reconciler
    assert len(retired) == 5
    assert all(x is gens[i]["reconciler"] for x, i in zip(retired, range(2, 7), strict=True))

    calls.clear()
    log = _Log()
    boot = gens[0]
    await _shutdown_fn()(
        SimpleNamespace(state=state),
        boot["orchestrator"],
        boot["reconciler"],
        boot["market_data"],
        None,
        log,
    )
    assert calls == [
        ("stop", "orchestrator.g7"), ("stop", "orchestrator.g0"),
        ("stop", "reconciler.g7"), ("stop", "reconciler.g6"), ("stop", "reconciler.g5"),
        ("stop", "reconciler.g4"), ("stop", "reconciler.g3"), ("stop", "reconciler.g2"),
        ("stop", "reconciler.g0"),
        ("stop", "market_data.g7"), ("stop", "market_data.g0"),
    ]
    assert log.events == []


# ───────────── 3. the relaunch rewire's audit notes ─────────────


def _fresh_orch() -> SimpleNamespace:
    return SimpleNamespace(slots={
        "STRAT_A": SimpleNamespace(strategy=_ReallocA()),
        "STRAT_B": SimpleNamespace(strategy=_ReallocB()),
    })


async def _boot(repo: _Repo, audit: _Audit):
    """One process boot: a real, empty SleeveAllocator and fresh strategies,
    with the state lifespan passes to the boot rewire."""
    from app.api.settings import _rewire_sleeve_locks

    alloc, orch = SleeveAllocator(), _fresh_orch()
    st = SimpleNamespace(_prior_sleeve_locks=None, engine_state_repo=repo, audit_logger=audit)
    await asyncio.wait_for(_rewire_sleeve_locks(st, alloc, orch), 5)
    return alloc, orch


# P.101 review 15 — both notes reworded (see each test).
_LOCK_NOTE = (
    "the saved lock is not a usable number, so the strategy is held at 0 "
    "until its sleeve is set again (the Strategy Lab slider saves a new lock); "
    "an unlock through the API can also end the hold, depending on the saved "
    "pre-lock sleeve"
)
_TARGET_NOTE = (
    "the weekly reallocator's saved cut is not a usable number, so the "
    "strategy is held at 0 until a weekly reallocation that sizes it "
    "re-derives the cut (one the reallocator stops sizing returns to its "
    "design sleeve at the next relaunch, unless LIVE's long-only posture "
    "excluded it, which keeps the 0); a drawdown-throttle recovery can also "
    "change it"
)


def _booted_request(alloc, orch, repo: _Repo, audit: _Audit):
    """P.101 review 14 — a request over the booted allocator, strategies and
    store, so the lock and unlock endpoints act on the held strategy."""
    state = SimpleNamespace(
        sleeve_allocator=alloc, orchestrator=orch, audit_logger=audit,
        engine_state_repo=repo,
    )
    return SimpleNamespace(app=SimpleNamespace(state=state))


@pytest.mark.asyncio
@pytest.mark.parametrize("ends_by", ["slider", "unlock", "unlock_refused"])
@pytest.mark.parametrize("bad", [math.nan, "garbage", 1.5], ids=_ids([math.nan, "garbage", 1.5]))
async def test_the_unusable_lock_note_points_to_the_strategy_lab_slider(bad, ends_by):
    """review 13 — the note said "until it is locked or unlocked again";
    setting the sleeve with the Strategy Lab slider saves a new lock.

    P.101 review 14 — updated: the note now reads "... until its sleeve is
    set again (the Strategy Lab slider saves a new lock) or it is unlocked"
    (pinned whole; round 13's note, without the unlock, fails). Review 13
    said an unlock does not end the hold, but it does: it releases the 0
    lock saved in the bad value's place and, with no pre-lock record,
    restores the design sleeve. Both ways the note names are run on the
    booted state: the slider (a new 0.05 lock) runs STRAT_A at 0.05 and
    saves that lock; an unlock releases the 0 lock (dropped from the saved
    set) and returns STRAT_A to its design 0.08. STRAT_B's 0.03 lock is
    untouched either way.

    P.101 review 15 — updated: the note now reads "... until its sleeve is
    set again (the Strategy Lab slider saves a new lock); an unlock through
    the API can also end the hold, depending on the saved pre-lock sleeve"
    (pinned whole; round 14's "... or it is unlocked" is asserted absent).
    Round 14 said an unlock ends the hold, but the app has no unlock
    control and whether one ends it depends on the saved pre-lock sleeve.
    The slider and the unlock with no saved pre-lock sleeve still end it
    as before; a new case, `unlock_refused`, shows the dependency: over an
    unusable saved pre-lock sleeve the unlock is refused (409), the 0 lock
    and the 0 sleeve stay, and the record is repaired to the 0 it is locked
    at, so the next unlock releases the lock but restores 0 — STRAT_A still
    runs at 0 until its sleeve is set again."""
    data: dict[str, Any] = {LOCKS: {"STRAT_A": bad, "STRAT_B": 0.03}}
    if ends_by == "unlock_refused":
        data[PK] = {"STRAT_A": "garbage"}
    repo = _CopyRepo(data)
    audit = _Audit()
    alloc, orch = await _boot(repo, audit)
    a = orch.slots["STRAT_A"].strategy
    assert a.sleeve_pct == 0.0
    assert repo.data[LOCKS] == {"STRAT_A": 0.0, "STRAT_B": 0.03}  # the 0 pin
    rows = audit.payloads(LOCK_AUDIT)
    assert len(rows) == 1
    assert rows[0]["strategy_id"] == "STRAT_A"
    assert rows[0]["note"] == _LOCK_NOTE
    assert "locked or unlocked again" not in rows[0]["note"]
    assert "or it is unlocked" not in rows[0]["note"]

    # The hold ends by the slider, and by an unlock depending on the saved
    # pre-lock sleeve.
    req = _booted_request(alloc, orch, repo, audit)
    if ends_by == "slider":
        out = await asyncio.wait_for(
            lock_sleeve("STRAT_A", SleeveLockIn(sleeve_pct=0.05), req), 5,
        )
        assert out["applied_pct"] == pytest.approx(0.05)
        assert a.sleeve_pct == pytest.approx(0.05)
        assert alloc._operator_locks["STRAT_A"] == pytest.approx(0.05)
        assert repo.data[LOCKS] == {"STRAT_A": pytest.approx(0.05), "STRAT_B": 0.03}
    elif ends_by == "unlock":
        out = await _unlock(req, "STRAT_A")
        assert out["restored"] is True
        assert out["prelock_synthesized"] == "design"
        assert a.sleeve_pct == pytest.approx(0.08)
        assert "STRAT_A" not in alloc._operator_locks
        assert repo.data[LOCKS] == {"STRAT_B": 0.03}
    else:
        exc = await _refused(req, "STRAT_A", 409)
        assert exc.detail.startswith(
            "The lock on STRAT_A was not released: its saved pre-lock sleeve "
            "('garbage') is not a usable number, so it was replaced with "
            "0.0000, the sleeve it is locked at"
        )
        assert a.sleeve_pct == 0.0
        assert alloc._operator_locks["STRAT_A"] == 0.0
        assert repo.data[LOCKS] == {"STRAT_A": 0.0, "STRAT_B": 0.03}
        assert repo.data[PK] == {"STRAT_A": 0.0}
        assert [r["payload"]["repaired_from"] for r in _refusals(req)] == ["lock"]
        # The next unlock releases the 0 lock and restores the 0 record.
        out = await _unlock(req, "STRAT_A")
        assert out["restored"] is True
        assert out["prelock_synthesized"] is None
        assert a.sleeve_pct == 0.0
        assert "STRAT_A" not in alloc._operator_locks
        assert repo.data[LOCKS] == {"STRAT_B": 0.03}
    assert alloc._operator_locks["STRAT_B"] == pytest.approx(0.03)
    assert len(_refusals(req)) == (1 if ends_by == "unlock_refused" else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [math.nan, "x", -0.3], ids=_ids([math.nan, "x", -0.3]))
async def test_the_unusable_target_note_says_the_next_reallocation_rederives_or_drops_it(bad):
    """review 13 — the note said the strategy is held "until the weekly
    reallocation re-derives it"; the reallocation may instead drop the cut
    (a strategy it no longer sizes), and a throttle recovery can change it.

    P.101 review 14 — updated: the note now says the next weekly
    reallocation re-derives the cut "when it sizes the strategy (one it no
    longer sizes stays at 0 until the next relaunch)" — dropping the cut
    does not raise a strategy held at 0 — and a drawdown-throttle recovery
    can also change it. Pinned whole; round 13's "(or drops it for a
    strategy it no longer sizes)" is gone.

    P.101 review 15 — updated: the note now says the strategy is held at 0
    "until a weekly reallocation that sizes it re-derives the cut (one the
    reallocator stops sizing returns to its design sleeve at the next
    relaunch, unless LIVE's long-only posture excluded it, which keeps the
    0); a drawdown-throttle recovery can also change it". Round 14 said
    "held at 0 for now; the next weekly reallocation re-derives the cut
    when it sizes the strategy (one it no longer sizes stays at 0 until
    the next relaunch)", which did not say what the relaunch then does or
    that a LIVE long-only exclusion keeps the 0. Pinned whole; round 14's
    wording is asserted absent."""
    repo = _CopyRepo({RK: {"targets": {"STRAT_A": bad, "STRAT_B": 0.05}}})
    audit = _Audit()
    _alloc, orch = await _boot(repo, audit)
    assert orch.slots["STRAT_A"].strategy.sleeve_pct == 0.0
    rows = audit.payloads(TARGET_AUDIT)
    assert len(rows) == 1
    assert rows[0]["strategy_id"] == "STRAT_A"
    assert rows[0]["note"] == _TARGET_NOTE
    assert "or drops it" not in rows[0]["note"]
    assert "held at 0 for now" not in rows[0]["note"]
    assert "stays at 0 until the next relaunch" not in rows[0]["note"]
    assert audit.payloads(LOCK_AUDIT) == []
