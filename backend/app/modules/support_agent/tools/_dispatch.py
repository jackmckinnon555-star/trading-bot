"""P.41.A — Tool dispatcher for the agent loop.

Routes tool_use blocks from Claude's response to the right handler.
Enforces per-tool budgets (each tool has a max-calls-per-session
counter). Writes one audit row per call. Catches handler exceptions
and returns them as ToolResult(ok=False, ...) so the agent loop
can show Claude what went wrong without crashing.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import structlog

log = structlog.get_logger("support_agent.tools.dispatch")


@dataclass(slots=True)
class ToolBudgets:
    """Per-tool call budgets for one session. Defaults match
    pivot plan §P.41.4."""

    read_file: int = 50
    write_file: int = 20
    apply_diff: int = 30
    run_pytest: int = 10
    run_tsc: int = 5
    run_vitest: int = 5
    search_codebase: int = 30
    get_audit_recent: int = 20
    get_health_tasks: int = 20
    build_installer: int = 1
    soft_reload: int = 2
    finish: int = 1

    def get(self, name: str) -> int:
        return getattr(self, name, 0)

    def consume(self, name: str) -> bool:
        """Returns True if budget had ≥ 1 left and was decremented."""
        remaining = self.get(name)
        if remaining <= 0:
            return False
        setattr(self, name, remaining - 1)
        return True


@dataclass(slots=True, frozen=True)
class ToolResult:
    """Outcome of a single tool call. `payload` is JSON-serializable."""

    ok: bool
    payload: Any = None
    error: str | None = None


@dataclass(slots=True)
class ToolContext:
    """Carrier passed to every handler. Provides app.state access,
    per-session budgets, and the audit logger."""

    session_id: int | None
    state: Any                  # FastAPI app.state (or test stub)
    budgets: ToolBudgets
    audit_logger: Any = None    # AuditLogger or None
    mode: str = "DEMO"          # snapshot at session start; refused tools check this
    apply_results: list = field(default_factory=list)  # ApplyResult stash for revert

    async def audit(self, action: str, payload: dict[str, Any] | None = None) -> None:
        if self.audit_logger is None:
            return
        try:
            await self.audit_logger.record(
                action=action,
                user="support_agent",
                payload={"session_id": self.session_id, **(payload or {})},
            )
        except Exception as e:
            log.warning("tool_dispatch.audit_err", action=action, err=str(e))


# ---------------------------------------------------------------------------
# Handler registry — populated by tool modules importing into the dispatcher

ToolHandler = Callable[..., Awaitable[ToolResult]]

_HANDLERS: dict[str, ToolHandler] = {}
_SCHEMAS: list[dict[str, Any]] = []


def register(name: str, schema: dict[str, Any], handler: ToolHandler) -> None:
    """Tool modules call this on import to wire themselves into the dispatcher."""
    _HANDLERS[name] = handler
    _SCHEMAS.append(schema)


def TOOL_DEFINITIONS() -> list[dict[str, Any]]:  # noqa: N802 — Anthropic naming
    """Return the registered Anthropic-formatted tool schemas. Called by
    the agent loop when building the messages.create() call."""
    # Lazy-import the tool modules so registration runs once.
    from app.modules.support_agent.tools import (  # noqa: F401
        apply_diff,
        build_installer,
        finish,
        get_audit_recent,
        get_health_tasks,
        read_file,
        run_pytest,
        # P.41.A.3 — schema-only stubs; real impls land in P.41.B.
        run_tsc,
        run_vitest,
        search_codebase,
        soft_reload,
        write_file,
    )
    return list(_SCHEMAS)


    # P.41.B — trust gradient. Write-side tools refused in LIVE.
    # The agent can still DIAGNOSE (read_file / search_codebase /
    # get_audit_recent / get_health_tasks) in LIVE, but anything
    # that mutates code or files routes through pending_review's
    # SUPPORT_PATCH HITL flow instead.
LIVE_REFUSED_TOOLS: frozenset[str] = frozenset({
    "write_file",
    "apply_diff",
    "run_pytest",        # subprocess writes coverage/cache files
    "run_tsc",           # subprocess
    "run_vitest",        # subprocess
    "build_installer",   # writes dist/, takes minutes
    "soft_reload",       # invalidates UI caches; not safe mid-LIVE
})


async def dispatch(ctx: ToolContext, name: str, args: dict[str, Any]) -> ToolResult:
    """Route a tool_use block to the registered handler.

    Order of operations:
      1. Lookup handler — unknown name → ok=False, "unknown tool"
      2. Trust gradient — refuse mutating tools when MODE=LIVE
      3. Budget check — exhausted → ok=False, audit row, no decrement
      4. Decrement budget BEFORE calling — refuses replay attacks
      5. Call handler — exceptions caught + reported as ok=False
      6. Audit the call (regardless of outcome)
    """
    # Lazy-import to ensure tools are registered
    TOOL_DEFINITIONS()

    handler = _HANDLERS.get(name)
    if handler is None:
        await ctx.audit("SUPPORT_AGENT_TOOL_UNKNOWN", {"name": name})
        return ToolResult(ok=False, error=f"unknown tool: {name}")

    # P.41.B trust gradient
    if (ctx.mode or "").upper() == "LIVE" and name in LIVE_REFUSED_TOOLS:
        await ctx.audit(
            "SUPPORT_AGENT_TOOL_REFUSED_LIVE_MODE",
            {"name": name},
        )
        return ToolResult(
            ok=False,
            error=(
                f"refused: {name} is not allowed in LIVE mode. "
                "Switch to DEMO/PAPER, or queue a SUPPORT_PATCH proposal "
                "via /api/support/propose-patch for HITL review."
            ),
        )

    if not ctx.budgets.consume(name):
        await ctx.audit("SUPPORT_AGENT_TOOL_BUDGET_EXCEEDED", {"name": name})
        return ToolResult(ok=False, error=f"budget exceeded for {name}")

    try:
        result = await handler(ctx, **args)
    except TypeError as e:
        # Schema mismatch — Claude sent unexpected kwargs
        await ctx.audit("SUPPORT_AGENT_TOOL_BAD_ARGS",
                        {"name": name, "err": str(e)[:200]})
        return ToolResult(ok=False, error=f"bad args: {e!s}")
    except Exception as e:
        log.exception("tool_dispatch.handler_err", name=name)
        await ctx.audit("SUPPORT_AGENT_TOOL_HANDLER_ERROR",
                        {"name": name, "err": str(e)[:200]})
        return ToolResult(ok=False, error=f"handler error: {e!s}")

    # Successful call — audit with outcome
    await ctx.audit(
        "SUPPORT_AGENT_TOOL_CALLED",
        {"name": name, "ok": result.ok,
         "error": result.error[:200] if result.error else None},
    )
    return result
