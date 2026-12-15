"""P.41.B — real `run_vitest` tool.

Runs `pnpm vitest run [selectors] --reporter=dot` from `frontend/`.
Returns `{passed, return_code, output_tail, elapsed_s}`. Selectors
are paths or `-t` patterns; default runs the whole frontend suite
(currently ~134 tests, ~10s wall-clock).
"""
from __future__ import annotations

import asyncio
import contextlib
import shutil
from pathlib import Path

from app.modules.support_agent.tools._dispatch import (
    ToolContext,
    ToolResult,
    register,
)

_FRONTEND_DIR = Path(__file__).resolve().parents[5] / "frontend"
_TAIL_BYTES = 4096


TOOL_SCHEMA = {
    "name": "run_vitest",
    "description": (
        "Run frontend vitest tests via `pnpm vitest run`. Optional "
        "`selectors` filters to specific test files or `-t` patterns. "
        "Returns {passed, return_code, output_tail, elapsed_s}. "
        "Default timeout 180s. Run after frontend/src/ edits."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "selectors": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Test path or `-t pattern` selectors.",
            },
            "timeout_s": {
                "type": "integer",
                "description": "Hard timeout in seconds (10–300). Default 180.",
                "default": 180,
            },
        },
        "required": [],
    },
}


def _resolve_pnpm() -> str | None:
    return shutil.which("pnpm")


async def execute(
    ctx: ToolContext,
    *,
    selectors: list[str] | None = None,
    timeout_s: int = 180,
) -> ToolResult:
    if not _FRONTEND_DIR.is_dir():
        return ToolResult(
            ok=False,
            error=f"frontend directory not found at {_FRONTEND_DIR}",
        )
    pnpm = _resolve_pnpm()
    if pnpm is None:
        return ToolResult(
            ok=False,
            error="pnpm not on PATH — install pnpm or run vitest manually",
        )

    timeout_s = max(10, min(int(timeout_s or 180), 300))

    cmd: list[str] = [pnpm, "vitest", "run", "--reporter=dot"]
    for s in (selectors or []):
        if isinstance(s, str) and s.strip():
            # Refuse path traversal in selectors
            norm = s.replace("\\", "/").strip()
            if ".." in norm.split("/"):
                return ToolResult(
                    ok=False,
                    error=f"refused: selector contains '..': {s!r}",
                )
            cmd.append(s)

    started = asyncio.get_event_loop().time()
    output = b""
    timed_out = False
    proc = None

    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            cwd=str(_FRONTEND_DIR),
        )
        try:
            stdout, _ = await asyncio.wait_for(
                proc.communicate(), timeout=timeout_s,
            )
            output = stdout or b""
        except TimeoutError:
            timed_out = True
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            try:
                stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=10)
                output = stdout or b""
            except TimeoutError:
                pass
    except (OSError, FileNotFoundError) as e:
        return ToolResult(ok=False, error=f"failed to spawn vitest: {e!s}")

    elapsed = asyncio.get_event_loop().time() - started
    rc = proc.returncode if proc and proc.returncode is not None else -1
    tail = output[-_TAIL_BYTES:].decode("utf-8", errors="replace")

    return ToolResult(
        ok=(rc == 0 and not timed_out),
        payload={
            "passed": rc == 0 and not timed_out,
            "return_code": rc,
            "output_tail": tail,
            "elapsed_s": round(elapsed, 2),
            "timed_out": timed_out,
            "n_selectors": len(selectors or []),
        },
        error=(
            f"vitest returned {rc}" + (" (timed out)" if timed_out else "")
            if rc != 0 or timed_out else None
        ),
    )


register("run_vitest", TOOL_SCHEMA, execute)
