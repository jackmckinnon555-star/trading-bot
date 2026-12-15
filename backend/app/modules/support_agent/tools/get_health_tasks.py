"""P.41.A.2 — `get_health_tasks` tool.

Returns the `/api/health/tasks` shape — per-task heartbeat + alive
flag. Critical for the agent to spot dead periodic loops as a
diagnostic step before reading code.
"""
from __future__ import annotations

from datetime import UTC, datetime

from app.modules.support_agent.tools._dispatch import (
    ToolContext,
    ToolResult,
    register,
)

TOOL_SCHEMA = {
    "name": "get_health_tasks",
    "description": (
        "Return the per-periodic-task heartbeat snapshot. Each entry: "
        "{name, last_heartbeat_ts, expected_interval_s, alive, state, "
        "spawned, in_grace, safety, last_error}. state is 'alive', "
        "'starting' (started this session, not beaten yet: not dead), "
        "'idle' (a loop this session does not run: not dead) or 'dead'. "
        "Use this to identify dead loops (lifecycle, walk-forward, "
        "drawdown throttle, equity writer, snapshot, self-refine, "
        "etc.) before diagnosing 'why is feature X not working?'"
    ),
    "input_schema": {
        "type": "object",
        "properties": {},
        "required": [],
    },
}


async def execute(ctx: ToolContext) -> ToolResult:
    repo = getattr(ctx.state, "heartbeat_repo", None)
    if repo is None or not hasattr(repo, "list_all"):
        return ToolResult(
            ok=False,
            error="heartbeat_repo not wired on app.state",
        )

    try:
        rows = await repo.list_all()
    except Exception as e:
        return ToolResult(ok=False, error=f"heartbeat query error: {e!s}")

    from app.db.repos.heartbeat_repo import heartbeat_state

    now = datetime.now(UTC)
    items: list[dict] = []
    for r in rows or []:
        last_ts = getattr(r, "last_heartbeat_iso", None) or getattr(r, "last_heartbeat", None)
        items.append({
            "name": getattr(r, "name", "?"),
            "last_heartbeat_ts": str(last_ts) if last_ts else None,
            "expected_interval_s": int(getattr(r, "expected_interval_s", 0) or 0),
            "alive": bool(getattr(r, "alive", True)),
            # P.103 (CG3) — the dashboard's reading: a loop starting inside
            # its grace, or one this session does not run, is not dead.
            "state": heartbeat_state(r),
            "spawned": getattr(r, "spawned", None),
            "in_grace": bool(getattr(r, "in_grace", False)),
            "safety": bool(getattr(r, "safety", False)),
            "last_error": getattr(r, "last_error", None),
        })

    n_dead = sum(1 for it in items if it["state"] == "dead")

    return ToolResult(
        ok=True,
        payload={
            "now": now.isoformat(),
            "n_tasks": len(items),
            "n_dead": n_dead,
            "n_starting": sum(1 for it in items if it["state"] == "starting"),
            "n_idle": sum(1 for it in items if it["state"] == "idle"),
            "tasks": items,
        },
    )


register("get_health_tasks", TOOL_SCHEMA, execute)
