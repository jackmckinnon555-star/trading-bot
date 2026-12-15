"""P.101 review 12 — saved sleeve values that are not usable, held at 0 once and said so.

- The relaunch rewire (`settings._rewire_sleeve_locks`, called by lifespan
  with a boot-shaped state) holds a strategy whose saved operator lock is not
  a usable number at 0 — now including a lock ABOVE 1.0, which the real
  SleeveAllocator refuses (silently, so the strategy ran at its design
  sleeve). It audits SLEEVE_LOCK_UNUSABLE_ON_REWIRE once and saves the 0 pin
  (other locks unchanged), so the next boot reads a usable lock and writes no
  further audit row. The lifespan boot call now passes the audit logger (the
  row was never written at boot).
- An unusable saved reallocator cut is held at 0 as before, and now audited
  once (SLEEVE_REALLOC_TARGET_UNUSABLE_ON_REWIRE) with 0.0 saved in its place;
  an operator lock still wins over a saved cut.
- LifecycleManager._operator_locks reads a lock above 1.0 as 0.
- Unlock over a saved pre-lock sleeve that is not a usable number restores
  nothing (round 11 read it as 0 and reported a restore), says so, drops only
  that strategy's record, and keeps every other strategy's raw record exactly
  as it was (lock and unlock write-backs rewrote them as 0). The correlation
  cut's record is not re-derived to 0 from such a record.
  P.101 review 13 — such an unlock (registered strategy) is now refused
  with a 409 and the lock kept; the record is repaired to the running
  sleeve (SLEEVE_UNLOCK_REFUSED), other raw records are still kept, and the
  next unlock restores the repaired value. The two unlock tests of section
  4 are updated for it.
  P.101 review 14 — with a lock held the record is repaired to the sleeve
  the strategy is LOCKED at (the running sleeve carries temporary cuts: a
  correlation cut that sat on the lock was applied a second time by the
  next unlock), and SLEEVE_UNLOCK_REFUSED gains `repaired_from` and
  `had_lock`. The same two tests are updated again for it; the cut test
  now pins the follow-up unlock's exact value (halved once, not twice).
  P.101 review 15 — the refusal's 409 detail is reworded ("capped at its
  design sleeve and, when it can be read, the weekly reallocator's cut";
  it ends by saying that while a drawdown-throttle tier is active the
  strategy returns to that sleeve when the tier recovers); the unlock
  test's whole-detail pin is updated for it.
- /api/health rates both new actions as warnings.
- P.101 review 15 — the lifespan boot rewire's state also carries the
  settings (the rewire now re-applies the running mode's active drawdown
  tier and reads the mode from them); the lifespan boot-state test is
  updated for it.
- P.101 review 19 — an unlock whose restore a correlation cut brought
  below the pre-lock value now says so ("restored to X: its pre-lock value
  Y (clamped to design), under the correlation cut that still applies to
  it."); round 18 called the cut result "its pre-lock value X"
  (R18-SLV-LEGACY-NOTE-MISLABEL). The cut test's follow-up unlock note is
  updated for it; it fails on the pre-round-19 code and passes now.

Tests named `..._control` pass on the pre-round-12 code too; every other test
fails there and passes now.
"""
from __future__ import annotations

import ast
import asyncio
import copy
import math
import pathlib
from types import SimpleNamespace
from typing import Any

import pytest
from app.api.strategies import SleeveLockIn, lock_sleeve, unlock_sleeve
from app.modules.strategies.orchestrator import _sleeve_risk_multiplier
from app.modules.strategies.sleeve_allocator import SleeveAllocator
from fastapi import HTTPException

from tests.unit.test_p501_review6_sleeves import (
    _Audit,
    _corr_rows,
    _levels,
    _mgr,
    _ReallocA,
    _ReallocB,
    _Repo,
    _request,
    _snapshot,
    _Tom,
)

LOCKS = "sleeve_operator_locks"
RK = "sleeve_realloc_applied"
PK = "sleeve_operator_prelock"
THROTTLE = "drawdown_throttle_state"
CUTS = "correlation_cuts_applied"
LEVELS = "correlation_cut_levels"
LOCK_AUDIT = "SLEEVE_LOCK_UNUSABLE_ON_REWIRE"
TARGET_AUDIT = "SLEEVE_REALLOC_TARGET_UNUSABLE_ON_REWIRE"

# NaN, negative, a bool, text — and above 1.0 (a number the allocator refuses).
_BAD_LOCKS = [math.nan, -0.5, True, "garbage", 1.5, "8"]
_BAD_TARGETS = [math.nan, -0.3, math.inf, True, "x", None]


