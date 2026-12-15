"""Round-8 review fixes — an unreadable pre-lock (or reallocator) store (review 8 G6).

- `_read_prelock` read a failed engine_state read as {} (no records). Lock
  and unlock wrote that back, erasing every strategy's pre-lock record (the
  review 7 C7 owed record included), and unlock rebuilt the design sleeve
  for a record that was only unreadable, with a note calling it a lock
  "placed before this build". It now returns None: nothing is written
  back, unlock restores and rebuilds nothing, keeps the cut's lock marker
  for the retry, and the note and the audit (`prelock_store_unreadable`)
  say so.
- The rebuilt restore for a lock with no record read a failed read of the
  reallocator's saved cut as "no cut" and restored the design sleeve above
  it. It now restores nothing (`realloc_store_unreadable`).
- Controls: a stored pre-lock value that is not a usable map still reads as
  "no records" (only a failed READ is unreadable).
- Pinned in review 9 (round-8 test gaps): while the pre-lock read fails,
  unlock rebuilds nothing even from a READABLE reallocator cut; and no
  engine_state store at all reads as "no records", not unreadable, for a
  registered slot (the legacy design rebuild still happens).
"""
from __future__ import annotations

import asyncio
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
from tests.unit.test_p501_review7_sleeves import (
    _unreadable_unlock_after_a_cut_on_the_lock,
)

PK = "sleeve_operator_prelock"
RK = "sleeve_realloc_applied"
LK = "correlation_cut_levels"
_PRELOCK_UNREAD = "the pre-lock record could not be read"
_REALLOC_UNREAD = "reallocator's saved cut could not be read"


async def _lock(req, sid: str, pct: float) -> dict[str, Any]:
    return await asyncio.wait_for(lock_sleeve(sid, SleeveLockIn(sleeve_pct=pct), req), 5)


async def _unlock(req, sid: str) -> dict[str, Any]:
    return await asyncio.wait_for(unlock_sleeve(sid, req), 5)


def _audit(req, action: str) -> dict[str, Any]:
    payloads = req.app.state.audit_logger.payloads(action)
    assert payloads, action
    return payloads[-1]


def _fail_next_read(repo: _Repo, key: str) -> int:
    """Fail only the next get of `key`; returns that read's number."""
    n = repo.gets.get(key, 0) + 1
    repo.fail_nth = {key: {n}}
    return n


def _two(repo: _Repo | None = None):
    a, b = _Tom("A"), _Tom("B")
    repo = repo if repo is not None else _Repo()
    req = _request(
        slots={"A": SimpleNamespace(strategy=a), "B": SimpleNamespace(strategy=b)},
        repo=repo,
    )
    return a, b, repo, req


# ─────────── an unreadable pre-lock store on unlock ───────────


