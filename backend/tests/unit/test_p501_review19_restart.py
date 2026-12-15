"""P.101 review 19 — soft_restart serialization, the rebuild steps both
soft_restart branches share, and the periodic loops that now report their own
failures.

1. soft_restart runs one rebuild at a time per app (``_soft_restart_lock``).
   Overlapping rebuilds each started a full stack before assigning app.state;
   the loser's orchestrator / reconciler / market-data streams kept running
   with nothing referencing or stopping them, and the first rebuild's
   ``finally`` cleared ``soft_restart_in_progress`` while the second was still
   half-built (the wiring check then evaluated a half-rebuilt state).
2. ``_after_engine_rebuilt`` (both branches, after the new engine is on
   app.state): the param tuner and the walk-forward CV follow the new mode
   (they kept the BOOT mode, so a LIVE-booted process switched to PAPER
   Tier-2-wrote relaxed params), the self-refine rotation follows the new
   orchestrator, the baseline validation subsystem is built when it is enabled
   and none exists (a boot that could not build one left the validation books
   frozen for the whole process), and the conviction loop is woken.
3. ``effective_baseline_config`` (bootstrap.py, new): the operator's stored
   ``baseline_config`` over the settings, pause default 0.25.
4. The reconciler soft_restart builds in PAPER/LIVE gets the heartbeat repo
   (the rebuilt reconciler had no liveness row: its death was invisible).
5. scheduler_runner: a report that ships without its account section or its
   deep sections is audited (REPORT_SECTION_FAILED).
6. A raising walk-forward validation, or one counterfactual fork that raises,
   no longer aborts the whole pass (CvSummary.errors / last_errors); the
   drawdown throttle's and the override-expiry loop's read failures are kept
   for their heartbeats.

The end-to-end soft_restart tests boot the app through the existing lifespan
harness (tests/unit/test_p501_review8_soft_restart_wiring.py fixtures); every
other test uses in-memory stubs.

Tests whose docstring says "control" pass on the pre-round-19 code, or fail
there only on a name round 19 added; each says which and why. Every other
test fails on the pre-round-19 code for the behavioural reason it names.
"""
from __future__ import annotations

import asyncio
import time
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from starlette.datastructures import State

import app.api.settings as settings_mod
import tests.unit.test_p501_review8_soft_restart_wiring as _r8

# The existing lifespan harness: PAPER (fake keys) / keyless DEMO apps booted
# through the real lifespan, and a POST /api/control/restart helper.
app_paper = _r8.app_paper
app_demo = _r8.app_demo
_restart = _r8._restart

# ═══════════════════════════ shared stubs ═══════════════════════════


class _ES:
    """In-memory engine_state repo; ``fail`` makes every get raise."""

    def __init__(self, store: dict[str, Any] | None = None) -> None:
        self.store: dict[str, Any] = dict(store or {})
        self.fail = False

    async def get(self, key: str):
        if self.fail:
            raise RuntimeError("engine_state unreadable")
        return self.store.get(key)

    async def set(self, key: str, value) -> None:
        self.store[key] = value


class _Audit:
    def __init__(self, fail_on: set[str] | None = None) -> None:
        self.rows: list[tuple[str, dict]] = []
        self.fail_on = set(fail_on or ())

    async def record(self, *, action, user="system", payload=None):
        if action in self.fail_on:
            raise RuntimeError("audit store down")
        self.rows.append((action, dict(payload or {})))

    def actions(self) -> list[str]:
        return [a for a, _ in self.rows]

    def payloads(self, action: str) -> list[dict]:
        return [p for a, p in self.rows if a == action]


class _LogSpy:
    """Stands in for a module's structlog logger: records (level, event, kw)."""

    def __init__(self) -> None:
        self.records: list[tuple[str, str, dict]] = []

    def __getattr__(self, level: str):
        def _log(event, *_a, **kw):
            self.records.append((level, event, kw))

        return _log

    def events(self) -> list[str]:
        return [e for _, e, _ in self.records]


class _WakeSpy(asyncio.Event):
    """The conviction loop's wake event; counts set() calls (the loop clears
    the event it waits on, so ``is_set()`` alone would race it)."""

    def __init__(self) -> None:
        super().__init__()
        self.sets = 0

    def set(self) -> None:
        self.sets += 1
        super().set()


async def _spin(n: int = 50) -> None:
    for _ in range(n):
        await asyncio.sleep(0)


# ════════════════ 1. soft_restart — one rebuild at a time ════════════════


class _RebuildFailedError(RuntimeError):
    pass


class _Rebuilds:
    """Stands in for ``_soft_restart_inner``. Each call (named by its
    request's ``label``) records enter/exit, the in-progress flag it sees, and
    waits on its own gate; a label in ``raise_for`` raises after its gate."""

    def __init__(self, *labels: str, raise_for: tuple[str, ...] = ()) -> None:
        self.events: list[tuple[str, str]] = []
        self.gates = {lb: asyncio.Event() for lb in labels}
        self.entered = {lb: asyncio.Event() for lb in labels}
        self.flag_at_enter: dict[str, Any] = {}
        self.flag_at_exit: dict[str, Any] = {}
        self.raise_for = set(raise_for)
        self.tasks: list[asyncio.Task] = []

    async def __call__(self, request, state, settings):
        label = request.label
        self.events.append(("enter", label))
        self.flag_at_enter[label] = getattr(state, "soft_restart_in_progress", None)
        self.entered[label].set()
        await self.gates[label].wait()
        self.flag_at_exit[label] = getattr(state, "soft_restart_in_progress", None)
        self.events.append(("exit", label))
        if label in self.raise_for:
            raise _RebuildFailedError(label)
        return {"ok": True, "label": label, "settings": settings}

    def start(self, state: State, label: str) -> asyncio.Task:
        req = SimpleNamespace(app=SimpleNamespace(state=state), label=label)
        t = asyncio.create_task(settings_mod.soft_restart(req))
        self.tasks.append(t)
        return t

    async def close(self) -> None:
        """Release every gate and reap the tasks (a failed assertion must not
        leave rebuilds pending on the loop)."""
        for g in self.gates.values():
            g.set()
        if self.tasks:
            await asyncio.wait_for(
                asyncio.gather(*self.tasks, return_exceptions=True), timeout=10
            )


