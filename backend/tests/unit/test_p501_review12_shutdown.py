"""P.101 review 12 — shutdown stops every generation a soft_restart tore
down; behavioural tests of the lifespan shutdown block and of soft_restart's
record of the generations it retires.

They replace review 10's source-text pins (substring asserts) with runs of
the real code:

1. The lifespan shutdown block is cut out of app/lifespan.py between the
   markers `_LS_START` and `_LS_END`, wrapped in
   `async def (app, orchestrator, reconciler, market_data, finnhub, log)`
   and run against recording fakes. Per component it stops the running
   object, then every retired generation newest first, then the boot
   object, each once, and a failing stop() does not skip the rest. The
   Finnhub clients (the one the lifespan built, and a different one on
   app.state) are closed after every stop, each once.
2. soft_restart's record of what it tears down: the loop between
   `_SR_START` and `_SR_END` in app/api/settings.py run on its own, and the
   real `_soft_restart_inner` run to the end of its teardown (a settings
   object whose `mode` raises `_Halt`, a BaseException, ends it before the
   rebuild) followed by the shutdown block.
3. Real Reconciler instances sharing an in-memory engine_state repo: the
   middle generation's unsaved close id is saved at shutdown, and (R11-LS-1)
   the running reconciler is stopped before the boot flush can interleave
   with its pass.

Extraction markers: each start marker must match exactly one line and the
end marker must follow it; otherwise `_extract` fails naming the marker.
Move the marker with the block; never loosen it.

Controls (labelled in their docstrings) pass on the pre-round-12 code too,
or fail there only because the block they cut out did not exist yet.

P.101 review 13 — soft_restart now records only retired RECONCILERS, the
last five (a second stop of an orchestrator or market data does no useful
work and only held memory); the lifespan shutdown loop is unchanged and
still handles a component with no retired list. The retire-loop tests and
the real-teardown tests of section 2 are updated for it (the `_SR_START`
marker moved with the loop); they fail on the round-12 code.
"""

from __future__ import annotations

import ast
import asyncio
import importlib
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest
from app.modules.executor.reconciler import Reconciler
from starlette.datastructures import State

_NAMES = ("orchestrator", "reconciler", "market_data")

# ── extraction markers ──────────────────────────────────────────────────
# app/lifespan.py — the shutdown stops and the Finnhub close.
_LS_START = "        for _name, _boot in ("
_LS_END = "        # Persist adaptive state on the way out"
# app/api/settings.py (_soft_restart_inner) — the record of retired objects
# (P.101 review 13: reconcilers only).
_SR_START = '    for _n in ("reconciler",):'
# P.101 review 13 — the components soft_restart no longer records as retired.
_NOT_RETIRED = ("orchestrator", "market_data")
_SR_END = "    # Stop existing components (idempotent)."

_LIQ_KEY = "reconciler_liquidation_order_ids"


def _extract(module_name: str, start: str, end: str) -> str:
    """The dedented source from the line starting with `start` up to (not
    including) the next line starting with `end`, read from the module's
    own file."""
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
    ast.parse(block)  # a marker that cuts a statement in half fails here
    return block


def _compile(module_name: str, block: str, signature: str, fn_name: str):
    mod = importlib.import_module(module_name)
    src = signature + "\n" + textwrap.indent(block, "    ")
    ns = dict(vars(mod))
    exec(compile(src, f"<{module_name} extract>", "exec"), ns)  # noqa: S102
    return ns[fn_name]


def _shutdown_fn():
    block = _extract("app.lifespan", _LS_START, _LS_END)
    return _compile(
        "app.lifespan",
        block,
        "async def _r12_shutdown(app, orchestrator, reconciler, market_data, "
        "finnhub, log):",
        "_r12_shutdown",
    )


def _retire_fn():
    block = _extract("app.api.settings", _SR_START, _SR_END)
    body = ast.parse(block).body
    assert len(body) == 1, "the soft_restart markers no longer hold one statement"
    assert isinstance(body[0], ast.For), (
        "the block between the soft_restart markers is no longer a for-loop"
    )
    return _compile("app.api.settings", block, "def _r12_retire(state):", "_r12_retire")