@pytest.mark.asyncio
async def test_an_unlock_whose_prelock_read_fails_restores_nothing_and_erases_no_record():
    """review 8 G6 — no rebuilt design restore, no {} written back; B keeps 0.04, the retry restores A."""
    a, b, repo, req = _two()
    b.sleeve_pct = 0.04  # a cut nothing persists for unlock to consult
    await _lock(req, "A", 0.02)
    await _lock(req, "B", 0.02)
    assert repo.data[PK] == {"A": pytest.approx(0.08), "B": pytest.approx(0.04)}
    sets_before = repo.sets.get(PK, 0)

    n = _fail_next_read(repo, PK)
    out = await _unlock(req, "A")
    assert repo.gets[PK] == n  # the failed read was unlock's own
    assert "A" not in req.app.state.sleeve_allocator._operator_locks
    assert a.sleeve_pct == pytest.approx(0.02)
    assert out["restored"] is False
    assert out["prelock_synthesized"] is None
    assert _PRELOCK_UNREAD in out["note"]
    assert "Call unlock again to finish" in out["note"]
    assert "before this build" not in out["note"]
    # Nothing written back: both records survive, and no write was attempted.
    assert repo.data[PK] == {"A": pytest.approx(0.08), "B": pytest.approx(0.04)}
    assert repo.sets.get(PK, 0) == sets_before
    audit = _audit(req, "SLEEVE_UNLOCKED")
    assert audit["prelock_store_unreadable"] is True
    assert audit["realloc_store_unreadable"] is False
    assert audit["prelock_synthesized"] is None
    assert audit["pre_lock_pct"] is None
    assert audit["restored"] is False
    assert audit["had_lock"] is True

    # B's record survived: its unlock restores 0.04, not the design 0.08.
    out_b = await _unlock(req, "B")
    assert b.sleeve_pct == pytest.approx(0.04)
    assert out_b["restored"] is True
    assert out_b["prelock_synthesized"] is None
    assert _audit(req, "SLEEVE_UNLOCKED")["prelock_store_unreadable"] is False

    # As the note says: the retry (no lock held) restores A from its record.
    out2 = await _unlock(req, "A")
    assert out2["restored"] is True
    assert out2["prelock_synthesized"] is None
    assert _PRELOCK_UNREAD not in out2["note"]
    assert a.sleeve_pct == pytest.approx(0.08)
    assert repo.data[PK] == {}
    assert _audit(req, "SLEEVE_UNLOCKED")["had_lock"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("record", [True, False])
async def test_an_unlock_whose_prelock_read_fails_rebuilds_nothing_from_a_readable_reallocator_cut(record):
    """review 8 G6 (pinned in review 9) — RK {TOM: 0.05} is readable, but no restore is rebuilt while the pre-lock read fails."""
    strat = _Tom()
    repo = _Repo({RK: {"targets": {"TOM": 0.05}}})
    req = _request(slots={"TOM": SimpleNamespace(strategy=strat)}, repo=repo)
    if record:
        await _lock(req, "TOM", 0.02)  # record 0.08
        assert repo.data[PK] == {"TOM": pytest.approx(0.08)}
    else:
        strat.sleeve_pct = 0.02
        req.app.state.sleeve_allocator.lock("TOM", 0.02)  # no pre-lock record
    pk_sets = repo.sets.get(PK, 0)

    n = _fail_next_read(repo, PK)
    out = await _unlock(req, "TOM")
    assert repo.gets[PK] == n  # the failed read was unlock's own
    assert "TOM" not in req.app.state.sleeve_allocator._operator_locks
    assert strat.sleeve_pct == pytest.approx(0.02)  # never the reallocator's 0.05
    assert out["restored"] is False
    assert out["prelock_synthesized"] is None
    assert _PRELOCK_UNREAD in out["note"]
    assert "reallocator's own" not in out["note"]
    assert repo.sets.get(PK, 0) == pk_sets
    audit = _audit(req, "SLEEVE_UNLOCKED")
    assert audit["prelock_store_unreadable"] is True
    assert audit["realloc_store_unreadable"] is False
    assert audit["prelock_synthesized"] is None
    assert audit["pre_lock_pct"] is None
    assert audit["restored"] is False

    # The retry restores from the record when there is one, else from the cut.
    out2 = await _unlock(req, "TOM")
    assert out2["restored"] is True
    if record:
        assert out2["prelock_synthesized"] is None
        assert "TOM" not in repo.data[PK]
    else:
        assert out2["prelock_synthesized"] == "reallocator_cut"
        assert strat.sleeve_pct == pytest.approx(0.05)


@pytest.mark.asyncio
async def test_an_unlock_whose_prelock_read_fails_keeps_the_cut_marker_for_the_retry():
    """review 8 G6 — the lock's cut marker is neither cleared nor re-derived from design; the retry re-derives 0.06 x 0.5."""
    strat = _Tom()
    strat.sleeve_pct = 0.06
    repo = _Repo()
    req = _request(slots={"TOM": SimpleNamespace(strategy=strat)}, repo=repo)
    await _lock(req, "TOM", 0.04)  # pre-lock 0.06
    repo.data.update({
        "correlation_cuts_applied": ["TOM"],
        LK: {"TOM": {"level": 0.02, "design": 0.08, "on_lock": 0.04}},
    })
    strat.sleeve_pct = 0.02

    _fail_next_read(repo, PK)
    out = await _unlock(req, "TOM")
    assert strat.sleeve_pct == pytest.approx(0.02)
    assert out["restored"] is False
    assert _PRELOCK_UNREAD in out["note"]
    assert _levels(repo)["TOM"] == {
        "level": pytest.approx(0.02), "design": pytest.approx(0.08), "on_lock": pytest.approx(0.04),
    }
    assert repo.sets.get(LK, 0) == 0
    assert repo.data[PK] == {"TOM": pytest.approx(0.06)}
    audit = _audit(req, "SLEEVE_UNLOCKED")
    assert audit["prelock_store_unreadable"] is True
    assert audit["correlation_cut_lock_marker_uncleared"] is False
    assert audit["correlation_cut_store_unreadable"] is False

    out2 = await _unlock(req, "TOM")
    assert out2["restored"] is True
    assert out2["prelock_synthesized"] is None
    assert strat.sleeve_pct == pytest.approx(0.03)  # never the design-based 0.04
    assert _levels(repo)["TOM"] == {
        "level": pytest.approx(0.03), "design": pytest.approx(0.08), "on_lock": None,
    }
    assert "TOM" not in repo.data[PK]


@pytest.mark.asyncio
async def test_an_unlock_mid_throttle_whose_prelock_read_fails_keeps_the_record_and_the_snapshot():
    """review 8 G6 (throttle) — the record is not erased; the retry still rewrites the recovery snapshot to it."""
    strat = _Tom()
    repo = _Repo()
    req = _request(slots={"TOM": SimpleNamespace(strategy=strat)}, repo=repo)
    await _lock(req, "TOM", 0.04)  # pre-lock 0.08
    repo.data["drawdown_throttle_state"] = {
        "mode": "PAPER", "active_level": "L1", "pre_throttle_sleeves": {"TOM": 0.04},
    }
    strat.sleeve_pct = 0.02

    _fail_next_read(repo, PK)
    out = await _unlock(req, "TOM")
    assert strat.sleeve_pct == pytest.approx(0.02)
    assert out["snapshot_rewritten"] is False
    assert _PRELOCK_UNREAD in out["note"]
    assert "RECOVERY" not in out["note"]
    assert repo.data["drawdown_throttle_state"]["pre_throttle_sleeves"] == {"TOM": pytest.approx(0.04)}
    assert repo.data[PK] == {"TOM": pytest.approx(0.08)}
    audit = _audit(req, "SLEEVE_UNLOCKED")
    assert audit["prelock_store_unreadable"] is True
    assert audit["throttle_active"] is True

    out2 = await _unlock(req, "TOM")
    assert out2["snapshot_rewritten"] is True
    assert repo.data["drawdown_throttle_state"]["pre_throttle_sleeves"] == {"TOM": pytest.approx(0.08)}
    assert strat.sleeve_pct == pytest.approx(0.02)  # left to the throttle
    assert "TOM" not in repo.data[PK]


@pytest.mark.asyncio
async def test_an_unregistered_unlock_whose_prelock_read_fails_changes_no_record():
    """review 8 G6 (slot None) — no write-back and no marker clear; the retry finishes both."""
    _strat, repo, req = _legacy_lock_setup(slot_registered=False, throttle_active=False)
    repo.data[PK] = {"OTHER": 0.05}

    _fail_next_read(repo, PK)
    out = await _unlock(req, "TOM")
    assert _PRELOCK_UNREAD in out["note"]
    assert "not registered, so nothing was written" not in out["note"]
    assert repo.data[PK] == {"OTHER": pytest.approx(0.05)}
    assert repo.sets.get(PK, 0) == 0
    assert _levels(repo)["TOM"]["on_lock"] == pytest.approx(0.04)
    assert repo.sets.get(LK, 0) == 0
    audit = _audit(req, "SLEEVE_UNLOCKED")
    assert audit["prelock_store_unreadable"] is True
    assert audit["correlation_cut_lock_marker_uncleared"] is False

    out2 = await _unlock(req, "TOM")
    assert _PRELOCK_UNREAD not in out2["note"]
    assert _levels(repo)["TOM"]["on_lock"] is None
    assert _levels(repo)["TOM"]["level"] == pytest.approx(0.02)
    assert repo.data[PK] == {"OTHER": pytest.approx(0.05)}
    assert _audit(req, "SLEEVE_UNLOCKED")["prelock_store_unreadable"] is False


# ─────────── an unreadable pre-lock store on lock ───────────


@pytest.mark.asyncio
@pytest.mark.parametrize("requested", [0.03, 0.12])
async def test_a_lock_whose_prelock_read_fails_is_refused_and_keeps_other_records(requested):
    """review 8 G6 (lock) + review 9 H4a — refused (503): no lock, no sleeve change, no {id: before} overwrite."""
    # P.101 review 9 — this lock used to apply with its pre-lock sleeve
    # unrecorded (only a response note the UI never shows said so), and its
    # unlock then rebuilt the design sleeve above that sleeve.
    _a, b, repo, req = _two()
    c = _Tom("C")
    req.app.state.orchestrator.slots["C"] = SimpleNamespace(strategy=c)
    b.sleeve_pct = 0.04
    await _lock(req, "B", 0.02)
    assert repo.data[PK] == {"B": pytest.approx(0.04)}
    sets_before = repo.sets.get(PK, 0)

    n = _fail_next_read(repo, PK)
    with pytest.raises(HTTPException) as exc:
        await _lock(req, "C", requested)
    assert exc.value.status_code == 503
    assert repo.gets[PK] == n
    assert c.sleeve_pct == pytest.approx(0.08)
    assert "C" not in req.app.state.sleeve_allocator._operator_locks
    assert repo.data[PK] == {"B": pytest.approx(0.04)}
    assert repo.sets.get(PK, 0) == sets_before
    assert "(0.0800)" in exc.value.detail  # the pre-lock sleeve it could not record
    # P.101 review 10 — the refusal names the ways to cut risk now.
    assert "disable it or pause trading" in exc.value.detail
    assert _audit(req, "SLEEVE_LOCK_REFUSED")["reason"] == "prelock_store_unreadable"
    assert _audit(req, "SLEEVE_LOCKED")["strategy_id"] == "B"

    await _unlock(req, "B")
    assert b.sleeve_pct == pytest.approx(0.04)


@pytest.mark.asyncio
async def test_another_locks_failed_prelock_read_keeps_the_record_an_unlock_owes():
    """review 8 G6 (C7) — X's lock no longer erases TOM's owed 0.08, so TOM ends at 0.04, not 0.01."""
    strat, repo, req = await _unreadable_unlock_after_a_cut_on_the_lock()
    repo.fail_keys = set()
    req.app.state.orchestrator.slots["X"] = SimpleNamespace(strategy=_Tom("X"))

    _fail_next_read(repo, PK)
    # P.101 review 9 — X's lock is refused now; it still erases nothing.
    with pytest.raises(HTTPException):
        await _lock(req, "X", 0.04)
    assert "X" not in req.app.state.sleeve_allocator._operator_locks
    assert repo.data[PK] == {"TOM": pytest.approx(0.08)}

    out = await _lock(req, "TOM", 0.08)
    assert out["applied_pct"] == pytest.approx(0.02)
    assert _audit(req, "SLEEVE_LOCKED")["prelock_kept"] is True
    await _unlock(req, "TOM")
    assert strat.sleeve_pct == pytest.approx(0.04)
    assert _levels(repo)["TOM"]["level"] == pytest.approx(0.04)


# ─────────── the reallocator's saved cut cannot be read ───────────


@pytest.mark.asyncio
@pytest.mark.parametrize("target", [0.05, None])
async def test_a_legacy_unlock_whose_reallocator_read_fails_restores_nothing(target):
    """review 8 G6 — no rebuilt design restore above an unread reallocator cut; the retry rebuilds from it."""
    strat = _Tom()
    strat.sleeve_pct = 0.02
    repo = _Repo({RK: {"targets": {"TOM": target}}} if target is not None else {})
    req = _request(slots={"TOM": SimpleNamespace(strategy=strat)}, repo=repo)
    req.app.state.sleeve_allocator.lock("TOM", 0.02)  # no pre-lock record

    n = _fail_next_read(repo, RK)
    out = await _unlock(req, "TOM")
    assert repo.gets[RK] == n
    assert strat.sleeve_pct == pytest.approx(0.02)
    assert out["restored"] is False
    assert out["prelock_synthesized"] is None
    assert _REALLOC_UNREAD in out["note"]
    assert "before this build" not in out["note"]
    audit = _audit(req, "SLEEVE_UNLOCKED")
    assert audit["realloc_store_unreadable"] is True
    assert audit["prelock_store_unreadable"] is False
    assert audit["prelock_synthesized"] is None

    out2 = await _unlock(req, "TOM")
    assert out2["restored"] is True
    assert _audit(req, "SLEEVE_UNLOCKED")["realloc_store_unreadable"] is False
    if target is None:
        assert out2["prelock_synthesized"] == "design"
        assert strat.sleeve_pct == pytest.approx(0.08)
    else:
        assert out2["prelock_synthesized"] == "reallocator_cut"
        assert strat.sleeve_pct == pytest.approx(0.05)


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["garbage", None, [0.05]])
async def test_an_unusable_reallocator_cut_never_rebuilds_the_design_sleeve(value):
    """review 8 G6 — a saved cut that is not a number reads as unreadable: nothing is restored above it."""
    strat = _Tom()
    strat.sleeve_pct = 0.02
    repo = _Repo({RK: {"targets": {"TOM": value}}})
    req = _request(slots={"TOM": SimpleNamespace(strategy=strat)}, repo=repo)
    req.app.state.sleeve_allocator.lock("TOM", 0.02)  # no pre-lock record

    out = await _unlock(req, "TOM")
    assert strat.sleeve_pct == pytest.approx(0.02)
    assert out["restored"] is False
    assert out["prelock_synthesized"] is None
    audit = _audit(req, "SLEEVE_UNLOCKED")
    assert audit["realloc_store_unreadable"] is True
    assert audit["prelock_store_unreadable"] is False


