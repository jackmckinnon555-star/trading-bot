"""P.41.A.2 — `search_codebase` tool.

Pure-Python recursive substring search. We don't depend on `rg`
being installed (PyInstaller bundle would need to ship it). Walk
the project tree under allowlisted roots; filter by glob; return
up to `max_results` matching `(path, line_no, line)`.

Denylist + always-refused files are excluded from results — the
agent shouldn't even see them when searching. (For DIAGNOSE-shaped
inspection, the agent can still call read_file directly on a
denylisted path.)
"""
from __future__ import annotations

import fnmatch

from app.modules.support_agent.file_reader import (
    ALLOWED_ROOTS,
    ALWAYS_REFUSED_PREFIXES,
    DENYLIST_PREFIXES,
    _project_root,
)
from app.modules.support_agent.tools._dispatch import (
    ToolContext,
    ToolResult,
    register,
)

TOOL_SCHEMA = {
    "name": "search_codebase",
    "description": (
        "Substring search across project source. `query` is a "
        "literal string (no regex). `glob` filters file paths "
        "(e.g. '**/*.py' or '**/*.tsx'). Default returns up to 50 "
        "matches. Excludes denylist + always-refused files. "
        "Useful for finding 'where is this called?' / 'who imports "
        "this?' before editing."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "Literal substring to search for (case-sensitive).",
            },
            "glob": {
                "type": "string",
                "description": (
                    "Path glob filter, e.g. '**/*.py'. Default '**/*'."
                ),
                "default": "**/*",
            },
            "max_results": {
                "type": "integer",
                "description": "Max matches to return. Default 50; max 200.",
                "default": 50,
            },
        },
        "required": ["query"],
    },
}


_MAX_FILE_BYTES = 1_000_000  # skip files > 1 MB
_HARD_RESULT_CAP = 200


def _is_excluded(rel_path: str) -> bool:
    for prefix in ALWAYS_REFUSED_PREFIXES:
        if rel_path == prefix or rel_path.startswith(prefix):
            return True
    return any(rel_path == prefix or rel_path.startswith(prefix) for prefix in DENYLIST_PREFIXES)


async def execute(
    ctx: ToolContext,
    *,
    query: str,
    glob: str = "**/*",
    max_results: int = 50,
) -> ToolResult:
    if not query:
        return ToolResult(ok=False, error="empty query")
    max_results = max(1, min(int(max_results or 50), _HARD_RESULT_CAP))

    root = _project_root()
    matches: list[dict] = []

    for root_dir in ALLOWED_ROOTS:
        if "/" in root_dir or "." not in root_dir.replace("/", ""):
            base = root / root_dir
        else:
            # Single-file allowlist entries (README.md, etc.)
            base = root / root_dir
        if not base.exists():
            continue

        candidate_paths = [base] if base.is_file() else [p for p in base.rglob("*") if p.is_file()]

        for p in candidate_paths:
            if len(matches) >= max_results:
                break
            try:
                rel = p.relative_to(root).as_posix()
            except ValueError:
                continue
            if _is_excluded(rel):
                continue
            if not fnmatch.fnmatch(rel, glob) and not fnmatch.fnmatch(p.name, glob):
                continue
            try:
                if p.stat().st_size > _MAX_FILE_BYTES:
                    continue
                with p.open("r", encoding="utf-8", errors="replace") as fh:
                    for i, line in enumerate(fh, start=1):
                        if query in line:
                            matches.append({
                                "path": rel,
                                "line": i,
                                "match": line.rstrip("\n")[:200],
                            })
                            if len(matches) >= max_results:
                                break
            except OSError:
                continue

        if len(matches) >= max_results:
            break

    return ToolResult(
        ok=True,
        payload={
            "query": query,
            "glob": glob,
            "n_matches": len(matches),
            "matches": matches,
            "truncated": len(matches) >= max_results,
        },
    )


register("search_codebase", TOOL_SCHEMA, execute)
