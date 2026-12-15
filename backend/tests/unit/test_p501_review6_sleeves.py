"""Round-6 review fixes — correlation cuts, sleeve locks and the throttle state.

- The weekly reallocation dropped its own earlier cut from its persisted map
  on a pass where the correlation-cut store could not be read, so the
  strategy stayed at that cut for good (review 6 #5).
- A cut made mid-throttle took its level from the throttle snapshot alone,
  above an operator lock placed meanwhile (review 6 #6), and never capped
  another mode's active snapshot (review 6 #17).
- Unlock with an unreadable cut store finished the restore at the running
  sleeve and deleted the pre-lock record (review 6 #7). The on_lock
  re-derive's own re-read or save failing is pinned too, with another
  strategy's cut record that must survive (review 6 #7, strengthened).
- Unlock paths that never re-derived the cut left its `on_lock` marker, so a
  later lock and unlock halved the sleeve again (review 6 #16).
- A failed (or unparseable) second read of the cut levels dropped every
  carried cut's record (review 6 #18).
- Every read-modify-write of `drawdown_throttle_state` now holds one lock
  (review 6 #19).
- Test gaps: unlock capping at a cut with no `on_lock` (review 6 unverified
  #1); `on_lock` read from the persisted locks, an unreadable store on lock,
  and the reapply path capping a throttle snapshot (review 6 unverified #7).
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from app.api.strategies import SleeveLockIn, lock_sleeve, unlock_sleeve
from app.modules.strategies.sleeve_allocator import SleeveAllocator

# ─────────────────────────────── fakes ───────────────────────────────


_THROTTLE_KEY = "drawdown_throttle_state"


def _lock_seen() -> tuple[bool, int | None]:
    """(THROTTLE_STATE_LOCK held, hold number) as the code under test sees it."""
    import app.modules.risk.drawdown_throttle as dt

    lock = dt.THROTTLE_STATE_LOCK
    return (lock.locked(), getattr(lock, "holds", None))


class _Repo:
    """engine_state double that can fail chosen reads and writes, and logs
    whether each read and write of the throttle state ran under the lock."""

    def __init__(self, data: dict | None = None) -> None:
        self.data: dict[str, Any] = dict(data or {})
        self.fail_keys: set[str] = set()
        self.fail_nth: dict[str, set[int]] = {}
        self.gets: dict[str, int] = {}
        self.set_fail_keys: set[str] = set()
        self.set_fail_nth: dict[str, set[int]] = {}
        self.sets: dict[str, int] = {}
        # (what, lock held, hold number) — gets and sets of the throttle
        # state, plus anything a test appends through `note`.
        self.lock_log: list[tuple[str, bool, int | None]] = []

    def note(self, what: str) -> None:
        self.lock_log.append((what, *_lock_seen()))

    async def get(self, key: str, default: Any = None) -> Any:
        if key == _THROTTLE_KEY:
            self.note("get")
        n = self.gets[key] = self.gets.get(key, 0) + 1
        if key in self.fail_keys or n in self.fail_nth.get(key, set()):
            raise RuntimeError("database is locked")
        return self.data.get(key, default)

    async def set(self, key: str, value: Any) -> None:
        if key == _THROTTLE_KEY:
            self.note("set")
        n = self.sets[key] = self.sets.get(key, 0) + 1
        if key in self.set_fail_keys or n in self.set_fail_nth.get(key, set()):
            raise RuntimeError("database is locked")
        self.data[key] = value


class _Audit:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def record(self, **kw: Any) -> None:
        self.calls.append(kw)

    def payloads(self, action: str) -> list[dict[str, Any]]:
        return [c.get("payload") or {} for c in self.calls if c.get("action") == action]


# Design sleeves live on the class (the sizer's base).
class _Tom:
    sleeve_pct = 0.08

    def __init__(self, sid: str = "TOM") -> None:
        self.id = sid


class _ReallocA:
    sleeve_pct = 0.08

    def __init__(self) -> None:
        self.id = "STRAT_A"


class _ReallocB:
    sleeve_pct = 0.08

    def __init__(self) -> None:
        self.id = "STRAT_B"


class _LcA:
    sleeve_pct = 0.2


class _LcB:
    sleeve_pct = 0.2


def _request(*, slots: dict | None = None, repo: _Repo | None = None):
    state = SimpleNamespace(
        sleeve_allocator=SleeveAllocator(),
        orchestrator=SimpleNamespace(slots=slots if slots is not None else {}),
        audit_logger=_Audit(),
        engine_state_repo=repo if repo is not None else _Repo(),
    )
    return SimpleNamespace(app=SimpleNamespace(state=state))


# 40 trades each — above the allocator's min_trades_per_strategy=30.
_WINNING = [10.0, -2.0] * 20


def _realloc_state(repo: _Repo):
    slots = {
        "STRAT_A": SimpleNamespace(strategy=_ReallocA()),
        "STRAT_B": SimpleNamespace(strategy=_ReallocB()),
    }
    return SimpleNamespace(
        orchestrator=SimpleNamespace(slots=slots),
        sleeve_allocator=SleeveAllocator(),
        conviction_gate=SimpleNamespace(last_pnls={"STRAT_A": _WINNING, "STRAT_B": _WINNING}),
        audit_logger=_Audit(),
        engine_state_repo=repo,
    )


def _corr_rows(n_days: int = 12) -> list[Any]:
    """A and B with identical daily P&L (rho = 1) in PAPER."""
    from datetime import datetime, timedelta

    d0 = datetime(2026, 6, 1, 18, 0)
    pattern = [1.0, -0.5, 2.0, -1.0] * 4
    rows = []
    for i in range(n_days):
        for sid in ("A", "B"):
            rows.append(SimpleNamespace(
                status="CLOSED", pnl=pattern[i], reason="TARGET", source="PAPER",
                signal_tags=[f"strat:{sid}"], exit_time=d0 + timedelta(days=i),
            ))
    return rows


class _TradesRepo:
    def __init__(self, rows: list[Any]) -> None:
        self.rows = rows

    async def own_closed_trades_since(self, *, source, since=None):
        return [r for r in self.rows if r.source == source]

    async def list_recent(self, limit=2000):
        return self.rows


def _mgr(rows, *, repo: _Repo, calls: list, orch=None, write_slots: bool = False):
    from app.modules.strategies.lifecycle_manager import LifecycleManager

    if orch is None:
        orch = SimpleNamespace(
            executor=SimpleNamespace(mode="PAPER"),
            slots={"A": SimpleNamespace(strategy=_LcA()), "B": SimpleNamespace(strategy=_LcB())},
        )

    async def setter(sid, sl):
        calls.append((sid, sl))
        if write_slots:
            orch.slots[sid].strategy.sleeve_pct = sl

    return LifecycleManager(orchestrator=orch, trades_repo=_TradesRepo(rows),
                            engine_state_repo=repo, audit_logger=_Audit(),
                            sleeve_setter=setter)


def _levels(repo: _Repo) -> dict[str, Any]:
    return repo.data.get("correlation_cut_levels") or {}


def _snapshot(repo: _Repo) -> dict[str, Any]:
    return repo.data["drawdown_throttle_state"]["pre_throttle_sleeves"]


async def _spin(n: int = 10) -> None:
    for _ in range(n):
        await asyncio.sleep(0)


# ─────────────────── #5 — the reallocation keeps its own cut ───────────────────


@pytest.mark.asyncio
async def test_a_failed_cut_store_read_keeps_the_reallocations_own_cut_on_record():
    """review 6 #5 — one failed cut-store read must not orphan the loop's own cut."""
    from app.modules.strategies.sleeve_realloc import run_sleeve_reallocation

    repo = _Repo({"sleeve_realloc_applied": {"targets": {"STRAT_A": 0.04}}})
    st = _realloc_state(repo)
    a = st.orchestrator.slots["STRAT_A"].strategy
    a.sleeve_pct = 0.04  # the loop's own earlier cut; evidence has recovered

    repo.fail_keys = {"correlation_cuts_applied"}
    await run_sleeve_reallocation(st)
    # The raise is deferred (nothing raised on an unreadable store) ...
    assert a.sleeve_pct == pytest.approx(0.04)
    # ... but the cut stays the loop's own.
    assert repo.data["sleeve_realloc_applied"]["targets"] == {"STRAT_A": pytest.approx(0.04)}

    repo.fail_keys = set()
    await run_sleeve_reallocation(st)
    assert a.sleeve_pct == pytest.approx(0.08)
    # A third pass keeps it there.
    await run_sleeve_reallocation(st)
    assert a.sleeve_pct == pytest.approx(0.08)


