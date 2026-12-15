"""P.101 review 14 — the unlock refusal over an unusable saved pre-lock sleeve
repairs from the LOCK (not the running sleeve), locks and unlocks run one at a
time, and the sleeve-hold audit notes say how a hold ends.

1. R13-UNLOCK-1. A lock at L whose correlation cut sat on the lock (record
   `on_lock` = L, the strategy running at L x CUT_FACTOR) and an unusable
   saved pre-lock sleeve: the refusal now repairs the record to the LOCK,
   min(L, design, the weekly reallocator's readable cut) (audit
   `repaired_from` "lock"), and the second unlock re-derives the cut from it
   once: L x CUT_FACTOR. Round 13 repaired to the running sleeve (already
   cut), so the second unlock cut it again: L x CUT_FACTOR**2.
2. R13-UNLOCK-2. A lock at L while a drawdown-throttle tier is active and the
   strategy runs throttled below L: the repair is L, not the throttled
   sleeve, and the second unlock rewrites the throttle's recovery snapshot
   entry to L. Round 13 repaired to the throttled sleeve, and the recovery
   then restored that cut value.
3. R13-UNLOCK-3. No lock held: the 409 no longer says a lock was not
   released ("TOM holds no lock, and its saved pre-lock sleeve ..."; "Unlock
   again to return the strategy to that sleeve."), the audit says
   `had_lock` False, and the repair comes from an active throttle tier's
   snapshot entry for the strategy ("throttle") when there is a usable one,
   else from the running sleeve ("running"); with a throttle, the second
   unlock leaves the recovery snapshot at that entry (round 13 rewrote it to
   the throttled running sleeve).
4. R13-UNLOCK-4. lock_sleeve and unlock_sleeve read, change and write the
   shared pre-lock record across several awaits. Run concurrently (an
   engine_state double whose get/set yield), the second writer dropped the
   first's change: a first lock's record was lost. They now run one at a
   time (strategies._SLEEVE_OP_LOCK), so every record survives.
5. The 503 (the repaired record could not be saved), with and without a held
   lock: the no-lock detail no longer says a lock was not released, and the
   audit row carries `repaired_from` and `had_lock`.
6. The relaunch rewire's audit notes: an unusable saved lock is held at 0
   "until its sleeve is set again (the Strategy Lab slider saves a new lock)
   or it is unlocked"; an unusable reallocator cut is re-derived by the next
   weekly reallocation "when it sizes the strategy (one it no longer sizes
   stays at 0 until the next relaunch)".

Tests named `..._control` pass on the pre-round-14 code too; every other test
fails there and passes now.

P.101 review 15 — updated pins (each test says what changed):
- The 409 detail (`_detail_409`, pinned whole by every refusal test here)
  now says the repair is "capped at its design sleeve and, when it can be
  read, the weekly reallocator's cut" (round 14: "no higher than its design
  sleeve or the weekly reallocator's cut", which read as if an unreadable
  cut applied too) and ends "Unlock again to release the lock and return
  the strategy to that sleeve" / "Unlock again to return the strategy to
  that sleeve", followed by " (while a drawdown-throttle tier is active,
  it returns to that sleeve when the tier recovers)." (mid-throttle the
  next unlock leaves the sleeve to the throttle, whose recovery restores
  the repair: sections 2 and 3 show it). No refusal behaviour changed; the
  503 detail is unchanged.
- Section 6's notes: an unusable saved lock is held at 0 "until its sleeve
  is set again (the Strategy Lab slider saves a new lock); an unlock
  through the API can also end the hold, depending on the saved pre-lock
  sleeve"; an unusable reallocator cut is held at 0 "until a weekly
  reallocation that sizes it re-derives the cut (one the reallocator stops
  sizing returns to its design sleeve at the next relaunch, unless LIVE's
  long-only posture excluded it, which keeps the 0); a drawdown-throttle
  recovery can also change it".
- The throttle states here are stamped PAPER and the requests configure no
  mode, so round 15's scoping of the unlock's throttle reads to the running
  mode reads them as before; no case changes for it.
Every updated test fails on the pre-round-15 code and passes now.

P.101 review 17 — updated pin (section 2): after the mid-throttle second
unlock rewrites TOM's snapshot entry, it cuts the running sleeve to what the
tier allows for the value just recorded when TOM runs above it (THR-R16-2),
with a note naming the new sleeve and `tier_recut_pct` in the SLEEVE_UNLOCKED
audit. With the reallocator cut 0.04 as the repair TOM now runs at 0.02
(round 16: 0.03); with the lock 0.06 it stays at 0.03 (`tier_recut_pct`
None). The re-cut cases fail on the pre-round-17 code for that reason, the
others on the audit, which had no `tier_recut_pct`; all pass now.
"""
from __future__ import annotations

import asyncio
import contextvars
import copy
import itertools
import math
from types import SimpleNamespace
from typing import Any

import pytest
from app.api.strategies import SleeveLockIn, lock_sleeve, unlock_sleeve
from app.modules.strategies.correlation_cuts import CUT_FACTOR

from tests.unit.test_p501_review6_sleeves import _Audit, _request, _Tom
from tests.unit.test_p501_review13_sleeves import (
    LOCK_AUDIT,
    LOCKS,
    PK,
    RK,
    TARGET_AUDIT,
    THROTTLE,
    UNLOCKED,
    _assert_lock_held,
    _boot,
    _CopyRepo,
    _ids,
    _locked_tom,
    _refusals,
    _refused,
    _same_raw,
    _unlock,
)

