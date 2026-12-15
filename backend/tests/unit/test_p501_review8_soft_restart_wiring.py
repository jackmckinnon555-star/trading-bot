"""P.101 review 8 — soft_restart wires the reconciler hooks before it starts.

G4 (raw#4): `_soft_restart_inner` started the rebuilt reconciler's loop
(`await reconciler.start()`) and the rebuilt orchestrator
(`await orchestrator.start()`) and only then, after the baseline /
event-router / LLM-governor awaits, wired `reconciler.close_in_flight`,
`reconciler.on_close`, `reconciler.on_entry_fill` and
`paper_executor.on_close`. The orchestrator's first tick can close an overdue
row (max-hold / EOD sweep) in that window; a reconciler pass that saw the
position flat found `close_in_flight` None and booked the review 6 #13
mis-booking (RECONCILED_EXTERNAL at the residual close's price for the whole
row). The store + wiring now run before `await reconciler.start()`, the same
store-then-start order lifespan uses.

Review 9 H5 (end-to-end pins at the bottom): `state.orchestrator` stays None
from the rebuilt loops' start until the state assignments.
  * PAPER/LIVE — the executor/reconciler close fan-out read only
    `state.orchestrator`, so a close in that window dropped its fan-out; it
    now falls back to the local rebuilt orchestrator, and the adaptive
    learner is attached before `await reconciler.start()`.
  * DEMO — `paper_executor.on_close` and the learner were wired only after
    the state assignments; both now precede `await orchestrator.start()`.
  * Both — the LLM cost-governor re-run ran before `state.orchestrator` was
    set (it reads the orchestrator from state); it now runs after.
"""
from __future__ import annotations

import ast
import asyncio
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from tests.integration.test_soft_restart_full_suite import _mk_app

_BACKEND = Path(__file__).resolve().parents[2]
_SETTINGS = _BACKEND / "app" / "api" / "settings.py"


def _closure_cell(fn, name: str):
    """The object `fn` closes over under `name`, or None."""
    code = getattr(fn, "__code__", None)
    if code is None:
        return None
    cells = getattr(fn, "__closure__", None) or ()
    for var, cell in zip(code.co_freevars, cells, strict=False):
        if var == name:
            try:
                return cell.cell_contents
            except ValueError:
                return None
    return None


# (target object, attribute) pairs the live branch must wire before start().
_HOOKS = (
    ("reconciler", "close_in_flight"),
    ("reconciler", "on_close"),
    ("reconciler", "on_entry_fill"),
    ("paper_executor", "on_close"),
)


def _is_await_call(node, obj: str, meth: str) -> bool:
    return (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Await)
        and isinstance(node.value.value, ast.Call)
        and isinstance(node.value.value.func, ast.Attribute)
        and node.value.value.func.attr == meth
        and isinstance(node.value.value.func.value, ast.Name)
        and node.value.value.func.value.id == obj
    )