@pytest.mark.asyncio
async def test_a_failed_cut_store_read_defers_a_locks_raise_and_carries_only_its_own_cut():
    """review 6 #5 (control, replaces the tautological foreign-cut test) — locks under an unreadable store."""
    # The former foreign-cut test never reached keep_own: an unlocked sleeve
    # below target that the map does not own is respected before that branch,
    # so it passed with keep_own removed or forced True. For an unlocked
    # strategy keep_own is reached only when the map already owns the sleeve,
    # so its ownership clauses are equivalent there. The only other way into
    # the branch is a lock above the running sleeve, pinned here: the raise
    # waits for a readable store, the map keeps the loop's own prior cut for a
    # locked strategy, and a locked strategy the loop never cut is not adopted.
    from app.modules.strategies.sleeve_realloc import run_sleeve_reallocation

    repo = _Repo({"sleeve_realloc_applied": {"targets": {"STRAT_A": 0.04}}})
    st = _realloc_state(repo)
    a = st.orchestrator.slots["STRAT_A"].strategy
    b = st.orchestrator.slots["STRAT_B"].strategy
    a.sleeve_pct = 0.04  # the loop's own earlier cut
    b.sleeve_pct = 0.03  # someone else's cut
    st.sleeve_allocator.lock("STRAT_A", 0.08)
    st.sleeve_allocator.lock("STRAT_B", 0.06)

    repo.fail_keys = {"correlation_cuts_applied"}
    await run_sleeve_reallocation(st)
    # Neither lock raises its sleeve while the cut store cannot be read ...
    assert a.sleeve_pct == pytest.approx(0.04)
    assert b.sleeve_pct == pytest.approx(0.03)
    # ... and the map carries only the loop's own cut.
    assert repo.data["sleeve_realloc_applied"]["targets"] == {"STRAT_A": pytest.approx(0.04)}

    repo.fail_keys = set()
    await run_sleeve_reallocation(st)
    assert a.sleeve_pct == pytest.approx(0.08)
    assert b.sleeve_pct == pytest.approx(0.06)
    assert repo.data["sleeve_realloc_applied"]["targets"] == {"STRAT_A": pytest.approx(0.04)}


