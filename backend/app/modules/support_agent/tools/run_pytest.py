"""P.41.A — `run_pytest` tool. Wraps `support_agent.test_runner.run_pytest`.

Runs the backend test suite (or a subset via selectors) as a
subprocess. Returns pass/fail + a tail of output. The agent loop
typically calls this immediately after `apply_diff` to gate the
edit before declaring victory.
"""
from __future__ import annotations

from app.modules.support_agent.test_runner import run_pytest as _run
from app.modules.support_agent.tools._dispatch import (
    ToolContext,
    ToolResult,
    register,
)

TOOL_SCHEMA = {
    "name": "run_pytest",
    "description": (
        "Run pytest from the backend/ root. Pass `selectors` to "
        "narrow scope (e.g. ['tests/unit/test_foo.py'] or "
        "['-k', 'foo_pattern']). Default = full suite. "
        "Returns {passed, return_code, output_tail (~4KB), elapsed_s}. "
        "Use this as the gate after every code change before calling "
        "finish(status='fixed')."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "selectors": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Optional pytest selectors. Tests files, "
                    "node ids, or `-k EXPR` patterns."
                ),
                "default": [],
            },
            "timeout_s": {
                "type": "integer",
                "description": "Hard timeout in seconds. Default 120; max 300.",
                "default": 120,
            },
        },
        "required": [],
    },
}


async def execute(
    ctx: ToolContext,
    *,
    selectors: list[str] | None = None,
    timeout_s: int = 120,
) -> ToolResult:
    timeout_s = max(10, min(int(timeout_s or 120), 300))
    result = await _run(
        selectors=list(selectors) if selectors else None,
        timeout_s=timeout_s,
    )
    return ToolResult(
        ok=result.passed,
        payload={
            "passed": result.passed,
            "return_code": result.return_code,
            "elapsed_s": round(result.elapsed_s, 2),
            "timed_out": result.timed_out,
            "output_tail": result.output_tail,
        },
        error=None if result.passed else (
            f"timeout after {timeout_s}s" if result.timed_out
            else f"pytest rc={result.return_code}"
        ),
    )


register("run_pytest", TOOL_SCHEMA, execute)