# ── fakes ───────────────────────────────────────────────────────────────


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

    def named(self, event):
        return [e for e in self.events if e[1] == event]


class _Part:
    """An orchestrator / reconciler / market_data: records each stop()."""

    def __init__(self, label, calls, exc=None):
        self.label = label
        self.calls = calls
        self.exc = exc

    async def stop(self):
        self.calls.append(("stop", self.label))
        if self.exc is not None:
            raise self.exc

    def __repr__(self):
        return f"<{self.label}>"


class _Finnhub:
    def __init__(self, label, calls, exc=None):
        self.label = label
        self.calls = calls
        self.exc = exc

    async def aclose(self):
        self.calls.append(("aclose", self.label))
        if self.exc is not None:
            raise self.exc


def _gen(tag, calls, **exc):
    """One generation of the three components, labelled '<name>.<tag>'."""
    return {n: _Part(f"{n}.{tag}", calls, exc.get(n)) for n in _NAMES}


def _app(**values):
    st = State()
    for k, v in values.items():
        setattr(st, k, v)
    return SimpleNamespace(state=st)


def _expected_stops(*tags):
    return [("stop", f"{n}.{t}") for n in _NAMES for t in tags]


async def _run_shutdown(app, boot, finnhub=None, log=None):
    log = log if log is not None else _Log()
    b = boot or {}
    await _shutdown_fn()(
        app,
        b.get("orchestrator"),
        b.get("reconciler"),
        b.get("market_data"),
        finnhub,
        log,
    )
    return log


# ── (1) the lifespan shutdown block ─────────────────────────────────────


@pytest.mark.asyncio
async def test_shutdown_stops_running_then_retired_newest_first_then_boot():
    """review 12 — three mode switches (boot -> g1 -> g2 -> run): per
    component, the running object, then g2, then g1, then boot, each once,
    component by component; the Finnhub client is closed last. The
    pre-round-12 block stopped only the running and boot objects, so the
    middle generations' last close-id save never got its retry."""
    calls: list = []
    boot, g1, g2, run = (_gen(t, calls) for t in ("boot", "g1", "g2", "run"))
    fh = _Finnhub("finnhub", calls)
    values = {"finnhub": fh}
    for n in _NAMES:
        values[n] = run[n]
        # As soft_restart records them: oldest first, the boot object first.
        values[f"_retired_{n}"] = [boot[n], g1[n], g2[n]]
    log = await _run_shutdown(_app(**values), boot, fh)
    assert calls == [*_expected_stops("run", "g2", "g1", "boot"), ("aclose", "finnhub")]
    assert log.events == []


@pytest.mark.asyncio
async def test_an_object_both_running_and_retired_is_stopped_once():
    """review 12 — a soft_restart interrupted after it recorded the running
    generation but before replacing it leaves that object running AND in
    the retired list (the boot object is in it too). Each is stopped once,
    and the middle generation g1 still gets its stop (it did not before)."""
    calls: list = []
    boot, g1, run = (_gen(t, calls) for t in ("boot", "g1", "run"))
    values = {}
    for n in _NAMES:
        values[n] = run[n]
        values[f"_retired_{n}"] = [boot[n], g1[n], run[n]]
    await _run_shutdown(_app(**values), boot)
    assert calls == _expected_stops("run", "g1", "boot")