# ───────────── #6 / #17 — a new cut made while a throttle is active ─────────────


@pytest.mark.asyncio
async def test_a_cut_on_a_lock_placed_mid_throttle_records_half_the_lock():
    """review 6 #6 — level from min(snapshot, lock) x 0.5, and the snapshot capped to it."""
    from app.modules.risk.sleeve_write import make_throttle_sleeve_setter

    repo = _Repo({
        "drawdown_throttle_state": {
            "mode": "PAPER", "active_level": "DRAWDOWN_THROTTLE_50PCT",
            "pre_throttle_sleeves": {"A": 0.2, "B": 0.2},
        },
        "sleeve_operator_locks": {"A": 0.04},
    })
    calls: list = []
    mgr = _mgr(_corr_rows(), repo=repo, calls=calls)
    mgr.orchestrator.slots["A"].strategy.sleeve_pct = 0.04
    mgr.orchestrator.slots["B"].strategy.sleeve_pct = 0.1
    await mgr._correlation_aware_cuts(sleeves={"A": 0.04, "B": 0.1}, decay_inputs=[])

    assert calls == [("A", pytest.approx(0.02))]
    rec = _levels(repo)["A"]
    assert rec["level"] == pytest.approx(0.02)
    assert rec["on_lock"] == pytest.approx(0.04)
    assert _snapshot(repo)["A"] == pytest.approx(0.02)
    assert _snapshot(repo)["B"] == pytest.approx(0.2)

    # RECOVERY through the real throttle setter (clamped to the lock) keeps the cut.
    alloc = SleeveAllocator()
    alloc.lock("A", 0.04)
    mgr.orchestrator.slots["A"].strategy.sleeve_pct = 0.02
    state = SimpleNamespace(orchestrator=mgr.orchestrator, sleeve_allocator=alloc)
    setter = make_throttle_sleeve_setter(lambda: state)
    await setter("A", _snapshot(repo)["A"])
    assert mgr.orchestrator.slots["A"].strategy.sleeve_pct == pytest.approx(0.02)


@pytest.mark.asyncio
async def test_a_paper_cut_caps_a_live_stamped_active_throttle_snapshot():
    """review 6 #17 — a cut is global, so another mode's recovery snapshot is capped too."""
    repo = _Repo({
        "drawdown_throttle_state": {
            "mode": "LIVE", "active_level": "DRAWDOWN_THROTTLE_50PCT",
            "pre_throttle_sleeves": {"A": 0.2, "B": 0.2},
        },
    })
    calls: list = []
    mgr = _mgr(_corr_rows(), repo=repo, calls=calls)  # executor mode PAPER
    await mgr._correlation_aware_cuts(sleeves={"A": 0.2, "B": 0.2}, decay_inputs=[])

    assert calls == [("A", pytest.approx(0.1))]
    # This mode's level: half the running (unthrottled PAPER) sleeve.
    assert _levels(repo)["A"]["level"] == pytest.approx(0.1)
    assert _snapshot(repo)["A"] == pytest.approx(0.10)
    assert _snapshot(repo)["B"] == pytest.approx(0.2)
    # The LIVE record is otherwise untouched.
    assert repo.data["drawdown_throttle_state"]["mode"] == "LIVE"
    assert repo.data["drawdown_throttle_state"]["active_level"] == "DRAWDOWN_THROTTLE_50PCT"


# ─────────────── #18 — a failed second read of the cut levels ───────────────


_C_RECORD = {"level": 0.03, "design": 0.2, "on_lock": 0.06}


@pytest.mark.asyncio
async def test_read_prior_cuts_keeps_the_parsed_record_when_the_second_read_fails():
    """review 6 #18 — raw levels are never less than the parsed records."""
    repo = _Repo({
        "correlation_cuts_applied": ["C"],
        "correlation_cut_levels": {"C": dict(_C_RECORD)},
    })
    repo.fail_nth = {"correlation_cut_levels": {2}}
    mgr = _mgr([], repo=repo, calls=[])
    listed, raw, records = await mgr._read_prior_cuts()
    assert listed == {"C"}
    assert records["C"]["level"] == pytest.approx(0.03)
    assert set(raw) == {"C"}
    assert raw["C"]["level"] == pytest.approx(0.03)
    assert raw["C"]["design"] == pytest.approx(0.2)
    assert raw["C"]["on_lock"] == pytest.approx(0.06)


@pytest.mark.asyncio
async def test_read_prior_cuts_keeps_the_parsed_record_when_the_second_read_is_unusable():
    """review 6 #18 (parse filter) — an entry that no longer parses on the second read never replaces the parsed one."""

    class _ChangingRepo(_Repo):
        async def get(self, key: str, default: Any = None) -> Any:
            value = await super().get(key, default)
            if key == "correlation_cut_levels" and self.gets[key] == 2:
                return {"C": "garbage"}  # rewritten between the two reads
            return value

    repo = _ChangingRepo({
        "correlation_cuts_applied": ["C"],
        "correlation_cut_levels": {"C": dict(_C_RECORD)},
    })
    mgr = _mgr([], repo=repo, calls=[])
    listed, raw, records = await mgr._read_prior_cuts()
    assert repo.gets["correlation_cut_levels"] == 2
    assert listed == {"C"}
    assert records["C"]["level"] == pytest.approx(0.03)
    # The unparseable copy would be persisted as C's level and drop the cut
    # (and its lock marker) to half design; the parsed record is kept.
    assert raw["C"] == {
        "level": pytest.approx(0.03), "design": pytest.approx(0.2),
        "on_lock": pytest.approx(0.06),
    }


