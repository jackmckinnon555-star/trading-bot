"""P.41.A.2 — `write_file` tool.

Full-file rewrite path. Used when Claude is creating a brand-new
file or wholesale-replacing one (vs apply_diff for surgical edits).

Allowlist enforced via `file_reader.is_writable_path`. Captures
the original on disk into the context's apply_results so a session
revert can roll back. Returns the post-image SHA-256.
"""
from __future__ import annotations

import hashlib

from app.modules.support_agent.file_reader import (
    _project_root,
    is_writable_path,
)
from app.modules.support_agent.patch_applier import (
    ApplyResult,
    FileApplyResult,
)
from app.modules.support_agent.tools._dispatch import (
    ToolContext,
    ToolResult,
    register,
)

TOOL_SCHEMA = {
    "name": "write_file",
    "description": (
        "Write the full contents of ONE file. Creates the file if "
        "missing; overwrites if present. Use this for new files or "
        "wholesale replacements. For surgical line edits, prefer "
        "apply_diff. Refused for denylist + always-refused paths."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Project-relative path to write.",
            },
            "contents": {
                "type": "string",
                "description": "Full file contents. Newlines as '\\n'.",
            },
            "rationale": {
                "type": "string",
                "description": "1-sentence reason for this write.",
            },
        },
        "required": ["path", "contents", "rationale"],
    },
}


_MAX_BYTES = 256 * 1024  # 256 KB per single write


async def execute(
    ctx: ToolContext,
    *,
    path: str,
    contents: str,
    rationale: str,
) -> ToolResult:
    if len(contents.encode("utf-8")) > _MAX_BYTES:
        return ToolResult(
            ok=False,
            error=f"refused: file too large (>{_MAX_BYTES} bytes); use apply_diff for incremental changes",
        )

    ok, reason = is_writable_path(path)
    if not ok:
        return ToolResult(
            ok=False,
            error=f"refused: {reason}",
        )

    root = _project_root()
    target = (root / path).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return ToolResult(ok=False, error="refused: resolved outside project root")

    # Capture original (None if creating new)
    original_bytes: bytes | None = None
    if target.exists() and target.is_file():
        try:
            original_bytes = target.read_bytes()
        except OSError as e:
            return ToolResult(ok=False, error=f"read error: {e!s}")

    sha_before = (
        hashlib.sha256(original_bytes).hexdigest() if original_bytes is not None else None
    )

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(contents, encoding="utf-8")
    except OSError as e:
        return ToolResult(ok=False, error=f"write error: {e!s}")

    sha_after = hashlib.sha256(contents.encode("utf-8")).hexdigest()

    # Stash an ApplyResult-shaped record so session revert can roll back
    file_result = FileApplyResult(
        path=path, applied=True, reason="ok",
        sha256_before=sha_before, sha256_after=sha_after,
    )
    apply_record = ApplyResult(files=[file_result])
    apply_record.originals[path] = original_bytes
    ctx.apply_results.append(apply_record)

    return ToolResult(
        ok=True,
        payload={
            "path": path,
            "sha256_before": sha_before,
            "sha256_after": sha_after,
            "bytes_written": len(contents.encode("utf-8")),
            "rationale": rationale,
        },
    )


register("write_file", TOOL_SCHEMA, execute)
