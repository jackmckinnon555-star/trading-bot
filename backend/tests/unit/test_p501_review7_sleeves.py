"""Round-7 review fixes — the correlation cut's marker of a released lock.

- `_clear_cut_on_lock` swallowed a failed read or write, so the marker stayed
  with nothing to say so, and a retried unlock (no lock held any more) never
  cleared it: a later lock and unlock halved the sleeve a second time. The
  failure is now in the note and the SLEEVE_UNLOCKED audit
  (`correlation_cut_lock_marker_uncleared`), and any unlock that does not
  re-derive the cut clears a stale marker (review 7 C6). A retried unlock
  whose own clear fails again is reported too (review 7 C6, strengthened).
- An unlock whose cut store could not be read kept the pre-lock record and
  the marker; a fresh lock then overwrote that record with the running (cut)
  sleeve, and its unlock re-derived the cut from it — halving again. A fresh
  lock now keeps an owed record while a listed cut still carries a released
  lock's marker (SLEEVE_LOCKED audit `prelock_kept`) (review 7 C7).
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from app.api.strategies import SleeveLockIn, lock_sleeve, unlock_sleeve
from tests.unit.test_p501_review6_sleeves import (
    _NOT_RESTORED,
    _levels,
    _legacy_lock_setup,
    _Repo,
    _request,
    _Tom,
)

_UNCLEARED = "record of the released lock could not be cleared"


def _audit(req, action: str) -> dict[str, Any]:
    payloads = req.app.state.audit_logger.payloads(action)
    assert payloads, action
    return payloads[-1]


def _recovered(repo: _Repo) -> None:
    repo.data["drawdown_throttle_state"] = {
        "mode": "PAPER", "active_level": None, "pre_throttle_sleeves": {},
    }


# ─────────── C6 — a failed marker clear is reported and heals on retry ───────────


@pytest.mark.asyncio
@pytest.mark.parametrize("failing", ["get", "set"])
async def test_a_failed_marker_clear_is_reported_and_a_retried_unlock_clears_it(failing):
    """review 7 C6 — note + audit on a failed clear; the retry (no lock held) clears; no second halving."""
    strat, repo, req = _legacy_lock_setup(slot_registered=True, throttle_active=True)
    if failing == "get":
        repo.fail_nth = {"correlation_cut_levels": {1}}
    else:
        repo.set_fail_nth = {"correlation_cut_levels": {1}}

    out = await unlock_sleeve("TOM", req)
    assert _levels(repo)["TOM"]["on_lock"] == pytest.approx(0.04)
    assert _UNCLEARED in out["note"]
    assert "call unlock again before re-locking" in out["note"]
    audit = _audit(req, "SLEEVE_UNLOCKED")
    assert audit["had_lock"] is True
    assert audit["correlation_cut_lock_marker_uncleared"] is True
    assert audit["correlation_cut_store_unreadable"] is False
    assert strat.sleeve_pct == pytest.approx(0.02)

    # The retry: the store is healthy and no lock is held any more.
    assert "TOM" not in req.app.state.sleeve_allocator._operator_locks
    out2 = await unlock_sleeve("TOM", req)
    rec = _levels(repo)["TOM"]
    assert rec["on_lock"] is None
    assert rec["level"] == pytest.approx(0.02)
    assert rec["design"] == pytest.approx(0.08)
    assert _UNCLEARED not in out2["note"]
    audit2 = _audit(req, "SLEEVE_UNLOCKED")
    assert audit2["had_lock"] is False
    assert audit2["correlation_cut_lock_marker_uncleared"] is False
    assert strat.sleeve_pct == pytest.approx(0.02)

    # The throttle recovers; a lock at design and an unlock keep the cut.
    _recovered(repo)
    lock_out = await lock_sleeve("TOM", SleeveLockIn(sleeve_pct=0.08), req)
    assert lock_out["applied_pct"] == pytest.approx(0.02)
    await unlock_sleeve("TOM", req)
    assert strat.sleeve_pct == pytest.approx(0.02)
    assert _levels(repo)["TOM"]["level"] == pytest.approx(0.02)


@pytest.mark.asyncio
async def test_an_unregistered_strategys_failed_marker_clear_heals_on_retry():
    """review 7 C6 (slot None) — the failure is reported and a retried unlock clears the marker."""
    strat, repo, req = _legacy_lock_setup(slot_registered=False, throttle_active=False)
    repo.fail_nth = {"correlation_cut_levels": {1}}

    out = await unlock_sleeve("TOM", req)
    assert _UNCLEARED in out["note"]
    assert _levels(repo)["TOM"]["on_lock"] == pytest.approx(0.04)
    assert _audit(req, "SLEEVE_UNLOCKED")["correlation_cut_lock_marker_uncleared"] is True

    out2 = await unlock_sleeve("TOM", req)
    assert _UNCLEARED not in out2["note"]
    assert _levels(repo)["TOM"]["on_lock"] is None
    assert _audit(req, "SLEEVE_UNLOCKED")["correlation_cut_lock_marker_uncleared"] is False

    # It registers later, at its cut; a lock at design and an unlock keep the cut.
    req.app.state.orchestrator.slots["TOM"] = SimpleNamespace(strategy=strat)
    await lock_sleeve("TOM", SleeveLockIn(sleeve_pct=0.08), req)
    await unlock_sleeve("TOM", req)
    assert strat.sleeve_pct == pytest.approx(0.02)


@pytest.mark.asyncio
@pytest.mark.parametrize("failing", ["get", "set"])
@pytest.mark.parametrize("registered", [True, False], ids=["throttled", "unregistered"])
async def test_a_retried_unlock_whose_own_marker_clear_fails_still_reports_it(failing, registered):
    """review 7 C6 (strengthened) — a retry (no lock held) whose clear fails again is reported; a third unlock clears it."""
    # The first unlock's clear fails (had_lock True), and so does the retry's
    # (had_lock False). Reporting only when a lock was held would tell the
    # operator the retry worked while the marker is still on the record.
    strat, repo, req = _legacy_lock_setup(slot_registered=registered, throttle_active=registered)
    if failing == "get":
        repo.fail_nth = {"correlation_cut_levels": {1, 2}}
    else:
        repo.set_fail_nth = {"correlation_cut_levels": {1, 2}}

    out = await asyncio.wait_for(unlock_sleeve("TOM", req), 5)
    assert _UNCLEARED in out["note"]
    assert _audit(req, "SLEEVE_UNLOCKED")["had_lock"] is True
    assert _audit(req, "SLEEVE_UNLOCKED")["correlation_cut_lock_marker_uncleared"] is True

    out2 = await asyncio.wait_for(unlock_sleeve("TOM", req), 5)
    # This retry's own clear was attempted, and failed.
    attempts = repo.gets if failing == "get" else repo.sets
    assert attempts["correlation_cut_levels"] == 2
    assert _levels(repo)["TOM"]["on_lock"] == pytest.approx(0.04)
    assert _UNCLEARED in out2["note"]
    assert "call unlock again before re-locking" in out2["note"]
    audit2 = _audit(req, "SLEEVE_UNLOCKED")
    assert audit2["had_lock"] is False
    assert audit2["correlation_cut_lock_marker_uncleared"] is True
    assert audit2["correlation_cut_store_unreadable"] is False

    # The store heals: the third unlock clears the marker and drops the suffix.
    out3 = await asyncio.wait_for(unlock_sleeve("TOM", req), 5)
    rec = _levels(repo)["TOM"]
    assert rec["on_lock"] is None
    assert rec["level"] == pytest.approx(0.02)
    assert rec["design"] == pytest.approx(0.08)
    assert _UNCLEARED not in out3["note"]
    audit3 = _audit(req, "SLEEVE_UNLOCKED")
    assert audit3["had_lock"] is False
    assert audit3["correlation_cut_lock_marker_uncleared"] is False
    assert strat.sleeve_pct == pytest.approx(0.02)


@pytest.mark.asyncio
@pytest.mark.parametrize("store", ["no_on_lock", "no_levels", "unparseable", "no_repo"])
async def test_an_unlock_with_no_marker_to_clear_reports_nothing(store):
    """review 7 C6 — nothing to clear reads as success: no note suffix, audit flag False (present)."""
    # Every early return of _clear_cut_on_lock: a record without a marker, no
    # levels map, an unusable record, and no engine_state at all. Reading any
    # of them as a failure would warn on every such unlock.
    strat, repo, req = _legacy_lock_setup(
        slot_registered=store != "no_repo", throttle_active=True,
    )
    if store == "no_on_lock":
        repo.data["correlation_cut_levels"] = {"TOM": {"level": 0.02, "design": 0.08}}
    elif store == "no_levels":
        del repo.data["correlation_cut_levels"]
    elif store == "unparseable":
        repo.data["correlation_cut_levels"] = {"TOM": "garbage"}
    else:
        req.app.state.engine_state_repo = None
    levels_before = repo.data.get("correlation_cut_levels")

    out = await unlock_sleeve("TOM", req)
    assert _UNCLEARED not in out["note"]
    audit = _audit(req, "SLEEVE_UNLOCKED")
    assert "correlation_cut_lock_marker_uncleared" in audit
    assert audit["correlation_cut_lock_marker_uncleared"] is False
    assert audit["correlation_cut_store_unreadable"] is False
    assert repo.data.get("correlation_cut_levels") == levels_before
    assert repo.sets.get("correlation_cut_levels", 0) == 0
    assert strat.sleeve_pct == pytest.approx(0.02)


@pytest.mark.asyncio
async def test_a_retry_after_an_unreadable_cut_store_still_rederives_rather_than_clears():
    """review 7 C6 (guard) — the cut_unreadable gate stays: the retry re-derives from the kept pre-lock."""
    strat = _Tom()
    repo = _Repo()
    req = _request(slots={"TOM": SimpleNamespace(strategy=strat)}, repo=repo)
    await lock_sleeve("TOM", SleeveLockIn(sleeve_pct=0.04), req)  # pre-lock 0.08
    repo.data.update({
        "correlation_cuts_applied": ["TOM"],
        "correlation_cut_levels": {"TOM": {"level": 0.02, "design": 0.08, "on_lock": 0.04}},
    })
    strat.sleeve_pct = 0.02

    repo.fail_keys = {"correlation_cuts_applied"}
    out = await unlock_sleeve("TOM", req)
    assert _NOT_RESTORED in out["note"]
    assert _UNCLEARED not in out["note"]
    assert _levels(repo)["TOM"]["on_lock"] == pytest.approx(0.04)
    audit = _audit(req, "SLEEVE_UNLOCKED")
    assert audit["correlation_cut_store_unreadable"] is True
    assert audit["correlation_cut_lock_marker_uncleared"] is False

    repo.fail_keys = set()
    out2 = await unlock_sleeve("TOM", req)  # no lock held
    assert out2["restored"] is True
    assert strat.sleeve_pct == pytest.approx(0.04)
    assert _levels(repo)["TOM"] == {
        "level": pytest.approx(0.04), "design": pytest.approx(0.08), "on_lock": None,
    }


# ────────── C7 — a fresh lock keeps the pre-lock record an unlock still owes ──────────


async def _unreadable_unlock_after_a_cut_on_the_lock():
    """Lock 0.04 (pre-lock 0.08), a cut halves it, then an unlock with the
    cut store unreadable keeps the pre-lock and the marker."""
    strat = _Tom()
    repo = _Repo()
    req = _request(slots={"TOM": SimpleNamespace(strategy=strat)}, repo=repo)
    await lock_sleeve("TOM", SleeveLockIn(sleeve_pct=0.04), req)
    repo.data.update({
        "correlation_cuts_applied": ["TOM"],
        "correlation_cut_levels": {"TOM": {"level": 0.02, "design": 0.08, "on_lock": 0.04}},
    })
    strat.sleeve_pct = 0.02

    repo.fail_keys = {"correlation_cuts_applied"}
    out = await unlock_sleeve("TOM", req)
    assert out["restored"] is False
    assert repo.data["sleeve_operator_prelock"] == {"TOM": pytest.approx(0.08)}
    assert _levels(repo)["TOM"]["on_lock"] == pytest.approx(0.04)
    return strat, repo, req


@pytest.mark.asyncio
async def test_a_new_lock_after_an_unreadable_unlock_keeps_the_owed_prelock():
    """review 7 C7 — re-lock instead of retrying: the owed 0.08 is kept, the next unlock gives 0.04 not 0.01."""
    strat, repo, req = await _unreadable_unlock_after_a_cut_on_the_lock()
    repo.fail_keys = set()

    out = await lock_sleeve("TOM", SleeveLockIn(sleeve_pct=0.08), req)
    assert out["applied_pct"] == pytest.approx(0.02)  # the cut still caps the lock
    assert strat.sleeve_pct == pytest.approx(0.02)
    assert repo.data["sleeve_operator_prelock"] == {"TOM": pytest.approx(0.08)}
    locked = _audit(req, "SLEEVE_LOCKED")
    assert locked["prelock_kept"] is True
    assert locked["before_pct"] == pytest.approx(0.02)

    out2 = await unlock_sleeve("TOM", req)
    assert out2["restored"] is True
    assert strat.sleeve_pct == pytest.approx(0.04)
    rec = _levels(repo)["TOM"]
    assert rec["level"] == pytest.approx(0.04)
    assert rec["on_lock"] is None
    assert "TOM" not in repo.data["sleeve_operator_prelock"]


@pytest.mark.asyncio
async def test_a_new_lock_below_the_cut_after_an_unreadable_unlock_restores_the_owed_cut():
    """review 7 C7 (lock below the cut) — the owed pre-lock is still restored to half of it."""
    strat, repo, req = await _unreadable_unlock_after_a_cut_on_the_lock()
    repo.fail_keys = set()

    await lock_sleeve("TOM", SleeveLockIn(sleeve_pct=0.01), req)
    assert strat.sleeve_pct == pytest.approx(0.01)
    assert _audit(req, "SLEEVE_LOCKED")["prelock_kept"] is True

    await unlock_sleeve("TOM", req)
    assert strat.sleeve_pct == pytest.approx(0.04)


@pytest.mark.asyncio
async def test_a_lingering_prelock_without_a_released_lock_marker_is_replaced():
    """review 7 C7 (fail-safe) — no marker evidence: the running sleeve is recorded, never the stale 0.08."""
    strat = _Tom()
    strat.sleeve_pct = 0.04  # cut after the stray entry was left
    repo = _Repo({"sleeve_operator_prelock": {"TOM": 0.08}})
    req = _request(slots={"TOM": SimpleNamespace(strategy=strat)}, repo=repo)

    await lock_sleeve("TOM", SleeveLockIn(sleeve_pct=0.02), req)
    assert repo.data["sleeve_operator_prelock"] == {"TOM": pytest.approx(0.04)}
    assert _audit(req, "SLEEVE_LOCKED")["prelock_kept"] is False

    await unlock_sleeve("TOM", req)
    assert strat.sleeve_pct == pytest.approx(0.04)


@pytest.mark.asyncio
async def test_a_lock_with_an_unreadable_store_replaces_a_kept_prelock_and_never_raises():
    """review 7 C7 (fail-safe) — an unreadable store is no evidence: the running sleeve is recorded."""
    strat, repo, req = await _unreadable_unlock_after_a_cut_on_the_lock()
    # The store is still unreadable at the re-lock.

    out = await lock_sleeve("TOM", SleeveLockIn(sleeve_pct=0.08), req)
    assert strat.sleeve_pct == pytest.approx(0.02)
    assert out["applied_pct"] == pytest.approx(0.02)
    assert repo.data["sleeve_operator_prelock"] == {"TOM": pytest.approx(0.02)}
    assert _audit(req, "SLEEVE_LOCKED")["prelock_kept"] is False


@pytest.mark.asyncio
async def test_a_marker_on_an_unlisted_record_does_not_keep_a_prelock():
    """review 7 C7 (fail-safe) — an unlisted cut is no evidence: keeping 0.08 there would raise the sleeve."""
    strat = _Tom()
    strat.sleeve_pct = 0.02
    repo = _Repo({
        "sleeve_operator_prelock": {"TOM": 0.08},
        "correlation_cuts_applied": [],
        "correlation_cut_levels": {"TOM": {"level": 0.02, "design": 0.08, "on_lock": 0.04}},
    })
    req = _request(slots={"TOM": SimpleNamespace(strategy=strat)}, repo=repo)

    await lock_sleeve("TOM", SleeveLockIn(sleeve_pct=0.02), req)
    assert repo.data["sleeve_operator_prelock"] == {"TOM": pytest.approx(0.02)}
    assert _audit(req, "SLEEVE_LOCKED")["prelock_kept"] is False

    await unlock_sleeve("TOM", req)
    assert strat.sleeve_pct == pytest.approx(0.02)


@pytest.mark.asyncio
async def test_a_listed_cut_with_no_lock_marker_does_not_keep_a_stray_prelock():
    """review 7 C7 (fail-safe) — a listed cut without on_lock is no evidence: keeping 0.08 would raise 0.03 to 0.06."""
    strat = _Tom()
    strat.sleeve_pct = 0.03  # below the cut: something else cut it further
    repo = _Repo({
        "sleeve_operator_prelock": {"TOM": 0.08},
        "correlation_cuts_applied": ["TOM"],
        "correlation_cut_levels": {"TOM": {"level": 0.06, "design": 0.08}},
    })
    req = _request(slots={"TOM": SimpleNamespace(strategy=strat)}, repo=repo)

    await lock_sleeve("TOM", SleeveLockIn(sleeve_pct=0.02), req)
    assert repo.data["sleeve_operator_prelock"] == {"TOM": pytest.approx(0.03)}
    assert _audit(req, "SLEEVE_LOCKED")["prelock_kept"] is False

    await unlock_sleeve("TOM", req)
    assert strat.sleeve_pct == pytest.approx(0.03)


@pytest.mark.asyncio
async def test_a_released_lock_marker_with_no_prelock_record_records_the_running_sleeve():
    """review 7 C7 (fail-safe) — the marker alone keeps nothing: with no record owed, unlock never raises above the running sleeve."""
    # A legacy lock at 0.06 (no pre-lock record) was halved to 0.03 by a cut,
    # then released by an unlock whose marker clear failed (C6); the operator
    # re-locks instead of retrying. There is no owed record to keep, so the
    # running sleeve is recorded. Keeping "nothing" would let the unlock
    # synthesize the design sleeve and re-derive the cut above 0.03.
    strat = _Tom()
    strat.sleeve_pct = 0.03
    repo = _Repo({
        "correlation_cuts_applied": ["TOM"],
        "correlation_cut_levels": {"TOM": {"level": 0.03, "design": 0.08, "on_lock": 0.06}},
    })
    req = _request(slots={"TOM": SimpleNamespace(strategy=strat)}, repo=repo)

    await lock_sleeve("TOM", SleeveLockIn(sleeve_pct=0.02), req)
    assert strat.sleeve_pct == pytest.approx(0.02)
    assert repo.data["sleeve_operator_prelock"] == {"TOM": pytest.approx(0.03)}
    assert _audit(req, "SLEEVE_LOCKED")["prelock_kept"] is False

    await unlock_sleeve("TOM", req)
    # Never above the sleeve it ran at before the lock. (It ends at 0.015:
    # the second halving the C6 note warns about when unlock is not retried.)
    assert strat.sleeve_pct <= 0.03 + 1e-9
    assert _audit(req, "SLEEVE_UNLOCKED")["prelock_synthesized"] is None


@pytest.mark.asyncio
async def test_a_relock_while_still_locked_keeps_the_first_prelock_without_consulting_the_cut():
    """review 7 C7 (control) — an already-locked re-lock never rewrites the pre-lock or reports prelock_kept."""
    _strat, repo, req = await _unreadable_unlock_after_a_cut_on_the_lock()
    repo.fail_keys = set()
    await lock_sleeve("TOM", SleeveLockIn(sleeve_pct=0.08), req)  # keeps 0.08

    out = await lock_sleeve("TOM", SleeveLockIn(sleeve_pct=0.06), req)
    assert out["applied_pct"] == pytest.approx(0.02)
    assert repo.data["sleeve_operator_prelock"] == {"TOM": pytest.approx(0.08)}
    assert _audit(req, "SLEEVE_LOCKED")["prelock_kept"] is False
