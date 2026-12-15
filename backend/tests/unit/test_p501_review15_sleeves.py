"""P.101 review 15 — an active drawdown-throttle tier survives a relaunch, an
unlock reads only this mode's tier, and the new sleeve wording.

1. R14-SLV-8. `drawdown_throttle.reapply_active_tier(repo, orchestrator, *,
   mode, audit_logger)` re-applies THIS MODE's active tier to rebuilt
   strategies as a cut only: each strategy goes to min(running, its
   pre-throttle snapshot x the tier's multiplier), or running x the
   multiplier when it has no usable snapshot entry; a sleeve is never
   raised; DRAWDOWN_TIER_REAPPLIED is audited with the cuts. Nothing changes
   when the state is another mode's, unstamped in LIVE, inactive, not a
   dict, unreadable (logged), or names a level the ladder does not have
   (logged). The KILL tier (multiplier 0) sets 0. `levels_for_mode(mode)`
   gives the ladder. Each "nothing changes" case is run next to the case
   that does cut, on the same harness, so none passes vacuously.
2. `settings._rewire_sleeve_locks` (the boot and soft_restart rewire) calls
   it last, after the locks and the reallocator's and correlation cuts,
   with `state.settings.mode`: a saved lock at 0.06 on STRAT_A and an active
   LIVE tier with snapshot A 0.08, B 0.08 leave A at min(0.06, 0.04) = 0.04
   and B at 0.04. Before round 15 the rebuilt strategies ran at A 0.06 and B
   at its full 0.08 design sleeve while the tier read active. With no mode
   on the state (no settings, or a blank mode) no tier is applied and
   `soft_restart.throttle_reapply_skipped` is logged.
3. The lifespan boot rewire's state carries `settings` (the first argument
   of lifespan's one `_rsl(...)` call, evaluated as review 12 does for the
   audit logger); booted with it, the tier is re-applied.
4. R14-SLV-2. In LIVE, a PAPER-stamped (or DEMO-stamped, or unstamped)
   active tier is not this mode's tier: `_drawdown_throttle_active` is
   False, so an unlock restores the pre-lock sleeve instead of taking the
   throttle branch; `_throttle_snapshot_value` is None, so the refusal over
   an unusable pre-lock record repairs from the running sleeve
   (`repaired_from` "running"); and `_rewrite_throttle_snapshot` leaves the
   other mode's snapshot alone. Round 14 read any stamped state as active,
   rewrote the PAPER snapshot and restored nothing. Control: this mode's
   tier, a legacy unstamped tier outside LIVE, and any tier with no mode
   configured are read as before.
5. The unlock refusal's 409: "(capped at its design sleeve and, when it can
   be read, the weekly reallocator's cut)" and it ends "... (while a
   drawdown-throttle tier is active, it returns to that sleeve when the
   tier recovers)." Round 14 said "(no higher than its design sleeve or the
   weekly reallocator's cut)" and ended at "that sleeve.".
6. The relaunch rewire's audit notes: an unusable saved lock "... (the
   Strategy Lab slider saves a new lock); an unlock through the API can
   also end the hold, depending on the saved pre-lock sleeve"; an unusable
   saved reallocator cut is "held at 0 until a weekly reallocation that
   sizes it re-derives the cut (one the reallocator stops sizing returns to
   its design sleeve at the next relaunch, unless LIVE's long-only posture
   excluded it, which keeps the 0); a drawdown-throttle recovery can also
   change it".

Tests named `..._control` pass on the pre-round-15 code too; every other test
fails there and passes now. Section 1's tests fail there because the
pre-round-15 throttle has no `reapply_active_tier` or `levels_for_mode`: no
tier was re-applied at all. Sections 2 and 3 show the same gap end to end
through the rewire, where the pre-round-15 code runs and leaves the rebuilt
strategies at their locks and design sleeves.

P.101 review 16 — updated pins (each test says what changed; each fails on
the pre-round-16 code and passes now):
- `reapply_active_tier` now RECORDS, for a strategy with no usable snapshot
  entry, the value it was cut from (its running sleeve) in this mode's
  still-active tier snapshot (`_record_reapply_snapshot`, logged
  drawdown_throttle.reapply_snapshot_recorded), so the tier's RECOVERY
  restores it and a later relaunch cuts from it rather than compounding
  (round 15 cut from the running sleeve each time and never wrote the
  state). A running sleeve that is not a finite non-negative number is cut
  to the cap from the design (class) sleeve, with `before` None (round 15
  skipped it). Section 1's cut test, the other-mode test and the
  never-raises test pin the write, the record and the non-number cut.
- An unlock that restores in this mode now rewrites ANOTHER mode's
  still-active tier snapshot entry for the strategy (only when present) to
  the restored value (`_rewrite_other_mode_snapshot`), so that tier's
  re-apply and RECOVERY no longer use the released lock. Section 4's two
  LIVE unlock tests pin the rewrite (this mode's `snapshot_rewritten` stays
  False; the refusal itself still writes no throttle state). Round 15 left
  the other mode's snapshot alone.

P.101 review 17 — updated pin: an unlock rewrites another mode's tier entry
only when that entry holds the lock the unlock released (R16-SLV-OTHERMODE-1).
In section 4's refusal test TOM held no lock, so the second unlock leaves the
other mode's 0.06 alone and the throttle state is never written (round 16
rewrote it to the restored 0.03). It fails on the pre-round-17 code and
passes now. The other LIVE unlock test (TOM's released 0.03 lock is the
entry) still pins the rewrite and is unchanged.

P.101 review 18 — updated pin: an entry of another mode's tier that does not
hold the released lock is now LOWERED to the restored value when it is above
it (never raised). In section 4's refusal test the other mode's 0.06 is above
the restored 0.03, so the second unlock rewrites it to 0.03 (one write; the
refusal itself still writes no throttle state). Round 17 left 0.06 there. It
fails on the pre-round-18 code and passes now.
"""
from __future__ import annotations

import ast
import asyncio
import copy
import math
import pathlib
from types import SimpleNamespace
from typing import Any

import app.api.settings as settings_mod
import app.api.strategies as strategies_mod
import app.modules.risk.drawdown_throttle as dt
import pytest
from app.api.strategies import unlock_sleeve
from app.modules.strategies.sleeve_allocator import SleeveAllocator
from fastapi import HTTPException

from tests.unit.test_p501_review6_sleeves import (
    _Audit,
    _ReallocA,
    _ReallocB,
    _Repo,
    _request,
    _Tom,
)
from tests.unit.test_p501_review13_sleeves import _CopyRepo

LOCKS = "sleeve_operator_locks"
RK = "sleeve_realloc_applied"
PK = "sleeve_operator_prelock"
THROTTLE = "drawdown_throttle_state"
REAPPLIED = "DRAWDOWN_TIER_REAPPLIED"
REFUSED = "SLEEVE_UNLOCK_REFUSED"
UNLOCKED = "SLEEVE_UNLOCKED"
LOCK_AUDIT = "SLEEVE_LOCK_UNUSABLE_ON_REWIRE"
TARGET_AUDIT = "SLEEVE_REALLOC_TARGET_UNUSABLE_ON_REWIRE"

