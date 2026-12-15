"""P.41.A — `finish` tool. Terminator.

Claude calls this exactly once per session. The agent loop
recognizes the call and exits cleanly with the supplied
status + summary. The dispatcher returns ok=True so the loop's
final tool_result frame is well-formed; the loop itself handles
the termination logic.
"""
from __future__ import annotations

from app.modules.support_agent.tools._dispatch import (
    ToolContext,
    ToolResult,
    register,
)

_VALID_STATUSES = {"fixed", "could_not_fix", "needs_operator", "aborted"}


TOOL_SCHEMA = {
    "name": "finish",
    "description": (
        "Terminate the session. Call this when you've completed the "
        "operator's request OR concluded you cannot proceed. "
        "`status` must be one of: 'fixed' (problem resolved + tests "
        "pass), 'could_not_fix' (you tried + couldn't), "
        "'needs_operator' (the fix requires manual operator action — "
        "e.g. denylisted module), 'aborted' (operator stopped you). "
        "`summary` is 1-3 sentences explaining what you did or why "
        "you stopped."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "status": {
                "type": "string",
                "enum": sorted(_VALID_STATUSES),
            },
            "summary": {
                "type": "string",
                "description": "1-3 sentence narrative.",
            },
        },
        "required": ["status", "summary"],
    },
}


async def execute(
    ctx: ToolContext,
    *,
    status: str,
    summary: str,
) -> ToolResult:
    if status not in _VALID_STATUSES:
        return ToolResult(
            ok=False,
            error=f"invalid status: {status!r} (expected one of {sorted(_VALID_STATUSES)})",
        )
    return ToolResult(
        ok=True,
        payload={"status": status, "summary": summary[:2000]},
    )


register("finish", TOOL_SCHEMA, execute)