@pytest.mark.asyncio
async def test_after_an_aborted_rebuild_shutdown_still_stops_the_retired_generation():
    """review 12 — a mode switch that aborted after its teardown (e.g. no
    credentials) leaves app.state's components None. The generation it tore
    down is stopped again at shutdown (its close-id save retried), then the
    boot object; before round 12 only the boot object was."""
    calls: list = []
    boot, g1 = _gen("boot", calls), _gen("g1", calls)
    values = {}
    for n in _NAMES:
        values[n] = None
        values[f"_retired_{n}"] = [boot[n], g1[n]]
    await _run_shutdown(_app(**values), boot)
    assert calls == _expected_stops("g1", "boot")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "shape",
    ["never_switched", "switch_interrupted_on_boot", "state_absent"],
)
async def test_control_the_boot_object_is_stopped_once(shape):
    """review 12 control (passes before round 12 too) — with no completed
    switch the boot object is stopped once: when it is still running, when
    an interrupted switch recorded it as retired while it kept running, and
    when app.state does not carry the component at all."""
    calls: list = []
    boot = _gen("boot", calls)
    values = {}
    for n in _NAMES:
        if shape == "never_switched":
            values[n] = boot[n]
        elif shape == "switch_interrupted_on_boot":
            values[n] = boot[n]
            values[f"_retired_{n}"] = [boot[n]]
    await _run_shutdown(_app(**values), boot)
    assert calls == _expected_stops("boot")


@pytest.mark.asyncio
async def test_a_failing_stop_does_not_skip_the_retired_generations():
    """review 12 — the running orchestrator's stop() and g1's both raise:
    g1 and the boot object are still stopped, the other components too,
    each failure is logged under the component's name, and the Finnhub
    client is still closed. Before round 12, g1 was never stopped."""
    calls: list = []
    boot = _gen("boot", calls)
    g1 = _gen("g1", calls, orchestrator=RuntimeError("g1 stop failed"))
    run = _gen("run", calls, orchestrator=RuntimeError("run stop failed"))
    fh = _Finnhub("finnhub", calls)
    values = {"finnhub": fh}
    for n in _NAMES:
        values[n] = run[n]
        values[f"_retired_{n}"] = [boot[n], g1[n]]
    log = await _run_shutdown(_app(**values), boot, fh)
    assert calls == [*_expected_stops("run", "g1", "boot"), ("aclose", "finnhub")]
    errs = log.named("shutdown.orchestrator_err")
    assert [e[2]["err"] for e in errs] == ["run stop failed", "g1 stop failed"]
    assert all(e[0] == "warning" for e in errs)


@pytest.mark.asyncio
async def test_control_a_failing_running_stop_still_stops_the_boot_object():
    """review 12 control (passes before round 12 too) — no retired list: a
    raising running stop() does not keep the boot object from stopping."""
    calls: list = []
    boot = _gen("boot", calls)
    run = _gen("run", calls, reconciler=RuntimeError("boom"))
    fh = _Finnhub("finnhub", calls)
    values = {"finnhub": fh}
    for n in _NAMES:
        values[n] = run[n]
    log = await _run_shutdown(_app(**values), boot, fh)
    assert calls == [*_expected_stops("run", "boot"), ("aclose", "finnhub")]
    assert [e[1] for e in log.events] == ["shutdown.reconciler_err"]


@pytest.mark.asyncio
async def test_finnhub_closes_the_lifespan_client_and_a_replaced_state_client_after_every_stop():
    """review 12 — app.state.finnhub was replaced by a different client:
    both it and the client the lifespan built are closed, each exactly
    once, after every component stop. Before round 12 the lifespan's own
    client was left open."""
    calls: list = []
    boot, g1, run = (_gen(t, calls) for t in ("boot", "g1", "run"))
    built = _Finnhub("fh.built", calls)
    replaced = _Finnhub("fh.state", calls)
    values = {"finnhub": replaced}
    for n in _NAMES:
        values[n] = run[n]
        values[f"_retired_{n}"] = [boot[n], g1[n]]
    await _run_shutdown(_app(**values), boot, built)
    closes = [c for c in calls if c[0] == "aclose"]
    assert sorted(closes) == [("aclose", "fh.built"), ("aclose", "fh.state")]
    last_stop = max(i for i, c in enumerate(calls) if c[0] == "stop")
    first_close = min(i for i, c in enumerate(calls) if c[0] == "aclose")
    assert first_close > last_stop
    assert calls[: last_stop + 1] == _expected_stops("run", "g1", "boot")