CUTS = "correlation_cuts_applied"
LEVELS = "correlation_cut_levels"
LOCKED = "SLEEVE_LOCKED"

# The unusable saved pre-lock values (as in review 13's harness), and an
# ACTIVE drawdown-throttle tier whose ENGAGE snapshot holds TOM's 0.06 lock.
_BAD_PRE = [math.nan, -0.5, True, "garbage", math.inf]
_ACTIVE = {
    "mode": "PAPER",
    "active_level": "DRAWDOWN_THROTTLE_50PCT",
    "pre_throttle_sleeves": {"TOM": 0.06, "OTHER": 0.05},
}

_WHAT = {
    "lock": "the sleeve it is locked at",
    "throttle": "the sleeve the drawdown throttle will restore it to",
    "running": "the sleeve it runs at now",
}


# P.101 review 15 — the closing words every 409 detail now ends with.
_TIER_TAIL = (
    " (while a drawdown-throttle tier is active, it returns to that sleeve "
    "when the tier recovers)."
)


def _detail_409(bad: Any, want: float, source: str, *, had_lock: bool) -> str:
    """The whole 409 detail for TOM.

    P.101 review 15 — in its new wording: "(capped at its design sleeve and,
    when it can be read, the weekly reallocator's cut)" (round 14: "(no
    higher than its design sleeve or the weekly reallocator's cut)"), and
    the closing sentence ends with `_TIER_TAIL`."""
    lead = (
        "The lock on TOM was not released: its" if had_lock
        else "TOM holds no lock, and its"
    )
    tail = (
        "release the lock and return the strategy to that sleeve" if had_lock
        else "return the strategy to that sleeve"
    )
    return (
        f"{lead} saved pre-lock sleeve ({repr(bad)[:40]}) is not a usable "
        f"number, so it was replaced with {want:.4f}, {_WHAT[source]} (capped "
        "at its design sleeve and, when it can be read, the weekly "
        f"reallocator's cut). Unlock again to {tail}{_TIER_TAIL}"
    )


def _refusal_payload(bad: Any, want: float | None, source: str, *, had_lock: bool,
                     saved: bool = True) -> dict[str, Any]:
    return {
        "strategy_id": "TOM",
        "reason": "prelock_unusable",
        "raw": repr(bad)[:40],
        "repaired_to": pytest.approx(want) if want is not None else None,
        "repaired_from": source,
        "had_lock": had_lock,
        "record_saved": saved,
    }


_BOB_CUT = {"level": 0.03, "design": 0.1, "on_lock": 0.06}


def _cut_on_lock(lock: float, running: float) -> dict[str, Any]:
    """TOM's correlation cut, made while the lock at `lock` was held (the
    lifecycle records the lock as `on_lock`), plus another strategy's cut."""
    return {
        CUTS: ["TOM", "BOB"],
        LEVELS: {
            "TOM": {"level": running, "design": 0.08, "on_lock": lock},
            "BOB": dict(_BOB_CUT),
        },
    }


# ───────────── 1. R13-UNLOCK-1 — a cut on the lock is applied once ─────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", _BAD_PRE, ids=_ids(_BAD_PRE))
async def test_a_cut_on_the_lock_is_applied_once_after_the_refusal_repairs_to_the_lock(bad):
    """review 14 (R13-UNLOCK-1) — TOM (design 0.08) is locked at 0.06 and a
    correlation cut halved it while locked (running 0.03, record on_lock
    0.06). The refusal repairs the record to the lock (0.06, "lock"), and the
    second unlock re-derives the cut from it once: 0.06 x CUT_FACTOR. Round 13
    repaired to the running 0.03, so the second unlock halved it again
    (0.06 x CUT_FACTOR**2).

    P.101 review 15 — updated: the whole 409 detail is pinned in its new
    wording (`_detail_409`: "capped at its design sleeve and, when it can be
    read, the weekly reallocator's cut", ending with `_TIER_TAIL`); round
    14's "no higher than" wording is asserted absent. The behaviour is
    unchanged."""
    lock = 0.06
    tom, repo, req = _locked_tom(
        {"TOM": bad, "OTHER": "garbage"},
        running=lock * CUT_FACTOR,
        lock=lock,
        extra=_cut_on_lock(lock, lock * CUT_FACTOR),
    )

    exc = await _refused(req, "TOM", 409)
    assert exc.detail == _detail_409(bad, 0.06, "lock", had_lock=True)
    assert "no higher than" not in exc.detail
    _assert_lock_held(req, repo, lock)
    assert tom.sleeve_pct == pytest.approx(lock * CUT_FACTOR)  # nothing changed yet
    saved = repo.data[PK]
    assert set(saved) == {"TOM", "OTHER"}
    assert type(saved["TOM"]) is float
    assert saved["TOM"] == pytest.approx(0.06)
    assert _same_raw(saved["OTHER"], "garbage")
    assert [r["payload"] for r in _refusals(req)] == [
        _refusal_payload(bad, 0.06, "lock", had_lock=True)
    ]
    assert LEVELS not in repo.sets  # the cut's record is untouched by the refusal

    out = await _unlock(req, "TOM")
    assert out["restored"] is True
    assert out["prelock_synthesized"] is None
    assert tom.sleeve_pct == pytest.approx(lock * CUT_FACTOR)
    assert tom.sleeve_pct != pytest.approx(lock * CUT_FACTOR**2)
    rec = repo.data[LEVELS]["TOM"]
    assert rec["level"] == pytest.approx(lock * CUT_FACTOR)
    assert rec["on_lock"] is None  # re-derived from the restored sleeve
    assert rec["design"] == pytest.approx(0.08)
    assert repo.data[LEVELS]["BOB"] == _BOB_CUT
    assert set(repo.data[PK]) == {"OTHER"}
    assert repo.data[LOCKS] == {}
    assert "TOM" not in req.app.state.sleeve_allocator._operator_locks
    unlocked = req.app.state.audit_logger.payloads(UNLOCKED)
    assert len(unlocked) == 1
    assert unlocked[0]["pre_lock_pct"] == pytest.approx(0.06)
    assert unlocked[0]["restored"] is True


