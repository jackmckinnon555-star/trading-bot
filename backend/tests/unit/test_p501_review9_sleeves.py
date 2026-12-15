"""Round-9 review fixes — sleeve locks and the pre-lock / reallocator stores (review 9 H4).

- A FIRST lock while the pre-lock store could not be read applied with
  nothing recorded; its unlock found no record, took the legacy path and
  rebuilt the design sleeve, raising a strategy locked from 0.04 to 0.08.
  The warning was a lock-response note the UI does not show. A failed SAVE
  of the record was swallowed the same way (and left any stale record in
  place for the unlock to restore). Both now refuse the lock with a 503:
  no sleeve change, no lock, no write, a SLEEVE_LOCK_REFUSED audit. A
  re-lock of a strategy that is already locked reads and writes nothing and
  still applies (review 9 H4a).
- A fresh lock still replaces a record left without a lock unless a
  correlation cut marks the released lock (review 7 C7): records are also
  left by failed write-backs and lost lock sets, and can predate a later
  cut. Every unlock that leaves its restore owed now says to retry before
  re-locking; one that owes nothing more does not (review 9 H4b/H4e).
- The reallocator's saved map, or its `targets`, that is not a dict read as
  "no cut" (design rebuild) while an unusable per-strategy value read as
  unreadable. Anything saved that is not usable now restores nothing, and
  the note says "could not be read or is not usable"; no saved map, or no
  entry for the strategy, is still "no cut" (review 9 H4c).
- A NaN, infinite, negative or bool saved value (pre-lock or reallocator)
  became the running sleeve. All are rejected; 0.0 is still usable
  (review 9 H4d).
- P.101 review 13 — an unlock over such a pre-lock value (registered
  strategy) is refused with a 409 and the lock kept; the record is repaired
  to the sleeve the strategy runs at (or the reallocator's lower cut), so
  the next unlock restores that. `test_a_nan_or_negative_prelock_record_
  restores_nothing` is updated for it.
- P.101 review 14 — the repair now comes from the sleeve the strategy is
  LOCKED at when a lock is held (else an active drawdown throttle's
  snapshot, else the running sleeve), still no higher than design or the
  reallocator's readable cut; SLEEVE_UNLOCK_REFUSED gains `repaired_from`
  and `had_lock`, and the 409 names the source. The same test is updated
  again for it.
- P.101 review 15 — the 409 detail is reworded (the repair is "capped at its
  design sleeve and, when it can be read, the weekly reallocator's cut", and
  it ends by saying that while a drawdown-throttle tier is active the
  strategy returns to that sleeve when the tier recovers). The same test's
  whole-detail pin is updated for it; the behaviour it pins is unchanged.
"""
from __future__ import annotations

import asyncio
import math
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException

from app.api.strategies import SleeveLockIn, lock_sleeve, unlock_sleeve
from tests.unit.test_p501_review6_sleeves import (
    _legacy_lock_setup,
    _levels,
    _Repo,
    _request,
    _Tom,
)

PK = "sleeve_operator_prelock"
RK = "sleeve_realloc_applied"
LK = "correlation_cut_levels"
LOCKS = "sleeve_operator_locks"
THROTTLE = "drawdown_throttle_state"
_OWED = "Do this before re-locking this strategy"
_OWED_SUFFIX = (
    " Do this before re-locking this strategy: a lock placed first can record "
    "the sleeve it runs at now in place of what this unlock owes, and its "
    "unlock would then restore less."
)
_NOT_USABLE = "reallocator's saved cut could not be read or is not usable"
_UNTIL_REWRITE = "restores nothing until the weekly reallocation rewrites it"


async def _lock(req, sid: str, pct: float) -> dict[str, Any]:
    return await asyncio.wait_for(lock_sleeve(sid, SleeveLockIn(sleeve_pct=pct), req), 5)


async def _unlock(req, sid: str) -> dict[str, Any]:
    return await asyncio.wait_for(unlock_sleeve(sid, req), 5)