def _hook_order_problems(src: str, fn_name: str = "_soft_restart_inner") -> list[str]:
    """Why a hook might still be unset when the reconciler loop (or the
    orchestrator right after it) starts. Empty list = every hook and the
    `<state>.reconciler = reconciler` store precede `await reconciler.start()`
    in the statement list that starts it."""
    tree = ast.parse(src)
    fns = [
        n for n in ast.walk(tree)
        if isinstance(n, ast.AsyncFunctionDef) and n.name == fn_name
    ]
    if len(fns) != 1:
        return [f"expected one {fn_name}, found {len(fns)}"]
    fn = fns[0]

    parent: dict = {}
    for node in ast.walk(fn):
        for field, value in ast.iter_fields(node):
            if isinstance(value, list):
                for i, child in enumerate(value):
                    if isinstance(child, ast.AST):
                        parent[child] = (node, field, i)
            elif isinstance(value, ast.AST):
                parent[value] = (node, field, None)

    starts = [n for n in ast.walk(fn) if _is_await_call(n, "reconciler", "start")]
    if len(starts) != 1:
        return [f"expected one `await reconciler.start()`, found {len(starts)}"]
    start = starts[0]
    body_owner, body_field, start_idx = parent[start]
    body = getattr(body_owner, body_field)

    orch_starts = [
        i for i, st in enumerate(body) if _is_await_call(st, "orchestrator", "start")
    ]
    problems: list[str] = []
    if not orch_starts or min(orch_starts) < start_idx:
        problems.append(
            "the live branch's `await orchestrator.start()` is not after "
            "`await reconciler.start()` in the same block"
        )

    def top_index(node) -> int | None:
        cur = node
        while cur in parent:
            p, field, idx = parent[cur]
            if p is body_owner and field == body_field:
                return idx
            cur = p
        return None

    def assigns(obj: str, attr: str):
        return [
            n for n in ast.walk(fn)
            if isinstance(n, ast.Assign)
            and any(
                isinstance(tg, ast.Attribute) and tg.attr == attr
                and isinstance(tg.value, ast.Name) and tg.value.id == obj
                for tg in n.targets
            )
            and top_index(n) is not None
        ]

    for obj, attr in _HOOKS:
        found = assigns(obj, attr)
        if len(found) != 1:
            problems.append(
                f"expected one {obj}.{attr} wiring in the block that starts "
                f"the reconciler, found {len(found)}"
            )
            continue
        if top_index(found[0]) >= start_idx:
            problems.append(f"{obj}.{attr} is wired after `await reconciler.start()`")

    stores = [
        n for n in body[:start_idx]
        if isinstance(n, ast.Assign)
        and isinstance(n.value, ast.Name) and n.value.id == "reconciler"
        and any(
            isinstance(tg, ast.Attribute) and tg.attr == "reconciler"
            for tg in n.targets
        )
    ]
    if not stores:
        problems.append("`<state>.reconciler = reconciler` is not stored before start()")
    return problems


def test_soft_restart_wires_the_reconciler_hooks_before_it_starts():
    """review 8 G4 — soft_restart stores the reconciler and wires every hook before `await reconciler.start()` (pre-fix: all wired after both starts)."""
    src = _SETTINGS.read_text(encoding="utf-8")
    assert _hook_order_problems(src) == []


_MUTANT = """
async def _soft_restart_inner(request, state, settings):
    reconciler = Reconciler(alpaca=None)
    paper_executor = object()
{pre}
    await reconciler.start()
    await orchestrator.start()
{post}
"""

_WIRE = (
    "    paper_executor.on_close = _f\n"
    "    if reconciler is not None:\n"
    "        reconciler.on_close = _f\n"
    "        reconciler.on_entry_fill = _g\n"
    "        reconciler.close_in_flight = _h\n"
)
_STORE = "    state.reconciler = reconciler\n"


@pytest.mark.parametrize(
    ("pre", "post", "ok"),
    [
        (_STORE + _WIRE, "    pass\n", True),
        (_STORE, _WIRE, False),  # the pre-fix order
        ("    pass\n", _STORE + _WIRE, False),
        (_WIRE, "    pass\n", False),  # wired but never stored first
        (_STORE + _WIRE.replace("    reconciler.close_in_flight = _h\n", ""),
         "    if reconciler is not None:\n        reconciler.close_in_flight = _h\n",
         False),  # one hook left behind
    ],
    ids=["fixed", "wired-after-start", "stored-and-wired-after", "no-store",
         "one-hook-late"],
)
def test_order_checker_flags_late_wiring(pre, post, ok):
    """review 8 G4 — the order checker itself flags the pre-fix order and partial fixes."""
    problems = _hook_order_problems(_MUTANT.format(pre=pre, post=post))
    assert (problems == []) is ok, problems


@pytest_asyncio.fixture
async def app_paper(monkeypatch, tmp_path):
    app = await _mk_app(
        tmp_path, monkeypatch, mode="PAPER",
        key="PKFAKEFAKEFAKEFAKE", secret="fakesecretfakesecretfakesecret",
    )
    from app.lifespan import lifespan as lifespan_cm

    async with lifespan_cm(app):
        yield app


