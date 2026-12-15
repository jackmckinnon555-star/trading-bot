"""P.41.B — real `build_installer` tool.

Runs the canonical ship sequence:
  1. pnpm build (frontend → backend/app/web_static)
  2. uv run pyinstaller tra_trading.spec --clean --noconfirm
  3. ISCC.exe installer/tra_trading.iss
  4. SHA-256 → dist/TraTrading-Setup.SHA256SUMS

Refused in LIVE mode. Rate-limited 1/hour globally (uses
`app.state.support_agent_last_build_ts`). Each step has its own
timeout; a step failure short-circuits with the output tail
attached so Claude can diagnose.

Returns `{ok, sha256, dist_size_bytes, steps[], elapsed_s}`.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path

from app.modules.support_agent.file_reader import _project_root
from app.modules.support_agent.tools._dispatch import (
    ToolContext,
    ToolResult,
    register,
)

_TAIL_BYTES = 4096
_RATE_LIMIT_SECONDS = 3600  # 1/hour globally


TOOL_SCHEMA = {
    "name": "build_installer",
    "description": (
        "Rebuild the friend-shareable installer end-to-end: pnpm build "
        "→ pyinstaller → Inno Setup → SHA-256. Refused in LIVE mode. "
        "Rate-limited 1/hour globally (~3 min wall-clock per call). "
        "Returns {ok, sha256, dist_size_bytes, steps, elapsed_s}."
    ),
    "input_schema": {
        "type": "object",
        "properties": {},
        "required": [],
    },
}


def _resolve_iscc() -> Path | None:
    """ISCC.exe ships with Inno Setup 6 on Windows. Try common
    install locations + PATH fallback."""
    if sys.platform != "win32":
        return None
    candidates = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Inno Setup 6" / "ISCC.exe",
        Path("C:/Program Files (x86)/Inno Setup 6/ISCC.exe"),
        Path("C:/Program Files/Inno Setup 6/ISCC.exe"),
    ]
    for c in candidates:
        try:
            if c.is_file():
                return c
        except OSError:
            continue
    via_path = shutil.which("ISCC.exe") or shutil.which("ISCC")
    return Path(via_path) if via_path else None


def _resolve_pnpm() -> str | None:
    return shutil.which("pnpm")


async def _run(cmd: list[str], cwd: Path, *, timeout_s: int) -> tuple[int, str, bool]:
    """Run a subprocess, return (rc, output_tail, timed_out)."""
    output = b""
    timed_out = False
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            cwd=str(cwd),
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
        rc = proc.returncode if proc.returncode is not None else -1
    except (OSError, FileNotFoundError) as e:
        return -1, f"spawn error: {e!s}", False
    tail = output[-_TAIL_BYTES:].decode("utf-8", errors="replace")
    return rc, tail, timed_out


async def execute(ctx: ToolContext) -> ToolResult:
    if ctx.mode == "LIVE":
        return ToolResult(
            ok=False, error="refused: build_installer is refused in LIVE mode",
        )

    # Rate limit: 1/hour globally across the whole app
    state = ctx.state
    now = datetime.now(UTC)
    if state is not None:
        last = getattr(state, "support_agent_last_build_ts", None)
        if isinstance(last, datetime):
            delta = (now - last).total_seconds()
            if delta < _RATE_LIMIT_SECONDS:
                wait_s = int(_RATE_LIMIT_SECONDS - delta)
                return ToolResult(
                    ok=False,
                    error=(
                        f"rate limited (1/hr): wait {wait_s}s before "
                        f"another build_installer call"
                    ),
                )

    root = _project_root()
    frontend_dir = root / "frontend"
    backend_dir = root / "backend"
    installer_iss = root / "installer" / "tra_trading.iss"
    dist_setup = root / "dist" / "TraTrading-Setup.exe"

    if not frontend_dir.is_dir() or not backend_dir.is_dir():
        return ToolResult(
            ok=False,
            error=f"project layout not found at {root}",
        )

    pnpm = _resolve_pnpm()
    if pnpm is None:
        return ToolResult(ok=False, error="pnpm not on PATH")

    iscc = _resolve_iscc()
    if iscc is None:
        return ToolResult(
            ok=False,
            error="ISCC.exe (Inno Setup 6) not found; install it or build manually",
        )

    started = asyncio.get_event_loop().time()
    steps: list[dict] = []

    # Step 1 — pnpm build
    rc, tail, timed_out = await _run(
        [pnpm, "build"], frontend_dir, timeout_s=240,
    )
    steps.append({"name": "pnpm build", "rc": rc, "ok": rc == 0 and not timed_out,
                  "output_tail": tail[-1500:]})
    if rc != 0 or timed_out:
        return ToolResult(
            ok=False,
            error=f"pnpm build failed (rc={rc}, timeout={timed_out})",
            payload={"steps": steps},
        )

    # Step 2 — pyinstaller
    rc, tail, timed_out = await _run(
        [sys.executable, "-m", "PyInstaller", "tra_trading.spec",
         "--clean", "--noconfirm"],
        backend_dir, timeout_s=600,
    )
    steps.append({"name": "pyinstaller", "rc": rc, "ok": rc == 0 and not timed_out,
                  "output_tail": tail[-1500:]})
    if rc != 0 or timed_out:
        return ToolResult(
            ok=False,
            error=f"pyinstaller failed (rc={rc}, timeout={timed_out})",
            payload={"steps": steps},
        )

    # Step 3 — Inno Setup
    rc, tail, timed_out = await _run(
        [str(iscc), str(installer_iss)], root, timeout_s=180,
    )
    steps.append({"name": "iscc", "rc": rc, "ok": rc == 0 and not timed_out,
                  "output_tail": tail[-1500:]})
    if rc != 0 or timed_out:
        return ToolResult(
            ok=False,
            error=f"ISCC failed (rc={rc}, timeout={timed_out})",
            payload={"steps": steps},
        )

    # Step 4 — SHA-256
    if not dist_setup.is_file():
        return ToolResult(
            ok=False,
            error=f"installer not found at {dist_setup} after ISCC",
            payload={"steps": steps},
        )
    try:
        data = dist_setup.read_bytes()
    except OSError as e:
        return ToolResult(
            ok=False,
            error=f"could not read installer: {e!s}",
            payload={"steps": steps},
        )
    sha = hashlib.sha256(data).hexdigest()
    sums_path = dist_setup.with_suffix(".SHA256SUMS")
    try:
        sums_path.write_text(sha + "\n", encoding="utf-8")
    except OSError as e:
        return ToolResult(
            ok=False,
            error=f"could not write SHA256SUMS: {e!s}",
            payload={"steps": steps, "sha256": sha},
        )
    steps.append({"name": "sha256", "rc": 0, "ok": True, "sha256": sha,
                  "size_bytes": len(data)})

    # Persist rate-limit timestamp
    if state is not None:
        state.support_agent_last_build_ts = now

    elapsed = asyncio.get_event_loop().time() - started

    return ToolResult(
        ok=True,
        payload={
            "sha256": sha,
            "dist_size_bytes": len(data),
            "elapsed_s": round(elapsed, 1),
            "steps": steps,
        },
    )


register("build_installer", TOOL_SCHEMA, execute)
