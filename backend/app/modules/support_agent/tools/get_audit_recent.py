"""P.41.A.2 — `get_audit_recent` tool.

Returns the last N audit rows. Critical for the agent to answer
"what just broke?" — recent breaker fires, killed strategies,
pending HITL reviews, prior agent sessions all surface here.

Reads via `app.state.audit_log_repo` (preferred) or falls back to
`app.state.audit_logger`. Filters by optional action prefix /
exact-action list.
"""
from __future__ import annotations

from app.modules.support_agent.tools._dispatch import (
    ToolContext,
    ToolResult,
    register,
)

TOOL_SCHEMA = {
    "name": "get_audit_recent",
    "description": (
        "Read recent rows from the bot's hash-chained audit log. "
        "Use this to diagnose 'what just happened?' — breaker fires, "
        "auto-disabled strategies, prior agent sessions, HITL "
        "decisions, etc. Filter by `action_prefix` (e.g. "
        "'BREAKER_') or `actions` (exact list). Default returns the "
        "most-recent 50 rows across all actions."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "action_prefix": {
                "type": "string",
                "description": (
                    "Optional case-sensitive prefix to filter on. "
                    "E.g. 'STRATEGY_' or 'SUPPORT_AGENT_'."
                ),
            },
            "actions": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Optional exact action names to filter to.",
            },
            "limit": {
                "type": "integer",
                "description": "Max rows to return (1-200). Default 50.",
                "default": 50,
            },
        },
        "required": [],
    },
}


async def execute(
    ctx: ToolContext,
    *,
    action_prefix: str | None = None,
    actions: list[str] | None = None,
    limit: int = 50,
) -> ToolResult:
    limit = max(1, min(int(limit or 50), 200))

    # Lifespan exposes the audit repo as `app.state.audit_repo`
    # (not `audit_log_repo`); we accept either for forward-compat.
    repo = (
        getattr(ctx.state, "audit_repo", None)
        or getattr(ctx.state, "audit_log_repo", None)
    )
    if repo is None:
        return ToolResult(
            ok=False,
            error="audit repo not wired on app.state",
        )

    try:
        if action_prefix:
            rows = await repo.filter(action_prefix=action_prefix, limit=limit)
        elif actions:
            rows = await repo.filter(actions=list(actions), limit=limit)
        else:
            rows = await repo.list_recent(limit=limit)
    except Exception as e:
        return ToolResult(ok=False, error=f"audit query error: {e!s}")

    items: list[dict] = []
    for row in rows or []:
        # Tolerate either dict-shaped or attribute-shaped rows
        if isinstance(row, dict):
            items.append({
                "id": row.get("id"),
                "ts": str(row.get("ts", "")),
                "action": row.get("action"),
                "user": row.get("user"),
                "payload": row.get("payload"),
            })
        else:
            ts_val = getattr(row, "ts", None)
            items.append({
                "id": getattr(row, "id", None),
                "ts": ts_val.isoformat() if hasattr(ts_val, "isoformat") else str(ts_val or ""),
                "action": getattr(row, "action", None),
                "user": getattr(row, "user", None),
                "payload": getattr(row, "payload", None),
            })

    return ToolResult(
        ok=True,
        payload={
            "n_rows": len(items),
            "rows": items,
            "filter": {
                "action_prefix": action_prefix,
                "actions": list(actions) if actions else None,
                "limit": limit,
            },
        },
    )


register("get_audit_recent", TOOL_SCHEMA, execute)