@pytest.mark.asyncio
async def test_a_run_whose_second_levels_read_fails_keeps_a_carried_cuts_record():
    """review 6 #18 — C's level and on_lock survive a new cut persisted the same run."""
    repo = _Repo({
        "correlation_cuts_applied": ["C"],
        "correlation_cut_levels": {"C": dict(_C_RECORD)},
    })
    repo.fail_nth = {"correlation_cut_levels": {2}}
    calls: list = []
    mgr = _mgr(_corr_rows(), repo=repo, calls=calls)
    await mgr._correlation_aware_cuts(
        sleeves={"A": 0.2, "B": 0.2, "C": 0.03}, decay_inputs=[])

    assert calls == [("A", pytest.approx(0.1))]
    assert repo.data["correlation_cuts_applied"] == ["A", "C"]
    levels = _levels(repo)
    assert set(levels) == {"A", "C"}
    assert levels["C"]["level"] == pytest.approx(0.03)
    assert levels["C"]["design"] == pytest.approx(0.2)
    assert levels["C"]["on_lock"] == pytest.approx(0.06)
    assert levels["A"]["level"] == pytest.approx(0.1)


# ─────────── #19 — every writer of the throttle state holds one lock ───────────


class _CountingLock(asyncio.Lock):
    """THROTTLE_STATE_LOCK that numbers each hold. A read and a write logged
    with the same number ran inside one hold, with no release in between."""

    def __init__(self) -> None:
        super().__init__()
        self.holds = 0

    async def acquire(self) -> bool:
        await super().acquire()
        self.holds += 1
        return True


@pytest.fixture
def state_lock(monkeypatch):
    """A fresh lock per test, so no test binds the module lock to its loop."""
    import app.modules.risk.drawdown_throttle as dt

    lock = _CountingLock()
    monkeypatch.setattr(dt, "THROTTLE_STATE_LOCK", lock, raising=True)
    return lock


def _active_state(**snap: float) -> dict[str, Any]:
    return {
        "mode": "PAPER", "active_level": "DRAWDOWN_THROTTLE_50PCT",
        "engaged_at": "x", "pre_throttle_sleeves": dict(snap),
        "consecutive_recovery_evals": 0,
    }


def _assert_one_hold(log: list[tuple[str, bool, int | None]], expected: list[str],
                     *, not_hold: int | None = None) -> int:
    """Every logged step ran under THROTTLE_STATE_LOCK, in one hold."""
    assert [what for what, _, _ in log] == expected
    assert all(held for _, held, _ in log), log
    holds = {h for _, _, h in log}
    assert len(holds) == 1, log
    (hold,) = holds
    assert hold is not None
    assert hold != not_hold
    return hold


@pytest.mark.asyncio
async def test_the_lifecycle_snapshot_cap_waits_for_the_throttle_state_lock(state_lock):
    """review 6 #19 (strengthened) — _cap_throttle_snapshot reads and writes in one lock hold."""
    repo = _Repo({"drawdown_throttle_state": _active_state(A=0.2, B=0.1)})
    mgr = _mgr([], repo=repo, calls=[])

    await state_lock.acquire()
    held_by_test = state_lock.holds
    task = asyncio.create_task(mgr._cap_throttle_snapshot("A", 0.05))
    try:
        await _spin()
        assert not task.done()
        assert repo.gets.get("drawdown_throttle_state", 0) == 0
        assert _snapshot(repo)["A"] == pytest.approx(0.2)
    finally:
        state_lock.release()
    await asyncio.wait_for(task, 5)
    assert _snapshot(repo)["A"] == pytest.approx(0.05)
    assert not state_lock.locked()
    # The capping write ran inside the hold its read took: nothing could
    # clear the tier between them and be overwritten by a stale copy.
    _assert_one_hold(repo.lock_log, ["get", "set"], not_hold=held_by_test)


@pytest.mark.asyncio
async def test_the_unlock_snapshot_rewrite_waits_for_the_throttle_state_lock(state_lock):
    """review 6 #19 (strengthened) — _rewrite_throttle_snapshot reads and writes in one lock hold."""
    from app.api.strategies import _rewrite_throttle_snapshot

    repo = _Repo({"drawdown_throttle_state": _active_state(TOM=0.04)})
    req = _request(repo=repo)

    await state_lock.acquire()
    held_by_test = state_lock.holds
    task = asyncio.create_task(_rewrite_throttle_snapshot(req, "TOM", 0.08))
    try:
        await _spin()
        assert not task.done()
        assert repo.gets.get("drawdown_throttle_state", 0) == 0
    finally:
        state_lock.release()
    assert await asyncio.wait_for(task, 5) is True
    assert _snapshot(repo)["TOM"] == pytest.approx(0.08)
    assert not state_lock.locked()
    _assert_one_hold(repo.lock_log, ["get", "set"], not_hold=held_by_test)


