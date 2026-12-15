"""P.101 review 16 — the drawdown tier's re-apply records what it cut from, a
lock placed during a tier stays under the tier, and an unlock keeps every
mode's tier snapshot in step.

1. THR-R15-1. An active LIVE tier with an EMPTY snapshot (engaged with no
   engine running): the relaunch rewire cuts S (design 0.10) to 0.05 and now
   records S: 0.10 in the tier's `pre_throttle_sleeves`
   (drawdown_throttle.reapply_snapshot_recorded). So a second re-apply (the
   same instances, or another relaunch after the throttle persisted its
   state) still gives 0.05, the tier's RECOVERY restores 0.10, and an
   escalation to 25PCT gives 0.025. Round 15 recorded nothing: each re-apply
   cut from the running sleeve (0.05 -> 0.025), the throttle's next write
   made the cut its snapshot, RECOVERY restored the cut (0.05) and the
   escalation cut the cut (0.0125).
2. THR-R15-5 / CLAIM-5. A snapshot {OTHER: 0.10} and S registered after the
   tier engaged: the re-apply cuts S and records the sleeve it was cut from
   (its design 0.10, or a reallocator cut 0.06 applied first), and RECOVERY
   restores both. Round 15 restored only OTHER. The recording re-reads the
   state under the lock and writes nothing when the tier escalated, cleared
   or became another mode's since the re-apply read it; an entry that is
   usable by then is kept (an unusable one is replaced). Each skipped case
   is followed, on the same store, by a re-apply that does record.
3. R15-SLV-NAN. A running sleeve that is not a finite non-negative number
   (NaN, negative, inf, text) under an active tier is cut to the design
   sleeve x the multiplier (its snapshot entry x the multiplier when it has
   one), audited with "before" null; the design value is recorded for one
   with no entry. Round 15 left NaN, inf and negative sleeves in place (the
   sizer reads NaN as full size) and skipped text.
4. THR-R15-2. A lock placed during a PAPER 50PCT tier (snapshot TOM 0.08,
   running 0.04) records 0.08 (what the tier restores, capped at design) as
   the pre-lock sleeve, not the tier's cut 0.04; an unlock during the tier
   leaves the snapshot at 0.08, and a relaunch gives 0.04. Round 15
   recorded 0.04, the unlock wrote it into the snapshot, and the relaunch
   gave 0.02 (design x 0.5 x 0.5) with no lock held.
5. THR-R15-3. A lock placed during this mode's tier still runs under it: the
   slot runs at the tier's cap (snapshot x multiplier), or where it runs now
   when the tier recorded no value for it or the state cannot be read; the
   operator's value is the saved lock; `drawdown_tier_capped` is True in the
   response and the SLEEVE_LOCKED audit, with the new note. Round 15 raised
   the slot to the lock. Controls: a lock below the cap, no tier, another
   mode's tier.
6. THR-R15-4. A LIVE tier's snapshot holds TOM's released lock 0.03; an
   unlock in PAPER restores TOM and rewrites that LIVE entry to the restored
   value (other LIVE entries untouched), so back in LIVE the relaunch cuts
   from it (0.04, not 0.015). Control: no LIVE entry for TOM, nothing
   written.
7. CLAIM-6. An unlock during this mode's tier for a strategy the tier has no
   snapshot entry for adds the entry (`snapshot_rewritten` True, no
   owed-restore suffix) and RECOVERY restores it. Round 15 left it out, kept
   the record and asked for another unlock. Control: an EMPTY snapshot is
   not written (one entry would narrow the throttle's escalation, which
   scales every current sleeve while the snapshot is empty); the record is
   kept, as before. The throttle-branch unlock notes now say "left where it
   is" (was "left where the throttle set it").

Tests named `..._control` pass on the pre-round-16 code too; every other test
fails there and passes now, for the behavioural reason given in its
docstring.

P.101 review 17 — updated pins (each test says what changed; each fails on
the pre-round-17 code and passes now):
- Section 2. `reapply_active_tier` now reads the state, cuts and records in
  ONE hold of THROTTLE_STATE_LOCK, on the state it read (THR-R16-1); the
  recording no longer re-reads it. The round-16 test of a state that changed
  between the read and the recording's re-read described a window that no
  longer exists; it is replaced by
  `test_a_throttle_run_waiting_on_the_state_lock_runs_after_the_recording`:
  the real throttle's run, started during the re-apply's read, waits on the
  lock and reads the recorded snapshot (an escalation steps S, a RECOVERY
  restores it, a RECOVERY_PENDING over an empty snapshot persists the
  recorded sleeves, not the cuts). The usable-entry test now puts the entry
  in the state the re-apply reads, pins one read, and judges the entries on
  it.
- Section 5. The lock-during-tier note now says what happens when the tier
  recovers and that the lock applies in full from the next relaunch or a
  re-lock then (THR-R16-3 / R16-CLAIM-4). A lock while the throttle state
  cannot be read is refused with HTTP 503 and SLEEVE_LOCK_REFUSED reason
  "throttle_state_unreadable", before any write (R16-CLAIM-2/3); round 16
  applied it capped at the running sleeve.

P.101 review 18 — updated pins (each test says what changed; each fails on
the pre-round-18 code and passes now):
- Section 5. A lock capped by a tier that recorded NO sleeve for the strategy
  now says that the tier's recovery leaves it where it runs ("The tier
  recorded no sleeve for this strategy, so its recovery leaves it at ...;
  the lock applies in full from the next relaunch, or if you lock it again
  after the tier recovers."); round 17's note promised a return to a sleeve
  the tier never recorded. The 503 refusal detail while the throttle state
  cannot be read now ends "try again. To cut this strategy's risk now,
  disable it or pause trading." (round 17: "try again.").

P.101 review 19 — updated pins (each updated test says what changed; each
fails on the pre-round-19 code and passes now):
- Section 5. Both lock-during-a-tier notes now say what a relaunch while the
  tier is active does (C18-5 / R18-PINSLV-NOTE-1): it runs the strategy at
  the tier's cut of the lock, so the lock applies in full only once the tier
  has recovered; with no entry for the strategy, it stays where it runs only
  if the tier recovers before the next relaunch, and after a relaunch during
  the tier the tier's recovery restores the lock. Round 18 said the lock
  applies in full from the next relaunch (a relaunch during the tier
  re-applies the tier) and that the no-entry tier's recovery leaves the
  strategy where it runs (after such a relaunch it restores the lock). The
  cap is unchanged.
"""
from __future__ import annotations

import asyncio
import copy
import math
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import app.api.settings as settings_mod
import app.modules.risk.drawdown_throttle as dt
import pytest
from app.api.strategies import SleeveLockIn, lock_sleeve, unlock_sleeve
from app.modules.risk.sleeve_write import make_throttle_sleeve_setter
from app.modules.strategies.sleeve_allocator import SleeveAllocator
from fastapi import HTTPException

from tests.unit.test_p501_review6_sleeves import _Audit, _Tom
from tests.unit.test_p501_review13_sleeves import _CopyRepo
from tests.unit.test_p501_review15_sleeves import _orch, _running, _Spy, _tier, _tom_req