T50 = "DRAWDOWN_THROTTLE_50PCT"
T25 = "DRAWDOWN_THROTTLE_25PCT"
TKILL = "DRAWDOWN_KILL"


def _ids(vals: list[Any]) -> list[str]:
    return [repr(v) for v in vals]


def _tier(mode: str | None, level: str | None, snap: dict[str, Any]) -> dict[str, Any]:
    """A persisted drawdown-throttle state; `mode` None leaves it unstamped
    (a legacy record)."""
    st: dict[str, Any] = {"active_level": level, "pre_throttle_sleeves": dict(snap)}
    if mode is not None:
        st["mode"] = mode
    return st


class _Spy:
    """Stands in for a module's structlog logger: records (level, event, kw)."""

    def __init__(self) -> None:
        self.events: list[tuple[str, str, dict[str, Any]]] = []

    # Positional-only: the events carry their own `level` and `event` keys.
    def _add(self, lv: str, ev: str, /, **kw: Any) -> None:
        self.events.append((lv, ev, kw))

    def debug(self, ev: str, /, **kw: Any) -> None:
        self._add("debug", ev, **kw)

    def info(self, ev: str, /, **kw: Any) -> None:
        self._add("info", ev, **kw)

    def warning(self, ev: str, /, **kw: Any) -> None:
        self._add("warning", ev, **kw)

    def error(self, ev: str, /, **kw: Any) -> None:
        self._add("error", ev, **kw)

    def exception(self, ev: str, /, **kw: Any) -> None:
        self._add("exception", ev, **kw)

    def named(self, event: str) -> list[tuple[str, dict[str, Any]]]:
        return [(lv, kw) for lv, ev, kw in self.events if ev == event]


@pytest.fixture
def dt_log(monkeypatch) -> _Spy:
    spy = _Spy()
    monkeypatch.setattr(dt, "log", spy)
    return spy


@pytest.fixture
def settings_log(monkeypatch) -> _Spy:
    spy = _Spy()
    monkeypatch.setattr(settings_mod, "log", spy)
    return spy


# ───────────── 1. R14-SLV-8 — reapply_active_tier ─────────────


class _Strat:
    """A rebuilt strategy: design sleeve 0.08 on the class, running sleeve on
    the instance (what the sizer reads)."""

    sleeve_pct = 0.08

    def __init__(self, sid: str, running: Any) -> None:
        self.id = sid
        self.sleeve_pct = running


def _orch(**running: Any) -> SimpleNamespace:
    return SimpleNamespace(
        slots={sid: SimpleNamespace(strategy=_Strat(sid, v)) for sid, v in running.items()}
    )


def _running(orch: SimpleNamespace) -> dict[str, Any]:
    return {sid: slot.strategy.sleeve_pct for sid, slot in orch.slots.items()}


async def _reapply(repo: Any, orch: Any, mode: str | None, audit: Any = None):
    return await asyncio.wait_for(
        dt.reapply_active_tier(repo, orch, mode=mode, audit_logger=audit), 5
    )


def _approx_cuts(cuts: dict[str, tuple[float, float]]) -> dict[str, Any]:
    return {k: (pytest.approx(b), pytest.approx(a)) for k, (b, a) in cuts.items()}


def _audit_payload(level: str, mode: str, mult: float,
                   cuts: dict[str, tuple[float, float]]) -> dict[str, Any]:
    return {
        "level": level,
        "mode": mode,
        "sleeve_multiplier": pytest.approx(mult),
        "cuts": {
            k: {"before": pytest.approx(b), "after": pytest.approx(a)}
            for k, (b, a) in cuts.items()
        },
    }


@pytest.mark.asyncio
async def test_an_active_live_tier_cuts_rebuilt_strategies_and_never_raises_one(dt_log):
    """review 15 (R14-SLV-8) — a LIVE-stamped active DRAWDOWN_THROTTLE_50PCT
    with snapshot A 0.08 (C 0.08, E 0.10): A running 0.08 -> 0.04 (its
    snapshot x 0.5); B has no snapshot entry, 0.05 -> 0.025 (running x 0.5);
    C already runs at 0.03, below its 0.04 cap, and is untouched; E runs at
    0.02 under a 0.05 cap and is NOT raised to it; Z at 0 stays 0. Returns
    and audits the two cuts (DRAWDOWN_TIER_REAPPLIED, user system); the
    persisted state is not written. A second pass (a later rewire of the
    same instances) leaves A at its cap.

    P.101 review 16 — updated: the strategies with no snapshot entry (B, and
    Z at 0) have the running sleeve they were cut from recorded in the
    tier's snapshot (B 0.05, Z 0.0; A, C and E's entries are kept), in one
    write of the state (mode and level unchanged), logged
    drawdown_throttle.reapply_snapshot_recorded. So the second pass cuts
    nothing: B stays at 0.025 (its recorded 0.05 x 0.5) and nothing more is
    written or audited. Round 15 wrote nothing, and the second pass cut B
    again from its running 0.025 to 0.0125 (the cuts compounded)."""
    state = _tier("LIVE", T50, {"A": 0.08, "C": 0.08, "E": 0.10})
    repo = _CopyRepo({THROTTLE: copy.deepcopy(state)})
    audit = _Audit()
    orch = _orch(A=0.08, B=0.05, C=0.03, E=0.02, Z=0.0)

    cuts = await _reapply(repo, orch, "LIVE", audit)

    want = {"A": (0.08, 0.04), "B": (0.05, 0.025)}
    assert cuts == _approx_cuts(want)
    assert _running(orch) == {
        "A": pytest.approx(0.04), "B": pytest.approx(0.025), "C": 0.03, "E": 0.02, "Z": 0.0,
    }
    assert orch.slots["E"].strategy.sleeve_pct == 0.02  # never raised to the 0.05 cap
    assert [c["action"] for c in audit.calls] == [REAPPLIED]
    assert audit.calls[0]["user"] == "system"
    assert audit.calls[0]["payload"] == _audit_payload(T50, "LIVE", 0.5, want)
    # P.101 review 16 — B and Z's pre-cut sleeves are recorded (round 15:
    # the state was only read).
    recorded = _tier("LIVE", T50, {"A": 0.08, "C": 0.08, "E": 0.10, "B": 0.05, "Z": 0.0})
    assert repo.sets == {THROTTLE: 1}
    assert repo.data[THROTTLE] == recorded
    assert dt_log.named("drawdown_throttle.tier_reapplied") == [
        ("warning", {"level": T50, "mode": "LIVE", "n": 2})
    ]
    assert dt_log.named("drawdown_throttle.reapply_snapshot_recorded") == [
        ("info", {"level": T50, "mode": "LIVE", "strategies": ["B", "Z"]})
    ]

    again = await _reapply(repo, orch, "LIVE", audit)
    assert again == {}  # round 15: B cut again, 0.025 -> 0.0125
    assert orch.slots["A"].strategy.sleeve_pct == pytest.approx(0.04)
    assert orch.slots["B"].strategy.sleeve_pct == pytest.approx(0.025)
    assert orch.slots["C"].strategy.sleeve_pct == 0.03
    assert repo.sets == {THROTTLE: 1}  # every entry is usable now: nothing more written
    assert repo.data[THROTTLE] == recorded
    assert [c["action"] for c in audit.calls] == [REAPPLIED]