@pytest.mark.asyncio
async def test_a_legacy_unlock_whose_reallocator_read_fails_keeps_the_cut_marker():
    """review 8 G6 — the marker stays for the retry, which re-derives design x 0.5 as a fault-free legacy unlock does."""
    strat, repo, req = _legacy_lock_setup(slot_registered=True, throttle_active=False)

    _fail_next_read(repo, RK)
    out = await _unlock(req, "TOM")
    assert strat.sleeve_pct == pytest.approx(0.02)
    assert _levels(repo)["TOM"]["on_lock"] == pytest.approx(0.04)
    assert repo.sets.get(LK, 0) == 0
    audit = _audit(req, "SLEEVE_UNLOCKED")
    assert audit["correlation_cut_lock_marker_uncleared"] is False
    assert audit["realloc_store_unreadable"] is True
    assert out["restored"] is False

    out2 = await _unlock(req, "TOM")
    assert out2["prelock_synthesized"] == "design"
    assert strat.sleeve_pct == pytest.approx(0.04)
    assert _levels(repo)["TOM"] == {
        "level": pytest.approx(0.04), "design": pytest.approx(0.08), "on_lock": None,
    }


# ─────────────────────────────── controls ───────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(("stored", "others"), [
    ("garbage", {}),
    ([0.08], {}),
    ({"TOM": "junk", "OTHER": 0.05}, {"OTHER": 0.05}),
])
async def test_an_unusable_prelock_value_still_reads_as_no_records(stored, others):
    """review 8 G6 (control) — only a failed READ is unreadable; an unusable value is replaced as before."""
    strat = _Tom()
    strat.sleeve_pct = 0.04
    repo = _Repo({PK: stored})
    req = _request(slots={"TOM": SimpleNamespace(strategy=strat)}, repo=repo)

    out = await _lock(req, "TOM", 0.02)
    assert repo.data[PK] == {"TOM": pytest.approx(0.04), **others}
    assert "note" not in out
    locked = _audit(req, "SLEEVE_LOCKED")
    assert locked["prelock_store_unreadable"] is False
    assert locked["prelock_kept"] is False

    out2 = await _unlock(req, "TOM")
    assert out2["restored"] is True
    assert out2["prelock_synthesized"] is None
    assert strat.sleeve_pct == pytest.approx(0.04)
    assert repo.data[PK] == others
    audit = _audit(req, "SLEEVE_UNLOCKED")
    assert audit["prelock_store_unreadable"] is False
    assert audit["realloc_store_unreadable"] is False