# (lock, running, the reallocator's saved cut map or a store-failure marker,
#  repaired, the sleeve after the second unlock)
_LOCK_REPAIR_CASES = {
    "realloc_cut_between_cut_and_lock": (0.06, 0.03, {"targets": {"TOM": 0.04}}, 0.04, 0.02),
    "realloc_cut_above_the_lock": (0.06, 0.03, {"targets": {"TOM": 0.07}}, 0.06, 0.03),
    "realloc_cut_unusable": (0.06, 0.03, {"targets": {"TOM": math.nan}}, 0.06, 0.03),
    "realloc_store_unreadable": (0.06, 0.03, "FAIL", 0.06, 0.03),
    "lock_above_design": (0.12, 0.04, None, 0.08, 0.04),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_LOCK_REPAIR_CASES))
async def test_with_a_lock_the_repair_is_the_lowest_of_lock_design_and_a_usable_realloc_cut(case):
    """review 14 (R13-UNLOCK-1) — with a lock held the repair is
    min(lock, design), lowered to the weekly reallocator's own cut only when
    that cut is readable, usable and lower. The strategy runs at a
    correlation cut on the lock (below all of these), which round 13 took as
    the repair; the second unlock then re-derives the cut from the repair
    once. A lock above the design sleeve (the allocator holds up to 1.0)
    repairs to the design sleeve.

    P.101 review 15 — updated: the whole 409 detail is pinned in its new
    wording (`_detail_409`): the repair is "capped at its design sleeve and,
    when it can be read, the weekly reallocator's cut" — the
    `realloc_store_unreadable` and `realloc_cut_unusable` cases are the ones
    the cut does not apply to — ending with `_TIER_TAIL`. The repair itself
    is unchanged."""
    lock, running, realloc, want, after = _LOCK_REPAIR_CASES[case]
    extra = _cut_on_lock(lock, running)
    if isinstance(realloc, dict):
        extra[RK] = copy.deepcopy(realloc)
    tom, repo, req = _locked_tom({"TOM": "garbage"}, running=running, lock=lock, extra=extra)
    if realloc == "FAIL":
        repo.fail_keys = {RK}

    exc = await _refused(req, "TOM", 409)
    assert exc.detail == _detail_409("garbage", want, "lock", had_lock=True)
    _assert_lock_held(req, repo, lock)
    assert repo.data[PK] == {"TOM": pytest.approx(want)}
    assert [r["payload"] for r in _refusals(req)] == [
        _refusal_payload("garbage", want, "lock", had_lock=True)
    ]
    if isinstance(realloc, dict):
        assert repr(repo.data[RK]) == repr(realloc)  # the saved cut is untouched
    assert RK not in repo.sets

    out = await _unlock(req, "TOM")
    assert out["restored"] is True
    assert tom.sleeve_pct == pytest.approx(after)
    assert tom.sleeve_pct == pytest.approx(want * CUT_FACTOR)
    assert repo.data[LEVELS]["TOM"]["on_lock"] is None
    assert repo.data[PK] == {}


# ───────────── 2. R13-UNLOCK-2 — mid-throttle, the repair is the lock ─────────────


_REWRITTEN_NOTE = (
    "lock released; a drawdown-throttle tier is active, so the sleeve is "
    "left where it is — its RECOVERY snapshot now carries the pre-lock "
    "value and restores it when the drawdown clears."
)