@pytest.mark.asyncio
async def test_finnhub_lifespan_client_is_closed_when_app_state_has_none():
    """review 12 — app.state.finnhub is None (or gone): the client the
    lifespan built is still closed, once. Before round 12 nothing was."""
    for values in ({"finnhub": None}, {}):
        calls: list = []
        built = _Finnhub("fh.built", calls)
        await _run_shutdown(_app(**values), None, built)
        assert calls == [("aclose", "fh.built")]


@pytest.mark.asyncio
async def test_finnhub_state_object_without_aclose_is_skipped_quietly():
    """review 12 — an app.state.finnhub with no aclose() is skipped (no
    false shutdown.finnhub_err) and the lifespan's client is closed. Before
    round 12 the AttributeError was logged as a close failure and the
    lifespan's client was left open."""
    calls: list = []
    built = _Finnhub("fh.built", calls)
    log = await _run_shutdown(_app(finnhub=SimpleNamespace(name="stub")), None, built)
    assert calls == [("aclose", "fh.built")]
    assert log.named("shutdown.finnhub_err") == []


@pytest.mark.asyncio
async def test_finnhub_close_error_does_not_skip_the_other_client():
    """review 12 — the replaced app.state client's aclose() raises: the
    error is logged and the lifespan's client is still closed once."""
    calls: list = []
    built = _Finnhub("fh.built", calls)
    replaced = _Finnhub("fh.state", calls, exc=RuntimeError("close failed"))
    log = await _run_shutdown(_app(finnhub=replaced), None, built)
    assert sorted(calls) == [("aclose", "fh.built"), ("aclose", "fh.state")]
    errs = log.named("shutdown.finnhub_err")
    assert [e[2]["err"] for e in errs] == ["close failed"]


@pytest.mark.asyncio
async def test_control_a_shared_finnhub_client_is_closed_once():
    """review 12 control (passes before round 12 too) — app.state.finnhub
    is the lifespan's own client: closed once, not twice."""
    calls: list = []
    built = _Finnhub("fh.built", calls)
    log = await _run_shutdown(_app(finnhub=built), None, built)
    assert calls == [("aclose", "fh.built")]
    assert log.events == []


# ── (2) soft_restart's record of what it tears down ─────────────────────


def test_retire_loop_records_only_the_torn_down_reconciler():
    """review 12 (the loop is new in round 12). P.101 review 13 — updated,
    no longer a control: only the reconciler is appended to
    `_retired_reconciler`; a torn-down orchestrator or market data creates
    no `_retired_<name>` list (round 12 recorded both), and a None
    reconciler creates none either."""
    retire = _retire_fn()
    orch, rec, md = object(), object(), object()
    state = State()
    state.orchestrator = orch
    state.reconciler = rec
    state.market_data = md
    retire(state)
    assert state._retired_reconciler == [rec]
    assert state._retired_reconciler[0] is rec
    for n in _NOT_RETIRED:
        assert not hasattr(state, f"_retired_{n}")

    state2 = State()
    state2.orchestrator = orch
    state2.reconciler = None
    retire(state2)
    assert not hasattr(state2, "_retired_reconciler")
    assert not hasattr(state2, "_retired_orchestrator")


def test_retire_loop_never_duplicates_and_compares_by_identity():
    """review 12 (new loop) — a retried switch on the same objects records
    them once; two distinct objects that compare equal are both recorded
    (identity, not ==). P.101 review 13 — updated to the reconciler, the
    one component still recorded; the orchestrator is not recorded at all
    (round 12 recorded it)."""

    class _EqualToAll:
        def __eq__(self, other):
            return True

        __hash__ = object.__hash__

    retire = _retire_fn()
    a, b = _EqualToAll(), _EqualToAll()
    state = State()
    state.reconciler = a
    state.orchestrator = object()
    retire(state)
    retire(state)
    assert len(state._retired_reconciler) == 1
    assert state._retired_reconciler[0] is a
    state.reconciler = b
    retire(state)
    retire(state)
    got = state._retired_reconciler
    assert len(got) == 2
    assert got[0] is a
    assert got[1] is b
    assert not hasattr(state, "_retired_orchestrator")