@pytest.mark.asyncio
async def test_an_unlock_with_no_record_and_a_readable_store_still_rebuilds_the_restore():
    """review 8 G6 (control) — a readable, empty pre-lock store is no fault: the legacy restore is rebuilt as before."""
    strat = _Tom()
    strat.sleeve_pct = 0.02
    repo = _Repo({RK: {"targets": {"OTHER": 0.01}}})
    req = _request(slots={"TOM": SimpleNamespace(strategy=strat)}, repo=repo)
    req.app.state.sleeve_allocator.lock("TOM", 0.02)  # no pre-lock record

    out = await _unlock(req, "TOM")
    assert out["restored"] is True
    assert out["prelock_synthesized"] == "design"
    assert strat.sleeve_pct == pytest.approx(0.08)
    audit = _audit(req, "SLEEVE_UNLOCKED")
    assert audit["prelock_store_unreadable"] is False
    assert audit["realloc_store_unreadable"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["legacy_lock", "lock_endpoint"])
async def test_no_engine_state_store_reads_as_no_records_for_a_registered_slot(how):
    """review 8 G6 (control, pinned in review 9) — no store is not an unreadable one: the legacy design rebuild still happens."""
    strat = _Tom()
    req = _request(slots={"TOM": SimpleNamespace(strategy=strat)})
    req.app.state.engine_state_repo = None
    if how == "legacy_lock":
        strat.sleeve_pct = 0.02
        req.app.state.sleeve_allocator.lock("TOM", 0.02)  # no pre-lock record
    else:
        out_lock = await _lock(req, "TOM", 0.02)  # nothing to record it in
        assert out_lock["applied_pct"] == pytest.approx(0.02)
        assert strat.sleeve_pct == pytest.approx(0.02)
        assert _audit(req, "SLEEVE_LOCKED")["prelock_store_unreadable"] is False

    out = await _unlock(req, "TOM")
    assert out["restored"] is True
    assert out["prelock_synthesized"] == "design"
    assert strat.sleeve_pct == pytest.approx(0.08)
    assert _PRELOCK_UNREAD not in out["note"]
    assert "Call unlock again" not in out["note"]
    audit = _audit(req, "SLEEVE_UNLOCKED")
    assert audit["had_lock"] is True
    assert audit["prelock_store_unreadable"] is False
    assert audit["realloc_store_unreadable"] is False