# (running mode, stamped mode, level, multiplier)
_LADDERS = {
    "live_50": ("LIVE", "LIVE", T50, 0.5),
    "live_25": ("LIVE", "LIVE", T25, 0.25),
    "live_kill": ("LIVE", "LIVE", TKILL, 0.0),
    "paper_50": ("PAPER", "PAPER", T50, 0.5),
    "paper_kill": ("PAPER", "PAPER", TKILL, 0.0),
    "demo_25": ("DEMO", "DEMO", T25, 0.25),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_LADDERS))
async def test_each_tier_cuts_by_its_own_multiplier_and_the_kill_tier_sets_zero(case):
    """review 15 (R14-SLV-8) — A (snapshot 0.08, running 0.08) goes to
    0.08 x the tier's multiplier and B (no snapshot entry, running 0.05) to
    0.05 x it: 0.04/0.025 at 50%, 0.02/0.0125 at 25%, and 0 for both under
    DRAWDOWN_KILL (multiplier 0), in each mode's own ladder. The audit row
    carries the multiplier."""
    mode, stamp, level, mult = _LADDERS[case]
    repo = _CopyRepo({THROTTLE: _tier(stamp, level, {"A": 0.08})})
    audit = _Audit()
    orch = _orch(A=0.08, B=0.05, Z=0.0)

    cuts = await _reapply(repo, orch, mode, audit)

    want = {"A": (0.08, 0.08 * mult), "B": (0.05, 0.05 * mult)}
    assert cuts == _approx_cuts(want)
    assert orch.slots["A"].strategy.sleeve_pct == pytest.approx(0.08 * mult)
    assert orch.slots["B"].strategy.sleeve_pct == pytest.approx(0.05 * mult)
    assert orch.slots["Z"].strategy.sleeve_pct == 0.0
    if mult == 0.0:
        assert orch.slots["A"].strategy.sleeve_pct == 0.0
        assert orch.slots["B"].strategy.sleeve_pct == 0.0
    assert audit.payloads(REAPPLIED) == [_audit_payload(level, mode, mult, want)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "entry", [math.nan, -0.5, True, "garbage", None, math.inf],
    ids=_ids([math.nan, -0.5, True, "garbage", None, math.inf]),
)
async def test_an_unusable_snapshot_entry_counts_as_no_entry(entry):
    """review 15 (R14-SLV-8) — a snapshot entry that is not a usable number
    (NaN, negative, a bool, text, null, inf) is no reference: the strategy
    is cut to its running sleeve x the multiplier (0.06 -> 0.03), like one
    with no entry at all."""
    repo = _CopyRepo({THROTTLE: _tier("LIVE", T50, {"A": entry, "B": 0.08})})
    orch = _orch(A=0.06, B=0.08)
    cuts = await _reapply(repo, orch, "LIVE")
    assert cuts == _approx_cuts({"A": (0.06, 0.03), "B": (0.08, 0.04)})
    assert orch.slots["A"].strategy.sleeve_pct == pytest.approx(0.03)


# (the stored state, the mode that reads it and changes nothing, the mode for
#  which the same state does cut)
_FOREIGN = {
    "paper_tier_in_live": (_tier("PAPER", T50, {"A": 0.08}), "LIVE", "PAPER"),
    "demo_tier_in_live": (_tier("DEMO", T50, {"A": 0.08}), "LIVE", "DEMO"),
    "live_tier_in_paper": (_tier("LIVE", T50, {"A": 0.08}), "PAPER", "LIVE"),
    "unstamped_tier_in_live": (_tier(None, T50, {"A": 0.08}), "LIVE", "PAPER"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_FOREIGN))
async def test_another_modes_tier_or_an_unstamped_one_in_live_changes_nothing(case):
    """review 15 (R14-SLV-8) — the throttle's own P.100 C9 filter: another
    mode's tier is not this mode's, and LIVE ignores an unstamped (legacy)
    state. Nothing is cut or audited. The same state read by the mode it
    belongs to (an unstamped one by PAPER, which adopts it) does cut, on
    the same harness.

    P.101 review 16 — updated: the other mode's read also writes nothing
    (asserted before the own-mode pass); the own-mode pass now records B's
    pre-cut 0.05 (B has no snapshot entry) in that tier's snapshot, one
    write, the stamp (or its absence) and the level kept. Round 15 wrote
    nothing on either pass."""
    state, other_mode, own_mode = _FOREIGN[case]
    repo = _CopyRepo({THROTTLE: copy.deepcopy(state)})
    audit = _Audit()
    orch = _orch(A=0.08, B=0.05)

    assert await _reapply(repo, orch, other_mode, audit) == {}
    assert _running(orch) == {"A": 0.08, "B": 0.05}
    assert audit.calls == []
    assert repo.sets == {}  # nothing is recorded into another mode's tier
    assert repo.data[THROTTLE] == state

    cuts = await _reapply(repo, orch, own_mode, audit)
    assert cuts == _approx_cuts({"A": (0.08, 0.04), "B": (0.05, 0.025)})
    assert len(audit.payloads(REAPPLIED)) == 1
    assert repo.sets == {THROTTLE: 1}
    want = copy.deepcopy(state)
    want["pre_throttle_sleeves"]["B"] = 0.05
    assert repo.data[THROTTLE] == want


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stored",
    [_tier("LIVE", None, {"A": 0.08}), _tier("LIVE", "", {"A": 0.08}), None,
     "garbage", ["LIVE", T50]],
    ids=["inactive", "blank_level", "no_state", "text", "list"],
)
async def test_an_inactive_or_unusable_state_changes_nothing(stored):
    """review 15 (R14-SLV-8) — no active level (None or blank), no saved
    state, or a saved value that is not a dict: nothing is cut or audited.
    Then an active LIVE tier is saved on the same store and the same
    strategies are cut."""
    repo = _CopyRepo({} if stored is None else {THROTTLE: copy.deepcopy(stored)})
    audit = _Audit()
    orch = _orch(A=0.08, B=0.05)

    assert await _reapply(repo, orch, "LIVE", audit) == {}
    assert _running(orch) == {"A": 0.08, "B": 0.05}
    assert audit.calls == []

    repo.data[THROTTLE] = _tier("LIVE", T50, {"A": 0.08})
    cuts = await _reapply(repo, orch, "LIVE", audit)
    assert set(cuts) == {"A", "B"}
    assert len(audit.payloads(REAPPLIED)) == 1