class _CopyRepo(_Repo):
    """engine_state double that reads and writes copies, like the real store
    (JSON in a row): changing a value read from it is not a save."""

    async def get(self, key: str, default: Any = None) -> Any:
        return copy.deepcopy(await super().get(key, default))

    async def set(self, key: str, value: Any) -> None:
        await super().set(key, copy.deepcopy(value))


def _boot_state(repo: _Repo, audit: _Audit) -> SimpleNamespace:
    """The state lifespan passes to the boot rewire (P.101 review 12)."""
    return SimpleNamespace(_prior_sleeve_locks=None, engine_state_repo=repo, audit_logger=audit)


def _fresh_orch() -> SimpleNamespace:
    """Fresh strategy instances at their design sleeve (class default 0.08)."""
    orch = SimpleNamespace(slots={
        "STRAT_A": SimpleNamespace(strategy=_ReallocA()),
        "STRAT_B": SimpleNamespace(strategy=_ReallocB()),
    })
    for slot in orch.slots.values():
        assert "sleeve_pct" not in vars(slot.strategy)
        assert slot.strategy.sleeve_pct == pytest.approx(0.08)
    return orch


async def _boot(repo: _Repo, audit: _Audit, state: SimpleNamespace | None = None):
    """One process boot: a real, empty SleeveAllocator and fresh strategies."""
    from app.api.settings import _rewire_sleeve_locks

    alloc, orch = SleeveAllocator(), _fresh_orch()
    st = state if state is not None else _boot_state(repo, audit)
    await asyncio.wait_for(_rewire_sleeve_locks(st, alloc, orch), 5)
    return alloc, orch


def _a(orch) -> Any:
    return orch.slots["STRAT_A"].strategy


def _b(orch) -> Any:
    return orch.slots["STRAT_B"].strategy


def _ids(vals: list[Any]) -> list[str]:
    return [repr(v) for v in vals]


# ───────────── 1. an unusable saved lock: held at 0, audited once, saved ─────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", _BAD_LOCKS, ids=_ids(_BAD_LOCKS))
async def test_boot_holds_an_unusable_lock_at_zero_audits_once_and_saves_the_pin(bad):
    """review 12 — NaN/negative/bool/text were held but re-audited at every boot
    (nothing saved); above 1.0 the allocator refused the lock and the strategy
    ran at its full design sleeve."""
    repo = _CopyRepo({LOCKS: {"STRAT_A": bad, "STRAT_B": 0.03, "GHOST": 0.02}})
    audit = _Audit()
    alloc, orch = await _boot(repo, audit)

    assert alloc._operator_locks == {
        "STRAT_A": 0.0, "STRAT_B": pytest.approx(0.03), "GHOST": pytest.approx(0.02),
    }
    assert alloc.get("STRAT_A") == 0.0
    assert _a(orch).sleeve_pct == 0.0
    assert _sleeve_risk_multiplier(_a(orch)) == 0.0
    assert _b(orch).sleeve_pct == pytest.approx(0.03)

    rows = [c for c in audit.calls if c.get("action") == LOCK_AUDIT]
    assert len(rows) == 1
    assert rows[0]["user"] == "system"
    p = rows[0]["payload"]
    assert p["strategy_id"] == "STRAT_A"
    assert p["raw"] == repr(bad)[:40]
    assert p["applied_pct"] == 0.0

    # The 0 pin is saved in place of the bad value; the other locks are unchanged.
    saved = repo.data[LOCKS]
    assert saved == {"STRAT_A": 0.0, "STRAT_B": 0.03, "GHOST": 0.02}
    assert type(saved["STRAT_A"]) is float
    assert repo.sets[LOCKS] == 1

    # The next boot (same store) reads a usable 0 lock: same hold, no new row, no write.
    alloc2, orch2 = await _boot(repo, audit)
    assert alloc2._operator_locks["STRAT_A"] == 0.0
    assert _a(orch2).sleeve_pct == 0.0
    assert _sleeve_risk_multiplier(_a(orch2)) == 0.0
    assert _b(orch2).sleeve_pct == pytest.approx(0.03)
    assert len(audit.payloads(LOCK_AUDIT)) == 1
    assert repo.sets[LOCKS] == 1
    assert audit.payloads(TARGET_AUDIT) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("good", [0.03, 1.0, "0.05", 0.0], ids=_ids([0.03, 1.0, "0.05", 0.0]))