@pytest.mark.asyncio
async def test_the_throttle_run_reads_its_prior_state_only_under_the_lock(state_lock):
    """review 6 #19 (strengthened) — run_once reads, decides, sets sleeves and persists in one hold."""
    from app.modules.risk.drawdown_throttle import DrawdownThrottle, ThrottleDecision

    stored = _active_state(A=0.2)
    stored["active_level"] = "DRAWDOWN_THROTTLE_25PCT"
    repo = _Repo({"drawdown_throttle_state": stored})

    async def setter(sid, sl):
        repo.note(f"sleeve:{sid}")

    throttle = DrawdownThrottle(equity_repo=None, engine_state_repo=repo,
                                sleeve_setter=setter, mode="PAPER")
    by_name = {lv.name: lv for lv in throttle.levels}
    seen_prior: list[dict] = []

    def evaluate(equity_rows, *, prior_state, current_sleeves):
        repo.note("evaluate")
        seen_prior.append(prior_state)
        return ThrottleDecision(
            kind="STEP_DOWN", new_level=by_name["DRAWDOWN_THROTTLE_50PCT"],
            prior_level=by_name["DRAWDOWN_THROTTLE_25PCT"], current_dd_pct=0.06,
            peak_combined_pnl=100_000.0, consecutive_recovery_evals=0,
            pre_throttle_sleeves={"A": 0.2}, new_sleeves={"A": 0.1},
        )

    throttle.evaluate = evaluate  # type: ignore[method-assign]

    await state_lock.acquire()
    held_by_test = state_lock.holds
    task = asyncio.create_task(throttle.run_once())
    try:
        await _spin()
        assert not task.done()
        assert repo.gets.get("drawdown_throttle_state", 0) == 0
    finally:
        state_lock.release()
    decision = await asyncio.wait_for(task, 5)
    assert decision.kind == "STEP_DOWN"
    # The decision was made from the state this run read ...
    assert seen_prior
    assert seen_prior[0].get("active_level") == "DRAWDOWN_THROTTLE_25PCT"
    # ... and the read, the decision, the sleeve write and the persist share one hold.
    _assert_one_hold(repo.lock_log, ["get", "evaluate", "sleeve:A", "set"],
                     not_hold=held_by_test)
    assert repo.data["drawdown_throttle_state"]["active_level"] == "DRAWDOWN_THROTTLE_50PCT"
    assert not state_lock.locked()


@pytest.mark.asyncio
async def test_the_throttle_engages_the_kill_switch_after_releasing_the_lock(state_lock):
    """review 6 #19 (strengthened) — the kill tier persists under the lock, then engages the kill released."""
    from app.modules.risk.drawdown_throttle import DrawdownThrottle, ThrottleDecision

    repo = _Repo()
    seen: list[tuple[str, bool]] = []

    class _KS:
        async def engage(self, *, reason):
            seen.append((reason, state_lock.locked()))
            repo.note("kill")

    async def setter(sid, sl):
        repo.note(f"sleeve:{sid}")

    throttle = DrawdownThrottle(equity_repo=None, engine_state_repo=repo,
                                kill_switch=_KS(), sleeve_setter=setter, mode="PAPER")
    kill_level = next(lv for lv in throttle.levels if lv.sleeve_multiplier == 0.0)
    decision = ThrottleDecision(
        kind="ENGAGE_LEVEL_N", new_level=kill_level, prior_level=None,
        current_dd_pct=0.6, peak_combined_pnl=100_000.0, consecutive_recovery_evals=0,
        pre_throttle_sleeves={"A": 0.2}, new_sleeves={"A": 0.0},
    )
    throttle.evaluate = lambda *a, **k: decision  # type: ignore[method-assign]

    await asyncio.wait_for(throttle.run_once(), 5)
    assert len(seen) == 1
    assert seen[0][0].startswith("drawdown_kill")
    assert seen[0][1] is False  # engaged with the lock released
    assert repo.data["drawdown_throttle_state"]["active_level"] == kill_level.name
    # The kill came after the tier's read, sleeve write and persist, which
    # all ran in one hold of the lock.
    *locked_steps, kill = repo.lock_log
    _assert_one_hold(locked_steps, ["get", "sleeve:A", "set"])
    assert kill[0] == "kill"
    assert kill[1] is False


@pytest.mark.asyncio
async def test_the_operator_override_waits_for_the_throttle_state_lock(state_lock):
    """review 6 #19 (strengthened) — drawdown_recovery_confirm reads, restores sleeves and writes in one hold."""
    from app.api.learning import DrawdownRecoveryConfirmIn, drawdown_recovery_confirm

    repo = _Repo({"drawdown_throttle_state": _active_state(A=0.2)})
    restored: list[dict] = []

    class _Throttle:
        mode = "PAPER"
        override_cooldown_s = 1800

        async def _set_sleeves(self, sleeves):
            repo.note("set_sleeves")
            restored.append(dict(sleeves))

    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        engine_state_repo=repo, audit_logger=None, drawdown_throttle=_Throttle(), settings=None,
    )))

    await state_lock.acquire()
    held_by_test = state_lock.holds
    task = asyncio.create_task(drawdown_recovery_confirm(DrawdownRecoveryConfirmIn(), req))
    try:
        await _spin()
        assert not task.done()
        assert repo.gets.get("drawdown_throttle_state", 0) == 0
    finally:
        state_lock.release()
    out = await asyncio.wait_for(task, 5)
    assert out["ok"] is True
    assert restored == [{"A": pytest.approx(0.2)}]
    assert repo.data["drawdown_throttle_state"]["active_level"] is None
    _assert_one_hold(repo.lock_log, ["get", "set_sleeves", "set"], not_hold=held_by_test)
    assert not state_lock.locked()


