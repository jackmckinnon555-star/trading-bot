"""P.41.A — per-tool unit tests."""
from __future__ import annotations

import pytest

from app.modules.support_agent.tools import TOOL_DEFINITIONS, dispatch
from app.modules.support_agent.tools._dispatch import (
    ToolBudgets,
    ToolContext,
)


def _ctx(**overrides) -> ToolContext:
    return ToolContext(
        session_id=1,
        state=None,
        budgets=overrides.pop("budgets", ToolBudgets()),
        audit_logger=overrides.pop("audit", None),
        mode=overrides.pop("mode", "DEMO"),
    )


# ─── tool registration ─────────────────────────────────────────────


def test_4_tools_registered():
    """P.41.A baseline — at minimum the 4 critical tools are present.
    P.41.A.2 added 4 more (write_file, search_codebase, get_audit_recent,
    get_health_tasks); see test_agent_tools_extended.py for the
    extended set."""
    defs = TOOL_DEFINITIONS()
    names = {t["name"] for t in defs}
    required = {"read_file", "apply_diff", "run_pytest", "finish"}
    assert required.issubset(names)


def test_each_tool_has_input_schema():
    for t in TOOL_DEFINITIONS():
        assert "name" in t
        assert "description" in t
        assert "input_schema" in t
        assert t["input_schema"]["type"] == "object"


# ─── read_file ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_read_file_happy():
    res = await dispatch(_ctx(), "read_file", {"path": "README.md"})
    assert res.ok
    assert res.payload["verdict"] == "ok"
    assert res.payload["content"]


@pytest.mark.asyncio
async def test_read_file_denylist_returns_content():
    res = await dispatch(_ctx(), "read_file", {"path": "backend/app/lifespan.py"})
    assert res.ok
    assert res.payload["verdict"] == "denylist"
    assert res.payload["content"]


@pytest.mark.asyncio
async def test_read_file_outside_root_refused():
    res = await dispatch(_ctx(), "read_file", {"path": "../../etc/passwd"})
    assert not res.ok
    assert "refused" in (res.error or "").lower()


@pytest.mark.asyncio
async def test_read_file_window_slicing():
    res = await dispatch(_ctx(), "read_file",
                         {"path": "README.md", "start_line": 1, "end_line": 3})
    assert res.ok
    # at most 3 lines returned
    nl_count = res.payload["content"].count("\n")
    assert nl_count <= 3


# ─── apply_diff ────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_apply_diff_refuses_denylist():
    res = await dispatch(_ctx(), "apply_diff", {
        "file_path": "backend/app/lifespan.py",
        "unified_diff": "@@ -0,0 +1 @@\n+nope\n",
        "rationale": "should be refused",
    })
    assert not res.ok


@pytest.mark.asyncio
async def test_apply_diff_creates_new_file_then_revertible():
    new_path = "backend/tests/_p41_apply_test_artifact.tmp"
    diff = (
        "--- /dev/null\n"
        "+++ b/" + new_path + "\n"
        "@@ -0,0 +1,2 @@\n"
        "+# created by tool test\n"
        "+marker_line_p41\n"
    )
    ctx = _ctx()
    res = await dispatch(ctx, "apply_diff", {
        "file_path": new_path,
        "unified_diff": diff,
        "rationale": "test",
    })
    try:
        assert res.ok, res.error
        assert res.payload["sha256_after"]
    finally:
        from app.modules.support_agent.file_reader import _project_root
        target = _project_root() / new_path
        if target.exists():
            target.unlink()


# ─── finish ────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_finish_valid_status():
    res = await dispatch(_ctx(), "finish",
                         {"status": "fixed", "summary": "ok"})
    assert res.ok
    assert res.payload["status"] == "fixed"


@pytest.mark.asyncio
async def test_finish_invalid_status():
    res = await dispatch(_ctx(), "finish",
                         {"status": "totally_made_up", "summary": "x"})
    assert not res.ok


# ─── budget enforcement ────────────────────────────────────────────


@pytest.mark.asyncio
async def test_per_tool_budget_exhaustion():
    budgets = ToolBudgets(read_file=2)
    ctx = _ctx(budgets=budgets)
    r1 = await dispatch(ctx, "read_file", {"path": "README.md"})
    r2 = await dispatch(ctx, "read_file", {"path": "README.md"})
    r3 = await dispatch(ctx, "read_file", {"path": "README.md"})
    assert r1.ok and r2.ok
    assert not r3.ok
    assert "budget exceeded" in (r3.error or "")


@pytest.mark.asyncio
async def test_unknown_tool_returns_error():
    res = await dispatch(_ctx(), "no_such_tool", {})
    assert not res.ok
    assert "unknown tool" in (res.error or "")


# ─── audit ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_dispatch_writes_audit_row():
    audited = []

    class FakeAudit:
        async def record(self, *, action, user, payload):
            audited.append(action)

    ctx = _ctx(audit=FakeAudit())
    await dispatch(ctx, "read_file", {"path": "README.md"})
    assert "SUPPORT_AGENT_TOOL_CALLED" in audited


@pytest.mark.asyncio
async def test_dispatch_audits_unknown_tool():
    audited = []

    class FakeAudit:
        async def record(self, *, action, user, payload):
            audited.append(action)

    ctx = _ctx(audit=FakeAudit())
    await dispatch(ctx, "ghost_tool", {})
    assert "SUPPORT_AGENT_TOOL_UNKNOWN" in audited