async def test_a_usable_lock_writes_no_audit_and_leaves_the_store_untouched_control(good):
    """control — a usable lock (1.0 included: the allocator holds it) is re-applied
    (clamped to design on the slot), not audited, and the store is not rewritten."""
    repo = _CopyRepo({LOCKS: {"STRAT_A": good, "STRAT_B": 0.03}})
    audit = _Audit()
    alloc, orch = await _boot(repo, audit)

    f = float(good)
    assert alloc._operator_locks == {"STRAT_A": pytest.approx(f), "STRAT_B": pytest.approx(0.03)}
    assert _a(orch).sleeve_pct == pytest.approx(min(0.08, f))
    assert audit.calls == []
    assert repo.sets.get(LOCKS, 0) == 0
    assert repo.data[LOCKS] == {"STRAT_A": good, "STRAT_B": 0.03}


@pytest.mark.asyncio
async def test_a_failed_pin_save_keeps_the_hold_and_the_next_boot_audits_again_control():
    """control — the save is best-effort: the hold stands without it, and a boot
    that still reads the bad value says so again (the row stays truthful)."""
    repo = _CopyRepo({LOCKS: {"STRAT_A": math.nan}})
    repo.set_fail_keys = {LOCKS}
    audit = _Audit()
    alloc, orch = await _boot(repo, audit)
    assert alloc._operator_locks == {"STRAT_A": 0.0}
    assert _a(orch).sleeve_pct == 0.0
    assert len(audit.payloads(LOCK_AUDIT)) == 1
    assert math.isnan(repo.data[LOCKS]["STRAT_A"])

    _alloc2, orch2 = await _boot(repo, audit)
    assert _a(orch2).sleeve_pct == 0.0
    assert len(audit.payloads(LOCK_AUDIT)) == 2


def _lifespan_boot_state(repo: _Repo, audit: _Audit, settings: Any) -> Any:
    """Build the state exactly as lifespan's boot call writes it: the first
    argument of its `_rsl(...)` call, evaluated with this repo and logger.

    P.101 review 15 — and with these `settings` (lifespan's own `settings`
    name): the call now passes them too. Only the names given here are
    defined, so a state expression that uses any other name fails."""
    import app.lifespan as lifespan_mod

    src = pathlib.Path(lifespan_mod.__file__).read_text(encoding="utf-8")
    calls = [
        n for n in ast.walk(ast.parse(src))
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "_rsl"
    ]
    assert len(calls) == 1, "expected the one boot call of _rewire_sleeve_locks"
    expr = ast.fix_missing_locations(ast.Expression(body=calls[0].args[0]))
    return eval(  # noqa: S307 — our own source, no builtins
        compile(expr, "<lifespan boot rewire state>", "eval"),
        {"__builtins__": {}},
        {
            "_NS": SimpleNamespace,
            "engine_state_repo": repo,
            "audit_logger": audit,
            "settings": settings,
        },
    )


@pytest.mark.asyncio
async def test_the_lifespan_boot_rewire_state_carries_the_audit_logger():
    """review 12 — lifespan built the boot state without the audit logger, so a
    lock held at 0 on a relaunch (the 2h keep-alive) was never audited.

    P.101 review 15 — updated: the boot call's state now also carries
    lifespan's `settings`. The rewire re-applies the running mode's active
    drawdown tier last and reads that mode from `state.settings` (with no
    settings it skips the re-apply), so a boot state without them left
    every strategy at its full size under an active tier. The state is
    evaluated with a settings object and must carry it as-is, next to the
    audit logger (round 14's state had no `settings`, and this fails on
    it). Booting with that state over a PAPER-stamped active 50% tier
    re-applies the tier with the mode from those settings: STRAT_B (locked
    at 0.03, its tier snapshot 0.03) runs at 0.015 and
    DRAWDOWN_TIER_REAPPLIED records mode PAPER and that one cut. STRAT_A's
    unusable lock is still held at 0 and audited once, as before."""
    repo = _CopyRepo({
        LOCKS: {"STRAT_A": math.nan, "STRAT_B": 0.03},
        THROTTLE: {
            "mode": "PAPER",
            "active_level": "DRAWDOWN_THROTTLE_50PCT",
            "pre_throttle_sleeves": {"STRAT_A": 0.08, "STRAT_B": 0.03},
        },
    })
    audit = _Audit()
    settings = SimpleNamespace(mode="PAPER")
    st = _lifespan_boot_state(repo, audit, settings)
    assert st._prior_sleeve_locks is None
    assert st.engine_state_repo is repo
    assert st.audit_logger is audit
    assert st.settings is settings

    alloc, orch = await _boot(repo, audit, state=st)
    assert alloc._operator_locks["STRAT_A"] == 0.0
    assert _a(orch).sleeve_pct == 0.0
    rows = audit.payloads(LOCK_AUDIT)
    assert [r["strategy_id"] for r in rows] == ["STRAT_A"]
    assert rows[0]["raw"] == "nan"
    # The running mode's tier, re-applied with the mode the settings carry.
    assert _b(orch).sleeve_pct == pytest.approx(0.015)
    tier = audit.payloads("DRAWDOWN_TIER_REAPPLIED")
    assert len(tier) == 1
    assert tier[0]["mode"] == "PAPER"
    assert tier[0]["level"] == "DRAWDOWN_THROTTLE_50PCT"
    assert tier[0]["cuts"] == {
        "STRAT_B": {"before": pytest.approx(0.03), "after": pytest.approx(0.015)},
    }