def _app_state(tag: str = "A") -> State:
    st = State()
    st.settings = SimpleNamespace(tag=tag)
    return st


@pytest.fixture
def rebuilds(monkeypatch):
    """Builds a _Rebuilds and puts it in place of ``_soft_restart_inner``
    (each test reaps it with ``close()`` in a finally)."""

    def _make(*labels: str, raise_for: tuple[str, ...] = ()) -> _Rebuilds:
        rb = _Rebuilds(*labels, raise_for=raise_for)
        monkeypatch.setattr(settings_mod, "_soft_restart_inner", rb)
        return rb

    return _make


@pytest.mark.asyncio
async def test_two_restarts_on_one_app_run_one_after_the_other(rebuilds):
    """review 19 — a second soft_restart on the same app starts its rebuild
    only after the first returned (pre-fix: both rebuilds ran at once, so the
    second entered while the first was still building)."""
    rb = rebuilds("A1", "A2")
    st = _app_state()
    try:
        t1 = rb.start(st, "A1")
        await asyncio.wait_for(rb.entered["A1"].wait(), 5)
        t2 = rb.start(st, "A2")
        await _spin()
        assert not rb.entered["A2"].is_set(), "the second rebuild overlapped the first"
        rb.gates["A1"].set()
        r1 = await asyncio.wait_for(t1, 5)
        await asyncio.wait_for(rb.entered["A2"].wait(), 5)
        rb.gates["A2"].set()
        r2 = await asyncio.wait_for(t2, 5)
    finally:
        await rb.close()
    assert rb.events == [
        ("enter", "A1"), ("exit", "A1"), ("enter", "A2"), ("exit", "A2"),
    ]
    assert (r1["label"], r2["label"]) == ("A1", "A2")
    # Each rebuild is handed the app's settings.
    assert r1["settings"] is st.settings
    assert r2["settings"] is st.settings
    assert st.soft_restart_in_progress is False


@pytest.mark.asyncio
async def test_the_in_progress_flag_stays_set_through_the_queued_rebuild(rebuilds):
    """review 19 — ``soft_restart_in_progress`` stays True while a queued
    rebuild runs, and is cleared only when it returns (pre-fix: the first
    rebuild's ``finally`` cleared it while the second was still half-built,
    so the ops loop's wiring check ran on the half-rebuilt state)."""
    rb = rebuilds("A1", "A2")
    st = _app_state()
    try:
        t1 = rb.start(st, "A1")
        await asyncio.wait_for(rb.entered["A1"].wait(), 5)
        t2 = rb.start(st, "A2")
        await _spin()
        rb.gates["A1"].set()
        await asyncio.wait_for(t1, 5)
        await asyncio.wait_for(rb.entered["A2"].wait(), 5)
        await _spin()
        # The first rebuild has returned; the second is mid-rebuild.
        assert st.soft_restart_in_progress is True
        rb.gates["A2"].set()
        await asyncio.wait_for(t2, 5)
    finally:
        await rb.close()
    assert rb.flag_at_enter == {"A1": True, "A2": True}
    assert rb.flag_at_exit == {"A1": True, "A2": True}
    assert st.soft_restart_in_progress is False


@pytest.mark.asyncio
async def test_a_rebuild_that_raises_releases_the_queued_one_and_clears_the_flag(rebuilds):
    """review 19 — a rebuild that raises propagates its error, clears the
    flag and releases the lock: the queued rebuild then runs to the end
    (pre-fix: the queued rebuild did not wait — it entered while the first was
    still running)."""
    rb = rebuilds("A1", "A2", raise_for=("A1",))
    st = _app_state()
    try:
        t1 = rb.start(st, "A1")
        await asyncio.wait_for(rb.entered["A1"].wait(), 5)
        t2 = rb.start(st, "A2")
        await _spin()
        assert not rb.entered["A2"].is_set(), "the second rebuild overlapped the first"
        rb.gates["A1"].set()
        with pytest.raises(_RebuildFailedError):
            await asyncio.wait_for(t1, 5)
        await asyncio.wait_for(rb.entered["A2"].wait(), 5)
        assert st.soft_restart_in_progress is True
        rb.gates["A2"].set()
        r2 = await asyncio.wait_for(t2, 5)
    finally:
        await rb.close()
    assert r2["label"] == "A2"
    assert rb.events == [
        ("enter", "A1"), ("exit", "A1"), ("enter", "A2"), ("exit", "A2"),
    ]
    assert st.soft_restart_in_progress is False


@pytest.mark.asyncio
async def test_the_lock_is_per_app(rebuilds):
    """review 19 — another app's rebuild is not blocked by this app's, while
    this app's second rebuild still waits for its first (pre-fix: nothing
    waited, so this app's second rebuild entered at once)."""
    rb = rebuilds("A1", "A2", "B1")
    sa, sb = _app_state("A"), _app_state("B")
    try:
        ta1 = rb.start(sa, "A1")
        await asyncio.wait_for(rb.entered["A1"].wait(), 5)
        ta2 = rb.start(sa, "A2")
        tb1 = rb.start(sb, "B1")
        await _spin()
        assert rb.entered["B1"].is_set(), "another app's rebuild was blocked"
        assert not rb.entered["A2"].is_set(), "this app's second rebuild overlapped"
        assert (sa.soft_restart_in_progress, sb.soft_restart_in_progress) == (True, True)
        rb.gates["B1"].set()
        await asyncio.wait_for(tb1, 5)
        assert sb.soft_restart_in_progress is False
        assert not rb.entered["A2"].is_set()
        rb.gates["A1"].set()
        await asyncio.wait_for(ta1, 5)
        await asyncio.wait_for(rb.entered["A2"].wait(), 5)
        rb.gates["A2"].set()
        await asyncio.wait_for(ta2, 5)
    finally:
        await rb.close()
    assert rb.events == [
        ("enter", "A1"), ("enter", "B1"), ("exit", "B1"),
        ("exit", "A1"), ("enter", "A2"), ("exit", "A2"),
    ]
    assert (sa.soft_restart_in_progress, sb.soft_restart_in_progress) == (False, False)