@pytest.mark.asyncio
async def test_an_unreadable_state_changes_nothing_and_is_logged(dt_log):
    """review 15 (R14-SLV-8) — the throttle state cannot be read: nothing is
    cut or audited, nothing raises, and the failure is logged
    (drawdown_throttle.reapply_state_unreadable). Once the store reads
    again, the active tier is re-applied."""
    repo = _CopyRepo({THROTTLE: _tier("LIVE", T50, {"A": 0.08})})
    repo.fail_keys = {THROTTLE}
    audit = _Audit()
    orch = _orch(A=0.08, B=0.05)

    assert await _reapply(repo, orch, "LIVE", audit) == {}
    assert _running(orch) == {"A": 0.08, "B": 0.05}
    assert audit.calls == []
    assert dt_log.named("drawdown_throttle.reapply_state_unreadable") == [
        ("error", {"err": "database is locked"})
    ]
    assert dt_log.named("drawdown_throttle.tier_reapplied") == []

    repo.fail_keys = set()
    cuts = await _reapply(repo, orch, "LIVE", audit)
    assert cuts == _approx_cuts({"A": (0.08, 0.04), "B": (0.05, 0.025)})


@pytest.mark.asyncio
async def test_a_level_the_ladder_does_not_have_changes_nothing_and_is_logged(dt_log):
    """review 15 (R14-SLV-8) — the saved level name is not one of this mode's
    tiers: nothing is cut or audited, and it is logged
    (drawdown_throttle.reapply_unknown_level). The same state with a real
    tier name cuts."""
    repo = _CopyRepo({THROTTLE: _tier("LIVE", "DRAWDOWN_THROTTLE_10PCT", {"A": 0.08})})
    audit = _Audit()
    orch = _orch(A=0.08, B=0.05)

    assert await _reapply(repo, orch, "LIVE", audit) == {}
    assert _running(orch) == {"A": 0.08, "B": 0.05}
    assert audit.calls == []
    assert dt_log.named("drawdown_throttle.reapply_unknown_level") == [
        ("warning", {"level": "DRAWDOWN_THROTTLE_10PCT", "mode": "LIVE"})
    ]

    repo.data[THROTTLE]["active_level"] = T25
    cuts = await _reapply(repo, orch, "LIVE", audit)
    assert cuts == _approx_cuts({"A": (0.08, 0.02), "B": (0.05, 0.0125)})


class _BrokenAudit:
    def __init__(self) -> None:
        self.calls = 0

    async def record(self, **kw: Any) -> None:
        self.calls += 1
        raise RuntimeError("audit store down")


@pytest.mark.asyncio
async def test_it_never_raises_skips_what_it_cannot_read_and_survives_a_failing_audit():
    """review 15 (R14-SLV-8) — no store or no orchestrator returns {}; a slot
    with no strategy or a sleeve that is not a number is skipped; a failing
    audit logger does not undo or stop the cuts.

    P.101 review 16 — updated: a sleeve that is not a number ("abc") is no
    longer skipped (the sizer would read it as full size): X is cut to the
    cap from its design sleeve (0.08 x 0.5 = 0.04), returned with `before`
    None, and, having no snapshot entry, its design 0.08 is recorded in the
    tier's snapshot. A slot with no strategy is still skipped (not cut, not
    recorded). Round 15 left X at "abc" and wrote nothing."""
    state = _tier("LIVE", T50, {"A": 0.08})
    orch = _orch(A=0.08)
    assert await _reapply(None, orch, "LIVE") == {}
    assert await _reapply(_CopyRepo({THROTTLE: state}), None, "LIVE") == {}
    assert orch.slots["A"].strategy.sleeve_pct == 0.08

    orch.slots["N"] = SimpleNamespace(strategy=None)
    orch.slots["X"] = SimpleNamespace(strategy=_Strat("X", "abc"))
    broken = _BrokenAudit()
    repo = _CopyRepo({THROTTLE: copy.deepcopy(state)})
    cuts = await _reapply(repo, orch, "LIVE", broken)
    assert cuts == {
        "A": (pytest.approx(0.08), pytest.approx(0.04)),
        "X": (None, pytest.approx(0.04)),
    }
    assert orch.slots["A"].strategy.sleeve_pct == pytest.approx(0.04)
    assert orch.slots["X"].strategy.sleeve_pct == pytest.approx(0.04)  # round 15: "abc"
    assert orch.slots["N"].strategy is None
    assert broken.calls == 1
    assert repo.sets == {THROTTLE: 1}
    assert repo.data[THROTTLE] == _tier("LIVE", T50, {"A": 0.08, "X": 0.08})

    # With a working audit logger the non-number's cut is audited with a
    # null `before`.
    audit = _Audit()
    orch2 = _orch(X="abc")
    await _reapply(_CopyRepo({THROTTLE: copy.deepcopy(state)}), orch2, "LIVE", audit)
    assert audit.payloads(REAPPLIED) == [{
        "level": T50, "mode": "LIVE", "sleeve_multiplier": pytest.approx(0.5),
        "cuts": {"X": {"before": None, "after": pytest.approx(0.04)}},
    }]


@pytest.mark.parametrize(
    ("mode", "attr"),
    [("LIVE", "DEFAULT_LEVELS"), ("live", "DEFAULT_LEVELS"), ("PAPER", "PAPER_LEVELS"),
     ("DEMO", "DEMO_LEVELS"), (None, "PAPER_LEVELS")],
)
def test_levels_for_mode_gives_each_modes_ladder(mode, attr):
    """review 15 — LIVE the real-money 5/8/10 ladder, PAPER and DEMO the
    looser 20/35/50 (no mode reads as PAPER)."""
    got = dt.levels_for_mode(mode)
    assert got == tuple(getattr(dt, attr))
    assert [lv.name for lv in got] == [T50, T25, TKILL]


# ───────────── 2. the rewire re-applies the tier last ─────────────


def _fresh_orch() -> SimpleNamespace:
    """Fresh strategy instances at their design sleeve (class default 0.08)."""
    orch = SimpleNamespace(slots={
        "STRAT_A": SimpleNamespace(strategy=_ReallocA()),
        "STRAT_B": SimpleNamespace(strategy=_ReallocB()),
    })
    for slot in orch.slots.values():
        assert "sleeve_pct" not in vars(slot.strategy)
    return orch


def _state(repo: _Repo, audit: _Audit, mode: Any = "LIVE", *, with_settings: bool = True):
    st = SimpleNamespace(_prior_sleeve_locks=None, engine_state_repo=repo, audit_logger=audit)
    if with_settings:
        st.settings = SimpleNamespace(mode=mode)
    return st