# ───────────── 2. an unusable saved reallocator cut: held, audited once, saved ─────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", _BAD_TARGETS, ids=_ids(_BAD_TARGETS))
async def test_boot_holds_an_unusable_realloc_target_at_zero_audits_once_and_saves_it(bad):
    """review 12 — the hold was only logged, and repeated at every relaunch."""
    repo = _CopyRepo({RK: {"targets": {"STRAT_A": bad, "STRAT_B": 0.05}, "ts": "2026-09-14"}})
    audit = _Audit()
    alloc, orch = await _boot(repo, audit)

    assert _a(orch).sleeve_pct == 0.0
    assert _sleeve_risk_multiplier(_a(orch)) == 0.0
    assert _b(orch).sleeve_pct == pytest.approx(0.05)
    assert alloc._operator_locks == {}  # a saved cut is not an operator lock

    rows = [c for c in audit.calls if c.get("action") == TARGET_AUDIT]
    assert len(rows) == 1
    assert rows[0]["user"] == "system"
    p = rows[0]["payload"]
    assert p["strategy_id"] == "STRAT_A"
    assert p["raw"] == repr(bad)[:40]
    assert p["applied_pct"] == 0.0
    assert audit.payloads(LOCK_AUDIT) == []

    saved = repo.data[RK]
    assert saved["targets"] == {"STRAT_A": 0.0, "STRAT_B": 0.05}
    assert type(saved["targets"]["STRAT_A"]) is float
    assert saved["ts"] == "2026-09-14"  # the rest of the map is kept
    assert repo.sets[RK] == 1

    _alloc2, orch2 = await _boot(repo, audit)
    assert _a(orch2).sleeve_pct == 0.0
    assert _b(orch2).sleeve_pct == pytest.approx(0.05)
    assert len(audit.payloads(TARGET_AUDIT)) == 1
    assert repo.sets[RK] == 1


@pytest.mark.asyncio
async def test_a_failed_target_save_still_audits_the_hold():
    """review 12 — the audit does not depend on the save; the next boot, which
    still reads the bad value, audits it again."""
    repo = _CopyRepo({RK: {"targets": {"STRAT_A": "x"}}})
    repo.set_fail_keys = {RK}
    audit = _Audit()
    _alloc, orch = await _boot(repo, audit)
    assert _a(orch).sleeve_pct == 0.0
    assert [p["strategy_id"] for p in audit.payloads(TARGET_AUDIT)] == ["STRAT_A"]
    assert repo.data[RK] == {"targets": {"STRAT_A": "x"}}  # unchanged: the save failed

    _alloc2, orch2 = await _boot(repo, audit)
    assert _a(orch2).sleeve_pct == 0.0
    assert len(audit.payloads(TARGET_AUDIT)) == 2


@pytest.mark.asyncio
async def test_an_operator_lock_still_wins_over_an_unusable_target_control():
    """control — a usable lock is applied; the saved cut for the same strategy is
    neither applied, audited nor rewritten."""
    repo = _CopyRepo({LOCKS: {"STRAT_A": 0.03}, RK: {"targets": {"STRAT_A": math.nan}}})
    audit = _Audit()
    alloc, orch = await _boot(repo, audit)
    assert alloc._operator_locks == {"STRAT_A": pytest.approx(0.03)}
    assert _a(orch).sleeve_pct == pytest.approx(0.03)
    assert audit.calls == []
    assert repo.sets.get(RK, 0) == 0