@pytest.mark.asyncio
async def test_soft_restart_lock_is_one_lazily_created_lock_per_app_state():
    """review 19 — CONTROL (``_soft_restart_lock`` is new in round 19: on the
    pre-round-19 code this fails only on the missing name; the behaviour it
    backs is pinned by the four serialization tests above). The lock is
    created on first use, stored on that app's state, reused, and not shared
    with another app."""
    sa, sb = _app_state("A"), _app_state("B")
    assert getattr(sa, "_soft_restart_lock", None) is None
    la = settings_mod._soft_restart_lock(sa)
    assert isinstance(la, asyncio.Lock)
    assert sa._soft_restart_lock is la
    assert settings_mod._soft_restart_lock(sa) is la
    lb = settings_mod._soft_restart_lock(sb)
    assert lb is not la
    # SimpleNamespace state (the unit-test shape) works the same way.
    ns = SimpleNamespace()
    assert settings_mod._soft_restart_lock(ns) is settings_mod._soft_restart_lock(ns)


@pytest.mark.asyncio
async def test_a_lone_rebuild_that_raises_clears_the_flag_and_the_next_one_runs(rebuilds):
    """review 19 — CONTROL (passes on the pre-round-19 code too: its
    try/finally already cleared the flag, and with no lock nothing could stay
    held). Pins that the lock round 19 added is released on an error: a later
    restart is not wedged behind a failed one."""
    rb = rebuilds("A1", "A2", raise_for=("A1",))
    st = _app_state()
    try:
        t1 = rb.start(st, "A1")
        rb.gates["A1"].set()
        with pytest.raises(_RebuildFailedError):
            await asyncio.wait_for(t1, 5)
        assert st.soft_restart_in_progress is False
        rb.gates["A2"].set()
        r2 = await asyncio.wait_for(rb.start(st, "A2"), 5)
    finally:
        await rb.close()
    assert r2["label"] == "A2"
    assert st.soft_restart_in_progress is False


# ════════ 2. _after_engine_rebuilt — the shared post-rebuild steps ════════


def _rebuilt_state(
    *,
    mode: str = "PAPER",
    cfg: Any = None,
    baseline_enabled: bool = False,
    runner: Any = None,
) -> SimpleNamespace:
    es = _ES({"baseline_config": cfg} if cfg is not None else {})
    return SimpleNamespace(
        settings=SimpleNamespace(
            mode=mode,
            baseline_enabled=baseline_enabled,
            baseline_starting_equity_per_strategy=20_000.0,
            baseline_book_drawdown_pause_pct=0.4,
        ),
        param_tuner=SimpleNamespace(mode="LIVE"),
        walk_forward_cv=SimpleNamespace(mode="LIVE"),
        refine_dispatcher=SimpleNamespace(orchestrator="torn-down"),
        conviction_wake=_WakeSpy(),
        baseline_runner=runner,
        engine_state_repo=es,
        db=object(),
        anthropic=object(),
        finnhub=object(),
        audit_logger=object(),
    )


@pytest.fixture
def baseline_build(monkeypatch):
    """Replaces bootstrap.build_baseline_subsystem; records each call's
    kwargs. ``fail`` makes it raise."""
    from app.modules.baseline import bootstrap

    rec = SimpleNamespace(calls=[], fail=None, out=None)

    async def _build(**kw):
        rec.calls.append(kw)
        if rec.fail is not None:
            raise rec.fail
        rec.out = (
            SimpleNamespace(strategies=[SimpleNamespace(id="ORB_BREAKOUT")]),
            SimpleNamespace(name="book_manager"),
            SimpleNamespace(name="broker"),
            SimpleNamespace(name="trade_repo"),
        )
        return rec.out

    monkeypatch.setattr(bootstrap, "build_baseline_subsystem", _build)
    return rec


@pytest.fixture
def settings_log(monkeypatch):
    spy = _LogSpy()
    monkeypatch.setattr(settings_mod, "log", spy)
    return spy


@pytest.mark.parametrize(
    ("cfg", "baseline_enabled", "starting", "pause"),
    [
        ({"enabled": True, "starting_equity": 5_000.0, "drawdown_pause_pct": 0.3},
         False, 5_000.0, 0.3),
        (None, True, 20_000.0, 0.4),
    ],
    ids=["stored-config-wins", "settings-when-nothing-stored"],
)
@pytest.mark.asyncio
async def test_after_engine_rebuilt_repoints_the_loops_builds_the_baseline_and_wakes(
    baseline_build, settings_log, cfg, baseline_enabled, starting, pause,
):
    """review 19 — CONTROL (``_after_engine_rebuilt`` is new in round 19: on
    the pre-round-19 code this fails only on the missing name; the behavioural
    failing-first pins are the end-to-end PAPER/DEMO restarts below). The
    tuner and the CV follow the (upper-cased) new mode, the refine rotation
    follows the new orchestrator, the conviction loop is woken, and a missing
    baseline subsystem is built with the effective config and stored."""
    st = _rebuilt_state(mode="paper", cfg=cfg, baseline_enabled=baseline_enabled)
    orch, md = SimpleNamespace(name="new-orch"), SimpleNamespace(name="md")

    await settings_mod._after_engine_rebuilt(st, orch, md)

    assert (st.param_tuner.mode, st.walk_forward_cv.mode) == ("PAPER", "PAPER")
    assert st.refine_dispatcher.orchestrator is orch
    assert st.conviction_wake.sets == 1
    assert len(baseline_build.calls) == 1
    kw = baseline_build.calls[0]
    assert kw["state"] is st
    assert kw["settings"] is st.settings
    assert kw["db"] is st.db
    assert kw["engine_state_repo"] is st.engine_state_repo
    assert kw["orchestrator"] is orch
    assert kw["market_data"] is md
    assert (kw["anthropic"], kw["finnhub"], kw["audit_logger"]) == (
        st.anthropic, st.finnhub, st.audit_logger,
    )
    assert (kw["starting_equity"], kw["drawdown_pause_pct"]) == (starting, pause)
    runner, bm, broker, trade_repo = baseline_build.out
    assert st.baseline_runner is runner
    assert st.baseline_book_manager is bm
    assert st.baseline_broker is broker
    assert st.baseline_trade_repo is trade_repo
    built = [kw for lv, e, kw in settings_log.records
             if e == "soft_restart.baseline_subsystem_built"]
    assert built == [{"strategies": ["ORB_BREAKOUT"]}]


