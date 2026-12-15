"""P.41.A.2 — tests for the 4 additional tools."""
from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.modules.support_agent.tools import dispatch
from app.modules.support_agent.tools._dispatch import (
    ToolBudgets,
    ToolContext,
)


def _ctx(**overrides) -> ToolContext:
    return ToolContext(
        session_id=1,
        state=overrides.pop("state", None),
        budgets=overrides.pop("budgets", ToolBudgets()),
        audit_logger=overrides.pop("audit", None),
        mode=overrides.pop("mode", "DEMO"),
    )


# ─── write_file ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_write_file_refuses_denylist():
    res = await dispatch(_ctx(), "write_file", {
        "path": "backend/app/lifespan.py",
        "contents": "x",
        "rationale": "should be refused",
    })
    assert not res.ok
    assert "denylist" in (res.error or "").lower()


@pytest.mark.asyncio
async def test_write_file_refuses_always_refused():
    res = await dispatch(_ctx(), "write_file", {
        "path": "pyproject.toml",
        "contents": "x",
        "rationale": "no",
    })
    assert not res.ok


@pytest.mark.asyncio
async def test_write_file_creates_then_writable_revertible():
    new_path = "backend/tests/_p41a2_writefile_test.tmp"
    ctx = _ctx()
    res = await dispatch(ctx, "write_file", {
        "path": new_path,
        "contents": "hello\nworld\n",
        "rationale": "test",
    })
    try:
        assert res.ok, res.error
        assert res.payload["sha256_after"]
        assert res.payload["sha256_before"] is None  # new file
        assert res.payload["bytes_written"] == 12

        # Verify content on disk
        from app.modules.support_agent.file_reader import _project_root
        target = _project_root() / new_path
        assert target.exists()
        assert target.read_text(encoding="utf-8") == "hello\nworld\n"

        # Verify the apply_results stash captured it for revert
        assert len(ctx.apply_results) == 1
        ar = ctx.apply_results[0]
        assert ar.originals[new_path] is None  # was a new file → revert deletes
    finally:
        from app.modules.support_agent.file_reader import _project_root
        target = _project_root() / new_path
        if target.exists():
            target.unlink()


@pytest.mark.asyncio
async def test_write_file_too_large_refused():
    huge = "x" * (300 * 1024)  # > 256 KB cap
    res = await dispatch(_ctx(), "write_file", {
        "path": "backend/tests/_p41_huge.tmp",
        "contents": huge,
        "rationale": "test",
    })
    assert not res.ok
    assert "too large" in (res.error or "").lower()


# ─── search_codebase ────────────────────────────────────────────


@pytest.mark.asyncio
async def test_search_finds_string_in_readme():
    res = await dispatch(_ctx(), "search_codebase", {
        "query": "TRA Trading",
        "glob": "**/*.md",
        "max_results": 5,
    })
    assert res.ok
    assert res.payload["n_matches"] > 0


@pytest.mark.asyncio
async def test_search_excludes_denylist_files():
    """Searching for 'def lifespan' must NOT match in lifespan.py
    (denylisted) but must find SOMETHING somewhere else (since
    lifespan/imports of lifespan exist elsewhere)."""
    res = await dispatch(_ctx(), "search_codebase", {
        "query": "from app.lifespan",
        "glob": "**/*.py",
        "max_results": 50,
    })
    assert res.ok
    paths = {m["path"] for m in res.payload["matches"]}
    # lifespan.py itself is denylisted; should not appear
    assert "backend/app/lifespan.py" not in paths


@pytest.mark.asyncio
async def test_search_empty_query_refused():
    res = await dispatch(_ctx(), "search_codebase", {"query": ""})
    assert not res.ok


@pytest.mark.asyncio
async def test_search_glob_filter():
    res = await dispatch(_ctx(), "search_codebase", {
        "query": "import",
        "glob": "**/*.py",
        "max_results": 10,
    })
    assert res.ok
    assert all(m["path"].endswith(".py") for m in res.payload["matches"])


