"""P.40 — Allowlist-gated file reader for the support agent.

Claude's DIAGNOSE / PATCH / FEATURE flows ask the agent to read
specific files; this module is the only privileged path that
actually reads from disk on Claude's behalf.

Three layers of safety:

1. **Always-refused list** — paths outside the project, dotfiles,
   build artifacts, secrets directories.
2. **Denylist** — safety-critical modules (risk/, executor/, audit/,
   lifespan.py, llm_cost_governor.py). Reads against denylist files
   are allowed for DIAGNOSE (so Claude can explain why something
   broke) but PATCH proposals targeting denylist files are refused
   downstream by `patch_applier.py`.
3. **Path traversal rejection** — any `..` segment, any absolute
   path outside the project root.

Also imposes a `max_lines` cap (default 2000) so a single file read
doesn't blow Claude's context window.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

# ---------------------------------------------------------------------------
# Project root resolution


def _project_root() -> Path:
    """Resolve to the repo root (`D:\\Claude\\trading-bot`).

    The package is installed at `backend/app/modules/support_agent/`,
    so `parents[4]` from this file = repo root.
    """
    return Path(__file__).resolve().parents[4]


# ---------------------------------------------------------------------------
# Allowlist + denylist (relative to project root)

# Always-refused: outside these the reader returns ALWAYS_REFUSED
ALLOWED_ROOTS: tuple[str, ...] = (
    "backend/app",
    "backend/scripts",
    "backend/tests",
    "frontend/src",
    "frontend/public",
    "docs",
    "OPERATIONS.md",
    "SHARE.md",
    "README.md",
    "CLAUDE.md",
)

# Denylist: read-allowed for DIAGNOSE, write-refused by patch_applier.
# Paths are relative-to-project-root prefixes; any file under these
# directories OR matching exactly is denylisted.
DENYLIST_PREFIXES: tuple[str, ...] = (
    "backend/app/lifespan.py",
    "backend/app/modules/risk/",
    "backend/app/modules/executor/kill_switch.py",
    "backend/app/modules/executor/live_trading_lock.py",
    "backend/app/modules/executor/reconciler.py",
    "backend/app/modules/executor/paper.py",
    "backend/app/modules/audit/",
    "backend/app/modules/strategies/llm_cost_governor.py",
    "backend/alembic/versions/",
)

# Always-refused under any condition (no escalation path, including patch)
ALWAYS_REFUSED_PREFIXES: tuple[str, ...] = (
    "data/",
    "dist/",
    ".git/",
    ".venv/",
    "node_modules/",
    "backend/.venv/",
    "frontend/node_modules/",
    "pyproject.toml",
    "frontend/package.json",
    "frontend/pnpm-lock.yaml",
    "backend/tra_trading.spec",
    "installer/",
)


# ---------------------------------------------------------------------------
# Read result


@dataclass(slots=True, frozen=True)
class FileReadResult:
    """Outcome of `read_file`. `verdict` is one of:
    - "ok"             — content populated; ok to use
    - "not_found"      — path doesn't exist
    - "denylist"       — exists but is denylisted (DIAGNOSE-only)
    - "always_refused" — exists but is in always-refused list
    - "outside_root"   — path traversal or absolute path outside project
    - "too_large"      — file exceeds max_lines cap
    """

    verdict: str
    path: str  # always normalized relative-to-root
    content: str | None = None
    line_count: int = 0
    truncated: bool = False
    reason: str | None = None


# ---------------------------------------------------------------------------
# Path classification


def _classify(rel_path: str) -> str:
    """Returns one of: 'ok', 'denylist', 'always_refused', 'outside_root'."""
    norm = rel_path.replace("\\", "/").lstrip("./").rstrip()
    if not norm or ".." in norm.split("/"):
        return "outside_root"

    # P.72 — match the always-refused + denylist prefixes CASE-INSENSITIVELY.
    # The operator runs on a case-insensitive filesystem (Windows), so
    # `backend/app/modules/RISK/guardrails.py` resolves to the same file as
    # the denylisted `.../risk/guardrails.py`; a case-sensitive `startswith`
    # let a case-variant slip past the denylist into the `backend/app`
    # allowlist and become writable. Casefolding here only ever REFUSES
    # more paths (tightens the guard), never allows an extra one.
    low = norm.casefold()

    for prefix in ALWAYS_REFUSED_PREFIXES:
        pl = prefix.casefold()
        if low == pl or low.startswith(pl):
            return "always_refused"

    for prefix in DENYLIST_PREFIXES:
        pl = prefix.casefold()
        if low == pl or low.startswith(pl):
            return "denylist"

    for root in ALLOWED_ROOTS:
        if norm in (root, root) or norm.startswith(root + "/"):
            return "ok"
        # exact-file allowlist entries (e.g. "OPERATIONS.md")
        if "/" not in root and norm == root:
            return "ok"

    return "outside_root"


def _resolve_safely(rel_path: str) -> Path | None:
    """Resolve a relative path against project root. Returns None if the
    resolved path escapes the project root (defense in depth on top of
    the `..` string-check).
    """
    root = _project_root()
    candidate = (root / rel_path).resolve()
    try:
        candidate.relative_to(root)
        return candidate
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Public API


def read_file(rel_path: str, *, max_lines: int = 2000) -> FileReadResult:
    """Read a project-relative path with allowlist gating.

    Returns a `FileReadResult` whose `verdict` indicates the outcome.
    Never raises on bad input — all error paths return a typed result.
    """
    norm = rel_path.replace("\\", "/").strip()

    # Empty / clearly invalid input
    if not norm:
        return FileReadResult(verdict="outside_root", path=rel_path,
                              reason="empty path")

    # Reject absolute paths up front — only allow project-relative input
    if norm.startswith("/") or (len(norm) > 1 and norm[1] == ":"):
        return FileReadResult(verdict="outside_root", path=norm,
                              reason="absolute path rejected")

    verdict = _classify(norm)
    if verdict in ("outside_root", "always_refused"):
        return FileReadResult(verdict=verdict, path=norm,
                              reason=f"classified as {verdict}")

    resolved = _resolve_safely(norm)
    if resolved is None:
        return FileReadResult(verdict="outside_root", path=norm,
                              reason="path escapes project root after resolve")
    if not resolved.exists():
        return FileReadResult(verdict="not_found", path=norm)
    if not resolved.is_file():
        return FileReadResult(verdict="not_found", path=norm,
                              reason="not a regular file")

    # `denylist` reads still proceed for DIAGNOSE — caller decides
    # whether to honor the verdict. We return the content + verdict
    # so the caller can audit AND read.

    try:
        text = resolved.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        return FileReadResult(verdict="not_found", path=norm,
                              reason=f"read error: {e}")

    lines = text.splitlines(keepends=True)
    truncated = False
    if len(lines) > max_lines:
        text = "".join(lines[:max_lines])
        truncated = True

    return FileReadResult(
        verdict=verdict,
        path=norm,
        content=text,
        line_count=min(len(lines), max_lines),
        truncated=truncated,
    )


def is_writable_path(rel_path: str) -> tuple[bool, str]:
    """Returns `(allowed_for_write, reason)`.

    The patch applier calls this before writing. Denylist paths
    are refused for write even though they're allowed for read.
    """
    norm = rel_path.replace("\\", "/").strip()
    if not norm:
        return False, "empty path"
    if norm.startswith("/") or (len(norm) > 1 and norm[1] == ":"):
        return False, "absolute path rejected"

    verdict = _classify(norm)
    if verdict == "ok":
        return True, "allowlist"
    return False, verdict