def _payloads(req, action: str) -> list[dict[str, Any]]:
    return req.app.state.audit_logger.payloads(action)


def _fail_next_read(repo: _Repo, key: str) -> int:
    """Fail only the next get of `key`; returns that read's number."""
    n = repo.gets.get(key, 0) + 1
    repo.fail_nth = {key: {n}}
    return n


def _fail_next_write(repo: _Repo, key: str) -> int:
    """Fail only the next set of `key`; returns that write's number."""
    n = repo.sets.get(key, 0) + 1
    repo.set_fail_nth = {key: {n}}
    return n


def _one(sid: str = "A", pct: float = 0.08, repo: _Repo | None = None):
    strat = _Tom(sid)
    strat.sleeve_pct = pct
    repo = repo if repo is not None else _Repo()
    return strat, repo, _request(slots={sid: SimpleNamespace(strategy=strat)}, repo=repo)


# ─────────── H4a — a first lock that cannot record its pre-lock sleeve ───────────


@pytest.mark.asyncio
@pytest.mark.parametrize("requested", [0.02, 0.12])
async def test_a_first_lock_whose_prelock_read_fails_is_refused_and_changes_nothing(requested):
    """review 9 H4a — 503; no lock, sleeve, record or lock-set write; the healthy retry records 0.04, never 0.08."""
    b, c = _Tom("B"), _Tom("C")
    repo = _Repo()
    req = _request(
        slots={"B": SimpleNamespace(strategy=b), "C": SimpleNamespace(strategy=c)}, repo=repo,
    )
    b.sleeve_pct = 0.04
    await _lock(req, "B", 0.02)
    c.sleeve_pct = 0.04  # below design; nothing else persists it
    pk_sets, lock_sets = repo.sets.get(PK, 0), repo.sets.get(LOCKS, 0)
    n_locked = len(_payloads(req, "SLEEVE_LOCKED"))

    n = _fail_next_read(repo, PK)
    with pytest.raises(HTTPException) as exc:
        await _lock(req, "C", requested)
    assert repo.gets[PK] == n  # the failed read was this lock's own
    assert exc.value.status_code == 503
    assert "could not be read" in exc.value.detail
    assert "(0.0400)" in exc.value.detail
    assert "not applied" in exc.value.detail
    assert c.sleeve_pct == pytest.approx(0.04)
    assert "C" not in req.app.state.sleeve_allocator._operator_locks
    assert req.app.state.sleeve_allocator._operator_locks == {"B": pytest.approx(0.02)}
    assert repo.data[PK] == {"B": pytest.approx(0.04)}
    assert repo.sets.get(PK, 0) == pk_sets
    assert repo.sets.get(LOCKS, 0) == lock_sets
    assert len(_payloads(req, "SLEEVE_LOCKED")) == n_locked
    refused = _payloads(req, "SLEEVE_LOCK_REFUSED")
    assert len(refused) == 1
    assert refused[-1]["strategy_id"] == "C"
    assert refused[-1]["reason"] == "prelock_store_unreadable"
    assert refused[-1]["before_pct"] == pytest.approx(0.04)
    assert refused[-1]["requested_pct"] == pytest.approx(requested)

    # The retry with a healthy store records 0.04, and its unlock restores it.
    out = await _lock(req, "C", requested)
    assert out["applied_pct"] == pytest.approx(min(requested, 0.08))
    assert repo.data[PK] == {"B": pytest.approx(0.04), "C": pytest.approx(0.04)}
    out2 = await _unlock(req, "C")
    assert out2["restored"] is True
    assert out2["prelock_synthesized"] is None
    assert c.sleeve_pct == pytest.approx(0.04)  # the tree's unrecorded lock came back at 0.08


