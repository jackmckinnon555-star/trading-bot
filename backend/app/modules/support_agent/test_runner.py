"""P.40 — Async pytest runner for support-agent patch validation.

After a patch applies, this module runs the test suite as a
subprocess and reports whether everything still passes. The result
gates whether the patch sticks or rolls back.

Pattern mirrors `app/api/backtest.py:201` (async create_subprocess_exec).

Returns a `TestRunResult` with `(passed, failed, return_code, output_tail)`.
We capture the LAST 4 KB of stdout+stderr so the operator UI can
display it when a patch is rejected by failing tests.
"""
from __future__ import annotations

import asyncio
import contextlib
import sys
from dataclasses import dataclass
from pathlib import Path

# Tail size cap for surfaced output in the UI
_TAIL_BYTES = 4096


@dataclass(slots=True, frozen=True)
class TestRunResult:
    return_code: int
    passed: bool        # True iff return_code == 0
    output_tail: str    # last ~4 KB of combined stdout+stderr
    elapsed_s: float
    timed_out: bool = False


async def run_pytest(
    *,
    selectors: list[str] | None = None,
    timeout_s: int = 300,
) -> TestRunResult:
    """Run pytest as a subprocess. `selectors` may be a list of test
    paths or `-k` patterns; default = run the whole `backend/tests/`
    suite quietly.

    Times out after `timeout_s` seconds — kills the process and
    returns `timed_out=True`. Default timeout is 5 minutes (the full
    backend suite finishes in ~3 minutes on dev hardware).
    """
    backend_root = Path(__file__).resolve().parents[3]  # backend/

    cmd = [
        sys.executable,
        "-m", "pytest",
        "-q",
        "--no-header",
        "--tb=line",
    ]
    if selectors:
        cmd.extend(selectors)
    else:
        cmd.append("tests")

    started = asyncio.get_event_loop().time()
    timed_out = False
    proc = None
    output = b""

    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            cwd=str(backend_root),
        )
        try:
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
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
        return TestRunResult(
            return_code=-1,
            passed=False,
            output_tail=f"failed to start pytest: {e!r}",
            elapsed_s=0.0,
            timed_out=False,
        )

    elapsed = asyncio.get_event_loop().time() - started
    rc = proc.returncode if proc and proc.returncode is not None else -1
    tail = output[-_TAIL_BYTES:].decode("utf-8", errors="replace")
    return TestRunResult(
        return_code=rc,
        passed=(rc == 0 and not timed_out),
        output_tail=tail,
        elapsed_s=elapsed,
        timed_out=timed_out,
    )