THROTTLE = "drawdown_throttle_state"
LOCKS = "sleeve_operator_locks"
PK = "sleeve_operator_prelock"
RK = "sleeve_realloc_applied"
REAPPLIED = "DRAWDOWN_TIER_REAPPLIED"
RECOVERY = "DRAWDOWN_RECOVERY"
LOCKED = "SLEEVE_LOCKED"
LOCK_REFUSED = "SLEEVE_LOCK_REFUSED"
UNLOCKED = "SLEEVE_UNLOCKED"
RECORDED = "drawdown_throttle.reapply_snapshot_recorded"

T50 = "DRAWDOWN_THROTTLE_50PCT"
T25 = "DRAWDOWN_THROTTLE_25PCT"


@pytest.fixture
def dt_log(monkeypatch) -> _Spy:
    spy = _Spy()
    monkeypatch.setattr(dt, "log", spy)
    return spy


@pytest.fixture
def fresh_state_lock(monkeypatch) -> asyncio.Lock:
    """P.101 review 17 — a new THROTTLE_STATE_LOCK for this test: a
    module-level asyncio.Lock binds to the first event loop that waits on it,
    each test runs on its own loop, and a throttle run waits on it here. The
    code reads the module global at call time."""
    lock = asyncio.Lock()
    monkeypatch.setattr(dt, "THROTTLE_STATE_LOCK", lock, raising=True)
    return lock


# ─────────────────────────────── harness ───────────────────────────────


class _S:
    """A strategy with design sleeve 0.10 (on the class, the sizer's base)."""

    sleeve_pct = 0.10

    def __init__(self) -> None:
        self.id = "S"


class _Other:
    sleeve_pct = 0.10

    def __init__(self) -> None:
        self.id = "OTHER"


class _T:
    sleeve_pct = 0.06

    def __init__(self) -> None:
        self.id = "T"


def _state_of(stored_mode: str, level: str | None, snap: dict[str, Any] | None) -> dict[str, Any]:
    """A persisted throttle state as the throttle writes it (`snap` None: no
    `pre_throttle_sleeves` key at all)."""
    st: dict[str, Any] = {
        "mode": stored_mode, "active_level": level, "consecutive_recovery_evals": 0,
    }
    if snap is not None:
        st["pre_throttle_sleeves"] = dict(snap)
    return st


async def _relaunch(repo: Any, mode: str, *classes: type, audit: Any = None) -> SimpleNamespace:
    """One boot or soft_restart rewire: fresh instances of `classes` at their
    design sleeves, a real empty SleeveAllocator, the mode on the state."""
    orch = SimpleNamespace(slots={})
    for cls in classes:
        inst = cls()
        assert "sleeve_pct" not in vars(inst)
        orch.slots[inst.id] = SimpleNamespace(strategy=inst)
    alloc = SleeveAllocator()
    state = SimpleNamespace(
        _prior_sleeve_locks=None, engine_state_repo=repo,
        audit_logger=audit if audit is not None else _Audit(),
        settings=SimpleNamespace(mode=mode), orchestrator=orch, sleeve_allocator=alloc,
    )
    await asyncio.wait_for(settings_mod._rewire_sleeve_locks(state, alloc, orch), 5)
    return state


def _sleeve(state: Any, sid: str) -> Any:
    return state.orchestrator.slots[sid].strategy.sleeve_pct


class _Row:
    def __init__(self, equity: float) -> None:
        self.account_equity = equity
        self.combined_pnl = 0.0


class _Equity:
    def __init__(self) -> None:
        self.rows: list[_Row] = []

    async def list_recent(self, limit: int = 1440, mode: str | None = None) -> list[_Row]:
        return list(self.rows)


_HEALTHY = [_Row(100_000.0)] * 12 + [_Row(99_500.0)]  # 0.5% drawdown
_LIVE_9PCT = [_Row(100_000.0)] * 12 + [_Row(91_000.0)]  # LIVE 25PCT (8-10%)


def _throttle(repo: Any, state: Any, mode: str) -> tuple[dt.DrawdownThrottle, _Equity, _Audit]:
    """The real DrawdownThrottle over this store, writing sleeves through the
    app's own setter (which never raises a sleeve above a held lock)."""
    eq, audit = _Equity(), _Audit()
    thr = dt.DrawdownThrottle(
        equity_repo=eq, engine_state_repo=repo, audit_logger=audit,
        orchestrator=state.orchestrator, mode=mode, starting_equity=100_000.0,
        sleeve_setter=make_throttle_sleeve_setter(lambda: state),
    )
    return thr, eq, audit


async def _recover(thr: dt.DrawdownThrottle, eq: _Equity) -> None:
    """Healthy equity for the required evaluations: RECOVERY on the last."""
    eq.rows = list(_HEALTHY)
    kinds = [(await asyncio.wait_for(thr.run_once(), 5)).kind
             for _ in range(thr.recovery_evals_required)]
    assert kinds == ["RECOVERY_PENDING"] * (thr.recovery_evals_required - 1) + ["RECOVERY"]


def _snap(repo: Any) -> dict[str, Any]:
    return repo.data[THROTTLE]["pre_throttle_sleeves"]


def _approx_map(m: dict[str, float]) -> dict[str, Any]:
    return {k: pytest.approx(v) for k, v in m.items()}


def _payload(level: str, mode: str, mult: float,
             cuts: dict[str, tuple[float | None, float]]) -> dict[str, Any]:
    return {
        "level": level,
        "mode": mode,
        "sleeve_multiplier": pytest.approx(mult),
        "cuts": {
            k: {"before": None if b is None else pytest.approx(b), "after": pytest.approx(a)}
            for k, (b, a) in cuts.items()
        },
    }


# ───────────── 1. THR-R15-1 — an empty-snapshot tier across relaunches ─────────────


@pytest.mark.asyncio
async def test_a_relaunch_under_an_empty_snapshot_tier_records_what_it_cut_from(dt_log):
    """review 16 (THR-R15-1) — the LIVE 50PCT tier engaged with no engine
    running, so its snapshot is empty. The relaunch rewire cuts S (design
    0.10) to 0.05 and now records S: 0.10 in the tier's snapshot (one write,
    the rest of the state unchanged, logged). A second re-apply of the same
    instances leaves S at 0.05. Round 15 wrote nothing and the second
    re-apply cut the cut again (0.025)."""
    stored = _state_of("LIVE", T50, {})
    repo = _CopyRepo({THROTTLE: copy.deepcopy(stored)})
    audit = _Audit()

    state = await _relaunch(repo, "LIVE", _S, audit=audit)

    assert _sleeve(state, "S") == pytest.approx(0.05)
    assert audit.payloads(REAPPLIED) == [_payload(T50, "LIVE", 0.5, {"S": (0.10, 0.05)})]
    assert repo.data[THROTTLE] == {**stored, "pre_throttle_sleeves": {"S": pytest.approx(0.10)}}
    assert repo.sets.get(THROTTLE) == 1
    assert dt_log.named(RECORDED) == [
        ("info", {"level": T50, "mode": "LIVE", "strategies": ["S"]}),
    ]

    again = await asyncio.wait_for(
        dt.reapply_active_tier(repo, state.orchestrator, mode="LIVE", audit_logger=audit), 5
    )
    assert again == {}
    assert _sleeve(state, "S") == pytest.approx(0.05)
    assert repo.sets.get(THROTTLE) == 1  # nothing left to record