@pytest.mark.parametrize(
    ("cfg", "baseline_enabled", "has_runner"),
    [
        ({"enabled": False}, True, False),
        (None, False, False),
        ({"enabled": True}, True, True),
    ],
    ids=["stored-disabled-over-settings", "disabled-everywhere", "runner-exists"],
)
@pytest.mark.asyncio
async def test_after_engine_rebuilt_builds_no_baseline_when_disabled_or_present(
    baseline_build, settings_log, cfg, baseline_enabled, has_runner,
):
    """review 19 — CONTROL (new name, as above; the pre-round-19 rebuild never
    built a baseline subsystem at all). Disabled (the stored config overrides
    settings) or an existing runner: nothing is built, the existing runner is
    kept by identity, and the other steps still run."""
    existing = SimpleNamespace(name="boot-runner") if has_runner else None
    st = _rebuilt_state(cfg=cfg, baseline_enabled=baseline_enabled, runner=existing)
    orch = SimpleNamespace(name="new-orch")

    await settings_mod._after_engine_rebuilt(st, orch, None)

    assert baseline_build.calls == []
    assert st.baseline_runner is existing
    assert not hasattr(st, "baseline_book_manager")
    assert (st.param_tuner.mode, st.walk_forward_cv.mode) == ("PAPER", "PAPER")
    assert st.refine_dispatcher.orchestrator is orch
    assert st.conviction_wake.sets == 1
    assert "soft_restart.baseline_subsystem_built" not in settings_log.events()


@pytest.mark.parametrize("where", ["build", "config_read"])
@pytest.mark.asyncio
async def test_after_engine_rebuilt_logs_a_baseline_failure_and_never_raises(
    baseline_build, settings_log, where,
):
    """review 19 — CONTROL (new name, as above). A build that raises, or a
    stored config that cannot be read, is logged and never raised: the
    rebuild goes on, nothing is stored, and the conviction loop is still
    woken. (P.101 review 20 — an unreadable config is logged as what it is,
    soft_restart.baseline_config_read_err, not as a build error.)"""
    st = _rebuilt_state(cfg={"enabled": True})
    if where == "build":
        baseline_build.fail = RuntimeError("warmup failed")
    else:
        st.engine_state_repo.fail = True

    await settings_mod._after_engine_rebuilt(st, SimpleNamespace(), None)

    assert len(baseline_build.calls) == (1 if where == "build" else 0)
    assert st.baseline_runner is None
    assert not hasattr(st, "baseline_book_manager")
    assert [(lv, e) for lv, e, _ in settings_log.records] == [
        (
            "exception",
            "soft_restart.baseline_build_err"
            if where == "build"
            else "soft_restart.baseline_config_read_err",
        ),
    ]
    assert st.conviction_wake.sets == 1


@pytest.mark.asyncio
async def test_after_engine_rebuilt_is_best_effort_step_by_step(baseline_build):
    """review 19 — CONTROL (new name, as above). A tuner whose mode cannot be
    set does not stop the CV, the refine rotation or the wake; no orchestrator
    means no baseline build; a state without the optional objects is fine."""

    class _Stubborn:
        @property
        def mode(self):
            return "LIVE"

        @mode.setter
        def mode(self, v):
            raise RuntimeError("read-only")

    st = _rebuilt_state(cfg={"enabled": True})
    st.param_tuner = _Stubborn()
    await settings_mod._after_engine_rebuilt(st, None, None)
    assert st.param_tuner.mode == "LIVE"
    assert st.walk_forward_cv.mode == "PAPER"
    assert st.refine_dispatcher.orchestrator is None
    assert st.conviction_wake.sets == 1
    assert baseline_build.calls == []

    bare = SimpleNamespace(settings=SimpleNamespace(mode=None))
    await settings_mod._after_engine_rebuilt(bare, None, None)
    assert vars(bare) == {"settings": bare.settings}


def _arm_restart_probe(app, monkeypatch, *, prior_mode: str):
    """Before a real soft_restart: the learning loops carry another mode (as
    after a mode switch), the conviction wake is a spy, the boot left no
    baseline subsystem, the operator's stored config enables it, and the real
    builder is wrapped to record its calls."""
    from app.modules.baseline import bootstrap

    st = app.state
    assert st.param_tuner is not None
    assert st.walk_forward_cv is not None
    assert st.refine_dispatcher is not None
    st.param_tuner.mode = prior_mode
    st.walk_forward_cv.mode = prior_mode
    wake = _WakeSpy()
    st.conviction_wake = wake
    st.baseline_runner = None
    real = bootstrap.build_baseline_subsystem
    built: list[tuple[dict, tuple]] = []

    async def _spy(**kw):
        out = await real(**kw)
        built.append((kw, out))
        return out

    monkeypatch.setattr(bootstrap, "build_baseline_subsystem", _spy)
    return wake, built


def _assert_rebuilt(app, old_orch, wake, built, *, mode: str):
    st = app.state
    new = st.orchestrator
    assert new is not None
    assert new is not old_orch
    assert (st.param_tuner.mode, st.walk_forward_cv.mode) == (mode, mode)
    assert st.refine_dispatcher.orchestrator is new
    assert wake.sets >= 1
    assert len(built) == 1
    kw, (runner, bm, broker, trade_repo) = built[0]
    assert kw["orchestrator"] is new
    assert kw["market_data"] is st.market_data
    assert (kw["starting_equity"], kw["drawdown_pause_pct"]) == (7_500.0, 0.2)
    assert st.baseline_runner is runner
    assert st.baseline_book_manager is bm
    assert st.baseline_broker is broker
    assert st.baseline_trade_repo is trade_repo


