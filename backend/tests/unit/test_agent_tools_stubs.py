"""P.41.A.3 / P.41.B — registry sanity check.

The 4 tools that shipped as stubs in P.41.A.3 (run_tsc / run_vitest /
build_installer / soft_reload) became real implementations in P.41.B.
The behavioral tests live in test_p41b_tools.py; this file just
asserts the full 12-tool registry is intact.
"""
from __future__ import annotations


def test_all_12_tools_registered():
    from app.modules.support_agent.tools import TOOL_DEFINITIONS
    names = {t["name"] for t in TOOL_DEFINITIONS()}
    assert names == {
        "read_file", "write_file", "apply_diff", "run_pytest",
        "search_codebase", "get_audit_recent", "get_health_tasks",
        "finish",
        "run_tsc", "run_vitest", "build_installer", "soft_reload",
    }


def test_live_refused_set_includes_mutating_tools():
    """Trust gradient: LIVE refuses tools that write to disk or
    invalidate UI caches; READ tools stay available."""
    from app.modules.support_agent.tools._dispatch import LIVE_REFUSED_TOOLS
    must_refuse_in_live = {
        "write_file", "apply_diff", "run_pytest", "run_tsc",
        "run_vitest", "build_installer", "soft_reload",
    }
    must_allow_in_live = {
        "read_file", "search_codebase", "get_audit_recent",
        "get_health_tasks", "finish",
    }
    assert must_refuse_in_live.issubset(LIVE_REFUSED_TOOLS)
    assert LIVE_REFUSED_TOOLS.isdisjoint(must_allow_in_live)