@pytest.mark.asyncio
async def test_a_second_relaunch_after_the_throttle_persisted_its_state_still_gives_the_tier(dt_log):
    """review 16 (THR-R15-1) — relaunch (S 0.05), one healthy evaluation
    (RECOVERY_PENDING, which persists the state and its snapshot), relaunch
    again: S is 0.05 both times and the snapshot stays S: 0.10. Round 15's
    RECOVERY_PENDING persisted the running cut as the snapshot (S: 0.05) and
    the second relaunch gave 0.025: the cuts compounded with each restart."""
    repo = _CopyRepo({THROTTLE: _state_of("LIVE", T50, {})})

    first = await _relaunch(repo, "LIVE", _S)
    assert _sleeve(first, "S") == pytest.approx(0.05)
    thr, eq, _audit = _throttle(repo, first, "LIVE")
    eq.rows = list(_HEALTHY)
    assert (await asyncio.wait_for(thr.run_once(), 5)).kind == "RECOVERY_PENDING"
    assert repo.data[THROTTLE]["active_level"] == T50
    assert repo.data[THROTTLE]["consecutive_recovery_evals"] == 1
    assert _snap(repo) == {"S": pytest.approx(0.10)}

    second = await _relaunch(repo, "LIVE", _S)
    assert _sleeve(second, "S") == pytest.approx(0.05)
    assert _snap(repo) == {"S": pytest.approx(0.10)}


@pytest.mark.asyncio
async def test_the_tiers_recovery_restores_the_sleeve_the_relaunch_cut_from():
    """review 16 (THR-R15-1) — after the relaunch cut S to 0.05, the drawdown
    clears for the required evaluations: RECOVERY restores S to its 0.10,
    audits it in `restored_sleeves` and clears the tier. Round 15's
    RECOVERY restored the cut, 0.05, and cleared the tier: S stayed at half
    size with no tier active."""
    repo = _CopyRepo({THROTTLE: _state_of("LIVE", T50, {})})
    state = await _relaunch(repo, "LIVE", _S)
    assert _sleeve(state, "S") == pytest.approx(0.05)
    thr, eq, audit = _throttle(repo, state, "LIVE")

    await _recover(thr, eq)

    assert _sleeve(state, "S") == pytest.approx(0.10)
    rec = audit.payloads(RECOVERY)
    assert len(rec) == 1
    assert rec[0]["restored_sleeves"] == {"S": pytest.approx(0.10)}
    assert repo.data[THROTTLE]["active_level"] is None
    assert _snap(repo) == {}


@pytest.mark.asyncio
async def test_an_escalation_after_the_relaunch_cuts_from_the_recorded_sleeve():
    """review 16 (THR-R15-1) — after the relaunch (S 0.05 at 50PCT) the LIVE
    drawdown reaches 9%: the throttle escalates to 25PCT from the snapshot,
    S 0.10 x 0.25 = 0.025, and the snapshot stays S: 0.10. Round 15
    escalated from the running cut (its snapshot was empty): 0.0125."""
    repo = _CopyRepo({THROTTLE: _state_of("LIVE", T50, {})})
    state = await _relaunch(repo, "LIVE", _S)
    thr, eq, _audit = _throttle(repo, state, "LIVE")

    eq.rows = list(_LIVE_9PCT)
    d = await asyncio.wait_for(thr.run_once(), 5)

    assert d.kind == "ENGAGE_LEVEL_N"
    assert d.new_level is not None
    assert d.new_level.name == T25
    assert _sleeve(state, "S") == pytest.approx(0.025)
    assert repo.data[THROTTLE]["active_level"] == T25
    assert _snap(repo) == {"S": pytest.approx(0.10)}


# ───────────── 2. THR-R15-5 / CLAIM-5 — a strategy registered after the ENGAGE ─────────────


# (saved reallocator cut map, S after the rewire, the sleeve S is recorded at)
_LATE = {
    "at_design": (None, 0.05, 0.10),
    "under_a_reallocator_cut": ({"targets": {"S": 0.06}}, 0.03, 0.06),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_LATE))
async def test_a_strategy_registered_after_the_engage_is_recorded_and_restored_by_recovery(
    case, dt_log,
):
    """review 16 (THR-R15-5 / CLAIM-5) — a PAPER 50PCT tier whose snapshot
    holds only OTHER 0.10; S has no entry. The relaunch cuts OTHER to 0.05
    and S to half the sleeve it runs at after the locks and cuts (its design
    0.10, or the reallocator's 0.06), and records that sleeve for S; OTHER's
    entry is kept. RECOVERY then restores both. Round 15 recorded nothing
    and RECOVERY restored only OTHER: S stayed at its cut."""
    realloc, s_after, s_recorded = _LATE[case]
    data: dict[str, Any] = {THROTTLE: _state_of("PAPER", T50, {"OTHER": 0.10})}
    if realloc is not None:
        data[RK] = copy.deepcopy(realloc)
    repo = _CopyRepo(data)
    audit = _Audit()

    state = await _relaunch(repo, "PAPER", _S, _Other, audit=audit)

    assert _sleeve(state, "S") == pytest.approx(s_after)
    assert _sleeve(state, "OTHER") == pytest.approx(0.05)
    assert audit.payloads(REAPPLIED) == [_payload(T50, "PAPER", 0.5, {
        "S": (s_recorded, s_after), "OTHER": (0.10, 0.05),
    })]
    assert _snap(repo) == _approx_map({"OTHER": 0.10, "S": s_recorded})
    assert dt_log.named(RECORDED) == [
        ("info", {"level": T50, "mode": "PAPER", "strategies": ["S"]}),
    ]

    thr, eq, taudit = _throttle(repo, state, "PAPER")
    await _recover(thr, eq)
    assert _sleeve(state, "S") == pytest.approx(s_recorded)
    assert _sleeve(state, "OTHER") == pytest.approx(0.10)
    assert taudit.payloads(RECOVERY)[0]["restored_sleeves"] == _approx_map(
        {"OTHER": 0.10, "S": s_recorded}
    )