# ─────────────── #7 — unlock with an unreadable correlation-cut store ───────────────


_NOT_RESTORED = "correlation-cut store could not be read, so the pre-lock sleeve was NOT restored"


@pytest.mark.asyncio
async def test_unlock_with_an_unreadable_cut_store_restores_nothing_and_keeps_the_prelock():
    """review 6 #7 (plain) — slot unchanged, pre-lock kept, honest note, audit flag."""
    strat = _Tom()
    repo = _Repo()
    req = _request(slots={"TOM": SimpleNamespace(strategy=strat)}, repo=repo)
    await lock_sleeve("TOM", SleeveLockIn(sleeve_pct=0.02), req)  # pre-lock 0.08
    assert strat.sleeve_pct == pytest.approx(0.02)

    repo.fail_keys = {"correlation_cuts_applied"}
    out = await unlock_sleeve("TOM", req)

    assert strat.sleeve_pct == pytest.approx(0.02)
    assert out["restored"] is False
    assert _NOT_RESTORED in out["note"]
    assert "kept on record" in out["note"]
    assert repo.data["sleeve_operator_prelock"] == {"TOM": pytest.approx(0.08)}
    audit = req.app.state.audit_logger.payloads("SLEEVE_UNLOCKED")
    assert audit
    assert audit[-1]["correlation_cut_store_unreadable"] is True
    assert audit[-1]["restored"] is False

    # The store reads again: a second unlock finishes the restore.
    repo.fail_keys = set()
    out2 = await unlock_sleeve("TOM", req)
    assert out2["restored"] is True
    assert strat.sleeve_pct == pytest.approx(0.08)
    assert "TOM" not in repo.data["sleeve_operator_prelock"]
    assert req.app.state.audit_logger.payloads("SLEEVE_UNLOCKED")[-1][
        "correlation_cut_store_unreadable"] is False


@pytest.mark.asyncio
async def test_unlock_mid_throttle_with_an_unreadable_cut_store_leaves_the_snapshot_alone():
    """review 6 #7 (throttle) — never writes the throttled running sleeve into the snapshot."""
    strat = _Tom()
    repo = _Repo()
    req = _request(slots={"TOM": SimpleNamespace(strategy=strat)}, repo=repo)
    await lock_sleeve("TOM", SleeveLockIn(sleeve_pct=0.04), req)  # pre-lock 0.08
    repo.data["drawdown_throttle_state"] = {
        "mode": "PAPER", "active_level": "L1", "pre_throttle_sleeves": {"TOM": 0.04},
    }
    strat.sleeve_pct = 0.02  # the throttle halved the lock

    repo.fail_keys = {"correlation_cuts_applied"}
    out = await unlock_sleeve("TOM", req)

    assert strat.sleeve_pct == pytest.approx(0.02)
    assert _snapshot(repo) == {"TOM": pytest.approx(0.04)}
    assert out["restored"] is False
    assert out["snapshot_rewritten"] is False
    assert _NOT_RESTORED in out["note"]
    assert repo.data["sleeve_operator_prelock"] == {"TOM": pytest.approx(0.08)}
    audit = req.app.state.audit_logger.payloads("SLEEVE_UNLOCKED")
    assert audit[-1]["correlation_cut_store_unreadable"] is True


_BOB_RECORD = {"level": 0.03, "design": 0.1, "on_lock": 0.06}


@pytest.mark.asyncio
@pytest.mark.parametrize("failing", ["set", "get"])
async def test_unlock_whose_rederived_cut_cannot_be_saved_restores_nothing_and_keeps_the_prelock(failing):
    """review 6 #7 (strengthened) — the on_lock re-derive's own re-read or save fails: nothing restored, no cut record lost."""
    # `get` fails the re-derive's re-read of the levels (the read after
    # read_cut_records'). Swallowing it would write a levels map holding only
    # TOM's record — erasing BOB's — and report the restore as finished.
    strat = _Tom()
    repo = _Repo()
    req = _request(slots={"TOM": SimpleNamespace(strategy=strat)}, repo=repo)
    await asyncio.wait_for(lock_sleeve("TOM", SleeveLockIn(sleeve_pct=0.04), req), 5)  # pre-lock 0.08
    assert repo.data["sleeve_operator_prelock"] == {"TOM": pytest.approx(0.08)}
    # A lifecycle cut halved the lock; another strategy has its own cut.
    repo.data.update({
        "correlation_cuts_applied": ["TOM", "BOB"],
        "correlation_cut_levels": {
            "TOM": {"level": 0.02, "design": 0.08, "on_lock": 0.04},
            "BOB": dict(_BOB_RECORD),
        },
    })
    strat.sleeve_pct = 0.02

    n = repo.gets.get("correlation_cut_levels", 0)
    if failing == "get":
        repo.fail_nth = {"correlation_cut_levels": {n + 2}}
    else:
        repo.set_fail_keys = {"correlation_cut_levels"}
    out = await asyncio.wait_for(unlock_sleeve("TOM", req), 5)

    # The failure was inside the re-derive: read_cut_records' read succeeded.
    assert repo.gets["correlation_cut_levels"] == n + 2
    # Not finished at the halved lock, and the record is not dropped.
    assert strat.sleeve_pct == pytest.approx(0.02)
    assert out["restored"] is False
    assert _NOT_RESTORED in out["note"]
    assert "kept on record" in out["note"]
    assert "restored to" not in out["note"]
    assert repo.data["sleeve_operator_prelock"] == {"TOM": pytest.approx(0.08)}
    # Neither this cut's record nor another strategy's was rewritten.
    assert _levels(repo)["TOM"]["on_lock"] == pytest.approx(0.04)
    assert _levels(repo)["BOB"] == _BOB_RECORD
    if failing == "get":
        assert repo.sets.get("correlation_cut_levels", 0) == 0
    audit = req.app.state.audit_logger.payloads("SLEEVE_UNLOCKED")
    assert audit[-1]["correlation_cut_store_unreadable"] is True
    assert audit[-1]["restored"] is False

    # The store works again: the retry re-derives from the kept pre-lock.
    repo.fail_nth = {}
    repo.set_fail_keys = set()
    out2 = await asyncio.wait_for(unlock_sleeve("TOM", req), 5)
    assert out2["restored"] is True
    assert strat.sleeve_pct == pytest.approx(0.04)  # 0.08 x 0.5
    rec = _levels(repo)["TOM"]
    assert rec["level"] == pytest.approx(0.04)
    assert rec["on_lock"] is None
    assert _levels(repo)["BOB"] == _BOB_RECORD
    assert "TOM" not in repo.data["sleeve_operator_prelock"]