def _recut_note(runs: float) -> str:
    """P.101 review 17 — the unlock's note when it cut the running sleeve to
    what the tier allows for the value it wrote into the tier's snapshot."""
    return (
        "lock released; a drawdown-throttle tier is active, so the strategy "
        f"now runs at {runs:.4f}, what the tier allows for its pre-lock value "
        "— its RECOVERY snapshot now carries the pre-lock value and restores "
        "it when the drawdown clears."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("realloc", "want", "runs_after"),
    [(None, 0.06, 0.03), ({"targets": {"TOM": 0.04}}, 0.04, 0.02)],
    ids=["no_realloc_cut", "realloc_cut_between_throttled_and_lock"],
)
@pytest.mark.parametrize("bad", [math.nan, "garbage", -0.5], ids=_ids([math.nan, "garbage", -0.5]))
async def test_mid_throttle_the_repair_is_the_lock_and_the_recovery_restores_it(
    bad, realloc, want, runs_after,
):
    """review 14 (R13-UNLOCK-2) — TOM is locked at 0.06 and a throttle tier
    halved it to 0.03 (its snapshot holds the lock). The refusal repairs the
    record to the lock (0.06, or a reallocator cut of 0.04 between the two),
    not the throttled 0.03, and leaves the throttle state alone; the second
    unlock rewrites TOM's snapshot entry to that value, so the recovery
    restores it. Round 13 repaired to 0.03 and wrote 0.03 into the snapshot:
    the throttle's own cut became the value its recovery restored.

    P.101 review 15 — updated: the whole 409 detail is pinned in its new
    wording (`_detail_409`). Its closing words, `_TIER_TAIL` ("while a
    drawdown-throttle tier is active, it returns to that sleeve when the
    tier recovers"), are what this test shows: the second unlock does not
    restore the repair (TOM stays at the throttle's 0.03) but writes it
    into the recovery snapshot. Round 14's detail said only "Unlock again
    to release the lock and return the strategy to that sleeve." The
    behaviour is unchanged.

    P.101 review 17 — updated: after rewriting TOM's snapshot entry, the
    second unlock re-reads the tier and cuts the running sleeve to what the
    50PCT tier allows for the value just recorded when TOM runs above it
    (THR-R16-2; never a raise). With the reallocator cut 0.04 as the repair,
    TOM now runs at 0.02 (0.04 x 0.5), the note says "the strategy now runs
    at 0.0200, what the tier allows for its pre-lock value" and the
    SLEEVE_UNLOCKED audit records `tier_recut_pct` 0.02; round 16 left TOM
    at the released lock's cut, 0.03, above what the tier allows for 0.04.
    With the lock 0.06 as the repair the cap is 0.03: TOM stays at 0.03,
    the note is unchanged and `tier_recut_pct` is None. The snapshot entry
    (what the recovery restores) is the repair either way."""
    recut = runs_after if runs_after < 0.03 - 1e-9 else None
    extra: dict[str, Any] = {THROTTLE: copy.deepcopy(_ACTIVE)}
    if realloc is not None:
        extra[RK] = copy.deepcopy(realloc)
    tom, repo, req = _locked_tom(
        {"TOM": bad, "OTHER": 0.05}, running=0.03, lock=0.06, extra=extra
    )

    exc = await _refused(req, "TOM", 409)
    assert exc.detail == _detail_409(bad, want, "lock", had_lock=True)
    _assert_lock_held(req, repo)
    assert tom.sleeve_pct == pytest.approx(0.03)
    assert repo.data[PK] == {"TOM": pytest.approx(want), "OTHER": pytest.approx(0.05)}
    assert [r["payload"] for r in _refusals(req)] == [
        _refusal_payload(bad, want, "lock", had_lock=True)
    ]
    assert repo.data[THROTTLE] == _ACTIVE
    assert THROTTLE not in repo.sets

    out = await _unlock(req, "TOM")
    assert out["restored"] is False  # the throttle governs the running sleeve
    assert out["snapshot_rewritten"] is True
    assert tom.sleeve_pct == pytest.approx(runs_after)
    assert out["current_pct"] == pytest.approx(runs_after)
    assert out["note"] == (_REWRITTEN_NOTE if recut is None else _recut_note(recut))
    assert repo.sets[THROTTLE] == 1  # the re-cut writes no throttle state
    snap = repo.data[THROTTLE]["pre_throttle_sleeves"]
    assert snap["TOM"] == pytest.approx(want)
    assert snap["TOM"] != pytest.approx(0.03)
    assert snap["OTHER"] == pytest.approx(0.05)
    assert repo.data[THROTTLE]["active_level"] == _ACTIVE["active_level"]
    assert repo.data[PK] == {"OTHER": pytest.approx(0.05)}  # carried by the snapshot now
    assert repo.data[LOCKS] == {}
    unlocked = req.app.state.audit_logger.payloads(UNLOCKED)
    assert len(unlocked) == 1
    assert unlocked[0]["snapshot_rewritten"] is True
    assert unlocked[0]["current_pct"] == pytest.approx(runs_after)
    assert unlocked[0]["tier_recut_pct"] == (None if recut is None else pytest.approx(recut))


# ───────────── 3. R13-UNLOCK-3 — no lock held ─────────────


def _unlocked_tom(prelock: dict[str, Any], *, running: float = 0.03,
                  extra: dict[str, Any] | None = None):
    """TOM (design 0.08) registered, running at `running`, with NO lock held
    (none in the allocator, none persisted) and `prelock` as the saved
    pre-lock map."""
    tom = _Tom("TOM")
    tom.sleeve_pct = running
    data: dict[str, Any] = {PK: prelock}
    data.update(copy.deepcopy(extra or {}))
    repo = _CopyRepo(data)
    req = _request(slots={"TOM": SimpleNamespace(strategy=tom)}, repo=repo)
    return tom, repo, req


def _throttle(snap: dict[str, Any], *, active: bool = True) -> dict[str, Any]:
    return {
        "mode": "PAPER",
        "active_level": "DRAWDOWN_THROTTLE_50PCT" if active else None,
        "pre_throttle_sleeves": dict(snap),
    }