class _SwapRepo(_CopyRepo):
    """Changes the stored throttle state just before its Nth read.

    P.101 review 17 — round 16's re-apply read the state, let go of the
    state lock, and its recording re-read it (N=2 was that re-read). Round
    17 reads it once, so a swap on a second read never fires; the tests
    below count the reads."""

    def __init__(self, data: dict[str, Any], *, on_read: int,
                 swap: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
        super().__init__(data)
        self.on_read = on_read
        self.swap = swap
        self.throttle_reads = 0

    async def get(self, key: str, default: Any = None) -> Any:
        if key == THROTTLE:
            self.throttle_reads += 1
            if self.throttle_reads == self.on_read:
                self.data[THROTTLE] = self.swap(copy.deepcopy(self.data[THROTTLE]))
        return await super().get(key, default)


class _RaceRepo(_CopyRepo):
    """P.101 review 17 — inside the FIRST read of the throttle state (the
    re-apply's read, made while it holds THROTTLE_STATE_LOCK) starts
    `start_run()`, a throttle run, as a task, and lets it reach the state
    lock and wait there before that read returns. Logs each read and write
    of the state as (op, "reapply" | "run")."""

    def __init__(self, data: dict[str, Any]) -> None:
        super().__init__(data)
        self.start_run: Callable[[], Any] | None = None
        self.run_task: asyncio.Task | None = None
        self.ops: list[tuple[str, str]] = []

    def _who(self) -> str:
        return "run" if asyncio.current_task() is self.run_task else "reapply"

    async def get(self, key: str, default: Any = None) -> Any:
        if key == THROTTLE and self.start_run is not None:
            start, self.start_run = self.start_run, None
            self.run_task = asyncio.create_task(start())
            for _ in range(5):
                await asyncio.sleep(0)
            # The run is waiting on the state lock and has not read the state.
            assert dt.THROTTLE_STATE_LOCK.locked()
            assert not self.run_task.done()
            assert self.ops == []
        if key == THROTTLE:
            self.ops.append(("get", self._who()))
        return await super().get(key, default)

    async def set(self, key: str, value: Any) -> None:
        if key == THROTTLE:
            self.ops.append(("set", self._who()))
        await super().set(key, value)


# (the LIVE 50PCT tier's snapshot, the waiting run is its last recovery
#  evaluation, the equity that run reads, its decision, S and OTHER after it,
#  the level and snapshot it leaves, the strategies the recording logged)
_RACES = {
    "escalation": (
        {"OTHER": 0.10}, False, _LIVE_9PCT, "ENGAGE_LEVEL_N",
        {"S": 0.025, "OTHER": 0.025}, T25, {"OTHER": 0.10, "S": 0.10}, ["S"],
    ),
    "recovery": (
        {"OTHER": 0.10}, True, _HEALTHY, "RECOVERY",
        {"S": 0.10, "OTHER": 0.10}, None, {}, ["S"],
    ),
    "recovery_pending_over_an_empty_snapshot": (
        {}, False, _HEALTHY, "RECOVERY_PENDING",
        {"S": 0.05, "OTHER": 0.05}, T50, {"S": 0.10, "OTHER": 0.10}, ["OTHER", "S"],
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_RACES))
async def test_a_throttle_run_waiting_on_the_state_lock_runs_after_the_recording(
    case, dt_log, fresh_state_lock,
):
    """review 16 (CLAIM-5) — the re-apply records, in this mode's still-active
    tier snapshot, the sleeve it cut each strategy with no usable entry from.

    P.101 review 17 — updated (THR-R16-1; was `test_the_recording_is_skipped
    _when_the_state_changed_since_the_reapply_read_it`): the re-apply now
    reads the state, cuts and records in ONE hold of THROTTLE_STATE_LOCK, so
    the window that test staged (the state changing between the re-apply's
    read and its recording's re-read) no longer exists. Here the real
    DrawdownThrottle's run starts while the re-apply reads the LIVE 50PCT
    state and waits on the lock. The re-apply reads the state once, cuts S
    and OTHER (0.10 -> 0.05) and writes its recording (S: 0.10, and OTHER:
    0.10 over an empty snapshot) before the run reads anything; the run
    then works from the recorded snapshot: an escalation to 25PCT steps S
    too (0.025), a RECOVERY restores S (0.10), and a RECOVERY_PENDING over
    the empty snapshot persists the recorded 0.10s, not the cuts. Round 16
    released the lock after its read: the run went in between, the
    escalation left S at 0.05 above the new tier, the RECOVERY left S at
    0.05 with no tier active, the RECOVERY_PENDING persisted the cuts (0.05)
    as the sleeves the tier restores, and the recording then wrote nothing
    (the tier had changed, or the entries were usable by then)."""
    snap, last_eval, rows, kind, after, level, snap_after, logged = _RACES[case]
    orch = SimpleNamespace(slots={
        "S": SimpleNamespace(strategy=_S()), "OTHER": SimpleNamespace(strategy=_Other()),
    })
    repo = _RaceRepo({THROTTLE: _state_of("LIVE", T50, snap)})
    thr, eq, taudit = _throttle(repo, SimpleNamespace(orchestrator=orch, sleeve_allocator=None), "LIVE")
    eq.rows = list(rows)
    if last_eval:
        repo.data[THROTTLE]["consecutive_recovery_evals"] = thr.recovery_evals_required - 1
    repo.start_run = thr.run_once

    cuts = await asyncio.wait_for(dt.reapply_active_tier(repo, orch, mode="LIVE"), 5)
    assert repo.run_task is not None
    decision = await asyncio.wait_for(repo.run_task, 5)

    assert cuts == {
        "S": (pytest.approx(0.10), pytest.approx(0.05)),
        "OTHER": (pytest.approx(0.10), pytest.approx(0.05)),
    }
    assert decision.kind == kind
    assert _running(orch) == _approx_map(after)
    st = repo.data[THROTTLE]
    assert st["mode"] == "LIVE"
    assert st["active_level"] == level
    assert st["pre_throttle_sleeves"] == _approx_map(snap_after)
    if kind == "RECOVERY":
        assert [p["restored_sleeves"] for p in taudit.payloads(RECOVERY)] == [
            _approx_map({"OTHER": 0.10, "S": 0.10}),
        ]
    # One read by the re-apply and its recording, then the waiting run.
    assert repo.ops == [("get", "reapply"), ("set", "reapply"), ("get", "run"), ("set", "run")]
    assert dt_log.named(RECORDED) == [
        ("info", {"level": T50, "mode": "LIVE", "strategies": logged}),
    ]


# (S's entry in the state the re-apply reads, what a second read of the
#  state would show for S, S after the re-apply, S's entry after the
#  recording, the strategies the recording logs)
_ON_THE_READ = {
    "usable_entry_kept": (0.07, "garbage", 0.035, 0.07, ["T"]),
    "unusable_entry_replaced": ("garbage", 0.07, 0.05, 0.10, ["S", "T"]),
    "nan_entry_replaced": (math.nan, 0.07, 0.05, 0.10, ["S", "T"]),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_ON_THE_READ))