@pytest.mark.asyncio
async def test_a_first_lock_whose_prelock_save_fails_is_refused_and_changes_nothing():
    """review 9 H4a (save) — a swallowed save let the lock apply unrecorded; its unlock rebuilt 0.08."""
    strat, repo, req = _one(pct=0.04)
    n = _fail_next_write(repo, PK)
    with pytest.raises(HTTPException) as exc:
        await _lock(req, "A", 0.02)
    assert repo.sets[PK] == n  # the failed save was this lock's own
    assert exc.value.status_code == 503
    assert "could not be saved" in exc.value.detail
    assert "(0.0400)" in exc.value.detail
    assert "not applied" in exc.value.detail
    assert strat.sleeve_pct == pytest.approx(0.04)
    assert "A" not in req.app.state.sleeve_allocator._operator_locks
    assert PK not in repo.data
    assert repo.sets.get(LOCKS, 0) == 0
    assert _payloads(req, "SLEEVE_LOCKED") == []
    refused = _payloads(req, "SLEEVE_LOCK_REFUSED")[-1]
    assert refused["reason"] == "prelock_store_unwritable"
    assert refused["strategy_id"] == "A"
    assert refused["before_pct"] == pytest.approx(0.04)

    await _lock(req, "A", 0.02)
    assert repo.data[PK] == {"A": pytest.approx(0.04)}
    out = await _unlock(req, "A")
    assert out["prelock_synthesized"] is None
    assert strat.sleeve_pct == pytest.approx(0.04)


@pytest.mark.asyncio
async def test_a_failed_save_over_a_stale_record_is_refused_so_the_record_is_never_restored():
    """review 9 H4a (save) — the stale 0.08 stayed on record and the unlock raised a 0.04 sleeve to it."""
    strat, repo, req = _one(pct=0.04, repo=_Repo({PK: {"A": 0.08}}))
    _fail_next_write(repo, PK)
    with pytest.raises(HTTPException) as exc:
        await _lock(req, "A", 0.02)
    assert exc.value.status_code == 503
    assert strat.sleeve_pct == pytest.approx(0.04)
    assert "A" not in req.app.state.sleeve_allocator._operator_locks
    assert repo.data[PK] == {"A": pytest.approx(0.08)}
    assert _payloads(req, "SLEEVE_LOCK_REFUSED")[-1]["reason"] == "prelock_store_unwritable"

    await _lock(req, "A", 0.02)  # healthy: the running sleeve replaces the stale record
    assert repo.data[PK] == {"A": pytest.approx(0.04)}
    await _unlock(req, "A")
    assert strat.sleeve_pct == pytest.approx(0.04)


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["read", "write"])
async def test_a_relock_while_locked_reads_no_prelock_and_still_applies(fault):
    """review 9 H4a (control) — no pre-lock read or write is needed, so a failing store refuses nothing."""
    strat, repo, req = _one(pct=0.04)
    await _lock(req, "A", 0.03)
    if fault == "read":
        repo.fail_keys = {PK}
    else:
        repo.set_fail_keys = {PK}
    reads, writes = repo.gets.get(PK, 0), repo.sets.get(PK, 0)

    out = await _lock(req, "A", 0.02)
    assert out["applied_pct"] == pytest.approx(0.02)
    assert strat.sleeve_pct == pytest.approx(0.02)
    assert req.app.state.sleeve_allocator._operator_locks["A"] == pytest.approx(0.02)
    assert repo.gets.get(PK, 0) == reads
    assert repo.sets.get(PK, 0) == writes
    assert repo.data[PK] == {"A": pytest.approx(0.04)}
    assert _payloads(req, "SLEEVE_LOCK_REFUSED") == []
    locked = _payloads(req, "SLEEVE_LOCKED")[-1]
    assert locked["prelock_store_unreadable"] is False
    assert locked["applied_pct"] == pytest.approx(0.02)

    repo.fail_keys, repo.set_fail_keys = set(), set()
    await _unlock(req, "A")
    assert strat.sleeve_pct == pytest.approx(0.04)