@pytest.mark.asyncio
async def test_an_unusable_lock_wins_over_an_unusable_target_and_only_the_lock_is_repaired():
    """review 12 — the lock's 0 pin is saved and audited; the locked strategy's
    saved cut is skipped (a lock wins), so it is neither audited nor rewritten."""
    repo = _CopyRepo({LOCKS: {"STRAT_A": "garbage"}, RK: {"targets": {"STRAT_A": "x"}}})
    audit = _Audit()
    alloc, orch = await _boot(repo, audit)
    assert alloc._operator_locks == {"STRAT_A": 0.0}
    assert _a(orch).sleeve_pct == 0.0
    assert len(audit.payloads(LOCK_AUDIT)) == 1
    assert audit.payloads(TARGET_AUDIT) == []
    assert repo.data[LOCKS] == {"STRAT_A": 0.0}
    assert repo.data[RK] == {"targets": {"STRAT_A": "x"}}
    assert repo.sets.get(RK, 0) == 0


# ───────────── 3. the lifecycle reads a lock above 1.0 as 0 ─────────────


@pytest.mark.asyncio
async def test_lifecycle_operator_locks_read_a_lock_above_one_as_zero():
    """review 12 — 1.5 was kept, so a cut's level sat far above the 0 hold."""
    repo = _Repo({LOCKS: {"A": 1.5, "B": "8", "C": 1.0000001, "D": 0.03, "E": 1.0, "F": 0.0}})
    mgr = _mgr([], repo=repo, calls=[])
    got = await mgr._operator_locks()
    assert got == {
        "A": 0.0, "B": 0.0, "C": 0.0,
        "D": pytest.approx(0.03), "E": pytest.approx(1.0), "F": 0.0,
    }


@pytest.mark.asyncio
async def test_lifecycle_operator_locks_keep_zero_to_one_control():
    """control — 0.0 through 1.0 (numeric strings included) are kept as they are."""
    repo = _Repo({LOCKS: {"A": 0.0, "B": 0.5, "C": 1.0, "D": "1", "E": "0.25"}})
    mgr = _mgr([], repo=repo, calls=[])
    got = await mgr._operator_locks()
    assert got == {
        "A": 0.0, "B": pytest.approx(0.5), "C": pytest.approx(1.0),
        "D": pytest.approx(1.0), "E": pytest.approx(0.25),
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [1.5, "8"], ids=_ids([1.5, "8"]))
async def test_a_mid_throttle_cut_on_a_lock_above_one_records_level_zero(bad):
    """review 12 — the cut's level comes from min(snapshot, lock) x 0.5 with the
    lock read as 0 (the rewire's hold), not min(0.2, 1.5) x 0.5 = 0.1."""
    repo = _Repo({
        THROTTLE: {
            "mode": "PAPER", "active_level": "DRAWDOWN_THROTTLE_50PCT",
            "pre_throttle_sleeves": {"A": 0.2, "B": 0.2},
        },
        LOCKS: {"A": bad},
    })
    calls: list = []
    mgr = _mgr(_corr_rows(), repo=repo, calls=calls)
    mgr.orchestrator.slots["A"].strategy.sleeve_pct = 0.1
    mgr.orchestrator.slots["B"].strategy.sleeve_pct = 0.1
    await mgr._correlation_aware_cuts(sleeves={"A": 0.1, "B": 0.1}, decay_inputs=[])

    assert calls == [("A", pytest.approx(0.05))]
    rec = _levels(repo)["A"]
    assert rec["level"] == 0.0
    assert rec["on_lock"] == 0.0
    assert _snapshot(repo)["A"] == 0.0
    assert _snapshot(repo)["B"] == pytest.approx(0.2)


# ───────────── 4. unlock / lock over an unusable pre-lock record ─────────────


async def _lock(req, sid: str, pct: float) -> dict[str, Any]:
    return await asyncio.wait_for(lock_sleeve(sid, SleeveLockIn(sleeve_pct=pct), req), 5)


async def _unlock(req, sid: str) -> dict[str, Any]:
    return await asyncio.wait_for(unlock_sleeve(sid, req), 5)


def _same_raw(got: Any, want: Any) -> bool:
    """Exactly the value that was read (NaN included), not a re-parse of it."""
    return type(got) is type(want) and repr(got) == repr(want)


_BAD_PRE = [math.nan, -0.5, True, "garbage", math.inf]
_OTHER_RAW = [math.nan, "garbage"]