async def test_an_entry_usable_by_the_recording_is_kept_and_the_rest_are_added(case, dt_log):
    """review 16 (CLAIM-5) — a usable snapshot entry is kept, an unusable one
    (text, NaN) is replaced with the sleeve the strategy was cut from, T's
    0.06 is added and OTHER's entry is untouched. Round 15 wrote nothing: T
    was never recorded.

    P.101 review 17 — updated: the recording no longer re-reads the state
    (round 16 re-read it after letting go of the state lock, and judged the
    entries on that second read); it writes on the one read the re-apply
    made and cut from, in the same hold. The entry is now in the state the
    re-apply reads, and a second read would show another value for S
    (`_SwapRepo`, swap on read 2): the state is read once (the swap never
    fires), S's usable 0.07 is kept (S cut from it to 0.035; only T is
    added), and an unusable entry is replaced with the 0.10 S was cut from
    (0.05). Round 16's recording re-read the state and judged S on it: it
    kept the usable 0.07 the second read showed although S had been cut
    from 0.10, and left the text S's entry had turned into on that read."""
    entry, second, s_after, s_recorded, logged = _ON_THE_READ[case]

    def _second_read(st: dict[str, Any]) -> dict[str, Any]:
        st["pre_throttle_sleeves"]["S"] = second
        return st

    stored = _state_of("LIVE", T50, {"OTHER": 0.10, "S": entry})
    repo = _SwapRepo({THROTTLE: copy.deepcopy(stored)}, on_read=2, swap=_second_read)
    orch = SimpleNamespace(slots={
        "S": SimpleNamespace(strategy=_S()), "T": SimpleNamespace(strategy=_T()),
    })

    cuts = await asyncio.wait_for(dt.reapply_active_tier(repo, orch, mode="LIVE"), 5)

    assert cuts == {
        "S": (pytest.approx(0.10), pytest.approx(s_after)),
        "T": (pytest.approx(0.06), pytest.approx(0.03)),
    }
    assert _running(orch) == {"S": pytest.approx(s_after), "T": pytest.approx(0.03)}
    assert repo.sets.get(THROTTLE) == 1
    assert _snap(repo) == _approx_map({"OTHER": 0.10, "S": s_recorded, "T": 0.06})
    assert repo.data[THROTTLE]["active_level"] == T50
    assert repo.data[THROTTLE]["mode"] == "LIVE"
    assert repo.throttle_reads == 1  # round 16: 2 (the recording re-read it)
    assert dt_log.named(RECORDED) == [
        ("info", {"level": T50, "mode": "LIVE", "strategies": logged}),
    ]


# ───────────── 3. R15-SLV-NAN — an unusable running sleeve under a tier ─────────────


_BAD_RUNNING = [math.nan, -0.5, math.inf, "abc"]


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", _BAD_RUNNING, ids=[repr(v) for v in _BAD_RUNNING])
async def test_an_unusable_running_sleeve_is_cut_to_design_times_the_multiplier(bad, dt_log):
    """review 16 (R15-SLV-NAN) — A runs at a sleeve that is not a finite
    non-negative number and has no snapshot entry under the LIVE 50PCT tier:
    it is cut to its design 0.08 x 0.5 = 0.04, audited with "before" null,
    and 0.08 is recorded as its entry; B (entry 0.08, running 0.08) is cut
    as before. A second re-apply keeps A at 0.04. Round 15 left NaN, inf
    and -0.5 in place (it compared a 0 stand-in against a 0 cap) and skipped
    text."""
    repo = _CopyRepo({THROTTLE: _tier("LIVE", T50, {"B": 0.08})})
    audit = _Audit()
    orch = _orch(A=bad, B=0.08)

    cuts = await asyncio.wait_for(
        dt.reapply_active_tier(repo, orch, mode="LIVE", audit_logger=audit), 5
    )

    a = orch.slots["A"].strategy.sleeve_pct
    assert isinstance(a, float)
    assert math.isfinite(a)
    assert a == pytest.approx(0.04)
    assert cuts == {"A": (None, pytest.approx(0.04)),
                    "B": (pytest.approx(0.08), pytest.approx(0.04))}
    assert audit.payloads(REAPPLIED) == [
        _payload(T50, "LIVE", 0.5, {"A": (None, 0.04), "B": (0.08, 0.04)})
    ]
    assert _snap(repo) == _approx_map({"B": 0.08, "A": 0.08})

    again = await asyncio.wait_for(dt.reapply_active_tier(repo, orch, mode="LIVE"), 5)
    assert again == {}
    assert orch.slots["A"].strategy.sleeve_pct == pytest.approx(0.04)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("level", "mult"), [(T50, 0.5), (T25, 0.25), ("DRAWDOWN_KILL", 0.0)],
)
async def test_an_unusable_running_sleeve_with_a_snapshot_entry_is_cut_from_the_entry(level, mult):
    """review 16 (R15-SLV-NAN) — A runs at NaN with a snapshot entry of
    0.06: it is cut to 0.06 x the tier's multiplier (0.03, 0.015, 0 under
    the kill tier), not left at NaN, audited with "before" null; nothing is
    recorded (its entry is usable). Round 15 left NaN in place."""
    repo = _CopyRepo({THROTTLE: _tier("PAPER", level, {"A": 0.06})})
    audit = _Audit()
    orch = _orch(A=math.nan)

    cuts = await asyncio.wait_for(
        dt.reapply_active_tier(repo, orch, mode="PAPER", audit_logger=audit), 5
    )

    a = orch.slots["A"].strategy.sleeve_pct
    assert math.isfinite(a)
    assert a == pytest.approx(0.06 * mult)
    assert cuts == {"A": (None, pytest.approx(0.06 * mult))}
    assert audit.payloads(REAPPLIED) == [_payload(level, "PAPER", mult, {"A": (None, 0.06 * mult)})]
    assert THROTTLE not in repo.sets


# ───────────── 4. THR-R15-2 — a lock placed and released during a tier ─────────────


def _paper_tier_tom(snap: dict[str, Any] | None = None) -> dict[str, Any]:
    return _state_of("PAPER", T50, {"TOM": 0.08} if snap is None else snap)


@pytest.mark.asyncio
async def test_a_lock_during_a_tier_records_what_the_tier_restores_and_a_relaunch_does_not_compound():
    """review 16 (THR-R15-2) — PAPER 50PCT, snapshot TOM 0.08, TOM running at
    the tier's 0.04. A lock at 0.06 records 0.08 as the pre-lock sleeve (the
    tier's snapshot, capped at design), not the cut 0.04. The unlock during
    the tier leaves the sleeve and rewrites the snapshot entry to 0.08 (so
    it stays 0.08). A relaunch then runs TOM at 0.08 x 0.5 = 0.04. Round 15
    recorded 0.04, the unlock wrote 0.04 into the snapshot, and the relaunch
    gave 0.02 with no lock held."""
    repo = _CopyRepo({THROTTLE: _paper_tier_tom()})
    tom, req = _tom_req(0.04, repo, "PAPER")

    await asyncio.wait_for(lock_sleeve("TOM", SleeveLockIn(sleeve_pct=0.06), req), 5)
    assert repo.data[PK] == {"TOM": pytest.approx(0.08)}

    out = await asyncio.wait_for(unlock_sleeve("TOM", req), 5)
    assert out["restored"] is False
    assert out["snapshot_rewritten"] is True
    assert tom.sleeve_pct == pytest.approx(0.04)
    assert _snap(repo) == {"TOM": pytest.approx(0.08)}
    assert repo.data[PK] == {}
    assert repo.data[LOCKS] == {}

    state = await _relaunch(repo, "PAPER", _Tom)
    assert _sleeve(state, "TOM") == pytest.approx(0.04)