async def _boot(state: Any):
    """One boot or soft_restart rewire: a real, empty SleeveAllocator and
    fresh strategies."""
    alloc, orch = SleeveAllocator(), _fresh_orch()
    await asyncio.wait_for(settings_mod._rewire_sleeve_locks(state, alloc, orch), 5)
    return alloc, orch


def _ab(orch) -> tuple[float, float]:
    return (orch.slots["STRAT_A"].strategy.sleeve_pct, orch.slots["STRAT_B"].strategy.sleeve_pct)


_SNAP = {"STRAT_A": 0.08, "STRAT_B": 0.08}

# (saved lock on A, saved reallocator cut map, tier level, running mode,
#  A and B after the rewire, the audited cuts)
_REWIRE = {
    "lock_above_the_tier_cap": (
        0.06, None, T50, "LIVE", (0.04, 0.04),
        {"STRAT_A": (0.06, 0.04), "STRAT_B": (0.08, 0.04)},
    ),
    "lower_case_mode": (
        0.06, None, T50, "live", (0.04, 0.04),
        {"STRAT_A": (0.06, 0.04), "STRAT_B": (0.08, 0.04)},
    ),
    "lock_below_the_tier_cap": (
        0.02, None, T50, "LIVE", (0.02, 0.04), {"STRAT_B": (0.08, 0.04)},
    ),
    "realloc_cut_then_the_tier": (
        0.06, {"targets": {"STRAT_B": 0.06}}, T50, "LIVE", (0.04, 0.04),
        {"STRAT_A": (0.06, 0.04), "STRAT_B": (0.06, 0.04)},
    ),
    "tier_25": (
        0.06, None, T25, "LIVE", (0.02, 0.02),
        {"STRAT_A": (0.06, 0.02), "STRAT_B": (0.08, 0.02)},
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_REWIRE))
async def test_the_rewire_reapplies_the_active_tier_after_the_locks_and_cuts(case):
    """review 15 (R14-SLV-8) — a relaunch or soft_restart rebuilds the
    strategies at their design sleeves; the rewire re-applied the saved lock
    (A 0.06) and the reallocator's cut but not the active LIVE tier, so
    before round 15 they ran at A 0.06 and B 0.08 while the tier read
    active (and its STAY runs never write). Now the tier is re-applied last,
    as a cut: A min(0.06, 0.08 x 0.5) = 0.04, B 0.04 (0.02 each at the 25%
    tier); a lock below the cap (0.02) is kept, never raised; a reallocator
    cut (B 0.06) is cut further. The lock itself is unchanged in the
    allocator and in the store, the tier's state is not written, and the
    cuts are audited. The mode is upper-cased."""
    lock, realloc, level, mode, (want_a, want_b), cuts = _REWIRE[case]
    data: dict[str, Any] = {LOCKS: {"STRAT_A": lock}, THROTTLE: _tier("LIVE", level, _SNAP)}
    if realloc is not None:
        data[RK] = copy.deepcopy(realloc)
    repo = _CopyRepo(data)
    audit = _Audit()

    alloc, orch = await _boot(_state(repo, audit, mode))

    a, b = _ab(orch)
    assert a == pytest.approx(want_a)
    assert b == pytest.approx(want_b)
    assert b != pytest.approx(0.08 if realloc is None else 0.06)  # the pre-round-15 sleeve
    assert alloc._operator_locks == {"STRAT_A": pytest.approx(lock)}
    assert repo.data[LOCKS] == {"STRAT_A": lock}
    assert LOCKS not in repo.sets
    assert THROTTLE not in repo.sets
    mult = {T50: 0.5, T25: 0.25}[level]
    assert audit.payloads(REAPPLIED) == [_audit_payload(level, "LIVE", mult, cuts)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "shape", ["no_settings", "mode_none", "mode_blank"],
)
async def test_with_no_mode_on_the_state_no_tier_is_applied_and_the_skip_is_logged(
    shape, settings_log,
):
    """review 15 — the rewire takes the mode from `state.settings.mode`. With
    no settings on the state (the pre-round-15 boot state) or a blank mode it
    does not guess one: no tier is applied (A keeps its 0.06 lock, B its
    design 0.08, nothing audited) and soft_restart.throttle_reapply_skipped
    is logged with reason "mode unknown". Pre-round-15 the rewire never
    looked, and logged nothing."""
    repo = _CopyRepo({LOCKS: {"STRAT_A": 0.06}, THROTTLE: _tier("LIVE", T50, _SNAP)})
    audit = _Audit()
    if shape == "no_settings":
        st = _state(repo, audit, with_settings=False)
    else:
        st = _state(repo, audit, None if shape == "mode_none" else "")

    _alloc, orch = await _boot(st)

    a, b = _ab(orch)
    assert a == pytest.approx(0.06)
    assert b == pytest.approx(0.08)
    assert audit.payloads(REAPPLIED) == []
    assert settings_log.named("soft_restart.throttle_reapply_skipped") == [
        ("warning", {"reason": "mode unknown"})
    ]
    assert settings_log.named("soft_restart.throttle_reapply_err") == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stored",
    [_tier("PAPER", T50, _SNAP), _tier(None, T50, _SNAP), _tier("LIVE", None, _SNAP)],
    ids=["paper_tier", "unstamped_tier", "inactive_tier"],
)
async def test_in_live_another_modes_or_an_inactive_tier_is_not_applied_control(stored):
    """control — booted in LIVE over a PAPER-stamped, an unstamped or an
    inactive tier: A runs at its 0.06 lock and B at its design 0.08, and no
    DRAWDOWN_TIER_REAPPLIED is written (on either code)."""
    repo = _CopyRepo({LOCKS: {"STRAT_A": 0.06}, THROTTLE: copy.deepcopy(stored)})
    audit = _Audit()
    _alloc, orch = await _boot(_state(repo, audit, "LIVE"))
    assert _ab(orch) == (pytest.approx(0.06), pytest.approx(0.08))
    assert audit.payloads(REAPPLIED) == []
    assert THROTTLE not in repo.sets


# ───────────── 3. the lifespan boot state carries settings ─────────────


def _lifespan_boot_state(repo: _Repo, audit: _Audit, settings: Any) -> Any:
    """The first argument of lifespan's one `_rsl(...)` call (the boot
    rewire), evaluated with this repo, logger and settings (as review 12
    does for the audit logger)."""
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
async def test_the_lifespan_boot_rewire_state_carries_the_settings(settings_log):
    """review 15 — lifespan built the boot rewire's state without the
    settings, so the rewire had no mode and a relaunch (the 2 h keep-alive,
    a crash) could not re-apply the active tier. The state now carries the
    process settings; booted with it, A (no lock) and B run at the LIVE
    tier's 0.04, audited, and no skip is logged."""
    repo = _CopyRepo({THROTTLE: _tier("LIVE", T50, _SNAP)})
    audit = _Audit()
    cfg = SimpleNamespace(mode="LIVE")
    st = _lifespan_boot_state(repo, audit, cfg)
    assert st.settings is cfg
    assert st.audit_logger is audit
    assert st.engine_state_repo is repo
    assert st._prior_sleeve_locks is None

    _alloc, orch = await _boot(st)
    assert _ab(orch) == (pytest.approx(0.04), pytest.approx(0.04))
    assert audit.payloads(REAPPLIED) == [
        _audit_payload(T50, "LIVE", 0.5, {"STRAT_A": (0.08, 0.04), "STRAT_B": (0.08, 0.04)})
    ]
    assert settings_log.named("soft_restart.throttle_reapply_skipped") == []