@pytest.mark.asyncio
async def test_an_unregistered_lock_is_not_refused_by_a_failing_prelock_store():
    """review 9 H4a (control) — no slot, no pre-lock record to read or write: the lock is stored as before."""
    _strat, repo, req = _one()
    req.app.state.orchestrator.slots.clear()
    repo.fail_keys = {PK}
    repo.set_fail_keys = {PK}
    out = await _lock(req, "A", 0.03)
    assert out["applied_to_slot"] is False
    assert req.app.state.sleeve_allocator._operator_locks["A"] == pytest.approx(0.03)
    assert repo.data[LOCKS] == {"A": pytest.approx(0.03)}
    assert _payloads(req, "SLEEVE_LOCK_REFUSED") == []


@pytest.mark.asyncio
async def test_no_engine_state_store_is_not_a_refusal():
    """review 9 H4a (control) — no store reads as no records and saves as a no-op; the lock applies."""
    strat, _repo, req = _one(pct=0.08)
    req.app.state.engine_state_repo = None
    out = await _lock(req, "A", 0.01)
    assert out["applied_pct"] == pytest.approx(0.01)
    assert strat.sleeve_pct == pytest.approx(0.01)
    assert req.app.state.sleeve_allocator._operator_locks["A"] == pytest.approx(0.01)
    assert _payloads(req, "SLEEVE_LOCK_REFUSED") == []
    out2 = await _unlock(req, "A")
    assert out2["restored"] is True
    assert out2["prelock_synthesized"] == "design"
    assert strat.sleeve_pct == pytest.approx(0.08)
    assert _payloads(req, "SLEEVE_UNLOCKED")[-1]["prelock_store_unreadable"] is False


# ─────────── H4b / H4e — an unlock that leaves its restore owed ───────────


@pytest.mark.asyncio
async def test_a_relock_before_the_retry_replaces_the_owed_record_and_the_note_warns_first():
    """review 9 H4b — kept: no marker, so a fresh lock records the running 0.02; the unlock note says to retry first."""
    strat, repo, req = _one()
    await _lock(req, "A", 0.02)  # record 0.08
    _fail_next_read(repo, PK)
    out = await _unlock(req, "A")
    assert "Call unlock again to finish" in out["note"]
    assert out["note"].endswith(_OWED_SUFFIX)
    assert out["note"].index("Call unlock again to finish") < out["note"].index(_OWED)

    await _lock(req, "A", 0.05)
    assert repo.data[PK] == {"A": pytest.approx(0.02)}
    assert _payloads(req, "SLEEVE_LOCKED")[-1]["prelock_kept"] is False
    await _unlock(req, "A")
    assert strat.sleeve_pct == pytest.approx(0.02)  # never above the sleeve it ran at


@pytest.mark.asyncio
async def test_a_record_left_by_a_failed_write_back_is_replaced_not_restored_above_a_later_cut():
    """review 9 H4b — why a fresh lock may not keep every record: this one is stale, and 0.03 is a later cut."""
    strat, repo, req = _one(pct=0.06)
    await _lock(req, "A", 0.02)
    _fail_next_write(repo, PK)
    await _unlock(req, "A")  # restored 0.06; the record could not be deleted
    assert strat.sleeve_pct == pytest.approx(0.06)
    assert repo.data[PK] == {"A": pytest.approx(0.06)}

    strat.sleeve_pct = 0.03  # a cut after the restore
    await _lock(req, "A", 0.02)
    assert _payloads(req, "SLEEVE_LOCKED")[-1]["prelock_kept"] is False
    await _unlock(req, "A")
    assert strat.sleeve_pct == pytest.approx(0.03)


