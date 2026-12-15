"""P.41.A — `read_file` tool. Wraps `support_agent.file_reader.read_file`.

Allowlist enforced; denylist files return verdict=denylist + content
(read is fine in DIAGNOSE; write is refused by `apply_diff`).
"""
from __future__ import annotations

from app.modules.support_agent.file_reader import read_file as _read
from app.modules.support_agent.tools._dispatch import (
    ToolContext,
    ToolResult,
    register,
)

TOOL_SCHEMA = {
    "name": "read_file",
    "description": (
        "Read a project file by relative path (e.g. "
        "'backend/app/api/health.py'). Use this to inspect code "
        "before editing. Allowlisted paths only; denylist paths "
        "return content with a 'denylist' verdict for inspection "
        "but you may NOT propose edits to those paths via apply_diff. "
        "Default returns the first 2000 lines; use start_line/end_line "
        "for narrow windows in large files."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Project-relative path, e.g. 'backend/app/main.py'.",
            },
            "start_line": {
                "type": "integer",
                "description": "1-based line to start reading from. Default 1.",
                "default": 1,
            },
            "end_line": {
                "type": "integer",
                "description": "Inclusive last line. Default 2000.",
                "default": 2000,
            },
        },
        "required": ["path"],
    },
}


async def execute(
    ctx: ToolContext,
    *,
    path: str,
    start_line: int = 1,
    end_line: int = 2000,
) -> ToolResult:
    if start_line < 1:
        start_line = 1
    if end_line < start_line:
        end_line = start_line
    max_lines = (end_line - start_line + 1) + (start_line - 1)
    res = _read(path, max_lines=max_lines)

    if res.verdict in ("outside_root", "always_refused"):
        return ToolResult(
            ok=False,
            error=f"refused: {res.verdict} ({res.reason or 'no reason'})",
        )
    if res.verdict == "not_found":
        return ToolResult(ok=False, error="file not found")

    # Slice to start_line:end_line window
    raw_lines = (res.content or "").splitlines(keepends=True)
    window = raw_lines[start_line - 1 : end_line]
    sliced = "".join(window)

    return ToolResult(
        ok=True,
        payload={
            "path": res.path,
            "verdict": res.verdict,
            "content": sliced,
            "start_line": start_line,
            "end_line": min(end_line, start_line - 1 + len(window)),
            "total_lines_in_file": res.line_count,
            "truncated": res.truncated,
        },
    )


register("read_file", TOOL_SCHEMA, execute)