@pytest.mark.asyncio
@pytest.mark.parametrize("other_raw", _OTHER_RAW, ids=_ids(_OTHER_RAW))
@pytest.mark.parametrize("bad", _BAD_PRE, ids=_ids(_BAD_PRE))
async def test_unlock_over_an_unusable_prelock_restores_nothing_and_keeps_other_raw_records(
    bad, other_raw,
):
    """review 12 — round 11 read the record as 0, restored the strategy to 0,
    reported a restore, and wrote every other strategy's unusable record back
    as 0.

    P.101 review 13 — updated: round 12 released the lock and restored
    nothing, and a retried unlock, a relaunch or a throttle recovery could
    then raise the strategy. Now the unlock is refused (409): the lock and
    the 0.02 sleeve stay, TOM's record is replaced with 0.02 (the running
    sleeve, below the 0.08 design), OTHER's raw record and THIRD's are kept
    exactly as they were, and SLEEVE_UNLOCK_REFUSED {reason:
    prelock_unusable, raw, repaired_to, record_saved} is audited (no
    SLEEVE_UNLOCKED). The next unlock restores 0.02 and drops only TOM's
    record, still keeping OTHER's raw one.

    P.101 review 14 — updated: TOM is locked at 0.02, so the record is
    repaired to the sleeve it is LOCKED at (0.02, the same value as the
    running sleeve here), the 409 names that source ("the sleeve it is
    locked at", no higher than design or the reallocator's cut) and the
    audit row gains `repaired_from: "lock"` and `had_lock: True`.

    P.101 review 15 — updated: the whole 409 detail is pinned in its new
    wording: the repair is "capped at its design sleeve and, when it can be
    read, the weekly reallocator's cut" (round 14's "no higher than its
    design sleeve or the weekly reallocator's cut" read as if an unreadable
    cut applied too), and it ends "... that sleeve (while a drawdown-
    throttle tier is active, it returns to that sleeve when the tier
    recovers)." (mid-throttle the next unlock does not restore it; the
    tier's recovery does). Round 14's text is asserted absent; the refusal
    itself is unchanged."""
    tom = _Tom("TOM")
    tom.sleeve_pct = 0.02
    repo = _Repo({PK: {"TOM": bad, "OTHER": other_raw, "THIRD": 0.05}})
    req = _request(slots={"TOM": SimpleNamespace(strategy=tom)}, repo=repo)
    req.app.state.sleeve_allocator.lock("TOM", 0.02)
    audit_log = req.app.state.audit_logger

    with pytest.raises(HTTPException) as exc:
        await _unlock(req, "TOM")
    assert exc.value.status_code == 409
    assert exc.value.detail == (
        f"The lock on TOM was not released: its saved pre-lock sleeve "
        f"({repr(bad)[:40]}) is not a usable number, so it was replaced with "
        "0.0200, the sleeve it is locked at (capped at its design sleeve and, "
        "when it can be read, the weekly reallocator's cut). Unlock again to "
        "release the lock and return the strategy to that sleeve (while a "
        "drawdown-throttle tier is active, it returns to that sleeve when the "
        "tier recovers)."
    )
    assert "no higher than" not in exc.value.detail
    assert req.app.state.sleeve_allocator._operator_locks == {"TOM": pytest.approx(0.02)}
    assert repo.sets.get(LOCKS, 0) == 0  # the saved lock set is not rewritten
    assert tom.sleeve_pct == pytest.approx(0.02)

    saved = repo.data[PK]
    assert set(saved) == {"TOM", "OTHER", "THIRD"}
    assert saved["TOM"] == pytest.approx(0.02)  # repaired to the lock's sleeve
    assert type(saved["TOM"]) is float
    assert _same_raw(saved["OTHER"], other_raw)  # kept exactly as it was
    assert saved["THIRD"] == pytest.approx(0.05)
    assert audit_log.payloads("SLEEVE_UNLOCK_REFUSED") == [{
        "strategy_id": "TOM",
        "reason": "prelock_unusable",
        "raw": repr(bad)[:40],
        "repaired_to": pytest.approx(0.02),
        "repaired_from": "lock",
        "had_lock": True,
        "record_saved": True,
    }]
    assert audit_log.payloads("SLEEVE_UNLOCKED") == []

    # The next unlock is an ordinary restore of the repaired record.
    out = await _unlock(req, "TOM")
    assert "TOM" not in req.app.state.sleeve_allocator._operator_locks
    assert tom.sleeve_pct == pytest.approx(0.02)
    assert out["restored"] is True
    assert out["snapshot_rewritten"] is False
    assert out["prelock_synthesized"] is None
    assert "not a usable number" not in out["note"]
    audit = audit_log.payloads("SLEEVE_UNLOCKED")[-1]
    assert audit["strategy_id"] == "TOM"
    assert audit["restored"] is True
    assert audit["pre_lock_pct"] == pytest.approx(0.02)
    assert audit["prelock_store_unreadable"] is False
    saved = repo.data[PK]
    assert set(saved) == {"OTHER", "THIRD"}  # TOM's record is dropped
    assert _same_raw(saved["OTHER"], other_raw)
    assert saved["THIRD"] == pytest.approx(0.05)