@pytest.mark.asyncio
async def test_unlock_of_a_lock_with_no_prelock_record_and_an_unreadable_store_says_to_retry():
    """review 6 #7 (no pre-lock record) — the note for a synthesized restore, and the retry that finishes it."""
    strat = _Tom()
    strat.sleeve_pct = 0.04
    repo = _Repo()
    req = _request(slots={"TOM": SimpleNamespace(strategy=strat)}, repo=repo)
    # A lock placed before the pre-lock record existed: no prelock entry.
    req.app.state.sleeve_allocator.lock("TOM", 0.04)

    repo.fail_keys = {"correlation_cuts_applied"}
    out = await unlock_sleeve("TOM", req)

    assert strat.sleeve_pct == pytest.approx(0.04)
    assert out["restored"] is False
    assert _NOT_RESTORED in out["note"]
    assert "Call unlock again to restore it." in out["note"]
    # P.101 review 9 — the retry-before-re-lock warning follows it.
    assert out["note"].endswith("its unlock would then restore less.")
    assert "kept on record" not in out["note"]
    assert "TOM" not in (repo.data.get("sleeve_operator_prelock") or {})
    audit = req.app.state.audit_logger.payloads("SLEEVE_UNLOCKED")
    assert audit[-1]["correlation_cut_store_unreadable"] is True
    assert audit[-1]["prelock_synthesized"] == "design"

    # As the note says: the store reads again and a second unlock restores design.
    repo.fail_keys = set()
    out2 = await unlock_sleeve("TOM", req)
    assert out2["restored"] is True
    assert out2["prelock_synthesized"] == "design"
    assert strat.sleeve_pct == pytest.approx(0.08)


# ─────────────── #16 — a released lock's marker on the cut record ───────────────


def _legacy_lock_setup(*, slot_registered: bool, throttle_active: bool):
    strat = _Tom()
    strat.sleeve_pct = 0.02
    slots = {"TOM": SimpleNamespace(strategy=strat)} if slot_registered else {}
    repo = _Repo({
        "correlation_cuts_applied": ["TOM"],
        "correlation_cut_levels": {"TOM": {"level": 0.02, "design": 0.08, "on_lock": 0.04}},
    })
    if throttle_active:
        repo.data["drawdown_throttle_state"] = {
            "mode": "PAPER", "active_level": "L1", "pre_throttle_sleeves": {"TOM": 0.02},
        }
    req = _request(slots=slots, repo=repo)
    # A lock placed before the pre-lock record existed: no prelock entry.
    req.app.state.sleeve_allocator.lock("TOM", 0.04)
    return strat, repo, req


@pytest.mark.asyncio
async def test_unlocking_a_legacy_lock_mid_throttle_clears_the_cuts_lock_marker():
    """review 6 #16 — relock and unlock after recovery must not halve the cut again."""
    strat, repo, req = _legacy_lock_setup(slot_registered=True, throttle_active=True)

    await unlock_sleeve("TOM", req)
    rec = _levels(repo)["TOM"]
    assert rec["on_lock"] is None
    assert rec["level"] == pytest.approx(0.02)
    assert rec["design"] == pytest.approx(0.08)
    assert strat.sleeve_pct == pytest.approx(0.02)

    # The throttle recovers (to the cut), then the operator locks at design and unlocks.
    repo.data["drawdown_throttle_state"] = {
        "mode": "PAPER", "active_level": None, "pre_throttle_sleeves": {},
    }
    out = await lock_sleeve("TOM", SleeveLockIn(sleeve_pct=0.08), req)
    assert out["applied_pct"] == pytest.approx(0.02)  # capped by the cut
    await unlock_sleeve("TOM", req)
    assert strat.sleeve_pct == pytest.approx(0.02)
    assert _levels(repo)["TOM"]["level"] == pytest.approx(0.02)