async def _owed(path: str):
    if path == "prelock":
        _s, repo, req = _one()
        await _lock(req, "A", 0.02)
        _fail_next_read(repo, PK)
        return req, "A"
    if path == "realloc":
        _s, repo, req = _legacy_lock_setup(slot_registered=True, throttle_active=False)
        _fail_next_read(repo, RK)
        return req, "TOM"
    if path == "realloc_unusable":
        _s, repo, req = _legacy_lock_setup(slot_registered=True, throttle_active=False)
        repo.data[RK] = {"targets": "garbage"}
        return req, "TOM"
    if path == "cut":
        _s, repo, req = _one()
        await _lock(req, "A", 0.02)
        repo.fail_keys = {"correlation_cuts_applied"}
        return req, "A"
    if path == "cut_no_record":
        _s, repo, req = _one(pct=0.02)
        req.app.state.sleeve_allocator.lock("A", 0.02)
        repo.fail_keys = {"correlation_cuts_applied"}
        return req, "A"
    if path == "throttle":
        _s, repo, req = _one()
        await _lock(req, "A", 0.02)
        repo.data[THROTTLE] = {"mode": "PAPER", "active_level": "L1", "pre_throttle_sleeves": {}}
        return req, "A"
    assert path == "unregistered_throttle"
    _s, repo, req = _one()
    await _lock(req, "A", 0.02)
    req.app.state.orchestrator.slots.clear()
    repo.data[THROTTLE] = {"mode": "PAPER", "active_level": "L1", "pre_throttle_sleeves": {}}
    return req, "A"


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [
    "prelock", "realloc", "realloc_unusable", "cut", "cut_no_record", "throttle",
    "unregistered_throttle",
])
async def test_every_unlock_that_leaves_its_restore_owed_says_to_retry_before_relocking(path):
    """review 9 H4b/H4e — the warning was only on a failed marker clear (review 7 C6)."""
    req, sid = await _owed(path)
    out = await _unlock(req, sid)
    assert out["restored"] is False
    assert out["snapshot_rewritten"] is False
    assert out["note"].endswith(_OWED_SUFFIX)
    assert out["note"].count(_OWED) == 1
    assert "halves its sleeve a second time" not in out["note"]  # not the C6 suffix


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [
    "restored", "legacy_design", "snapshot_rewritten", "legacy_throttle",
    "unregistered", "c6",
])
async def test_an_unlock_that_owes_nothing_more_does_not_warn(path):
    """review 9 H4b/H4e (control) — a finished restore, a rewritten recovery snapshot, or the C6 suffix instead."""
    if path == "legacy_throttle":
        _s, repo, req = _legacy_lock_setup(slot_registered=True, throttle_active=True)
        sid = "TOM"
    elif path == "c6":
        _s, repo, req = _legacy_lock_setup(slot_registered=True, throttle_active=True)
        repo.set_fail_nth = {LK: {1}}
        sid = "TOM"
    elif path == "legacy_design":
        _s, repo, req = _one(pct=0.02)
        req.app.state.sleeve_allocator.lock("A", 0.02)  # no pre-lock record, no cut
        sid = "A"
    else:
        _s, repo, req = _one()
        await _lock(req, "A", 0.02)
        sid = "A"
        if path == "snapshot_rewritten":
            repo.data[THROTTLE] = {
                "mode": "PAPER", "active_level": "L1", "pre_throttle_sleeves": {"A": 0.02},
            }
        elif path == "unregistered":
            req.app.state.orchestrator.slots.clear()
    out = await _unlock(req, sid)
    assert _OWED not in out["note"]
    if path in ("restored", "legacy_design"):
        assert out["restored"] is True
    if path == "snapshot_rewritten":
        assert out["snapshot_rewritten"] is True
    if path == "c6":
        assert "call unlock again before re-locking" in out["note"]
        assert _payloads(req, "SLEEVE_UNLOCKED")[-1]["correlation_cut_lock_marker_uncleared"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("key", [RK, PK])
async def test_a_legacy_relock_before_the_retry_never_ends_above_the_fault_free_sleeve(key):
    """review 9 H4e (documented) — the re-lock halves again (errs smaller); the first unlock's note warned."""
    strat, repo, req = _legacy_lock_setup(slot_registered=True, throttle_active=False)
    _fail_next_read(repo, key)
    out = await _unlock(req, "TOM")
    assert out["restored"] is False
    assert strat.sleeve_pct == pytest.approx(0.02)
    assert out["note"].endswith(_OWED_SUFFIX)
    repo.fail_nth = {}
    await _lock(req, "TOM", 0.08)
    await _unlock(req, "TOM")
    assert strat.sleeve_pct <= 0.04 + 1e-9  # the fault-free legacy unlock ends at 0.04
    assert _levels(repo)["TOM"]["level"] <= 0.04 + 1e-9


# ─────────── H4c — an unusable reallocator map ───────────


def _legacy(stored: Any, *, present: bool = True):
    strat, repo, req = _one("TOM", 0.02, repo=_Repo({RK: stored} if present else {}))
    req.app.state.sleeve_allocator.lock("TOM", 0.02)  # no pre-lock record
    return strat, repo, req


@pytest.mark.asyncio
@pytest.mark.parametrize("stored", [
    "garbage", ["TOM"], 0.05, {}, {"ts": "x"}, {"targets": "garbage"}, {"targets": ["TOM"]},
    {"targets": None}, {"targets": {"TOM": "garbage"}}, {"targets": {"TOM": None}},
])
async def test_an_unusable_reallocator_map_restores_nothing(stored):
    """review 9 H4c — a non-dict map or targets rebuilt the design sleeve; now like an unusable value."""
    strat, repo, req = _legacy(stored)
    out = await _unlock(req, "TOM")
    assert strat.sleeve_pct == pytest.approx(0.02)
    assert out["restored"] is False
    assert out["prelock_synthesized"] is None
    assert _NOT_USABLE in out["note"]
    assert _UNTIL_REWRITE in out["note"]
    assert "before this build" not in out["note"]
    audit = _payloads(req, "SLEEVE_UNLOCKED")[-1]
    assert audit["realloc_store_unreadable"] is True
    assert audit["prelock_store_unreadable"] is False
    assert audit["restored"] is False
    assert audit["prelock_synthesized"] is None

    # A retry reads the same unusable map: still nothing restored.
    out2 = await _unlock(req, "TOM")
    assert out2["restored"] is False
    assert strat.sleeve_pct == pytest.approx(0.02)

    # As the note says: once the weekly reallocation rewrites the map, it restores.
    repo.data[RK] = {"targets": {"TOM": 0.05}}
    out3 = await _unlock(req, "TOM")
    assert out3["restored"] is True
    assert out3["prelock_synthesized"] == "reallocator_cut"
    assert strat.sleeve_pct == pytest.approx(0.05)


@pytest.mark.asyncio
@pytest.mark.parametrize(("stored", "present"), [
    (None, False), ({"targets": {}}, True), ({"targets": {"OTHER": 0.01}, "ts": "x"}, True),
    ({"targets": {"OTHER": "garbage"}}, True),
])
async def test_no_saved_map_or_no_entry_is_still_no_cut(stored, present):
    """review 9 H4c (control) — only a saved map (or own entry) that is not usable restores nothing."""
    strat, _repo, req = _legacy(stored, present=present)
    out = await _unlock(req, "TOM")
    assert out["restored"] is True
    assert out["prelock_synthesized"] == "design"
    assert strat.sleeve_pct == pytest.approx(0.08)
    assert _NOT_USABLE not in out["note"]
    assert _payloads(req, "SLEEVE_UNLOCKED")[-1]["realloc_store_unreadable"] is False


# ─────────── H4d — NaN, infinite, negative and bool saved values ───────────


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [
    float("nan"), "nan", -0.5, "-0.5", float("inf"), "inf", float("-inf"), "-inf", True, False,
])
async def test_a_nan_or_negative_reallocator_cut_is_never_restored(value):
    """review 9 H4d — min(nan, design) is nan, -0.5 passed the design clamp, and a bool read as 1.0/0.0."""
    strat, _repo, req = _legacy({"targets": {"TOM": value}})
    out = await _unlock(req, "TOM")
    assert math.isfinite(strat.sleeve_pct)
    assert strat.sleeve_pct == pytest.approx(0.02)
    assert out["restored"] is False
    assert out["prelock_synthesized"] is None
    assert _NOT_USABLE in out["note"]
    assert _payloads(req, "SLEEVE_UNLOCKED")[-1]["realloc_store_unreadable"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [0.0, "0.0", 0])