# (engine_state extras, keys whose reads fail, repaired, repaired_from)
_NO_LOCK_CASES = {
    "throttle_snapshot": (
        {THROTTLE: _throttle({"TOM": 0.06, "OTHER": 0.05})}, set(), 0.06, "throttle"),
    "throttle_snapshot_with_a_lower_realloc_cut": (
        {THROTTLE: _throttle({"TOM": 0.06}), RK: {"targets": {"TOM": 0.04}}},
        set(), 0.04, "throttle"),
    "throttle_snapshot_above_design": (
        {THROTTLE: _throttle({"TOM": 0.12})}, set(), 0.08, "throttle"),
    "throttle_not_active": (
        {THROTTLE: _throttle({"TOM": 0.06}, active=False)}, set(), 0.03, "running"),
    "throttle_without_an_entry": (
        {THROTTLE: _throttle({"OTHER": 0.05})}, set(), 0.03, "running"),
    "throttle_entry_unusable": (
        {THROTTLE: _throttle({"TOM": "x"})}, set(), 0.03, "running"),
    "throttle_entry_above_one": (
        {THROTTLE: _throttle({"TOM": 1.5})}, set(), 0.03, "running"),
    "throttle_store_unreadable": ({}, {THROTTLE}, 0.03, "running"),
    "no_throttle": ({}, set(), 0.03, "running"),
    "no_throttle_with_a_lower_realloc_cut": (
        {RK: {"targets": {"TOM": 0.02}}}, set(), 0.02, "running"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_NO_LOCK_CASES))
@pytest.mark.parametrize("bad", [math.nan, "garbage"], ids=_ids([math.nan, "garbage"]))
async def test_with_no_lock_the_refusal_says_so_and_repairs_from_the_throttle_or_running(bad, case):
    """review 14 (R13-UNLOCK-3) — no lock is held. The 409 detail begins
    "TOM holds no lock, and its saved pre-lock sleeve" and asks to "Unlock
    again to return the strategy to that sleeve."; round 13 said "The lock on
    TOM was not released". The repair is an active throttle tier's usable
    snapshot entry for TOM (at most 1.0; "throttle"), else the running sleeve
    ("running"), no higher than the design sleeve or a lower reallocator cut.
    The audit row says had_lock False and where the repair came from. No lock
    is created or persisted, and the throttle state is not written.

    P.101 review 15 — updated: the detail now ends "Unlock again to return
    the strategy to that sleeve (while a drawdown-throttle tier is active,
    it returns to that sleeve when the tier recovers)." (round 14 ended
    "... to that sleeve."), and the whole detail is pinned in its new
    wording (`_detail_409`: "capped at its design sleeve and, when it can be
    read, the weekly reallocator's cut"). The throttle states here are
    stamped PAPER and the request configures no mode, so round 15's scoping
    of the throttle read to the running mode reads them as before. The
    repair itself is unchanged."""
    extra, fail_keys, want, source = _NO_LOCK_CASES[case]
    tom, repo, req = _unlocked_tom({"TOM": bad, "OTHER": "garbage"}, running=0.03, extra=extra)
    repo.fail_keys = set(fail_keys)

    exc = await _refused(req, "TOM", 409)
    assert exc.detail.startswith("TOM holds no lock, and its saved pre-lock sleeve")
    assert exc.detail.endswith(
        "Unlock again to return the strategy to that sleeve" + _TIER_TAIL
    )
    assert not exc.detail.endswith("to that sleeve.")
    assert "was not released" not in exc.detail
    assert exc.detail == _detail_409(bad, want, source, had_lock=False)

    assert tom.sleeve_pct == pytest.approx(0.03)  # nothing restored or changed
    assert req.app.state.sleeve_allocator._operator_locks == {}
    assert LOCKS not in repo.data
    assert LOCKS not in repo.sets
    saved = repo.data[PK]
    assert set(saved) == {"TOM", "OTHER"}
    assert saved["TOM"] == pytest.approx(want)
    assert _same_raw(saved["OTHER"], "garbage")
    assert THROTTLE not in repo.sets
    if THROTTLE in extra:
        assert repr(repo.data[THROTTLE]) == repr(extra[THROTTLE])

    rows = _refusals(req)
    assert [r["payload"] for r in rows] == [
        _refusal_payload(bad, want, source, had_lock=False)
    ]
    assert rows[0]["payload"]["had_lock"] is False
    assert req.app.state.audit_logger.payloads(UNLOCKED) == []