@pytest.mark.asyncio
async def test_unlocking_an_unregistered_strategys_lock_clears_the_cuts_lock_marker():
    """review 6 #16 (slot None) — the same marker is cleared when the strategy is not registered."""
    strat, repo, req = _legacy_lock_setup(slot_registered=False, throttle_active=False)

    await unlock_sleeve("TOM", req)
    rec = _levels(repo)["TOM"]
    assert rec["on_lock"] is None
    assert rec["level"] == pytest.approx(0.02)

    # It registers later, at its cut; a lock at design and an unlock keep the cut.
    req.app.state.orchestrator.slots["TOM"] = SimpleNamespace(strategy=strat)
    await lock_sleeve("TOM", SleeveLockIn(sleeve_pct=0.08), req)
    await unlock_sleeve("TOM", req)
    assert strat.sleeve_pct == pytest.approx(0.02)


# ───────────────────── unverified #1 / #7 — test gaps ─────────────────────


@pytest.mark.asyncio
async def test_unlock_caps_the_restore_at_a_cut_that_did_not_sit_on_the_lock():
    """review 6 unverified#1 — a listed cut with no on_lock caps the pre-lock restore."""
    strat = _Tom()
    repo = _Repo()
    req = _request(slots={"TOM": SimpleNamespace(strategy=strat)}, repo=repo)
    await lock_sleeve("TOM", SleeveLockIn(sleeve_pct=0.06), req)  # pre-lock 0.08
    assert repo.data["sleeve_operator_prelock"] == {"TOM": pytest.approx(0.08)}
    repo.data.update({
        "correlation_cuts_applied": ["TOM"],
        "correlation_cut_levels": {"TOM": {"level": 0.04, "design": 0.08}},
    })
    strat.sleeve_pct = 0.04

    out = await unlock_sleeve("TOM", req)
    assert out["restored"] is True
    assert strat.sleeve_pct == pytest.approx(0.04)
    # The cut's record is left as it was.
    assert _levels(repo)["TOM"]["level"] == pytest.approx(0.04)


@pytest.mark.asyncio
async def test_a_new_cut_records_the_persisted_operator_lock_and_unlock_rederives_it():
    """review 6 unverified#7 — on_lock comes from sleeve_operator_locks, end to end."""
    repo = _Repo()
    calls: list = []
    mgr = _mgr(_corr_rows(), repo=repo, calls=calls, write_slots=True)
    orch = mgr.orchestrator
    req = _request(slots=orch.slots, repo=repo)
    a = orch.slots["A"].strategy

    await lock_sleeve("A", SleeveLockIn(sleeve_pct=0.1), req)  # pre-lock 0.2
    assert repo.data["sleeve_operator_locks"] == {"A": pytest.approx(0.1)}
    await mgr._correlation_aware_cuts(sleeves={"A": 0.1, "B": 0.2}, decay_inputs=[])
    assert calls == [("A", pytest.approx(0.05))]
    rec = _levels(repo)["A"]
    assert rec["level"] == pytest.approx(0.05)
    assert rec["on_lock"] == pytest.approx(0.1)

    await unlock_sleeve("A", req)
    # Re-derived from the restored pre-lock sleeve: 0.2 x 0.5.
    assert a.sleeve_pct == pytest.approx(0.1)
    rec = _levels(repo)["A"]
    assert rec["level"] == pytest.approx(0.1)
    assert rec["on_lock"] is None


@pytest.mark.asyncio
async def test_a_lock_with_an_unreadable_cut_store_never_raises_the_sleeve():
    """review 6 unverified#7 — lock_sleeve holds before_pct when the cut store cannot be read."""
    strat = _Tom()
    strat.sleeve_pct = 0.04
    repo = _Repo()
    repo.fail_keys = {"correlation_cuts_applied"}
    req = _request(slots={"TOM": SimpleNamespace(strategy=strat)}, repo=repo)

    out = await lock_sleeve("TOM", SleeveLockIn(sleeve_pct=0.06), req)
    assert strat.sleeve_pct == pytest.approx(0.04)
    assert out["applied_pct"] == pytest.approx(0.04)
    assert out.get("correlation_cut_capped") is True


@pytest.mark.asyncio
async def test_a_skipped_run_caps_an_active_throttle_snapshot_above_a_prior_cut():
    """review 6 unverified#7 — _reapply_prior_cut lowers the throttle's recovery snapshot."""
    repo = _Repo({
        "correlation_cuts_applied": ["A"],
        "correlation_cut_levels": {"A": {"level": 0.1, "design": 0.2}},
        "drawdown_throttle_state": _active_state(A=0.2, B=0.2),
    })
    calls: list = []
    rows = [r for r in _corr_rows() if "strat:A" in r.signal_tags]  # too few strategies
    mgr = _mgr(rows, repo=repo, calls=calls)
    mgr.orchestrator.slots["A"].strategy.sleeve_pct = 0.1
    mgr.orchestrator.slots["B"].strategy.sleeve_pct = 0.1
    await mgr._correlation_aware_cuts(sleeves={"A": 0.1, "B": 0.1}, decay_inputs=[])

    assert calls == []  # the running (throttled) sleeve is already at the cut
    assert _snapshot(repo)["A"] == pytest.approx(0.1)
    assert _snapshot(repo)["B"] == pytest.approx(0.2)