async def test_a_zero_reallocator_cut_is_still_usable(value):
    """review 9 H4d (control) — 0.0 is a real cut (finite, not negative)."""
    strat, _repo, req = _legacy({"targets": {"TOM": value}})
    out = await _unlock(req, "TOM")
    assert out["restored"] is True
    assert out["prelock_synthesized"] == "reallocator_cut"
    assert strat.sleeve_pct == pytest.approx(0.0)
    assert _payloads(req, "SLEEVE_UNLOCKED")[-1]["realloc_store_unreadable"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [
    float("nan"), "nan", -0.5, "-0.5", float("inf"), "inf", "-inf", True, False,
])
@pytest.mark.parametrize("realloc", [None, 0.05, 0.01])
async def test_a_nan_or_negative_prelock_record_restores_nothing(value, realloc):
    """review 9 H4d read it as no record (the legacy path rebuilt the design
    sleeve or the reallocator cut); review 12 released the lock and restored
    nothing, so a retried unlock, a relaunch or a throttle recovery could
    then raise the strategy.

    P.101 review 13 — updated: the unlock is REFUSED (409) and the lock
    kept. Nothing about the strategy changes; its record is replaced with
    min(running sleeve 0.02, design 0.08, the reallocator's own readable
    cut), i.e. 0.02, or 0.01 under a 0.01 cut (a 0.05 cut is not lower);
    OTHER's record is kept; SLEEVE_UNLOCK_REFUSED is audited and no
    SLEEVE_UNLOCKED. The next unlock is an ordinary restore of that value
    (never the design 0.08 or the 0.05 cut).

    P.101 review 14 — updated: TOM is locked, so the repair comes from the
    sleeve it is LOCKED at (0.02; round 13 used the running sleeve, which
    carries temporary cuts): min(lock 0.02, design 0.08, the reallocator's
    readable cut) — the same values here, since the lock and the running
    sleeve are both 0.02. The refusal names the source ("the sleeve it is
    locked at", no higher than design or the reallocator's cut; the whole
    409 detail is pinned) and SLEEVE_UNLOCK_REFUSED records
    `repaired_from: "lock"` and `had_lock: True`.

    P.101 review 15 — updated: the whole 409 detail is pinned in its new
    wording. "(no higher than its design sleeve or the weekly reallocator's
    cut)" read as if the cut always applied; it applies only when the
    reallocator's saved cut can be read, so the detail now says "(capped at
    its design sleeve and, when it can be read, the weekly reallocator's
    cut)". "Unlock again to release the lock and return the strategy to
    that sleeve." did not hold mid-throttle (the second unlock then leaves
    the sleeve to the throttle and its recovery restores the repair), so it
    now ends "... to that sleeve (while a drawdown-throttle tier is active,
    it returns to that sleeve when the tier recovers)." Round 14's text is
    asserted absent. Everything else about the refusal is unchanged."""
    repaired = 0.02 if realloc in (None, 0.05) else realloc
    data: dict[str, Any] = {PK: {"TOM": value, "OTHER": 0.05}}
    if realloc is not None:
        data[RK] = {"targets": {"TOM": realloc}}
    strat, repo, req = _one("TOM", 0.02, repo=_Repo(data))
    req.app.state.sleeve_allocator.lock("TOM", 0.02)

    with pytest.raises(HTTPException) as exc:
        await _unlock(req, "TOM")
    assert exc.value.status_code == 409
    assert exc.value.detail == (
        f"The lock on TOM was not released: its saved pre-lock sleeve "
        f"({repr(value)[:40]}) is not a usable number, so it was replaced with "
        f"{repaired:.4f}, the sleeve it is locked at (capped at its design "
        "sleeve and, when it can be read, the weekly reallocator's cut). Unlock "
        "again to release the lock and return the strategy to that sleeve "
        "(while a drawdown-throttle tier is active, it returns to that sleeve "
        "when the tier recovers)."
    )
    assert "no higher than" not in exc.value.detail
    # The lock stays (in memory, and the saved lock set is not rewritten).
    assert req.app.state.sleeve_allocator._operator_locks == {"TOM": pytest.approx(0.02)}
    assert repo.sets.get(LOCKS, 0) == 0
    assert strat.sleeve_pct == pytest.approx(0.02)
    # The record is repaired; the other strategy's record is kept.
    assert repo.data[PK] == {"TOM": pytest.approx(repaired), "OTHER": pytest.approx(0.05)}
    assert type(repo.data[PK]["TOM"]) is float
    assert repo.sets[PK] == 1
    refused = _payloads(req, "SLEEVE_UNLOCK_REFUSED")
    assert refused == [{
        "strategy_id": "TOM",
        "reason": "prelock_unusable",
        "raw": repr(value)[:40],
        "repaired_to": pytest.approx(repaired),
        "repaired_from": "lock",
        "had_lock": True,
        "record_saved": True,
    }]
    assert _payloads(req, "SLEEVE_UNLOCKED") == []

    # The next unlock is an ordinary restore of the repaired record.
    out = await _unlock(req, "TOM")
    assert "TOM" not in req.app.state.sleeve_allocator._operator_locks
    assert math.isfinite(strat.sleeve_pct)
    assert strat.sleeve_pct == pytest.approx(repaired)
    assert out["restored"] is True
    assert out["prelock_synthesized"] is None
    assert out["note"] == (
        f"lock released; sleeve restored to its pre-lock value {repaired:.4f} "
        "(clamped to design)."
    )
    assert repo.data[PK] == {"OTHER": pytest.approx(0.05)}
    audit = _payloads(req, "SLEEVE_UNLOCKED")[-1]
    assert audit["restored"] is True
    assert audit["pre_lock_pct"] == pytest.approx(repaired)
    assert audit["prelock_store_unreadable"] is False
    assert audit["prelock_synthesized"] is None
    assert len(_payloads(req, "SLEEVE_UNLOCK_REFUSED")) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [float("nan"), -0.5, True])