# ───────────── 4. R14-SLV-2 — an unlock reads only this mode's tier ─────────────


def _live_req(slots: dict[str, Any], repo: _Repo, mode: Any = "LIVE", *,
              with_settings: bool = True):
    req = _request(slots=slots, repo=repo)
    if with_settings:
        req.app.state.settings = SimpleNamespace(mode=mode)
    return req


def _tom_req(running: float, repo: _Repo, mode: Any = "LIVE", *, lock: float | None = None,
             with_settings: bool = True):
    tom = _Tom("TOM")
    tom.sleeve_pct = running
    req = _live_req({"TOM": SimpleNamespace(strategy=tom)}, repo, mode,
                    with_settings=with_settings)
    if lock is not None:
        req.app.state.sleeve_allocator.lock("TOM", lock)
    return tom, req


_TOM_SNAP = {"TOM": 0.03, "OTHER": 0.05}

# (running mode, the stored tier) — never this mode's tier.
_NOT_OURS = {
    "paper_tier_in_live": ("LIVE", _tier("PAPER", T50, _TOM_SNAP)),
    "demo_tier_in_live": ("LIVE", _tier("DEMO", T25, _TOM_SNAP)),
    "unstamped_tier_in_live": ("LIVE", _tier(None, T50, _TOM_SNAP)),
    "live_tier_in_paper": ("PAPER", _tier("LIVE", T50, _TOM_SNAP)),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_NOT_OURS))
async def test_another_modes_tier_is_not_active_has_no_snapshot_and_is_never_rewritten(case):
    """review 15 (R14-SLV-2) — LIVE's throttle ignores a PAPER- or
    DEMO-stamped state and an unstamped legacy one (and PAPER a LIVE one),
    so the unlock helpers must too: `_drawdown_throttle_active` is False,
    `_throttle_snapshot_value` is None, and `_rewrite_throttle_snapshot`
    returns False without writing. Round 14 read every one of them as the
    active tier (True, 0.03) and rewrote the other mode's snapshot."""
    mode, stored = _NOT_OURS[case]
    repo = _CopyRepo({THROTTLE: copy.deepcopy(stored)})
    _tom, req = _tom_req(0.03, repo, mode)

    assert await strategies_mod._drawdown_throttle_active(req) is False
    assert await strategies_mod._throttle_snapshot_value(req, "TOM") is None
    assert await strategies_mod._rewrite_throttle_snapshot(req, "TOM", 0.07) is False
    assert THROTTLE not in repo.sets
    assert repo.data[THROTTLE] == stored


# (running mode or None for no settings on the state, the stored tier)
_OURS = {
    "live_tier_in_live": ("LIVE", _tier("LIVE", T50, _TOM_SNAP)),
    "paper_tier_in_paper": ("PAPER", _tier("PAPER", T50, _TOM_SNAP)),
    "unstamped_tier_in_paper": ("PAPER", _tier(None, T50, _TOM_SNAP)),
    "paper_tier_no_settings": (None, _tier("PAPER", T50, _TOM_SNAP)),
    "live_tier_blank_mode": ("", _tier("LIVE", T50, _TOM_SNAP)),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_OURS))
