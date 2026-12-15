"""P.41.A — Tool-use API for the in-app coding agent.

Each tool is a self-contained module exporting:
  * TOOL_SCHEMA — Anthropic tool-use definition (name, description, input_schema)
  * execute(ctx, **kwargs) -> ToolResult — the implementation

The dispatcher (_dispatch.py) registers all schemas and routes
tool_use blocks from Claude's response to the right handler with
per-tool budget enforcement and audit logging.

P.41.A ships 4 critical tools — the smallest set that proves the
loop works:

  read_file    — read project source for diagnosis
  apply_diff   — apply a unified diff (P.40's existing patch_applier)
  run_pytest   — gate every code change behind tests
  finish       — terminator; Claude calls this to end the session

P.41.B+ adds the rest (write_file, run_tsc, run_vitest,
search_codebase, get_audit_recent, get_health_tasks,
build_installer, soft_reload).
"""
from app.modules.support_agent.tools._dispatch import (
    TOOL_DEFINITIONS,
    ToolBudgets,
    ToolContext,
    ToolResult,
    dispatch,
)

__all__ = [
    "TOOL_DEFINITIONS",
    "ToolBudgets",
    "ToolContext",
    "ToolResult",
    "dispatch",
]