@pytest.mark.timeout(300)
@pytest.mark.asyncio
async def test_paper_soft_restart_starts_the_reconciler_with_its_hooks_wired(
    app_paper, monkeypatch,
):
    """review 8 G4 end to end — the real PAPER soft_restart starts the rebuilt reconciler already stored and wired, the rebuilt executor's on_close included (pre-fix: every hook None at start())."""
    from app.modules.executor.reconciler import Reconciler

    app = app_paper
    seen: list[dict] = []
    executors: list = []
    orig_start = Reconciler.start

    async def _spy_start(self):
        # The executor the hooks fall back to (the local paper_executor):
        # its on_close must already be the same fan-out as the reconciler's.
        ex = _closure_cell(self.close_in_flight, "paper_executor")
        executors.append(ex)
        seen.append({
            "stored": app.state.reconciler is self,
            "close_in_flight": self.close_in_flight is not None,
            "on_close": self.on_close is not None,
            "on_entry_fill": self.on_entry_fill is not None,
            "executor_on_close_is_the_fanout": (
                getattr(ex, "on_close", None) is not None
                and ex.on_close is self.on_close
            ),
        })
        await orig_start(self)

    monkeypatch.setattr(Reconciler, "start", _spy_start)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await asyncio.wait_for(c.post("/api/control/restart"), timeout=180)
    assert r.status_code == 200, r.text
    assert r.json().get("ok") is True, r.json()

    assert seen == [{
        "stored": True, "close_in_flight": True, "on_close": True,
        "on_entry_fill": True, "executor_on_close_is_the_fanout": True,
    }]
    rec, ex = app.state.reconciler, app.state.executor
    assert executors == [ex]
    assert ex.on_close is rec.on_close
    assert ex.try_claim_close(4242) is True
    try:
        assert rec.close_in_flight(4242) is True
    finally:
        ex.release_close(4242)
    assert rec.close_in_flight(4242) is False


# ───────────── review 9 H5 — the close fan-out, learner and governor ─────────────

_TID = 987654


def _closed_row():
    return SimpleNamespace(
        id=_TID, pnl=-3.0, entry_time=datetime(2026, 9, 18, 14, 0),
        signal_score=0.5, signal_tags=[], regime=None, regime_at_entry=None,
    )


def _record_learning(monkeypatch, app):
    """The long-lived learner; its accruals are recorded, nothing persisted."""
    learner = app.state.adaptive_learner
    assert learner is not None
    learned: list = []
    cls = type(learner)
    monkeypatch.setattr(
        cls, "on_trade_close", lambda self, **k: learned.append((self, k["pnl"]))
    )

    async def _persist(self):
        return None

    monkeypatch.setattr(cls, "persist", _persist)
    return learner, learned


def _spy_fanout(monkeypatch, app):
    """Every StrategyOrchestrator.fanout_close: which engine, and whether
    state.orchestrator was still unset at that moment."""
    from app.modules.strategies.orchestrator import StrategyOrchestrator

    fanned: list[dict] = []
    real = StrategyOrchestrator.fanout_close

    async def _spy(self, trade):
        fanned.append({
            "orch": self,
            "trade_id": getattr(trade, "id", None),
            "state_orch_none": getattr(app.state, "orchestrator", None) is None,
            "learner": getattr(self, "adaptive_learner", None),
        })
        await real(self, trade)

    monkeypatch.setattr(StrategyOrchestrator, "fanout_close", _spy)
    return fanned


def _spy_governor(app):
    """Stand-in for the lifespan closure: it reads the orchestrator from
    app.state, as run_llm_governor_once does."""
    saw: list = []

    async def _gov():
        saw.append(getattr(app.state, "orchestrator", None))

    app.state.run_llm_governor_once = _gov
    return saw


async def _restart(app):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await asyncio.wait_for(c.post("/api/control/restart"), timeout=240)
    assert r.status_code == 200, r.text
    assert r.json().get("ok") is True, r.json()