@pytest.mark.timeout(300)
@pytest.mark.asyncio
async def test_paper_restart_repoints_learning_loops_builds_baseline_and_wakes(
    app_paper, monkeypatch,
):
    """review 19 end to end (PAPER branch) — after a real soft_restart the
    tuner and the CV run in the new mode, the refine rotation reads the
    rebuilt orchestrator, the conviction loop is woken, and the baseline
    subsystem the boot did not have is built from the stored config
    (pre-fix: the tuner/CV kept the old mode, the rotation kept the torn-down
    orchestrator, nothing woke the loop and no baseline was built)."""
    app = app_paper
    old = app.state.orchestrator
    await app.state.engine_state_repo.set(
        "baseline_config",
        {"enabled": True, "starting_equity": 7_500.0, "drawdown_pause_pct": 0.2},
    )
    wake, built = _arm_restart_probe(app, monkeypatch, prior_mode="LIVE")

    await _restart(app)

    _assert_rebuilt(app, old, wake, built, mode="PAPER")


@pytest.mark.timeout(300)
@pytest.mark.asyncio
async def test_demo_restart_repoints_learning_loops_builds_baseline_and_wakes(
    app_demo, monkeypatch,
):
    """review 19 end to end (DEMO branch) — the same shared steps run after
    the DEMO rebuild (pre-fix: the tuner/CV kept the PAPER mode of the process
    that switched to DEMO, the rotation kept the torn-down orchestrator,
    nothing woke the conviction loop and no baseline was built)."""
    app = app_demo
    old = app.state.orchestrator
    await app.state.engine_state_repo.set(
        "baseline_config",
        {"enabled": True, "starting_equity": 7_500.0, "drawdown_pause_pct": 0.2},
    )
    wake, built = _arm_restart_probe(app, monkeypatch, prior_mode="PAPER")

    await _restart(app)

    _assert_rebuilt(app, old, wake, built, mode="DEMO")


# ════════════ 3. effective_baseline_config (bootstrap.py, new) ════════════


def _bl_settings(**kw) -> SimpleNamespace:
    base = {
        "baseline_enabled": True,
        "baseline_starting_equity_per_strategy": 20_000.0,
        "baseline_book_drawdown_pause_pct": 0.4,
    }
    base.update(kw)
    return SimpleNamespace(**base)


def test_effective_baseline_config_stored_values_win_over_settings():
    """review 19 — CONTROL (bootstrap.py is new in round 19 and has no
    pre-round-19 original: on the old tree this fails only on the import, and
    against the old modules with bootstrap.py present it passes). It pins the
    precedence the pre-round-19 lifespan applied inline and that boot and
    soft_restart now share: each stored field wins over its setting,
    independently."""
    from app.modules.baseline.bootstrap import effective_baseline_config as eff

    s = _bl_settings()
    assert eff(
        {"enabled": False, "starting_equity": 5_000, "drawdown_pause_pct": 0.1}, s
    ) == (False, 5_000.0, 0.1)
    assert eff({"enabled": False}, s) == (False, 20_000.0, 0.4)
    assert eff({"starting_equity": 2_500}, s) == (True, 2_500.0, 0.4)
    assert eff({"drawdown_pause_pct": 0.15}, s) == (True, 20_000.0, 0.15)
    # The operator's stored OFF wins over an enabled setting, and a stored ON
    # over a disabled one.
    assert eff({"enabled": True}, _bl_settings(baseline_enabled=False))[0] is True


def test_effective_baseline_config_falls_back_to_settings_then_defaults():
    """review 19 — CONTROL (new module, as above). No stored config (None, or
    not a dict) -> the settings; settings without the fields -> the defaults
    (disabled, 10 000 per strategy, pause 0.25), which match app.config."""
    from app.config import Settings
    from app.modules.baseline.bootstrap import effective_baseline_config as eff

    s = _bl_settings()
    for cfg in (None, {}, [], "enabled", 3):
        assert eff(cfg, s) == (True, 20_000.0, 0.4), cfg
    assert eff(None, SimpleNamespace()) == (False, 10_000.0, 0.25)
    assert eff({"enabled": True}, SimpleNamespace()) == (True, 10_000.0, 0.25)
    fields = Settings.model_fields
    assert fields["baseline_enabled"].default is False
    assert fields["baseline_starting_equity_per_strategy"].default == 10_000.0
    assert fields["baseline_book_drawdown_pause_pct"].default == 0.25


def test_effective_baseline_config_coerces_the_stored_values():
    """review 19 — CONTROL (new module, as above). Stored values are coerced
    (bool / float); a stored key that is present wins even when falsy."""
    from app.modules.baseline.bootstrap import effective_baseline_config as eff

    got = eff({"enabled": 1, "starting_equity": "2500", "drawdown_pause_pct": "0.15"},
              _bl_settings(baseline_enabled=False))
    assert got == (True, 2_500.0, 0.15)
    assert all(type(v) is t for v, t in zip(got, (bool, float, float), strict=True))
    assert eff({"enabled": None}, _bl_settings())[0] is False
    assert eff({"enabled": 0}, _bl_settings())[0] is False
    with pytest.raises((TypeError, ValueError)):
        eff({"starting_equity": "lots"}, _bl_settings())


# ════════ 4. the PAPER/LIVE rebuild's reconciler gets the heartbeat repo ════════