@pytest.mark.asyncio
async def test_with_no_lock_mid_throttle_the_second_unlock_keeps_the_recovery_snapshot():
    """review 14 (R13-UNLOCK-3) — no lock, a throttle tier halved TOM from
    0.06 to 0.03 (snapshot 0.06). The refusal repairs to the snapshot entry
    (0.06) and the second unlock leaves the recovery at 0.06. Round 13
    repaired to the throttled 0.03 and the second unlock wrote 0.03 into the
    snapshot, so the recovery would have left TOM at the throttle's cut.

    P.101 review 15 — updated: the whole 409 detail is pinned in its new
    wording (`_detail_409`); its closing `_TIER_TAIL` is what the second
    unlock here shows (TOM stays at 0.03 and the recovery snapshot carries
    the repaired 0.06). The behaviour is unchanged."""
    tom, repo, req = _unlocked_tom(
        {"TOM": math.nan},
        running=0.03,
        extra={THROTTLE: _throttle({"TOM": 0.06, "OTHER": 0.05})},
    )
    exc = await _refused(req, "TOM", 409)
    assert exc.detail == _detail_409(math.nan, 0.06, "throttle", had_lock=False)
    assert repo.data[PK] == {"TOM": pytest.approx(0.06)}

    out = await _unlock(req, "TOM")
    assert out["snapshot_rewritten"] is True
    assert out["restored"] is False
    assert tom.sleeve_pct == pytest.approx(0.03)
    snap = repo.data[THROTTLE]["pre_throttle_sleeves"]
    assert snap == {"TOM": pytest.approx(0.06), "OTHER": pytest.approx(0.05)}
    assert snap["TOM"] != pytest.approx(0.03)
    assert repo.data[PK] == {}
    unlocked = req.app.state.audit_logger.payloads(UNLOCKED)
    assert len(unlocked) == 1
    assert unlocked[0]["had_lock"] is False
    assert unlocked[0]["pre_lock_pct"] == pytest.approx(0.06)
    assert len(_refusals(req)) == 1


# ───────────── 4. R13-UNLOCK-4 — one lock or unlock at a time ─────────────

_CALLER: contextvars.ContextVar[str] = contextvars.ContextVar("r14_sleeve_caller", default="-")


class _YieldingRepo(_CopyRepo):
    """engine_state double whose every get and set yields to the event loop
    first (a real store awaits I/O), and logs which call made it."""

    def __init__(self, data: dict[str, Any]) -> None:
        super().__init__(data)
        self.ops: list[tuple[str, str, str]] = []

    async def get(self, key: str, default: Any = None) -> Any:
        await asyncio.sleep(0)
        self.ops.append((_CALLER.get(), "get", key))
        return await super().get(key, default)

    async def set(self, key: str, value: Any) -> None:
        await asyncio.sleep(0)
        self.ops.append((_CALLER.get(), "set", key))
        await super().set(key, value)


@pytest.fixture
def fresh_sleeve_op_lock(monkeypatch):
    """A new asyncio.Lock in place of strategies._SLEEVE_OP_LOCK for this test:
    a module-level lock binds to the first event loop that waits on it, and
    each test runs on its own loop. The code reads the global at call time.
    (raising=False: the pre-round-14 module has no such lock.)"""
    import app.api.strategies as strategies_mod

    monkeypatch.setattr(strategies_mod, "_SLEEVE_OP_LOCK", asyncio.Lock(), raising=False)


def _three_strategies():
    """A (0.05) and C (0.06) unlocked, B locked at 0.02 with its saved
    pre-lock sleeve 0.04; all design 0.08."""
    a, b, c = _Tom("A"), _Tom("B"), _Tom("C")
    a.sleeve_pct, b.sleeve_pct, c.sleeve_pct = 0.05, 0.02, 0.06
    repo = _YieldingRepo({PK: {"B": 0.04}, LOCKS: {"B": 0.02}})
    req = _request(
        slots={s.id: SimpleNamespace(strategy=s) for s in (a, b, c)}, repo=repo
    )
    req.app.state.sleeve_allocator.lock("B", 0.02)
    return (a, b, c), repo, req


def _op(req, tag: str):
    if tag == "lock A":
        return lambda: lock_sleeve("A", SleeveLockIn(sleeve_pct=0.03), req)
    if tag == "lock C":
        return lambda: lock_sleeve("C", SleeveLockIn(sleeve_pct=0.04), req)
    assert tag == "unlock B"
    return lambda: unlock_sleeve("B", req)


async def _tagged(tag: str, fn) -> dict[str, Any]:
    _CALLER.set(tag)  # this task's own context
    return await fn()


# (the two calls, started in this order; the saved pre-lock map at the end)
_CONCURRENT = {
    "lock_A_with_unlock_B": (("lock A", "unlock B"), {"A": 0.05}),
    "unlock_B_with_lock_A": (("unlock B", "lock A"), {"A": 0.05}),
    "lock_A_with_lock_C": (("lock A", "lock C"), {"B": 0.04, "A": 0.05, "C": 0.06}),
}


def _check_end_state(strats, repo, req, calls: tuple[str, ...], want_pre: dict[str, float]):
    a, b, c = strats
    # The saved pre-lock record: every strategy's record survives.
    assert repo.data[PK] == {k: pytest.approx(v) for k, v in want_pre.items()}
    assert a.sleeve_pct == pytest.approx(0.03)
    locks = req.app.state.sleeve_allocator._operator_locks
    if "unlock B" in calls:
        assert b.sleeve_pct == pytest.approx(0.04)  # B's pre-lock sleeve restored
        assert locks == {"A": pytest.approx(0.03)}
    else:
        assert c.sleeve_pct == pytest.approx(0.04)
        assert locks == {
            "A": pytest.approx(0.03), "B": pytest.approx(0.02), "C": pytest.approx(0.04),
        }
    assert repo.data[LOCKS] == {k: pytest.approx(v) for k, v in locks.items()}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_CONCURRENT))
