"""P.41.B — real tool implementations + trust gradient tests."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.modules.support_agent.tools import dispatch
from app.modules.support_agent.tools._dispatch import (
    LIVE_REFUSED_TOOLS,
    ToolBudgets,
    ToolContext,
)


def _ctx(*, mode: str = "DEMO", state=None) -> ToolContext:
    return ToolContext(
        session_id=1,
        state=state,
        budgets=ToolBudgets(),
        audit_logger=None,
        mode=mode,
    )


# ─── soft_reload — pure (no subprocess) ────────────────────────────


@pytest.mark.asyncio
async def test_soft_reload_sets_signal():
    state = SimpleNamespace()
    res = await dispatch(_ctx(state=state), "soft_reload", {"reason": "test"})
    assert res.ok
    assert hasattr(state, "support_agent_reload_signal")
    assert state.support_agent_reload_reason == "test"
    # Timestamp parses
    datetime.fromisoformat(state.support_agent_reload_signal)


@pytest.mark.asyncio
async def test_soft_reload_without_state_fails_gracefully():
    res = await dispatch(_ctx(state=None), "soft_reload", {})
    assert not res.ok
    assert "app.state" in (res.error or "")


# ─── trust gradient ────────────────────────────────────────────────


def test_live_refused_tools_set_is_correct():
    """Make sure the LIVE_REFUSED_TOOLS frozenset matches what we want."""
    assert "write_file" in LIVE_REFUSED_TOOLS
    assert "apply_diff" in LIVE_REFUSED_TOOLS
    assert "build_installer" in LIVE_REFUSED_TOOLS
    assert "soft_reload" in LIVE_REFUSED_TOOLS
    # READ-only tools remain available in LIVE
    assert "read_file" not in LIVE_REFUSED_TOOLS
    assert "search_codebase" not in LIVE_REFUSED_TOOLS
    assert "get_audit_recent" not in LIVE_REFUSED_TOOLS
    assert "get_health_tasks" not in LIVE_REFUSED_TOOLS
    assert "finish" not in LIVE_REFUSED_TOOLS


@pytest.mark.asyncio
async def test_live_mode_refuses_write_file():
    res = await dispatch(_ctx(mode="LIVE"), "write_file", {
        "path": "backend/tests/_p41b_live_block.tmp",
        "contents": "should_not_write",
        "rationale": "must be refused",
    })
    assert not res.ok
    assert "LIVE" in (res.error or "")


@pytest.mark.asyncio
async def test_live_mode_refuses_apply_diff():
    res = await dispatch(_ctx(mode="LIVE"), "apply_diff", {
        "file_path": "backend/tests/_p41b_live_block.tmp",
        "unified_diff": "@@ -0,0 +1 @@\n+x\n",
        "line_count": 1,
        "rationale": "test",
    })
    assert not res.ok
    assert "LIVE" in (res.error or "")


@pytest.mark.asyncio
async def test_live_mode_refuses_build_installer():
    res = await dispatch(_ctx(mode="LIVE"), "build_installer", {})
    assert not res.ok
    assert "LIVE" in (res.error or "")


@pytest.mark.asyncio
async def test_live_mode_allows_read_file():
    """READ-only tools must still work in LIVE so the operator can
    diagnose without auto-modifying code."""
    res = await dispatch(_ctx(mode="LIVE"), "read_file", {"path": "README.md"})
    assert res.ok
    assert res.payload["content"]


@pytest.mark.asyncio
async def test_live_mode_allows_search_codebase():
    res = await dispatch(_ctx(mode="LIVE"), "search_codebase", {
        "query": "TRA Trading",
        "glob": "**/*.md",
        "max_results": 3,
    })
    assert res.ok


# ─── build_installer — refusal paths only (we don't run a real build in tests) ──


@pytest.mark.asyncio
async def test_build_installer_rate_limited():
    """Within an hour of a previous build, refuse with wait time."""
    state = SimpleNamespace()
    state.support_agent_last_build_ts = datetime.now(timezone.utc) - timedelta(minutes=10)
    res = await dispatch(_ctx(state=state), "build_installer", {})
    assert not res.ok
    assert "rate limited" in (res.error or "").lower()


# ─── run_tsc / run_vitest — refusal paths only ────────────────────


@pytest.mark.asyncio
async def test_run_tsc_refuses_when_pnpm_missing(monkeypatch):
    """If pnpm isn't on PATH, return a clear error rather than crash."""
    monkeypatch.setattr(
        "app.modules.support_agent.tools.run_tsc._resolve_pnpm",
        lambda: None,
    )
    res = await dispatch(_ctx(), "run_tsc", {})
    assert not res.ok
    assert "pnpm" in (res.error or "").lower()


@pytest.mark.asyncio
async def test_run_vitest_refuses_when_pnpm_missing(monkeypatch):
    monkeypatch.setattr(
        "app.modules.support_agent.tools.run_vitest._resolve_pnpm",
        lambda: None,
    )
    res = await dispatch(_ctx(), "run_vitest", {})
    assert not res.ok
    assert "pnpm" in (res.error or "").lower()


@pytest.mark.asyncio
async def test_run_vitest_refuses_path_traversal_selector(monkeypatch):
    """Don't let Claude smuggle path traversal into a vitest selector."""
    monkeypatch.setattr(
        "app.modules.support_agent.tools.run_vitest._resolve_pnpm",
        lambda: "/usr/bin/pnpm",  # pretend it's there
    )
    res = await dispatch(_ctx(), "run_vitest", {
        "selectors": ["../../etc/passwd"],
    })
    assert not res.ok
    assert ".." in (res.error or "")