async def _reconciler_beat_after(hb, t0: float, timeout: float = 60.0) -> dict | None:
    """The 'reconciler' row once it beats after ``t0`` (bounded wait)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        rows = {r.name: r for r in await hb.list_all()}
        row = rows.get("reconciler")
        if row is not None and row.last_heartbeat_unix >= t0:
            return {"interval": row.expected_interval_s, "spawned": row.spawned,
                    "safety": row.safety}
        await asyncio.sleep(0.25)
    return None


@pytest.mark.timeout(300)
@pytest.mark.asyncio
async def test_paper_restart_hands_the_rebuilt_reconciler_the_heartbeat_repo(
    app_paper, monkeypatch,
):
    """review 19 (C-01) end to end — the reconciler soft_restart builds is
    constructed with the app's heartbeat repo, registers its row as running
    in this process and beats it (pre-fix: built without it, so after a
    restart the row read 'stopped on purpose' and a dead or failing rebuilt
    reconciler — the REST fill/close sync — showed nowhere)."""
    from app.modules.executor.reconciler import Reconciler

    app = app_paper
    st = app.state
    hb = st.heartbeat_repo
    old = st.reconciler
    assert hb is not None
    assert old is not None
    seen: list[dict] = []
    real_init = Reconciler.__init__

    def _spy_init(self, *a, **kw):
        seen.append(dict(kw))
        real_init(self, *a, **kw)

    monkeypatch.setattr(Reconciler, "__init__", _spy_init)
    t0 = datetime.now(UTC).timestamp()

    await _restart(app)

    rec = st.reconciler
    assert rec is not None
    assert rec is not old
    assert len(seen) == 1
    assert seen[0].get("heartbeat_repo") is hb
    assert rec.heartbeat_repo is hb
    spawned = hb.spawned_at("reconciler")
    assert spawned is not None
    assert spawned >= t0
    beat = await _reconciler_beat_after(hb, t0)
    assert beat is not None, "the rebuilt reconciler never beat its heartbeat"
    assert beat["spawned"] is True
    assert beat["safety"] is True
    assert beat["interval"] >= 120


# ═════════════ 5. scheduler_runner — a report shipped without a section ═════════════

_ET = ZoneInfo("America/New_York")
# A Wednesday well past the 16:05 ET daily cutoff.
_NOW_ET = datetime(2026, 7, 15, 17, 0, tzinfo=_ET)


class _ReportSettings:
    daily_report_cron_hour = 16
    daily_report_cron_minute = 5
    reports_output_dir = ""
    baseline_capital_tiers = (5_000.0, 50_000.0)
    baseline_starting_equity_per_strategy = 10_000.0
    email_reports_to = ""
    smtp_host = "smtp.gmail.com"
    smtp_port = 587


def _daily_deps(db, audit):
    from app.db.repos.engine_state_repo import EngineStateRepo
    from app.db.repos.trades_repo import TradesRepo
    from app.modules.market_data.anthropic_client import AnthropicClient
    from app.modules.reports.scheduler_runner import ReportTickDeps

    return ReportTickDeps(
        db=db,
        trades_repo=TradesRepo(db),
        engine_state_repo=EngineStateRepo(db),
        settings=_ReportSettings(),
        audit_logger=audit,
        anthropic=AnthropicClient(api_key=None),
        baseline_runner=None,
    )


@pytest.mark.asyncio
async def test_a_failed_deep_section_is_audited_and_the_report_still_ships(
    db, tmp_path: Path, monkeypatch,
):
    """review 19 — a daily report whose deep sections raised still ships,
    and the failure is audited as REPORT_SECTION_FAILED (pre-fix: only a log
    line and the heartbeat error; the audit trail showed a clean
    REPORT_FILE_WRITTEN)."""
    from app.modules.reports import deep_sections
    from app.modules.reports.scheduler_runner import run_report_tick

    async def _boom(**_kw):
        raise RuntimeError("deep boom")

    monkeypatch.setattr(deep_sections, "build_deep_sections", _boom)
    audit = _Audit()
    deps = _daily_deps(db, audit)

    result = await run_report_tick(deps, now_et=_NOW_ET, output_root=tmp_path)

    assert audit.payloads("REPORT_SECTION_FAILED") == [{
        "cadence": "daily", "period_label": "2026-07-15",
        "section": "deep_sections", "error": "deep boom",
    }]
    assert [c for c, _, _ in result.written] == ["daily"]
    assert (tmp_path / "daily" / "daily_2026-07-15.html").is_file()
    assert "REPORT_FILE_WRITTEN" in audit.actions()
    assert "REPORT_GENERATION_FAILED" not in audit.actions()
    assert result.errors == [("daily", "2026-07-15", "deep_sections: deep boom")]
    assert await deps.engine_state_repo.get("report_last_sent") == {"daily": "2026-07-15"}


class _PeriodTrades:
    """The real-account trades repo for a periodic report whose range read
    fails."""

    async def list_closed_between(self, *, start, end):
        raise RuntimeError("database is locked")

    async def list_open(self, **_kw):
        return []


class _BaselineTrades:
    async def list_closed_between(self, *, start, end):
        return []


def _weekly_due(monkeypatch):
    from app.modules.baseline import weekly_report
    from app.modules.reports import report_scheduler
    from app.modules.reports.report_scheduler import DueReport

    due = DueReport(
        cadence="weekly", period_label="2026-W28",
        ref_date=date(2026, 7, 10), period_kind="WEEKLY",
    )
    monkeypatch.setattr(report_scheduler, "due_reports", lambda *a, **k: [due])

    async def _envelope(**_kw):
        return SimpleNamespace(
            payload={
                "period_label": "2026-W28",
                "period_start": "2026-07-06",
                "period_end": "2026-07-12",
                "aggregate": {
                    "diversified_book_pnl_at_50k_total": -4.10,
                    "n_strategies_positive": 0,
                    "n_strategies_total": 1,
                },
                "strategies": [
                    {"strategy_id": "SMALL_CAP_RUNNER", "n_trades": 2,
                     "win_rate": 0.5, "realized_pnl_sleeve": -4.10,
                     "sharpe_observed": -0.179, "max_drawdown_pct": 0.001},
                ],
            },
            narrative_md=None,
        )

    monkeypatch.setattr(weekly_report, "generate_baseline_report", _envelope)


def _weekly_deps(audit):
    from app.modules.reports.scheduler_runner import ReportTickDeps

    return ReportTickDeps(
        db=None,
        trades_repo=_PeriodTrades(),
        engine_state_repo=_ES(),
        settings=_ReportSettings(),
        audit_logger=audit,
        anthropic=None,
        baseline_runner=SimpleNamespace(book_repo=None, trade_repo=_BaselineTrades()),
    )


@pytest.mark.asyncio
async def test_a_failed_account_section_is_audited_and_the_report_still_ships(
    tmp_path: Path, monkeypatch,
):
    """review 19 — a weekly report whose real-account section could not be
    built still ships (with its in-file notice), and the failure is audited as
    REPORT_SECTION_FAILED (pre-fix: the audit trail showed only a clean
    REPORT_FILE_WRITTEN for a report missing the account it leads with)."""
    from app.modules.reports.scheduler_runner import run_report_tick

    _weekly_due(monkeypatch)
    audit = _Audit()
    deps = _weekly_deps(audit)

    result = await run_report_tick(deps, now_et=_NOW_ET, output_root=tmp_path)

    assert audit.payloads("REPORT_SECTION_FAILED") == [{
        "cadence": "weekly", "period_label": "2026-W28",
        "section": "account_section", "error": "database is locked",
    }]
    assert [(c, lb) for c, lb, _ in result.written] == [("weekly", "2026-W28")]
    out = Path(result.written[0][2])
    assert out.is_file()
    assert "real-account section could not be built" in out.read_text(encoding="utf-8")
    assert "REPORT_FILE_WRITTEN" in audit.actions()
    assert "REPORT_GENERATION_FAILED" not in audit.actions()
    assert result.errors == [
        ("weekly", "2026-W28", "account_section: database is locked"),
    ]
    assert deps.engine_state_repo.store.get("report_last_sent") == {"weekly": "2026-W28"}


@pytest.mark.asyncio
async def test_a_section_audit_that_fails_does_not_sink_the_report(
    tmp_path: Path, monkeypatch,
):
    """review 19 — CONTROL (passes on the pre-round-19 code, which never
    recorded a section failure). Pins that the new audit is best-effort: an
    audit store that refuses REPORT_SECTION_FAILED does not stop the report
    from being written and recorded."""
    from app.modules.reports.scheduler_runner import run_report_tick

    _weekly_due(monkeypatch)
    audit = _Audit(fail_on={"REPORT_SECTION_FAILED"})
    deps = _weekly_deps(audit)

    result = await run_report_tick(deps, now_et=_NOW_ET, output_root=tmp_path)

    assert [(c, lb) for c, lb, _ in result.written] == [("weekly", "2026-W28")]
    assert Path(result.written[0][2]).is_file()
    assert audit.actions().count("REPORT_FILE_WRITTEN") == 1
    assert "REPORT_GENERATION_FAILED" not in audit.actions()


# ═════ 6. one failure no longer aborts a pass; loops keep their read errors ═════


def _cv_verdict(verdict: str, strategy_id: str, param: str, cur: float, prop: float):
    from app.modules.strategies.backtest_validator import BacktestVerdict

    return BacktestVerdict(
        verdict=verdict, strategy_id=strategy_id, param=param,
        current_value=cur, proposed_value=prop,
        sharpe_current=0.5, sharpe_proposed=0.4,
        calmar_current=None, calmar_proposed=None,
        max_dd_current_pct=None, max_dd_proposed_pct=None,
        n_trades_current=35, n_trades_proposed=35, window_days=60,
        reasons=("fixture",), ts="2026-09-21T15:00:00+00:00",
    )


class _CvValidator:
    """validate() raises for the specs in ``raise_for``; otherwise answers the
    verdict ``verdicts`` names for the spec."""

    def __init__(self, raise_for: set, verdicts: dict) -> None:
        self.raise_for = raise_for
        self.verdicts = verdicts
        self.calls: list[tuple[str, str]] = []

    async def validate(self, *, strategy_id, param, current_value, proposed_value,
                       window_days=60):
        self.calls.append((strategy_id, param))
        if (strategy_id, param) in self.raise_for:
            raise RuntimeError("bars unavailable")
        return _cv_verdict(self.verdicts[(strategy_id, param)], strategy_id, param,
                           current_value, proposed_value)


@pytest.mark.asyncio
async def test_walk_forward_cv_counts_a_raising_validation_and_checks_the_rest():
    """review 19 — a spec whose validation raises is recorded in
    CvSummary.errors (its override left as it is) and every later spec is
    still checked: the failing one reverts, the passing one is kept (pre-fix:
    the first raising validate() aborted the whole weekly pass, so no later
    tuned param was ever re-validated)."""
    from app.modules.strategies.backtest_validator import VERDICT_FAIL, VERDICT_PASS
    from app.modules.strategies.walk_forward_cv import WalkForwardCv

    es = _ES({
        "strategy_MOMENTUM_V2_tuned_params": {"min_score": 1.9, "max_spread_bps": 7.0},
        "strategy_CALENDAR_SEASONALITY_tuned_params": {"atr_stop_mult": 2.5},
    })
    audit = _Audit()
    validator = _CvValidator(
        raise_for={("MOMENTUM_V2", "min_score")},
        verdicts={
            ("MOMENTUM_V2", "max_spread_bps"): VERDICT_FAIL,
            ("CALENDAR_SEASONALITY", "atr_stop_mult"): VERDICT_PASS,
        },
    )
    cv = WalkForwardCv(validator=validator, engine_state_repo=es,
                       audit_logger=audit, mode="LIVE")

    summary = await cv.run_once()

    assert validator.calls == [
        ("MOMENTUM_V2", "min_score"),
        ("MOMENTUM_V2", "max_spread_bps"),
        ("CALENDAR_SEASONALITY", "atr_stop_mult"),
    ]
    assert summary.errors == ["MOMENTUM_V2.min_score: RuntimeError"]
    assert (summary.n_reverted, summary.n_kept) == (1, 1)
    assert [(c.strategy_id, c.param, c.reverted) for c in summary.checks] == [
        ("MOMENTUM_V2", "max_spread_bps", True),
        ("CALENDAR_SEASONALITY", "atr_stop_mult", False),
    ]
    mv2 = es.store["strategy_MOMENTUM_V2_tuned_params"]
    assert mv2["min_score"] == 1.9  # nothing verified either way: left as is
    assert "min_score_prior" not in mv2
    assert (mv2["max_spread_bps"], mv2["max_spread_bps_prior"]) == (10.0, 7.0)
    assert es.store["strategy_CALENDAR_SEASONALITY_tuned_params"] == {"atr_stop_mult": 2.5}
    assert [p.get("param") for p in audit.payloads("WALK_FORWARD_REVERTED")] == [
        "max_spread_bps",
    ]


class _ForkRepo:
    """In-memory counterfactual fork repo; ``collapse`` raises for
    ``fail_ids``."""

    def __init__(self, forks: list[SimpleNamespace], fail_ids: set[int]) -> None:
        self.forks = {f.id: f for f in forks}
        self.fail_ids = set(fail_ids)
        self.collapsed: list[int] = []

    async def list_active(self):
        return [f for f in self.forks.values() if f.ts_collapsed is None]

    async def collapse(self, fid, **kw):
        if fid in self.fail_ids:
            raise RuntimeError("database is locked")
        self.collapsed.append(fid)
        self.forks[fid].ts_collapsed = kw["ts_collapsed"]
        self.forks[fid].operator_decision = kw["operator_decision"]
        return True

    async def get(self, fid):
        return self.forks.get(fid)


def _fork(fid: int) -> SimpleNamespace:
    return SimpleNamespace(
        id=fid, strategy_id="X", proposal_kind="STRATEGY_DISABLE",
        proposed_change={}, ts_started=datetime(2026, 9, 1, 14, 0),
        ts_collapsed=None, operator_decision=None,
    )


@pytest.mark.asyncio
async def test_counterfactual_collapse_isolates_a_raising_fork():
    """review 19 — one fork whose collapse raises does not stop the others:
    they collapse, are audited and returned, and the failure lands in
    ``last_errors``; the next pass starts with a clean list (pre-fix: the
    raise aborted the pass every hour, so no fork after it ever collapsed)."""
    from app.modules.learning.counterfactual_fork import CounterfactualForkRunner

    repo = _ForkRepo([_fork(1), _fork(2), _fork(3)], fail_ids={2})
    audit = _Audit()
    runner = CounterfactualForkRunner(repo=repo, trades_repo=None,
                                      audit_logger=audit, ttl_days=7)
    now = datetime(2026, 9, 21, 15, 0, tzinfo=UTC)

    collapsed = await runner.collapse_due(now=now)

    assert [r.id for r in collapsed] == [1, 3]
    assert repo.collapsed == [1, 3]
    assert runner.last_errors == ["fork 2: RuntimeError: database is locked"]
    assert [p["fork_id"] for p in audit.payloads("COUNTERFACTUAL_FORK_COLLAPSED")] == [1, 3]

    repo.fail_ids.clear()
    again = await runner.collapse_due(now=now)
    assert [r.id for r in again] == [2]
    assert runner.last_errors == []


class _EquityRepo:
    def __init__(self, rows: list[Any] | None = None, fail: bool = False) -> None:
        self.rows = list(rows or [])
        self.fail = fail

    async def list_recent(self, *, limit: int = 100, mode: str | None = None):
        if self.fail:
            raise RuntimeError("equity db locked")
        return list(self.rows)


def _throttle(equity_repo):
    from app.modules.risk.drawdown_throttle import DrawdownThrottle

    return DrawdownThrottle(
        equity_repo=equity_repo, engine_state_repo=_ES(), orchestrator=None,
        starting_equity=0.0, min_history_rows=2, min_peak_fraction=0.0,
    )


@pytest.mark.asyncio
async def test_drawdown_throttle_run_once_keeps_its_equity_read_error_and_newest_row():
    """review 19 — CONTROL (``last_equity_error`` / ``last_newest_row_ts`` are
    new in round 19 and nothing before it read them; on the pre-round-19 code
    this fails only on the missing names). A failed equity read is kept for
    the loop's heartbeat; the next clean read clears it and records the
    newest row's stamp, a naive stamp read as UTC."""
    eq = _EquityRepo(fail=True)
    t = _throttle(eq)

    d1 = await t.run_once()
    assert d1.kind == "NO_DATA"
    assert t.last_equity_error == "equity db locked"
    assert t.last_newest_row_ts is None

    eq.fail = False
    eq.rows = [
        SimpleNamespace(combined_pnl=100.0, ts=datetime(2026, 9, 21, 14, 0)),
        SimpleNamespace(combined_pnl=101.0, ts=datetime(2026, 9, 21, 14, 5)),
        SimpleNamespace(combined_pnl=99.0, ts=None),
    ]
    await t.run_once()
    assert t.last_equity_error is None
    assert t.last_newest_row_ts == datetime(2026, 9, 21, 14, 5, tzinfo=UTC)

    # An aware stamp is compared as it is; no rows -> no stamp.
    eq.rows = [
        SimpleNamespace(combined_pnl=100.0, ts=datetime(2026, 9, 21, 14, 0)),
        SimpleNamespace(combined_pnl=100.0,
                        ts=datetime(2026, 9, 21, 10, 30, tzinfo=ZoneInfo("America/New_York"))),
    ]
    await t.run_once()
    assert t.last_newest_row_ts == datetime(2026, 9, 21, 14, 30, tzinfo=UTC)
    eq.rows = []
    await t.run_once()
    assert (t.last_equity_error, t.last_newest_row_ts) == (None, None)