@pytest.mark.asyncio
async def test_a_lock_during_a_tier_whose_snapshot_is_above_design_records_the_design_sleeve():
    """review 16 (THR-R15-2) — the tier's snapshot holds 0.10 for TOM (design
    0.08; a sleeve saved by an older build): the pre-lock record is the
    snapshot capped at design, 0.08. Round 15 recorded the running 0.05."""
    repo = _CopyRepo({THROTTLE: _paper_tier_tom({"TOM": 0.10})})
    _tom, req = _tom_req(0.05, repo, "PAPER")
    await asyncio.wait_for(lock_sleeve("TOM", SleeveLockIn(sleeve_pct=0.03), req), 5)
    assert repo.data[PK] == {"TOM": pytest.approx(0.08)}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stored",
    [None, _state_of("PAPER", None, {"TOM": 0.08}), _state_of("LIVE", T50, {"TOM": 0.08}),
     _state_of("PAPER", T50, {"OTHER": 0.08})],
    ids=["no_state", "inactive", "another_modes_tier", "no_entry_for_tom"],
)
async def test_with_no_tier_value_for_it_the_lock_records_the_running_sleeve_control(stored):
    """control — with no tier in this mode, or a tier with no entry for TOM,
    the pre-lock record is the sleeve TOM runs at (0.05), as before."""
    repo = _CopyRepo({} if stored is None else {THROTTLE: copy.deepcopy(stored)})
    _tom, req = _tom_req(0.05, repo, "PAPER")
    await asyncio.wait_for(lock_sleeve("TOM", SleeveLockIn(sleeve_pct=0.03), req), 5)
    assert repo.data[PK] == {"TOM": pytest.approx(0.05)}


# ───────────── 5. THR-R15-3 — a lock placed during a tier runs under it ─────────────


def _tier_note(lock: float, runs: float, entry: float) -> str:
    """P.101 review 17 — the lock-during-tier note now says what happens when
    the tier ends (round 16: "(the lower of the two applies until the tier
    recovers)").

    P.101 review 19 — it now also says that a relaunch while the tier is
    active runs the strategy under the tier, and that the lock applies in
    full only once the tier has recovered (round 18: "the lock applies in
    full from the next relaunch, or if you lock it again then.").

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
    strategy: its recovery restores nothing for it (round 17 used
    `_tier_note`, which promised a return to a sleeve the tier recorded).

    P.101 review 19 — it now says the strategy stays where it runs only if
    the tier recovers before the next relaunch; a relaunch while the tier is
    active runs it at the tier's cut of the lock and the tier's recovery then
    restores the lock (round 18: "so its recovery leaves it at ...; the lock
    applies in full from the next relaunch, or if you lock it again after
    the tier recovers.")."""
    return (
        f"lock recorded at {lock:.4f}; the strategy runs at {runs:.4f} because a "
        "drawdown-throttle tier is active. The tier recorded no sleeve for this "
        "strategy, so if it recovers before the next relaunch the strategy stays "
        f"at {runs:.4f}; a relaunch while the tier is active runs it at the tier's "
        "cut of the lock, and the tier's recovery then restores the lock. The "
        "lock applies in full from a relaunch after the tier has recovered, or "
        "if you lock it again then."
    )


# The round-18 wording both notes dropped in round 19 (a relaunch while the
# tier is active does not apply the lock in full).
_R18_FULL_AT_RELAUNCH = "the lock applies in full from the next relaunch"


# (running mode, stored state or None, running, lock, runs at)
_CAPPED = {
    "paper_50_lock_0.06": ("PAPER", _paper_tier_tom(), 0.04, 0.06, 0.04),
    "paper_50_lock_0.08": ("PAPER", _paper_tier_tom(), 0.04, 0.08, 0.04),
    "paper_25_lock_0.06": ("PAPER", _state_of("PAPER", T25, {"TOM": 0.08}), 0.02, 0.06, 0.02),
    "live_50_lock_0.06": ("LIVE", _state_of("LIVE", T50, {"TOM": 0.08}), 0.04, 0.06, 0.04),
    "no_entry_for_tom": ("PAPER", _paper_tier_tom({"OTHER": 0.08}), 0.04, 0.06, 0.04),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_CAPPED))
async def test_a_lock_placed_during_a_tier_runs_at_no_more_than_the_tier_allows(case):
    """review 16 (THR-R15-3) — TOM runs at the tier's cut; a lock above it
    (0.06, or 0.08 = design) is recorded at the operator's value (allocator
    and saved lock set) but the slot runs at the tier's cap: snapshot x the
    multiplier (0.04 at 50PCT, 0.02 at 25PCT, in PAPER or LIVE), or where it
    runs now (0.04) when the tier has no entry for TOM or the throttle state
    cannot be read (never raised). `drawdown_tier_capped` is True in the
    response and the SLEEVE_LOCKED audit, with the tier note. Round 15 ran
    the slot at the lock, above the tier's cut.

    P.101 review 17 — updated: the note (`_tier_note`, pinned whole) now
    says that when the tier recovers the strategy returns to the sleeve the
    tier recorded before it engaged (no higher than the lock), and that the
    lock applies in full from the next relaunch or a re-lock then (THR-R16-3
    / R16-CLAIM-4); round 16's "(the lower of the two applies until the tier
    recovers)" is asserted absent. The `state_unreadable` case moved to
    `test_a_lock_is_refused_while_the_throttle_state_cannot_be_read`: the
    lock is now refused there. The cap itself is unchanged.

    P.101 review 18 — updated (the `no_entry_for_tom` case only): the tier
    recorded no sleeve for TOM, so the note (`_no_entry_note`, pinned whole)
    now says its recovery leaves TOM at 0.04 and that the lock applies in
    full from the next relaunch, or a re-lock after the tier recovers; round
    17's promise that the strategy returns to the sleeve the tier recorded
    is asserted absent. The other cases keep `_tier_note`, and the cap is
    unchanged in every case.

    P.101 review 19 — updated (every case; C18-5 / R18-PINSLV-NOTE-1): both
    notes (still pinned whole) now say what a relaunch while the tier is
    active does. `_tier_note`: "... (no higher than the lock); a relaunch
    while the tier is active runs it at the tier's cut of the lock. The lock
    applies in full once the tier has recovered, from the next relaunch, or
    if you lock it again then."; `_no_entry_note`: "... so if it recovers
    before the next relaunch the strategy stays at 0.0400; a relaunch while
    the tier is active runs it at the tier's cut of the lock, and the tier's
    recovery then restores the lock. The lock applies in full from a
    relaunch after the tier has recovered, or if you lock it again then.".
    Round 18's "the lock applies in full from the next relaunch" (false for
    a relaunch during the tier, which re-applies the tier) is asserted
    absent. The cap, the saved lock and the audit are unchanged. What those
    relaunches give is pinned in test_p501_review18_sleeves.py."""
    mode, stored, running, lock, runs = _CAPPED[case]
    repo = _CopyRepo({THROTTLE: copy.deepcopy(stored)})
    tom, req = _tom_req(running, repo, mode)

    out = await asyncio.wait_for(lock_sleeve("TOM", SleeveLockIn(sleeve_pct=lock), req), 5)

    assert tom.sleeve_pct == pytest.approx(runs)
    assert out["applied_pct"] == pytest.approx(runs)
    assert out["drawdown_tier_capped"] is True
    assert "correlation_cut_capped" not in out
    if case == "no_entry_for_tom":
        assert out["note"] == _no_entry_note(lock, runs)
        assert "returns to the sleeve the tier recorded" not in out["note"]
        assert "so its recovery leaves it at" not in out["note"]  # round 18
    else:
        assert out["note"] == _tier_note(lock, runs, stored["pre_throttle_sleeves"]["TOM"])
    assert _R18_FULL_AT_RELAUNCH not in out["note"]
    assert "the lower of the two applies until the tier recovers" not in out["note"]
    assert req.app.state.sleeve_allocator._operator_locks == {"TOM": pytest.approx(lock)}
    assert repo.data[LOCKS] == {"TOM": pytest.approx(lock)}
    locked = req.app.state.audit_logger.payloads(LOCKED)
    assert len(locked) == 1
    assert locked[0]["applied_pct"] == pytest.approx(runs)
    assert locked[0]["before_pct"] == pytest.approx(running)
    assert locked[0]["requested_pct"] == pytest.approx(lock)
    assert locked[0]["drawdown_tier_capped"] is True
    assert locked[0]["correlation_cut_capped"] is False
    assert THROTTLE not in repo.sets  # the lock only reads the tier