@pytest.mark.asyncio
async def test_unlock_over_a_usable_prelock_reports_no_unusable_record_control():
    """control — a usable record is restored as before (the new audit fields read False/None)."""
    tom = _Tom("TOM")
    tom.sleeve_pct = 0.04
    repo = _Repo({PK: {"OTHER": 0.05}})
    req = _request(slots={"TOM": SimpleNamespace(strategy=tom)}, repo=repo)
    await _lock(req, "TOM", 0.02)
    out = await _unlock(req, "TOM")
    assert out["restored"] is True
    assert tom.sleeve_pct == pytest.approx(0.04)
    assert repo.data[PK] == {"OTHER": pytest.approx(0.05)}
    audit = req.app.state.audit_logger.payloads("SLEEVE_UNLOCKED")[-1]
    assert audit.get("prelock_unusable") in (False, None)
    assert audit.get("prelock_unusable_raw") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("who", ["THIRD", "TOM"])
@pytest.mark.parametrize("other_raw", _OTHER_RAW, ids=_ids(_OTHER_RAW))
async def test_a_lock_keeps_other_strategies_raw_unusable_records(other_raw, who):
    """review 12 — a first lock (of a third strategy, or of TOM over its own bad
    record) rewrote every other unusable record as 0; now only the locked
    strategy's record changes, to the sleeve it runs at."""
    tom, third = _Tom("TOM"), _Tom("THIRD")
    tom.sleeve_pct = 0.04
    third.sleeve_pct = 0.06
    repo = _Repo({PK: {"TOM": math.nan, "OTHER": other_raw, "OTHER2": "-0.5"}})
    req = _request(
        slots={"TOM": SimpleNamespace(strategy=tom), "THIRD": SimpleNamespace(strategy=third)},
        repo=repo,
    )
    out = await _lock(req, who, 0.02)
    assert out["applied_pct"] == pytest.approx(0.02)

    saved = repo.data[PK]
    assert _same_raw(saved["OTHER"], other_raw)
    assert _same_raw(saved["OTHER2"], "-0.5")
    if who == "THIRD":
        assert set(saved) == {"TOM", "OTHER", "OTHER2", "THIRD"}
        assert saved["THIRD"] == pytest.approx(0.06)
        assert _same_raw(saved["TOM"], math.nan)  # not the locked strategy: kept raw
    else:
        assert set(saved) == {"TOM", "OTHER", "OTHER2"}
        assert saved["TOM"] == pytest.approx(0.04)  # replaced by the running sleeve
    assert req.app.state.audit_logger.payloads("SLEEVE_LOCK_REFUSED") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [math.nan, "garbage", -0.5], ids=_ids([math.nan, "garbage", -0.5]))