async def test_this_modes_tier_or_an_unscoped_read_is_active_as_before_control(case):
    """control — this mode's tier, a legacy unstamped tier outside LIVE, and
    any tier when no mode is configured (no settings on the state, or a
    blank mode: read unscoped, as before) are active: the snapshot value is
    0.03 and the snapshot entry is rewritten."""
    mode, stored = _OURS[case]
    repo = _CopyRepo({THROTTLE: copy.deepcopy(stored)})
    _tom, req = _tom_req(0.03, repo, mode or "", with_settings=mode is not None)

    assert await strategies_mod._drawdown_throttle_active(req) is True
    assert await strategies_mod._throttle_snapshot_value(req, "TOM") == pytest.approx(0.03)
    assert await strategies_mod._rewrite_throttle_snapshot(req, "TOM", 0.07) is True
    assert repo.sets[THROTTLE] == 1
    assert repo.data[THROTTLE]["pre_throttle_sleeves"] == {
        "TOM": pytest.approx(0.07), "OTHER": pytest.approx(0.05),
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("stamp", ["PAPER", "DEMO", None], ids=["paper", "demo", "unstamped"])
async def test_an_unlock_in_live_restores_the_prelock_sleeve_under_another_modes_tier(stamp):
    """review 15 (R14-SLV-2) — TOM is locked at 0.03 with a saved pre-lock
    sleeve of 0.06, and the saved throttle state is another mode's active
    tier whose snapshot holds TOM's lock. In LIVE that tier is not active,
    so the unlock restores 0.06 and leaves the other mode's snapshot alone.
    Round 14 took the throttle branch: TOM stayed at 0.03 (restored False)
    and the PAPER snapshot was rewritten to 0.06.

    P.101 review 16 — updated: the restore still happens in LIVE (the
    throttle branch is not taken, `snapshot_rewritten` False), and then the
    other mode's still-active tier, whose snapshot recorded TOM's released
    0.03 lock, has that entry rewritten to the restored 0.06 (one write;
    OTHER, the stamp or its absence, and the level kept), so switching back
    neither re-applies the tier from the lock nor lets its RECOVERY restore
    the lock. Round 15 left the other mode's snapshot at 0.03."""
    stored = _tier(stamp, T50, _TOM_SNAP)
    repo = _CopyRepo({THROTTLE: copy.deepcopy(stored), PK: {"TOM": 0.06}, LOCKS: {"TOM": 0.03}})
    tom, req = _tom_req(0.03, repo, "LIVE", lock=0.03)

    out = await asyncio.wait_for(unlock_sleeve("TOM", req), 5)

    assert out["restored"] is True
    assert out["snapshot_rewritten"] is False
    assert out["note"] == "lock released; sleeve restored to its pre-lock value 0.0600 (clamped to design)."
    assert tom.sleeve_pct == pytest.approx(0.06)
    assert repo.sets.get(THROTTLE, 0) == 1  # round 15: never written
    assert repo.data[THROTTLE] == _tier(stamp, T50, {"TOM": 0.06, "OTHER": 0.05})
    assert ("mode" in repo.data[THROTTLE]) is (stamp is not None)  # never stamped by the rewrite
    assert repo.data[PK] == {}
    assert repo.data[LOCKS] == {}
    unlocked = req.app.state.audit_logger.payloads(UNLOCKED)
    assert len(unlocked) == 1
    assert unlocked[0]["throttle_active"] is False
    assert unlocked[0]["restored"] is True


@pytest.mark.asyncio
async def test_an_unlock_in_paper_under_its_own_tier_takes_the_throttle_branch_control():
    """control — the same setup read by the mode that owns the tier (PAPER):
    the throttle governs, TOM stays at 0.03 and the snapshot entry becomes
    the pre-lock 0.06 (on either code)."""
    repo = _CopyRepo({
        THROTTLE: _tier("PAPER", T50, _TOM_SNAP), PK: {"TOM": 0.06}, LOCKS: {"TOM": 0.03},
    })
    tom, req = _tom_req(0.03, repo, "PAPER", lock=0.03)
    out = await asyncio.wait_for(unlock_sleeve("TOM", req), 5)
    assert out["restored"] is False
    assert out["snapshot_rewritten"] is True
    assert tom.sleeve_pct == pytest.approx(0.03)
    assert repo.data[THROTTLE]["pre_throttle_sleeves"]["TOM"] == pytest.approx(0.06)


_WHAT = {
    "lock": "the sleeve it is locked at",
    "throttle": "the sleeve the drawdown throttle will restore it to",
    "running": "the sleeve it runs at now",
}


def _detail_409(raw: str, repaired: float, source: str, *, had_lock: bool) -> str:
    """The whole round-15 409 detail for TOM."""
    lead = (
        "The lock on TOM was not released: its" if had_lock
        else "TOM holds no lock, and its"
    )
    tail = (
        "release the lock and return the strategy to that sleeve" if had_lock
        else "return the strategy to that sleeve"
    )
    return (
        f"{lead} saved pre-lock sleeve ({raw}) is not a usable number, so it "
        f"was replaced with {repaired:.4f}, {_WHAT[source]} (capped at its "
        "design sleeve and, when it can be read, the weekly reallocator's "
        f"cut). Unlock again to {tail} (while a drawdown-throttle tier is "
        "active, it returns to that sleeve when the tier recovers)."
    )


async def _refused(req, status: int) -> HTTPException:
    with pytest.raises(HTTPException) as ei:
        await asyncio.wait_for(unlock_sleeve("TOM", req), 5)
    assert ei.value.status_code == status
    return ei.value


def _refusals(req) -> list[dict[str, Any]]:
    return req.app.state.audit_logger.payloads(REFUSED)


@pytest.mark.asyncio
@pytest.mark.parametrize("stamp", ["PAPER", None], ids=["paper", "unstamped"])
async def test_in_live_the_refusal_repair_ignores_another_modes_tier_snapshot(stamp):
    """review 15 (R14-SLV-2) — TOM holds no lock, runs at 0.03, and its saved
    pre-lock sleeve is unusable; the saved state is another mode's active
    tier with a snapshot of 0.06 for TOM. In LIVE that snapshot is not a
    sleeve LIVE's throttle will restore, so the repair is the running 0.03
    (`repaired_from` "running"); round 14 repaired to the other mode's 0.06
    ("throttle"). The second unlock restores 0.03 (no tier is active in
    LIVE) and the other mode's snapshot is never written.

    P.101 review 16 — updated: the refusal still writes no throttle state
    (now asserted right after it), but the second unlock, a restore in LIVE,
    rewrites the other mode's still-active tier snapshot entry for TOM to
    the restored 0.03 (one write; OTHER, the stamp or its absence and the
    level kept). Round 15 never wrote that snapshot.

    P.101 review 17 — updated: another mode's tier entry is rewritten only
    when it holds the lock the unlock released (R16-SLV-OTHERMODE-1). TOM
    held no lock here, so the other mode's 0.06 is a value that tier
    recorded from something else, and the second unlock (still a restore of
    0.03 in LIVE, `had_lock` False in its audit) leaves it: the throttle
    state is never written, by the refusal or by the unlock. Round 16
    rewrote it to 0.03, lowering the sleeve that tier's RECOVERY restores.

    P.101 review 18 — updated: an entry that does not hold the released lock
    is now lowered to the restored value when it is above it, never raised
    (`_rewrite_other_mode_snapshot`). The other mode's 0.06 is above the
    0.03 this LIVE unlock restores (`had_lock` False, no lock released), so
    the second unlock rewrites it to 0.03: one write of the throttle state,
    OTHER's 0.05, the level and the stamp (or its absence) kept; this mode's
    `snapshot_rewritten` stays False. The refusal still writes no throttle
    state. Round 17 left 0.06, so that tier's RECOVERY would restore TOM to
    twice the sleeve the unlock restored."""
    stored = _tier(stamp, T50, {"TOM": 0.06, "OTHER": 0.05})
    repo = _CopyRepo({THROTTLE: copy.deepcopy(stored), PK: {"TOM": "garbage"}})
    tom, req = _tom_req(0.03, repo, "LIVE")

    exc = await _refused(req, 409)
    assert THROTTLE not in repo.sets  # the refusal writes no throttle state
    assert repo.data[THROTTLE] == stored
    # The repair first (round 14: 0.06 from "throttle"), then the whole text.
    assert repo.data[PK] == {"TOM": pytest.approx(0.03)}
    assert _refusals(req) == [{
        "strategy_id": "TOM",
        "reason": "prelock_unusable",
        "raw": "'garbage'",
        "repaired_to": pytest.approx(0.03),
        "repaired_from": "running",
        "had_lock": False,
        "record_saved": True,
    }]
    assert exc.detail == _detail_409("'garbage'", 0.03, "running", had_lock=False)
    assert tom.sleeve_pct == pytest.approx(0.03)

    out = await asyncio.wait_for(unlock_sleeve("TOM", req), 5)
    assert out["restored"] is True
    assert out["snapshot_rewritten"] is False
    assert tom.sleeve_pct == pytest.approx(0.03)
    assert repo.data[PK] == {}
    # Round 17 never wrote it (no lock was released); the 0.06 entry is above
    # the restored 0.03, so it is now lowered to 0.03 (one write).
    assert repo.sets.get(THROTTLE) == 1
    assert repo.data[THROTTLE] == {
        **stored, "pre_throttle_sleeves": {"TOM": pytest.approx(0.03), "OTHER": 0.05},
    }
    unlocked = req.app.state.audit_logger.payloads(UNLOCKED)
    assert len(unlocked) == 1
    assert unlocked[0]["had_lock"] is False
    assert unlocked[0]["restored"] is True
    assert unlocked[0]["throttle_active"] is False


# ───────────── 5. the 409 text ─────────────

# (running mode, lock held, running sleeve, extra engine state, keys whose
#  reads fail, repaired, repaired_from)
_TEXT_CASES = {
    "locked": ("LIVE", 0.06, 0.03, {}, set(), 0.06, "lock"),
    "locked_realloc_cut_unreadable": ("LIVE", 0.06, 0.03, {}, {RK}, 0.06, "lock"),
    "locked_realloc_cut_lower": (
        "LIVE", 0.06, 0.03, {RK: {"targets": {"TOM": 0.04}}}, set(), 0.04, "lock",
    ),
    "no_lock_running": ("LIVE", None, 0.03, {}, set(), 0.03, "running"),
    "no_lock_own_tier": (
        "PAPER", None, 0.03, {THROTTLE: _tier("PAPER", T50, {"TOM": 0.06})}, set(),
        0.06, "throttle",
    ),
    "locked_own_tier": (
        "LIVE", 0.06, 0.03, {THROTTLE: _tier("LIVE", T50, {"TOM": 0.06})}, set(),
        0.06, "lock",
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_TEXT_CASES))
async def test_the_409_says_capped_when_readable_and_how_a_tier_recovery_restores_it(case):
    """review 15 — the 409 detail now says the repair is "capped at its
    design sleeve and, when it can be read, the weekly reallocator's cut"
    (an unreadable cut store does not lower it: the lock's 0.06 stands) and
    ends "... (while a drawdown-throttle tier is active, it returns to that
    sleeve when the tier recovers)." Round 14: "(no higher than its design
    sleeve or the weekly reallocator's cut)", ending at "that sleeve.".
    Under this mode's active tier the claim holds: the second unlock writes
    the repaired value into the tier's recovery snapshot."""
    mode, lock, running, extra, fail, want, source = _TEXT_CASES[case]
    data: dict[str, Any] = {PK: {"TOM": "garbage"}}
    if lock is not None:
        data[LOCKS] = {"TOM": lock}
    data.update(copy.deepcopy(extra))
    repo = _CopyRepo(data)
    repo.fail_keys = set(fail)
    tom, req = _tom_req(running, repo, mode, lock=lock)

    exc = await _refused(req, 409)
    assert exc.detail == _detail_409("'garbage'", want, source, had_lock=lock is not None)
    assert "no higher than its design sleeve" not in exc.detail
    assert exc.detail.endswith(
        "(while a drawdown-throttle tier is active, it returns to that sleeve "
        "when the tier recovers)."
    )
    assert [r["repaired_from"] for r in _refusals(req)] == [source]
    assert repo.data[PK] == {"TOM": pytest.approx(want)}

    if THROTTLE in extra:
        repo.fail_keys = set()
        out = await asyncio.wait_for(unlock_sleeve("TOM", req), 5)
        assert out["restored"] is False
        assert out["snapshot_rewritten"] is True
        assert tom.sleeve_pct == pytest.approx(running)
        assert repo.data[THROTTLE]["pre_throttle_sleeves"]["TOM"] == pytest.approx(want)


# ───────────── 6. the relaunch rewire's audit notes ─────────────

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
async def test_the_unusable_lock_note_says_an_api_unlock_may_end_the_hold(bad):
    """review 15 — the note said the hold ends "or it is unlocked"; the app
    has no unlock control, and whether an unlock ends the hold depends on
    the saved pre-lock sleeve (see the control below). Pinned whole."""
    repo = _CopyRepo({LOCKS: {"STRAT_A": bad, "STRAT_B": 0.03}})
    audit = _Audit()
    _alloc, orch = await _boot(_state(repo, audit, with_settings=False))
    assert orch.slots["STRAT_A"].strategy.sleeve_pct == 0.0
    rows = audit.payloads(LOCK_AUDIT)
    assert len(rows) == 1
    assert rows[0]["strategy_id"] == "STRAT_A"
    assert rows[0]["note"] == _LOCK_NOTE_15
    assert not rows[0]["note"].endswith("or it is unlocked")


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [math.nan, "x", -0.3], ids=_ids([math.nan, "x", -0.3]))
async def test_the_unusable_target_note_says_when_the_hold_ends(bad):
    """review 15 — the note said "held at 0 for now; the next weekly
    reallocation re-derives the cut when it sizes the strategy (one it no
    longer sizes stays at 0 until the next relaunch)". It now reads "held at
    0 until a weekly reallocation that sizes it re-derives the cut (one the
    reallocator stops sizing returns to its design sleeve at the next
    relaunch, unless LIVE's long-only posture excluded it, which keeps the
    0); a drawdown-throttle recovery can also change it". Pinned whole."""
    repo = _CopyRepo({RK: {"targets": {"STRAT_A": bad, "STRAT_B": 0.05}}})
    audit = _Audit()
    _alloc, orch = await _boot(_state(repo, audit, with_settings=False))
    assert orch.slots["STRAT_A"].strategy.sleeve_pct == 0.0
    rows = audit.payloads(TARGET_AUDIT)
    assert len(rows) == 1
    assert rows[0]["strategy_id"] == "STRAT_A"
    assert rows[0]["note"] == _TARGET_NOTE_15
    assert "stays at 0 until the next relaunch" not in rows[0]["note"]
    assert audit.payloads(LOCK_AUDIT) == []