@pytest.mark.asyncio
async def test_override_expiry_keeps_its_read_error_until_a_clean_read():
    """review 19 — CONTROL (``state.override_expiry_last_error`` is new in
    round 19 and nothing before it read it; on the pre-round-19 code this fails
    only on that name). In LIVE an unreadable overrides record is kept for the
    loop's heartbeat (never raised); the next clean read clears it."""
    from app.modules.strategies.live_enable import (
        LIVE_OVERRIDES_KEY,
        enforce_live_override_expiry,
    )

    es = _ES({LIVE_OVERRIDES_KEY: {}})
    es.fail = True
    st = SimpleNamespace(
        settings=SimpleNamespace(mode="LIVE"), engine_state_repo=es,
        orchestrator=SimpleNamespace(slots={}),
    )

    assert await enforce_live_override_expiry(st) == {}
    assert st.override_expiry_last_error == "overrides record unreadable: RuntimeError"

    es.fail = False
    assert await enforce_live_override_expiry(st) == {}
    assert st.override_expiry_last_error is None


@pytest.mark.asyncio
async def test_override_expiry_outside_live_leaves_the_error_alone():
    """review 19 — CONTROL (passes on the pre-round-19 code too). Outside LIVE
    the enforcement returns before any read and touches nothing."""
    from app.modules.strategies.live_enable import enforce_live_override_expiry

    es = _ES()
    es.fail = True
    st = SimpleNamespace(settings=SimpleNamespace(mode="PAPER"),
                         engine_state_repo=es,
                         orchestrator=SimpleNamespace(slots={}))
    assert await enforce_live_override_expiry(st) == {}
    assert not hasattr(st, "override_expiry_last_error")