def test_retire_loop_keeps_the_newest_five_reconcilers():
    """P.101 review 13 — updated from review 12's
    `test_control_retire_loop_keeps_the_newest_three` (the cap was three):
    seven switches keep the FIVE newest torn-down reconcilers, oldest
    first, in the same list object; five switches keep all five."""
    retire = _retire_fn()
    objs = [object() for _ in range(7)]
    state = State()
    state.reconciler = objs[0]
    retire(state)
    lst = state._retired_reconciler
    for i, o in enumerate(objs[1:], start=2):
        state.reconciler = o
        retire(state)
        if i == 5:
            assert len(lst) == 5
            assert all(x is y for x, y in zip(lst, objs[:5], strict=True))
    assert state._retired_reconciler is lst
    assert len(lst) == 5
    assert all(x is y for x, y in zip(lst, objs[2:], strict=True))


def test_retire_loop_replaces_a_reconciler_record_that_is_not_a_list():
    """review 12 (new loop) — a `_retired_<name>` that is not a list is
    replaced by a list holding the torn-down object. P.101 review 13 —
    updated to the reconciler (the one component still recorded); a junk
    `_retired_orchestrator` is now left alone (round 12 replaced it)."""
    retire = _retire_fn()
    rec = object()
    state = State()
    state.reconciler = rec
    state.orchestrator = object()
    state._retired_reconciler = ("junk",)
    state._retired_orchestrator = ("junk",)
    retire(state)
    assert state._retired_reconciler == [rec]
    assert state._retired_reconciler[0] is rec
    assert state._retired_orchestrator == ("junk",)


class _Halt(BaseException):
    """Raised by `_HaltingSettings.mode`. `_soft_restart_inner` first reads
    the mode right after its teardown (for the prior-kill capture), so this
    ends the call before the rebuild. A BaseException: none of the
    function's `suppress(Exception)` guards swallow it."""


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


def _install(state, gen):
    for n in _NAMES:
        setattr(state, n, gen[n])


def _stops_by_name(orchestrator, reconciler, market_data):
    """Expected shutdown stops, component by component, with each
    component's own generation tags in order (P.101 review 13: only the
    reconciler has retired generations)."""
    tags = {
        "orchestrator": orchestrator, "reconciler": reconciler,
        "market_data": market_data,
    }
    return [("stop", f"{n}.{t}") for n in _NAMES for t in tags[n]]


def _assert_only_reconcilers_retired(state, gens, labels):
    """soft_restart recorded exactly `labels` as retired reconcilers (by
    identity, oldest first) and no orchestrator or market data."""
    assert [r.label for r in state._retired_reconciler] == [
        f"reconciler.{t}" for t in labels
    ]
    for got, t in zip(state._retired_reconciler, labels, strict=True):
        assert got is gens[t]["reconciler"]
    for n in _NOT_RETIRED:
        assert not hasattr(state, f"_retired_{n}")


@pytest.mark.asyncio
async def test_two_mode_switches_then_shutdown_stops_the_middle_generation_again(monkeypatch):
    """review 12 — two real soft_restart teardowns (g0 -> g1 -> g2), then
    the real shutdown block: g2, then g1 (its last save retried), then g0.
    Before round 12 g1 was stopped only at its switch.

    P.101 review 13 — updated: only the reconcilers are recorded as
    retired, so only the middle RECONCILER g1 is stopped again (g2, g1,
    g0); the orchestrator and market data stop the running g2 and the boot
    g0 only (round 12 stopped their g1 again as well)."""
    calls: list = []
    g0, g1, g2 = (_gen(t, calls) for t in ("g0", "g1", "g2"))
    state = State()
    _install(state, g0)
    await _switch_mode(state, monkeypatch)
    _install(state, g1)
    await _switch_mode(state, monkeypatch)
    _install(state, g2)
    # The teardowns ran (each switch stopped the generation it replaced).
    assert calls == [("stop", f"{n}.g0") for n in _NAMES] + [
        ("stop", f"{n}.g1") for n in _NAMES
    ]
    _assert_only_reconcilers_retired(state, {"g0": g0, "g1": g1}, ["g0", "g1"])
    calls.clear()
    await _run_shutdown(SimpleNamespace(state=state), g0)
    assert calls == _stops_by_name(
        orchestrator=("g2", "g0"),
        reconciler=("g2", "g1", "g0"),
        market_data=("g2", "g0"),
    )