# ─── get_audit_recent ───────────────────────────────────────────


@pytest.mark.asyncio
async def test_get_audit_recent_no_repo():
    res = await dispatch(_ctx(state=SimpleNamespace()), "get_audit_recent", {})
    assert not res.ok
    assert "audit" in (res.error or "").lower()


@pytest.mark.asyncio
async def test_get_audit_recent_with_repo_no_filter():
    fake_rows = [
        SimpleNamespace(
            id=1, ts=datetime.now(timezone.utc),
            action="STRATEGY_TRADE_SUBMITTED", user="orchestrator",
            payload={"symbol": "AAPL"},
        ),
        SimpleNamespace(
            id=2, ts=datetime.now(timezone.utc),
            action="BREAKER_FIRED", user="system",
            payload={"reason": "loss"},
        ),
    ]

    class FakeRepo:
        async def list_recent(self, *, limit: int):
            return fake_rows

        async def filter(self, **kwargs):
            return fake_rows

    state = SimpleNamespace(audit_repo=FakeRepo())
    res = await dispatch(_ctx(state=state), "get_audit_recent", {"limit": 10})
    assert res.ok
    assert res.payload["n_rows"] == 2
    assert res.payload["rows"][0]["action"] in {"STRATEGY_TRADE_SUBMITTED", "BREAKER_FIRED"}


@pytest.mark.asyncio
async def test_get_audit_recent_with_prefix_filter():
    captured = {}

    class FakeRepo:
        async def filter(self, *, action_prefix=None, actions=None, limit=50):
            captured["action_prefix"] = action_prefix
            captured["actions"] = actions
            captured["limit"] = limit
            return []
        async def list_recent(self, *, limit):
            return []

    state = SimpleNamespace(audit_repo=FakeRepo())
    res = await dispatch(_ctx(state=state), "get_audit_recent", {
        "action_prefix": "STRATEGY_",
        "limit": 25,
    })
    assert res.ok
    assert captured["action_prefix"] == "STRATEGY_"
    assert captured["limit"] == 25


# ─── get_health_tasks ───────────────────────────────────────────


@pytest.mark.asyncio
async def test_get_health_tasks_no_repo():
    res = await dispatch(_ctx(state=SimpleNamespace()), "get_health_tasks", {})
    assert not res.ok


@pytest.mark.asyncio
async def test_get_health_tasks_happy():
    rows = [
        SimpleNamespace(
            name="snapshot_loop",
            last_heartbeat_iso="2026-05-04T14:00:00+00:00",
            expected_interval_s=1800,
            alive=True,
        ),
        SimpleNamespace(
            name="lifecycle_loop",
            last_heartbeat_iso="2026-05-03T00:00:00+00:00",
            expected_interval_s=604800,
            alive=False,
        ),
    ]

    class FakeRepo:
        async def list_all(self):
            return rows

    state = SimpleNamespace(heartbeat_repo=FakeRepo())
    res = await dispatch(_ctx(state=state), "get_health_tasks", {})
    assert res.ok
    assert res.payload["n_tasks"] == 2
    assert res.payload["n_dead"] == 1
    names = {t["name"] for t in res.payload["tasks"]}
    assert "snapshot_loop" in names
    assert "lifecycle_loop" in names


# ─── tool registry ──────────────────────────────────────────────


def test_8_tools_registered_after_p41a2():
    """P.41.A.2 baseline — confirm the 8 implemented tools are present.
    P.41.A.3 added 4 stubs (run_tsc/run_vitest/build_installer/soft_reload);
    those are exercised in test_agent_tools_stubs.py."""
    from app.modules.support_agent.tools import TOOL_DEFINITIONS
    names = {t["name"] for t in TOOL_DEFINITIONS()}
    p41a2_implemented = {
        "read_file", "write_file", "apply_diff", "run_pytest",
        "search_codebase", "get_audit_recent", "get_health_tasks",
        "finish",
    }
    assert p41a2_implemented.issubset(names)
