"""P.41.A — `apply_diff` tool. Wraps `support_agent.patch_applier.apply`.

Single-file unified-diff application. Pre-image hash is verified;
mismatch → no write. Writability allowlist enforced (denylist files
refused). Returns the post-image SHA-256 so Claude can confirm the
edit landed cleanly.

Tracks the originals on `ToolContext.session_writes` (a list owned
by the agent loop) so the session's runner can revert if a later
test run fails.
"""
from __future__ import annotations

from app.modules.support_agent.patch_applier import apply as _apply
from app.modules.support_agent.schema import HunkSpec
from app.modules.support_agent.tools._dispatch import (
    ToolContext,
    ToolResult,
    register,
)

TOOL_SCHEMA = {
    "name": "apply_diff",
    "description": (
        "Apply a unified diff to ONE file. Standard `@@ -A,B +C,D @@` "
        "format with ' '/'+'/'-' line prefixes. Pre-image must match "
        "the file on disk exactly — drift triggers refusal. Refused "
        "for denylist files (lifespan.py, risk/, executor/, audit/, "
        "alembic/versions/). To create a new file, use a diff with "
        "'@@ -0,0 +1,N @@' header — the applier handles that."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "file_path": {
                "type": "string",
                "description": "Project-relative path to edit.",
            },
            "unified_diff": {
                "type": "string",
                "description": (
                    "Standard unified-diff body. May include the "
                    "`--- a/...`/`+++ b/...` headers; the applier "
                    "ignores them and binds to file_path."
                ),
            },
            "rationale": {
                "type": "string",
                "description": "1-sentence reason for this edit.",
            },
        },
        "required": ["file_path", "unified_diff", "rationale"],
    },
}


async def execute(
    ctx: ToolContext,
    *,
    file_path: str,
    unified_diff: str,
    rationale: str,
) -> ToolResult:
    # Estimate line count for the schema validator + the applier's
    # per-call cap (500 line ceiling per diff).
    line_count = sum(
        1 for line in unified_diff.splitlines()
        if line.startswith(("+", "-")) and not line.startswith(("+++", "---"))
    )
    line_count = max(1, min(line_count, 2000))

    hunk = HunkSpec(
        file_path=file_path,
        unified_diff=unified_diff,
        line_count=line_count,
        rationale=rationale,
    )
    result = _apply([hunk])

    if not result.all_applied:
        first = next((f for f in result.files if not f.applied), None)
        return ToolResult(
            ok=False,
            error=(
                f"refused: {first.reason}" if first else "no files applied"
            ),
            payload={
                "file_path": file_path,
                "files": [
                    {"path": f.path, "applied": f.applied, "reason": f.reason}
                    for f in result.files
                ],
            },
        )

    # Stash originals on the context for session-level revert.
    ctx.apply_results.append(result)

    f0 = result.files[0]
    return ToolResult(
        ok=True,
        payload={
            "file_path": f0.path,
            "sha256_before": f0.sha256_before,
            "sha256_after": f0.sha256_after,
        },
    )


register("apply_diff", TOOL_SCHEMA, execute)