@pytest.mark.asyncio
@pytest.mark.parametrize("held", [None, 0.03], ids=["first_lock", "relock"])
async def test_a_lock_is_refused_while_the_throttle_state_cannot_be_read(held):
    """review 16 (THR-R15-3) — with this mode's throttle state unreadable, a
    lock of 0.06 on TOM (running 0.04) ran at 0.04 (never raised) with the
    tier note, and the saved lock was 0.06.

    P.101 review 17 — updated (was the `state_unreadable` case of the test
    above): one read of the throttle state now decides both the pre-lock
    record and the running cap, and while it cannot be read the lock is
    REFUSED (R16-CLAIM-2/3), before anything is written: HTTP 503 with the
    detail pinned whole, SLEEVE_LOCK_REFUSED audited with reason
    "throttle_state_unreadable" (no SLEEVE_LOCKED), TOM stays at 0.04, no
    lock is placed or saved and no pre-lock sleeve is recorded; a lock
    already held (0.03, a re-lock) stays as it was. Round 16 applied the
    lock: it recorded the running sleeve (a tier's cut, when one is active)
    as the pre-lock value, which an unlock during the tier then wrote into
    the tier's snapshot, and its note blamed an active tier.

    P.101 review 18 — updated: the detail (still pinned whole) now ends
    "try again. To cut this strategy's risk now, disable it or pause
    trading." (round 17 ended at "try again."): the refusal says how to cut
    the strategy's risk while the lock cannot be placed. Nothing else
    changed."""
    data: dict[str, Any] = {THROTTLE: _paper_tier_tom()}
    if held is not None:
        data[LOCKS] = {"TOM": held}
    repo = _CopyRepo(data)
    repo.fail_keys = {THROTTLE}
    tom, req = _tom_req(0.04, repo, "PAPER", lock=held)

    with pytest.raises(HTTPException) as ei:
        await asyncio.wait_for(lock_sleeve("TOM", SleeveLockIn(sleeve_pct=0.06), req), 5)

    assert ei.value.status_code == 503
    assert ei.value.detail == (
        "sleeve lock refused: the drawdown-throttle state could not be read, so "
        "whether a tier limits this strategy, and which sleeve an unlock should "
        "restore, is unknown. The lock was not applied and TOM stays at 0.0400; "
        "try again. To cut this strategy's risk now, disable it or pause trading."
    )
    assert tom.sleeve_pct == pytest.approx(0.04)
    assert req.app.state.sleeve_allocator._operator_locks == (
        {} if held is None else {"TOM": pytest.approx(held)}
    )
    assert repo.sets == {}  # no lock set saved, no pre-lock record
    assert repo.data.get(LOCKS) == (None if held is None else {"TOM": held})
    assert PK not in repo.data
    audit = req.app.state.audit_logger
    assert audit.payloads(LOCK_REFUSED) == [{
        "strategy_id": "TOM",
        "requested_pct": pytest.approx(0.06),
        "before_pct": pytest.approx(0.04),
        "reason": "throttle_state_unreadable",
    }]
    assert audit.payloads(LOCKED) == []


# (running mode, stored state or None, running, lock)
_UNCAPPED = {
    "lock_below_the_tier_cap": ("PAPER", _paper_tier_tom(), 0.04, 0.03),
    "no_tier": ("PAPER", None, 0.08, 0.06),
    "inactive_tier": ("PAPER", _state_of("PAPER", None, {"TOM": 0.08}), 0.08, 0.06),
    "another_modes_tier": ("PAPER", _state_of("LIVE", T50, {"TOM": 0.08}), 0.08, 0.06),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_UNCAPPED))
async def test_a_lock_under_the_tier_cap_or_with_no_tier_applies_as_is_control(case):
    """control — a lock below the tier's cap (0.03 < 0.04) applies as is; with
    no tier in this mode (none saved, inactive, or another mode's) the lock
    applies as before (0.06). No capped flag, no note, the lock saved."""
    mode, stored, running, lock = _UNCAPPED[case]
    repo = _CopyRepo({} if stored is None else {THROTTLE: copy.deepcopy(stored)})
    tom, req = _tom_req(running, repo, mode)

    out = await asyncio.wait_for(lock_sleeve("TOM", SleeveLockIn(sleeve_pct=lock), req), 5)

    assert tom.sleeve_pct == pytest.approx(lock)
    assert out["applied_pct"] == pytest.approx(lock)
    assert not out.get("drawdown_tier_capped")
    assert "note" not in out
    assert repo.data[LOCKS] == {"TOM": pytest.approx(lock)}


# ───────────── 6. THR-R15-4 — an unlock in another mode rewrites that mode's entry ─────────────


# (saved pre-lock map, the sleeve the PAPER unlock restores)
_RESTORES = {"prelock_0.08": ({"TOM": 0.08}, 0.08), "prelock_0.06": ({"TOM": 0.06}, 0.06),
             "no_prelock_design": ({}, 0.08)}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_RESTORES))