async def test_a_lock_over_an_unusable_prelock_value_records_the_running_sleeve(value):
    """review 9 H4d (control) — an unusable record is no record, not a refusal: a fresh lock records 0.04."""
    strat, repo, req = _one("TOM", 0.04, repo=_Repo({PK: {"TOM": value, "OTHER": 0.05}}))
    out = await _lock(req, "TOM", 0.02)
    assert out["applied_pct"] == pytest.approx(0.02)
    assert repo.data[PK] == {"TOM": pytest.approx(0.04), "OTHER": pytest.approx(0.05)}
    locked = _payloads(req, "SLEEVE_LOCKED")[-1]
    assert locked["prelock_kept"] is False
    out2 = await _unlock(req, "TOM")
    assert out2["prelock_synthesized"] is None
    assert strat.sleeve_pct == pytest.approx(0.04)


@pytest.mark.asyncio
async def test_a_zero_prelock_record_is_still_restored():
    """review 9 H4d (control) — a lock placed on a fully cut (0.0) sleeve restores 0.0."""
    strat, repo, req = _one("TOM", 0.0)
    await _lock(req, "TOM", 0.0)
    assert repo.data[PK] == {"TOM": pytest.approx(0.0)}
    out = await _unlock(req, "TOM")
    assert out["restored"] is True
    assert out["prelock_synthesized"] is None
    assert strat.sleeve_pct == pytest.approx(0.0)