@pytest.mark.timeout(300)
@pytest.mark.asyncio
async def test_paper_soft_restart_start_window_close_reaches_the_rebuilt_engine(
    app_paper, monkeypatch,
):
    """review 9 H5 PAPER — at reconciler.start() the executor's close fan-out reaches the local rebuilt orchestrator (state.orchestrator still None) with the learner attached; the governor re-run sees the rebuilt orchestrator (pre-fix: fan-out dropped, learner None, governor saw None)."""
    from app.modules.executor.reconciler import Reconciler

    app = app_paper
    old = app.state.orchestrator
    learner, learned = _record_learning(monkeypatch, app)
    fanned = _spy_fanout(monkeypatch, app)
    gov_saw = _spy_governor(app)
    at_start: list[dict] = []
    orig_start = Reconciler.start

    async def _spy_start(self):
        ex = _closure_cell(self.close_in_flight, "paper_executor")
        fan = getattr(ex, "on_close", None)
        at_start.append({
            "ex": ex,
            "is_the_fanout": fan is not None and fan is self.on_close,
            "state_orch_none": getattr(app.state, "orchestrator", None) is None,
        })
        if fan is not None:
            await asyncio.wait_for(fan(_closed_row()), timeout=30)
        await orig_start(self)

    monkeypatch.setattr(Reconciler, "start", _spy_start)

    await _restart(app)

    new = app.state.orchestrator
    assert new is not None
    assert new is not old
    assert len(at_start) == 1
    assert at_start[0]["ex"] is app.state.executor
    assert at_start[0]["is_the_fanout"] is True
    assert at_start[0]["state_orch_none"] is True
    assert [
        (f["orch"] is new, f["trade_id"], f["state_orch_none"], f["learner"] is learner)
        for f in fanned
    ] == [(True, _TID, True, True)]
    assert learned == [(learner, -3.0)]
    assert len(gov_saw) == 1
    assert gov_saw[0] is new


@pytest_asyncio.fixture
async def app_demo(monkeypatch, tmp_path):
    app = await _mk_app(tmp_path, monkeypatch, mode="DEMO")
    from app.lifespan import lifespan as lifespan_cm

    async with lifespan_cm(app):
        yield app


@pytest.mark.timeout(300)
@pytest.mark.asyncio
async def test_demo_soft_restart_wires_close_fanout_and_learner_before_the_first_tick(
    app_demo, monkeypatch,
):
    """review 9 H5 DEMO — when the rebuilt orchestrator's start() is called its executor's on_close is wired and reaches it (state.orchestrator still None) with the learner attached; the governor re-run sees it (pre-fix: on_close None, learner None, governor saw None)."""
    from app.modules.strategies.orchestrator import StrategyOrchestrator

    app = app_demo
    old = app.state.orchestrator
    learner, learned = _record_learning(monkeypatch, app)
    fanned = _spy_fanout(monkeypatch, app)
    gov_saw = _spy_governor(app)
    armed = {"on": False}
    at_start: list[dict] = []
    orig_start = StrategyOrchestrator.start

    async def _spy_start(self):
        if armed["on"]:
            fan = getattr(self.executor, "on_close", None)
            at_start.append({
                "orch": self,
                "ex": self.executor,
                "wired": fan is not None,
                "state_orch_none": getattr(app.state, "orchestrator", None) is None,
            })
            if fan is not None:
                await asyncio.wait_for(fan(_closed_row()), timeout=30)
        await orig_start(self)

    monkeypatch.setattr(StrategyOrchestrator, "start", _spy_start)

    armed["on"] = True
    try:
        await _restart(app)
    finally:
        armed["on"] = False

    new = app.state.orchestrator
    assert new is not None
    assert new is not old
    assert len(at_start) == 1
    s = at_start[0]
    assert s["orch"] is new
    assert s["ex"] is app.state.executor
    assert (s["wired"], s["state_orch_none"]) == (True, True)
    assert [
        (f["orch"] is new, f["trade_id"], f["state_orch_none"], f["learner"] is learner)
        for f in fanned
    ] == [(True, _TID, True, True)]
    assert learned == [(learner, -3.0)]
    assert len(gov_saw) == 1
    assert gov_saw[0] is new