async def test_an_unlock_in_paper_rewrites_the_live_tiers_entry_for_the_released_lock(case):
    """review 16 (THR-R15-4) — TOM was locked at 0.03 in LIVE and a LIVE
    50PCT tier engaged over the lock (its snapshot holds TOM 0.03, OTHER
    0.05). In PAPER the unlock restores TOM (its pre-lock sleeve, or design
    with no record) and now rewrites the LIVE tier's TOM entry to that value
    (the level, mode and OTHER's entry unchanged). Back in LIVE, the
    relaunch cuts TOM from it. Round 15 left 0.03 in the LIVE snapshot: the
    LIVE relaunch ran TOM at 0.015 and the LIVE RECOVERY would restore the
    released lock."""
    prelock, restored = _RESTORES[case]
    stored = _state_of("LIVE", T50, {"TOM": 0.03, "OTHER": 0.05})
    repo = _CopyRepo({THROTTLE: copy.deepcopy(stored), LOCKS: {"TOM": 0.03}, PK: dict(prelock)})
    tom, req = _tom_req(0.03, repo, "PAPER", lock=0.03)

    out = await asyncio.wait_for(unlock_sleeve("TOM", req), 5)

    assert out["restored"] is True
    assert tom.sleeve_pct == pytest.approx(restored)
    assert repo.sets.get(THROTTLE) == 1
    assert repo.data[THROTTLE] == {
        **stored, "pre_throttle_sleeves": {"TOM": pytest.approx(restored), "OTHER": 0.05},
    }

    state = await _relaunch(repo, "LIVE", _Tom)
    assert _sleeve(state, "TOM") == pytest.approx(restored * 0.5)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stored",
    [_state_of("LIVE", T50, {"OTHER": 0.05}), _state_of("LIVE", None, {"TOM": 0.03}),
     _state_of("LIVE", T50, None)],
    ids=["no_entry_for_tom", "inactive_live_state", "no_snapshot"],
)
async def test_an_unlock_in_paper_writes_nothing_when_the_live_tier_has_no_entry_control(stored):
    """control — the LIVE state has no entry for TOM (or no snapshot), or is
    not active: the PAPER unlock restores 0.08 and never writes the throttle
    state."""
    repo = _CopyRepo({THROTTLE: copy.deepcopy(stored), LOCKS: {"TOM": 0.03}, PK: {"TOM": 0.08}})
    tom, req = _tom_req(0.03, repo, "PAPER", lock=0.03)

    out = await asyncio.wait_for(unlock_sleeve("TOM", req), 5)

    assert out["restored"] is True
    assert tom.sleeve_pct == pytest.approx(0.08)
    assert THROTTLE not in repo.sets
    assert repo.data[THROTTLE] == stored


# ───────────── 7. CLAIM-6 — an unlock adds a missing snapshot entry ─────────────

_REWRITTEN_NOTE = (
    "lock released; a drawdown-throttle tier is active, so the sleeve is left "
    "where it is — its RECOVERY snapshot now carries the pre-lock value and "
    "restores it when the drawdown clears."
)
_OWED = "Do this before re-locking this strategy"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "snap", [{"OTHER": 0.05}, {"OTHER": 0.05, "RSI": 0.02}], ids=["one_other", "two_others"],
)
async def test_an_unlock_during_the_tier_adds_the_strategys_missing_snapshot_entry(snap):
    """review 16 (CLAIM-6) — TOM (locked 0.03, pre-lock 0.06) has no entry in
    this mode's PAPER 50PCT snapshot (it holds other strategies). The unlock
    adds TOM: 0.06 (`snapshot_rewritten` True, the other entries kept),
    clears the pre-lock record, leaves the sleeve at 0.03 and owes nothing
    (no retry suffix). RECOVERY then restores TOM to 0.06. Round 15 wrote
    nothing, kept the record and asked for an unlock after the recovery; the
    recovery restored nothing for TOM."""
    stored = _state_of("PAPER", T50, snap)
    repo = _CopyRepo({THROTTLE: copy.deepcopy(stored), LOCKS: {"TOM": 0.03}, PK: {"TOM": 0.06}})
    tom, req = _tom_req(0.03, repo, "PAPER", lock=0.03)

    out = await asyncio.wait_for(unlock_sleeve("TOM", req), 5)

    assert out["restored"] is False
    assert out["snapshot_rewritten"] is True
    assert out["note"] == _REWRITTEN_NOTE
    assert _OWED not in out["note"]
    assert tom.sleeve_pct == pytest.approx(0.03)
    assert repo.data[PK] == {}
    assert repo.data[THROTTLE] == {**stored, "pre_throttle_sleeves": _approx_map({**snap, "TOM": 0.06})}
    unlocked = req.app.state.audit_logger.payloads(UNLOCKED)
    assert [u["snapshot_rewritten"] for u in unlocked] == [True]

    state = SimpleNamespace(
        orchestrator=req.app.state.orchestrator, sleeve_allocator=req.app.state.sleeve_allocator,
    )
    thr, eq, _audit = _throttle(repo, state, "PAPER")
    await _recover(thr, eq)
    assert tom.sleeve_pct == pytest.approx(0.06)


@pytest.mark.asyncio
@pytest.mark.parametrize("snap", [{}, None], ids=["empty", "no_snapshot_key"])
async def test_an_unlock_during_the_tier_leaves_an_empty_snapshot_alone_control(snap):
    """control — this mode's tier has an EMPTY snapshot (or none): the unlock
    does not write one entry into it (the throttle scales from every
    current sleeve while it is empty, and one entry would narrow its
    escalation to TOM alone). `snapshot_rewritten` is False, the pre-lock
    record is kept for an unlock after the recovery (with the retry
    suffix), and the throttle state is never written — as before."""
    stored = _state_of("PAPER", T50, snap)
    repo = _CopyRepo({THROTTLE: copy.deepcopy(stored), LOCKS: {"TOM": 0.03}, PK: {"TOM": 0.06}})
    tom, req = _tom_req(0.03, repo, "PAPER", lock=0.03)

    out = await asyncio.wait_for(unlock_sleeve("TOM", req), 5)

    assert out["restored"] is False
    assert out["snapshot_rewritten"] is False
    assert "The pre-lock value is kept on record" in out["note"]
    assert _OWED in out["note"]
    assert tom.sleeve_pct == pytest.approx(0.03)
    assert repo.data[PK] == {"TOM": pytest.approx(0.06)}
    assert THROTTLE not in repo.sets
    assert repo.data[THROTTLE] == stored


_KEPT_NOTE = (
    "lock released; a drawdown-throttle tier is active, so the sleeve is left "
    "where it is. The pre-lock value is kept on record — call unlock again "
    "after the throttle recovers to restore it."
)
_NO_RECORD_NOTE = (
    "lock released; a drawdown-throttle tier is active, so the sleeve is left "
    "where it is — its RECOVERY restores the pre-throttle snapshot when the "
    "drawdown clears."
)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["rewritten", "kept_on_record", "no_record"])
async def test_the_throttle_branch_unlock_notes_say_left_where_it_is(case):
    """review 16 — the three unlock notes under this mode's tier say the
    sleeve "is left where it is" (a lock placed during a tier may have left
    it below the tier's cut): the snapshot rewritten; the rewrite could not
    be saved (the record is kept, with the retry suffix); no pre-lock record.
    Round 15 said "left where the throttle set it"."""
    data: dict[str, Any] = {THROTTLE: _paper_tier_tom(), LOCKS: {"TOM": 0.03}}
    if case != "no_record":
        data[PK] = {"TOM": 0.06}
    repo = _CopyRepo(data)
    if case == "kept_on_record":
        repo.set_fail_keys = {THROTTLE}
    _tom, req = _tom_req(0.03, repo, "PAPER", lock=0.03)

    out = await asyncio.wait_for(unlock_sleeve("TOM", req), 5)

    assert "left where the throttle set it" not in out["note"]
    if case == "rewritten":
        assert out["note"] == _REWRITTEN_NOTE
    elif case == "kept_on_record":
        assert out["snapshot_rewritten"] is False
        assert out["note"].startswith(_KEPT_NOTE + " " + _OWED)
        assert repo.data[PK] == {"TOM": pytest.approx(0.06)}
    else:
        assert out["note"] == _NO_RECORD_NOTE