@pytest.mark.asyncio
async def test_seven_mode_switches_retry_only_the_five_newest_retired_reconcilers(monkeypatch):
    """P.101 review 13 — updated from review 12's
    `test_five_mode_switches_retry_only_the_three_newest_retired_generations`
    (a three-entry cap on all three components). Seven switches (g0 .. g7):
    shutdown stops the running reconciler g7, the FIVE newest retired
    reconcilers g6 .. g2 newest first, then the boot g0 (g1 fell off the
    cap); the orchestrator and market data stop g7 and g0 only."""
    calls: list = []
    gens = [_gen(f"g{i}", calls) for i in range(8)]
    state = State()
    _install(state, gens[0])
    for g in gens[1:]:
        await _switch_mode(state, monkeypatch)
        _install(state, g)
    _assert_only_reconcilers_retired(
        state, {f"g{i}": g for i, g in enumerate(gens)}, [f"g{i}" for i in range(2, 7)],
    )
    calls.clear()
    await _run_shutdown(SimpleNamespace(state=state), gens[0])
    assert calls == _stops_by_name(
        orchestrator=("g7", "g0"),
        reconciler=("g7", "g6", "g5", "g4", "g3", "g2", "g0"),
        market_data=("g7", "g0"),
    )


@pytest.mark.asyncio
async def test_a_repeatedly_interrupted_switch_does_not_crowd_out_older_generations(monkeypatch):
    """review 12 — g0 -> g1 -> g2, then switches interrupted after their
    teardown (g2 stays on app.state), then g3. g2 is recorded once, so g1
    is still retried at shutdown. Before round 12 neither g2 nor g1 was
    stopped at shutdown.

    P.101 review 13 — updated: the cap is five and only reconcilers are
    recorded, so FIVE interrupted switches (had g2 been recorded five times
    the cap would have dropped g1; three no longer would). Retired
    reconcilers are [g0, g1, g2]; shutdown stops reconcilers g3, g2, g1, g0
    and the orchestrator and market data g3 and g0 only."""
    calls: list = []
    g0, g1, g2, g3 = (_gen(t, calls) for t in ("g0", "g1", "g2", "g3"))
    state = State()
    _install(state, g0)
    await _switch_mode(state, monkeypatch)
    _install(state, g1)
    await _switch_mode(state, monkeypatch)
    _install(state, g2)
    for _ in range(5):
        await _switch_mode(state, monkeypatch)
    _install(state, g3)
    _assert_only_reconcilers_retired(
        state, {"g0": g0, "g1": g1, "g2": g2}, ["g0", "g1", "g2"],
    )
    calls.clear()
    await _run_shutdown(SimpleNamespace(state=state), g0)
    assert calls == _stops_by_name(
        orchestrator=("g3", "g0"),
        reconciler=("g3", "g2", "g1", "g0"),
        market_data=("g3", "g0"),
    )


# ── (3) real reconcilers sharing one engine_state ───────────────────────


class _EngineState:
    """engine_state in memory, shared by every reconciler generation. A read
    takes the stored value at the call and then yields, as a database read
    does; `fail_sets` makes the next writes raise; `on_get` runs at each
    read."""

    def __init__(self):
        self.store: dict = {}
        self.fail_sets = 0
        self.on_get = None

    async def get(self, key):
        val = self.store.get(key)
        val = list(val) if isinstance(val, list) else val
        if self.on_get is not None:
            self.on_get()
        await asyncio.sleep(0)
        return val

    async def set(self, key, value):
        if self.fail_sets > 0:
            self.fail_sets -= 1
            raise RuntimeError("database is locked")
        self.store[key] = list(value) if isinstance(value, list) else value
        await asyncio.sleep(0)