async def test_concurrent_lock_and_unlock_keep_every_saved_prelock_record(case, fresh_sleeve_op_lock):
    """review 14 (R13-UNLOCK-4) — the two calls start together on a store
    whose reads and writes yield. Before round 14 their read-modify-writes of
    the pre-lock record interleaved: both read {B: 0.04}, and the later write
    dropped the other's change, so A's first-lock record (0.05) was lost and
    its unlock would have restored something else. Now they run one at a
    time: every record survives, and the store sees all of one call's reads
    and writes before any of the other's."""
    calls, want_pre = _CONCURRENT[case]
    strats, repo, req = _three_strategies()

    outs = await asyncio.wait_for(
        asyncio.gather(*(_tagged(t, _op(req, t)) for t in calls)), 5
    )
    assert all(o["ok"] is True for o in outs)

    _check_end_state(strats, repo, req, calls, want_pre)
    locked = req.app.state.audit_logger.payloads(LOCKED)
    a_row = next(p for p in locked if p["strategy_id"] == "A")
    assert a_row["before_pct"] == pytest.approx(0.05)
    assert a_row["prelock_kept"] is False
    # One call at a time: the store's log is two runs, in the order started.
    runs = [tag for tag, _ in itertools.groupby(t for t, _, _ in repo.ops)]
    assert runs == list(calls)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_CONCURRENT))
async def test_the_same_calls_one_after_the_other_keep_every_record_control(case):
    """control — the same calls awaited one after the other (no overlap) end
    in the same state on either code: the harness itself loses nothing."""
    calls, want_pre = _CONCURRENT[case]
    strats, repo, req = _three_strategies()
    for t in calls:
        _CALLER.set(t)
        out = await asyncio.wait_for(_op(req, t)(), 5)
        assert out["ok"] is True
    _check_end_state(strats, repo, req, calls, want_pre)


# ───────────── 5. the 503, with and without a held lock ─────────────

