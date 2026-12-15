"""P.41.B — real `soft_reload` tool.

Sets `app.state.support_agent_reload_signal` to the current ISO
timestamp. The frontend's existing `/api/support/health` endpoint
exposes this signal so React Query can detect "code changed,
invalidate everything" via comparison against a remembered value
on next poll.

No process restart. The signal is purely an instruction to the
frontend: "all your queries are stale; refetch on next render."

Frontend integration (planned for P.41.C): the SupportDrawer
subscribes to this signal and calls `queryClient.invalidateQueries()`
on change. For now, the operator can manually F5 the page after
a successful patch + tests-pass cycle, or rely on individual
hooks' refetch intervals to catch up naturally.
"""
from __future__ import annotations

from datetime import UTC, datetime

from app.modules.support_agent.tools._dispatch import (
    ToolContext,
    ToolResult,
    register,
)

TOOL_SCHEMA = {
    "name": "soft_reload",
    "description": (
        "Signal the frontend to invalidate all React Query caches "
        "after a code change. Sets app.state.support_agent_reload_signal "
        "to the current ISO timestamp. No process restart. Use after "
        "applying a patch that affects API responses."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "reason": {
                "type": "string",
                "description": "Optional one-sentence reason for the reload (audited).",
            },
        },
        "required": [],
    },
}


async def execute(ctx: ToolContext, *, reason: str = "") -> ToolResult:
    state = ctx.state
    if state is None:
        return ToolResult(
            ok=False,
            error="app.state unavailable — soft_reload requires a running app context",
        )

    now_iso = datetime.now(UTC).isoformat()
    state.support_agent_reload_signal = now_iso
    state.support_agent_reload_reason = (reason or "")[:200]

    return ToolResult(
        ok=True,
        payload={
            "signaled_at": now_iso,
            "reason": (reason or "")[:200],
            "note": (
                "Frontend will pick up the signal on next /api/support/health "
                "poll and invalidate cached queries."
            ),
        },
    )


register("soft_reload", TOOL_SCHEMA, execute)