def _reconciler(repo, *close_ids, interval=3600.0):
    return Reconciler(
        alpaca=SimpleNamespace(liquidation_order_ids=set(close_ids)),  # type: ignore[arg-type]
        trades=None,  # type: ignore[arg-type]
        engine_state_repo=repo,
        interval_seconds=interval,
    )


@pytest.mark.asyncio
async def test_the_middle_reconcilers_unsaved_close_id_is_saved_at_shutdown(monkeypatch):
    """review 12 — real reconcilers, two real soft_restart teardowns. The
    middle generation's stop() could not save its own close id (a locked
    database at the switch). Shutdown stops it again and the id is saved.
    Before round 12 it was never stopped again: after a restart that close
    would not be recognised as this install's own."""
    repo = _EngineState()
    boot = _reconciler(repo, "close-boot")
    mid = _reconciler(repo, "close-mid")
    run = _reconciler(repo, "close-run")
    state = State()
    state.reconciler = boot
    await _switch_mode(state, monkeypatch)
    assert repo.store[_LIQ_KEY] == ["close-boot"]  # boot's stop saved it
    state.reconciler = mid
    repo.fail_sets = 1
    await _switch_mode(state, monkeypatch)
    assert repo.fail_sets == 0  # mid's save was attempted and failed
    assert repo.store[_LIQ_KEY] == ["close-boot"]
    state.reconciler = run
    await _run_shutdown(SimpleNamespace(state=state), {"reconciler": boot})
    assert sorted(repo.store[_LIQ_KEY]) == ["close-boot", "close-mid", "close-run"]


async def _ls1_pair():
    """R11-LS-1: the boot reconciler (its save at the switch failed, so its
    close id is still unsaved) and the running reconciler, whose live loop
    is mid-pass: it loaded the saved list (empty) and, once its broker read
    returns, rewrites the whole list with its new close id, as
    `Reconciler.run_once` does."""
    repo = _EngineState()
    boot = _reconciler(repo, "close-boot")
    run = _reconciler(repo, "close-run")
    run._liq_ids_loaded = True
    broker_reply = asyncio.Event()

    async def pass_in_flight():
        await broker_reply.wait()
        new = run._live_liq_ids() - run._persisted_liq_ids
        if new:
            order = (run._liq_id_order + sorted(new))[-500:]
            await repo.set(_LIQ_KEY, order)
            run._liq_id_order = order
            run._persisted_liq_ids = set(order)
        return {}

    run.run_once = pass_in_flight  # type: ignore[method-assign]
    await run.start()  # the real loop
    await asyncio.sleep(0)  # the pass is in flight
    # The broker read returns while another coroutine awaits the database.
    repo.on_get = broker_reply.set
    return repo, boot, run


@pytest.mark.asyncio
async def test_control_running_reconciler_stops_first_so_a_boot_flush_cannot_lose_its_id():
    """review 12 control for R11-LS-1 (running-first held before round 12
    too) — the shutdown block stops the running reconciler first: its pass
    is cancelled before it can write over the boot flush, and both close
    ids are saved. The first half shows the hazard is real: stopped
    boot-first, the running pass writes between the boot flush's read and
    its write, and the running reconciler's id is lost."""
    repo, boot, run = await _ls1_pair()
    await boot.stop()
    await run.stop()
    assert repo.store[_LIQ_KEY] == ["close-boot"]  # close-run lost

    repo, boot, run = await _ls1_pair()
    app = _app(reconciler=run, _retired_reconciler=[boot])
    await _run_shutdown(app, {"reconciler": boot})
    assert sorted(repo.store[_LIQ_KEY]) == ["close-boot", "close-run"]
    assert run._task is None