_503 = {
    True: (
        "The lock on TOM was not released: its saved pre-lock sleeve is not a "
        "usable number and could not be replaced. Try again."
    ),
    False: (
        "TOM holds no lock, and its saved pre-lock sleeve is not a usable "
        "number and could not be replaced. Try again."
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("had_lock", [True, False], ids=["lock_held", "no_lock"])
@pytest.mark.parametrize("bad", [math.nan, "garbage", True], ids=_ids([math.nan, "garbage", True]))
async def test_the_503_says_whether_a_lock_is_held_and_audits_it(bad, had_lock):
    """review 14 — the repaired record could not be saved: 503. With a lock
    the detail is unchanged ("The lock on TOM was not released: ..."); with
    none it now says "TOM holds no lock, and its saved pre-lock sleeve ..."
    (round 13 said a lock was not released either way). The audit row now
    carries repaired_from ("lock" with a lock held, else "running" here) and
    had_lock, with no repaired value. Nothing is written but the refused
    save; once the store takes writes again the retry is the 409 with the
    same lead.

    P.101 review 15 — updated: the retry's whole 409 detail is pinned in its
    new wording (`_detail_409`: "capped at its design sleeve and, when it
    can be read, the weekly reallocator's cut", ending with `_TIER_TAIL`).
    The 503 detail is unchanged."""
    if had_lock:
        tom, repo, req = _locked_tom({"TOM": bad, "THIRD": 0.05}, running=0.03, lock=0.06)
    else:
        tom, repo, req = _unlocked_tom({"TOM": bad, "THIRD": 0.05}, running=0.03)
    repo.set_fail_keys = {PK}
    source, want = ("lock", 0.06) if had_lock else ("running", 0.03)

    exc = await _refused(req, "TOM", 503)
    assert exc.detail == _503[had_lock]
    assert tom.sleeve_pct == pytest.approx(0.03)
    assert repo.sets == {PK: 1}  # attempted once, refused by the store
    assert _same_raw(repo.data[PK]["TOM"], bad)
    if had_lock:
        _assert_lock_held(req, repo)
    else:
        assert req.app.state.sleeve_allocator._operator_locks == {}
        assert LOCKS not in repo.data
    assert [r["payload"] for r in _refusals(req)] == [
        _refusal_payload(bad, None, source, had_lock=had_lock, saved=False)
    ]

    repo.set_fail_keys = set()
    exc = await _refused(req, "TOM", 409)
    assert exc.detail == _detail_409(bad, want, source, had_lock=had_lock)
    assert repo.data[PK] == {"TOM": pytest.approx(want), "THIRD": pytest.approx(0.05)}
    assert [r["payload"]["record_saved"] for r in _refusals(req)] == [False, True]


# ───────────── 6. the relaunch rewire's audit notes ─────────────

# Round 14's notes (P.101 review 15: asserted gone) and round 15's.
_LOCK_NOTE_14 = (
    "the saved lock is not a usable number, so the strategy is held at 0 "
    "until its sleeve is set again (the Strategy Lab slider saves a new "
    "lock) or it is unlocked"
)
_TARGET_NOTE_14 = (
    "the weekly reallocator's saved cut is not a usable number, so the "
    "strategy is held at 0 for now; the next weekly reallocation re-derives "
    "the cut when it sizes the strategy (one it no longer sizes stays at 0 "
    "until the next relaunch), and a drawdown-throttle recovery can also "
    "change it"
)
_LOCK_NOTE_15 = (
    "the saved lock is not a usable number, so the strategy is held at 0 "
    "until its sleeve is set again (the Strategy Lab slider saves a new "
    "lock); an unlock through the API can also end the hold, depending on "
    "the saved pre-lock sleeve"
)
_TARGET_NOTE_15 = (
    "the weekly reallocator's saved cut is not a usable number, so the "
    "strategy is held at 0 until a weekly reallocation that sizes it "
    "re-derives the cut (one the reallocator stops sizing returns to its "
    "design sleeve at the next relaunch, unless LIVE's long-only posture "
    "excluded it, which keeps the 0); a drawdown-throttle recovery can also "
    "change it"
)


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [math.nan, "garbage", 1.5], ids=_ids([math.nan, "garbage", 1.5]))
async def test_the_unusable_lock_note_says_an_unlock_also_ends_the_hold(bad):
    """review 14 — the note named only the Strategy Lab slider; an unlock
    also ends the hold (see the control below), so it now says so.

    P.101 review 15 — updated: the note now reads "... (the Strategy Lab
    slider saves a new lock); an unlock through the API can also end the
    hold, depending on the saved pre-lock sleeve" (pinned whole). Round 14's
    "... or it is unlocked" overstated it: the app has no unlock control,
    and an unlock over an unusable saved pre-lock sleeve is refused and
    keeps the hold (review 13's lock-note test runs that case), while one
    over a usable record restores it (the control below). Round 14's note
    is asserted gone."""
    repo = _CopyRepo({LOCKS: {"STRAT_A": bad, "STRAT_B": 0.03}})
    audit = _Audit()
    _alloc, orch = await _boot(repo, audit)
    assert orch.slots["STRAT_A"].strategy.sleeve_pct == 0.0
    rows = audit.payloads(LOCK_AUDIT)
    assert len(rows) == 1
    assert rows[0]["strategy_id"] == "STRAT_A"
    assert rows[0]["note"] == _LOCK_NOTE_15
    assert rows[0]["note"] != _LOCK_NOTE_14
    assert rows[0]["note"].endswith(
        "an unlock through the API can also end the hold, depending on the "
        "saved pre-lock sleeve"
    )
    assert "or it is unlocked" not in rows[0]["note"]


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [math.nan, "x", -0.3], ids=_ids([math.nan, "x", -0.3]))
async def test_the_unusable_target_note_says_the_cut_is_rederived_only_when_sized(bad):
    """review 14 — the note said the next reallocation re-derives the cut
    "or drops it for a strategy it no longer sizes"; such a strategy is not
    freed by the reallocation but stays at 0 until the next relaunch.

    P.101 review 15 — updated: the note now says the strategy is held at 0
    "until a weekly reallocation that sizes it re-derives the cut (one the
    reallocator stops sizing returns to its design sleeve at the next
    relaunch, unless LIVE's long-only posture excluded it, which keeps the
    0); a drawdown-throttle recovery can also change it" (pinned whole).
    Round 14's "held at 0 for now ... (one it no longer sizes stays at 0
    until the next relaunch)" did not say what the relaunch then does, or
    that a LIVE long-only exclusion keeps the 0; it is asserted gone. The
    cut is still re-derived only by a reallocation that sizes the
    strategy."""
    repo = _CopyRepo({RK: {"targets": {"STRAT_A": bad, "STRAT_B": 0.05}}})
    audit = _Audit()
    _alloc, orch = await _boot(repo, audit)
    assert orch.slots["STRAT_A"].strategy.sleeve_pct == 0.0
    rows = audit.payloads(TARGET_AUDIT)
    assert len(rows) == 1
    assert rows[0]["strategy_id"] == "STRAT_A"
    assert rows[0]["note"] == _TARGET_NOTE_15
    assert rows[0]["note"] != _TARGET_NOTE_14
    assert "a weekly reallocation that sizes it re-derives the cut" in rows[0]["note"]
    assert "drops it" not in rows[0]["note"]
    assert "stays at 0 until the next relaunch" not in rows[0]["note"]
    assert audit.payloads(LOCK_AUDIT) == []


@pytest.mark.asyncio
async def test_an_unlock_ends_the_hold_of_an_unusable_saved_lock_control():
    """control — the claim the new lock note makes: after the relaunch holds
    STRAT_A at 0 over an unusable saved lock, an unlock with a usable saved
    pre-lock sleeve releases the 0 pin and restores that sleeve."""
    repo = _CopyRepo({
        LOCKS: {"STRAT_A": math.nan, "STRAT_B": 0.03},
        PK: {"STRAT_A": 0.05, "STRAT_B": 0.08},
    })
    audit = _Audit()
    alloc, orch = await _boot(repo, audit)
    a = orch.slots["STRAT_A"].strategy
    assert a.sleeve_pct == 0.0
    assert alloc._operator_locks["STRAT_A"] == 0.0
    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        sleeve_allocator=alloc,
        orchestrator=orch,
        audit_logger=audit,
        engine_state_repo=repo,
    )))
    out = await asyncio.wait_for(unlock_sleeve("STRAT_A", req), 5)
    assert out["restored"] is True
    assert a.sleeve_pct == pytest.approx(0.05)
    assert "STRAT_A" not in alloc._operator_locks
    assert repo.data[LOCKS] == {"STRAT_B": pytest.approx(0.03)}