async def test_unlock_over_an_unusable_prelock_does_not_rederive_the_cut_to_zero(bad):
    """review 12 (R11-SLV-4) — read as 0, the record re-derived the cut that
    halved the lock (0.02 -> 0.01) to 0 x 0.5 = 0 and dropped the strategy to 0.
    Round 12 restored nothing, kept the cut's level and cleared only the
    marker of the released lock.

    P.101 review 13 — updated: the unlock is refused (409), so nothing about
    the cut changes at all: level 0.01, the marker of the lock (on_lock
    0.02) and the listing all stay, as do the lock (in memory and in the
    saved lock set) and the 0.01 sleeve. The record is repaired to the
    running 0.01 and SLEEVE_UNLOCK_REFUSED is audited. The follow-up unlock
    releases the lock and restores from that record without ever reaching 0
    or raising the strategy; its exact value is not pinned here (it
    re-derives the cut from the already-cut 0.01 and lands at 0.005, below
    the 0.0100 the 409 promises — reported as a suspected defect).

    P.101 review 14 — updated: that defect is fixed. TOM is locked at 0.02,
    so the record is repaired to the sleeve it is LOCKED at (0.02), not the
    running 0.01 that already carries the cut; the 409 says so ("the sleeve
    it is locked at") and SLEEVE_UNLOCK_REFUSED records `repaired_to` 0.02,
    `repaired_from: "lock"`, `had_lock: True`. Nothing about the cut, the
    lock or the 0.01 sleeve changes on the refusal, as before. The
    follow-up unlock restores the 0.02 record and re-derives the cut from
    it ONCE: the sleeve is exactly 0.01 (round 13: 0.005, halved twice),
    the cut's record is {level 0.01, design 0.08, on_lock None}, and the
    SLEEVE_UNLOCKED audit reports pre_lock_pct 0.02.

    P.101 review 19 — updated (R18-SLV-LEGACY-NOTE-MISLABEL): the follow-up
    unlock's note now names both values, "restored to 0.0100: its pre-lock
    value 0.0200 (clamped to design), under the correlation cut that still
    applies to it."; round 18 said "restored to its pre-lock value 0.0100",
    calling the correlation cut's 0.01 the pre-lock value (the record was
    0.02). The sleeve values, the cut's record and the audit are unchanged."""
    tom = _Tom("TOM")
    tom.sleeve_pct = 0.01  # the lock (0.02) halved by the correlation cut
    cut_rec = {"level": 0.01, "design": 0.08, "on_lock": 0.02}
    repo = _Repo({
        PK: {"TOM": bad},
        LOCKS: {"TOM": 0.02},
        CUTS: ["TOM"],
        LEVELS: {"TOM": dict(cut_rec)},
    })
    req = _request(slots={"TOM": SimpleNamespace(strategy=tom)}, repo=repo)
    req.app.state.sleeve_allocator.lock("TOM", 0.02)
    audit_log = req.app.state.audit_logger

    with pytest.raises(HTTPException) as exc:
        await _unlock(req, "TOM")
    assert exc.value.status_code == 409
    assert "replaced with 0.0200, the sleeve it is locked at" in exc.value.detail
    assert "replaced with 0.0100" not in exc.value.detail  # round 13: the running sleeve
    assert _levels(repo)["TOM"] == cut_rec  # round 11: level 0.0; round 12: on_lock None
    assert repo.sets.get(LEVELS, 0) == 0
    assert repo.data[CUTS] == ["TOM"]
    assert tom.sleeve_pct == pytest.approx(0.01)  # round 11: 0.0
    assert req.app.state.sleeve_allocator._operator_locks == {"TOM": pytest.approx(0.02)}
    assert repo.data[LOCKS] == {"TOM": pytest.approx(0.02)}
    assert repo.sets.get(LOCKS, 0) == 0
    assert repo.data[PK] == {"TOM": pytest.approx(0.02)}
    assert audit_log.payloads("SLEEVE_UNLOCK_REFUSED") == [{
        "strategy_id": "TOM",
        "reason": "prelock_unusable",
        "raw": repr(bad)[:40],
        "repaired_to": pytest.approx(0.02),
        "repaired_from": "lock",
        "had_lock": True,
        "record_saved": True,
    }]
    assert audit_log.payloads("SLEEVE_UNLOCKED") == []

    # The follow-up unlock: released, the 0.02 record restored and the cut
    # re-derived from it once — 0.01, never 0 and never halved twice.
    out = await _unlock(req, "TOM")
    assert "TOM" not in req.app.state.sleeve_allocator._operator_locks
    assert out["restored"] is True
    assert out["note"] == (
        "lock released; sleeve restored to 0.0100: its pre-lock value 0.0200 "
        "(clamped to design), under the correlation cut that still applies to it."
    )
    assert "its pre-lock value 0.0100" not in out["note"]  # round 18: the cut's value
    assert tom.sleeve_pct == pytest.approx(0.01)  # round 13: 0.005
    assert _levels(repo)["TOM"] == {
        "level": pytest.approx(0.01), "design": pytest.approx(0.08), "on_lock": None,
    }
    assert repo.data[CUTS] == ["TOM"]
    assert "TOM" not in repo.data[PK]
    audit = audit_log.payloads("SLEEVE_UNLOCKED")[-1]
    assert audit["pre_lock_pct"] == pytest.approx(0.02)
    assert audit["restored"] is True
    assert audit["correlation_cut_lock_marker_uncleared"] is False


# ───────────── 5. /api/health rates both new actions as warnings ─────────────


@pytest.mark.parametrize("action", [LOCK_AUDIT, TARGET_AUDIT])
def test_health_rates_both_new_actions_warning(action):
    """review 12 — they rated 'info', so a damaged saved sleeve held at 0 never
    showed on the health badge; a warning, not critical (nothing is at risk)."""
    from app.api.health import _classify_audit_action, is_critical_audit_action

    assert _classify_audit_action(action) == "warning"
    assert is_critical_audit_action(action) is False