# (the saved pre-lock record for STRAT_A, whether the unlock ends the hold, A after)
_UNLOCK_ENDS = {
    "usable_prelock_restored": ({"STRAT_A": 0.05}, True, 0.05),
    "no_prelock_design": ({}, True, 0.08),
    "unusable_prelock_refused": ({"STRAT_A": "garbage"}, False, 0.0),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_UNLOCK_ENDS))
async def test_whether_an_unlock_ends_the_hold_depends_on_the_saved_prelock_control(case):
    """control — the claim the new lock note makes: after a relaunch holds
    STRAT_A at 0 over an unusable saved lock, an unlock with a usable saved
    pre-lock sleeve (0.05) or none (design 0.08) ends the hold, while one
    over an unusable pre-lock record is refused (409) and the 0 lock stays."""
    prelock, ends, want = _UNLOCK_ENDS[case]
    repo = _CopyRepo({LOCKS: {"STRAT_A": math.nan, "STRAT_B": 0.03}, PK: dict(prelock)})
    audit = _Audit()
    alloc, orch = await _boot(_state(repo, audit, with_settings=False))
    a = orch.slots["STRAT_A"].strategy
    assert a.sleeve_pct == 0.0
    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        sleeve_allocator=alloc, orchestrator=orch, audit_logger=audit, engine_state_repo=repo,
    )))
    if ends:
        out = await asyncio.wait_for(unlock_sleeve("STRAT_A", req), 5)
        assert out["restored"] is True
        assert "STRAT_A" not in alloc._operator_locks
    else:
        with pytest.raises(HTTPException) as ei:
            await asyncio.wait_for(unlock_sleeve("STRAT_A", req), 5)
        assert ei.value.status_code == 409
        assert alloc._operator_locks["STRAT_A"] == 0.0
    assert a.sleeve_pct == pytest.approx(want)
