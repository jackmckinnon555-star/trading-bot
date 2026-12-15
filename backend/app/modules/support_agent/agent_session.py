"""P.41.A — Tool-use loop orchestrator (Claude-Code-in-the-Box).

Replaces P.40's one-shot `agent.SupportAgent.diagnose()` /
`propose_patch()` with a multi-turn tool-use loop.

The loop:

  1. Send system prompt + messages history + tool catalog to Anthropic
  2. Read response:
     - `tool_use` blocks → dispatch each tool; collect results
     - `text` blocks → stream to operator (live UI; not yet wired in P.41.A)
  3. Append (assistant turn) + (user-tool-results turn) to history
  4. Repeat until `finish` is called OR a budget is exhausted

Budgets:
  - Total tokens (input + output) ≤ max_tokens (default 100,000)
  - Wall-clock ≤ max_seconds (default 300 = 5 min)
  - Per-tool call counter via ToolBudgets

Outcome: an `AgentSessionOutcome` with status + summary + applied
patches. The session row in `agent_sessions` is updated throughout.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import structlog

from app.modules.support_agent.tools._dispatch import (
    TOOL_DEFINITIONS,
    ToolBudgets,
    ToolContext,
    dispatch,
)

log = structlog.get_logger("support_agent.agent_session")


# ---------------------------------------------------------------------------
# Outcome


@dataclass(slots=True)
class AgentSessionOutcome:
    status: str             # "fixed" | "could_not_fix" | "needs_operator" |
                            # "aborted" | "token_budget_exceeded" |
                            # "time_budget_exceeded" | "tool_call_budget_exceeded" |
                            # "no_finish_called"
                            # (must stay within ck_agent_sessions_status)
    summary: str
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    tool_calls_made: int = 0
    files_modified: list[str] = field(default_factory=list)
    finished_at: str = ""
    elapsed_s: float = 0.0


# ---------------------------------------------------------------------------
# Loop


class AgentSession:
    """One tool-use loop iteration. Construct → run() → outcome.

    Stateless across calls — every run is a fresh session. Persistence
    + WS streaming live in higher layers (api/support.py + WS broadcaster).
    """

    def __init__(
        self,
        *,
        anthropic_client,             # AnthropicClient (or stub w/ messages_create_with_tools)
        system_prompt: str,
        request_text: str,
        session_id: int | None = None,
        audit_logger=None,
        max_tokens: int = 100_000,
        max_seconds: int = 300,
        max_tool_calls: int = 200,
        budgets: ToolBudgets | None = None,
        feature: str = "support_agent",
        per_call_max_tokens: int = 4096,
        state: Any = None,
        mode: str = "DEMO",
        on_event=None,                # async callback for streaming UI
        budget_check=None,            # async () -> bool; False stops the loop
    ) -> None:
        self.anthropic = anthropic_client
        self.system_prompt = system_prompt
        self.request_text = request_text
        self.session_id = session_id
        self.audit = audit_logger
        self.max_tokens = max_tokens
        self.max_seconds = max_seconds
        self.max_tool_calls = max_tool_calls
        self.budgets = budgets or ToolBudgets()
        self.feature = feature
        self.per_call_max_tokens = per_call_max_tokens
        self.state = state
        self.mode = mode
        self.on_event = on_event  # async fn(event_dict) -> None
        self.budget_check = budget_check

    async def _emit(self, kind: str, payload: dict[str, Any]) -> None:
        if self.on_event is None:
            return
        try:
            await self.on_event({"kind": kind, **payload})
        except Exception as e:
            log.warning("agent_session.emit_err", kind=kind, err=str(e))

    async def _audit(self, action: str, payload: dict[str, Any] | None = None) -> None:
        if self.audit is None:
            return
        try:
            await self.audit.record(
                action=action,
                user="support_agent",
                payload={"session_id": self.session_id, **(payload or {})},
            )
        except Exception as e:
            log.warning("agent_session.audit_err", action=action, err=str(e))

    async def run(self) -> AgentSessionOutcome:
        """Execute the loop. Returns outcome regardless of success."""
        started = time.monotonic()
        await self._audit("SUPPORT_AGENT_SESSION_STARTED", {
            "request_text": self.request_text[:300],
            "mode": self.mode,
        })
        await self._emit("session_started", {
            "request_text": self.request_text,
            "mode": self.mode,
        })

        ctx = ToolContext(
            session_id=self.session_id,
            state=self.state,
            budgets=self.budgets,
            audit_logger=self.audit,
            mode=self.mode,
        )

        # Conversation messages (Anthropic Messages API shape)
        messages: list[dict[str, Any]] = [
            {"role": "user", "content": self.request_text}
        ]

        tools = TOOL_DEFINITIONS()

        tokens_in = 0
        tokens_out = 0
        cost_usd = 0.0
        tool_calls_made = 0
        outcome: AgentSessionOutcome | None = None

        while True:
            # Time budget check
            elapsed = time.monotonic() - started
            if elapsed > self.max_seconds:
                outcome = AgentSessionOutcome(
                    status="time_budget_exceeded",
                    summary=f"5-minute wall-clock limit hit after {elapsed:.0f}s.",
                )
                break

            # Token budget check
            if tokens_in + tokens_out > self.max_tokens:
                outcome = AgentSessionOutcome(
                    status="token_budget_exceeded",
                    summary=f"Token budget hit at {tokens_in + tokens_out} total.",
                )
                break

            # Tool-call budget check
            if tool_calls_made > self.max_tool_calls:
                outcome = AgentSessionOutcome(
                    status="tool_call_budget_exceeded",
                    summary=f"Tool-call budget hit at {tool_calls_made}.",
                )
                break

            # LLM budget check before every call, so a session that reaches
            # the support_agent cap, or loses its spend record, stops.
            if self.budget_check is not None:
                try:
                    allowed = bool(await self.budget_check())
                except Exception as e:  # noqa: BLE001 — fail closed
                    log.warning("agent_session.budget_check_err", err=str(e))
                    allowed = False
                if not allowed:
                    # `aborted`: the agent_sessions CHECK constraint allows
                    # no budget-specific status, and an unlisted one fails
                    # the finalize write, leaving the session `active`.
                    outcome = AgentSessionOutcome(
                        status="aborted",
                        summary=(
                            "Stopped: the support agent's LLM budget refused the next "
                            "call (cap reached, or the spend record couldn't be read)."
                        ),
                    )
                    break

            # Anthropic call
            resp = await self.anthropic.messages_create_with_tools(
                system_prompt=self.system_prompt,
                messages=messages,
                tools=tools,
                max_tokens=self.per_call_max_tokens,
                temperature=0.2,
                feature=self.feature,
            )
            if resp is None:
                outcome = AgentSessionOutcome(
                    status="could_not_fix",
                    summary="Anthropic API unavailable.",
                )
                break

            # Accumulate usage
            usage = getattr(resp, "usage", None)
            if usage is not None:
                tokens_in += int(getattr(usage, "input_tokens", 0) or 0)
                tokens_out += int(getattr(usage, "output_tokens", 0) or 0)

            # Stop condition: end_turn without finish — synthetic nudge
            stop_reason = getattr(resp, "stop_reason", None)

            # Walk content blocks
            content_blocks = list(resp.content or [])
            tool_use_blocks = [b for b in content_blocks if getattr(b, "type", None) == "tool_use"]
            text_blocks = [b for b in content_blocks if getattr(b, "type", None) == "text"]

            for tb in text_blocks:
                txt = getattr(tb, "text", "") or ""
                if txt.strip():
                    await self._emit("assistant_text", {"text": txt})

            if not tool_use_blocks:
                # Claude ended turn without calling finish
                if stop_reason == "end_turn":
                    # Push synthetic nudge once; if Claude STILL doesn't call
                    # finish on the next turn, terminate as no_finish.
                    nudged = any(
                        m.get("role") == "user"
                        and isinstance(m.get("content"), str)
                        and "[system] please call finish" in m["content"]
                        for m in messages
                    )
                    if nudged:
                        outcome = AgentSessionOutcome(
                            status="no_finish_called",
                            summary="Claude ended turn without calling finish twice.",
                        )
                        break
                    messages.append({
                        "role": "assistant",
                        "content": [{"type": "text", "text": (text_blocks[0].text if text_blocks else "(no output)")}],
                    })
                    messages.append({
                        "role": "user",
                        "content": (
                            "[system] please call finish(status=..., summary=...) "
                            "to terminate the session."
                        ),
                    })
                    continue
                outcome = AgentSessionOutcome(
                    status="could_not_fix",
                    summary=f"Unexpected stop_reason: {stop_reason}",
                )
                break

            # Dispatch each tool call
            tool_results_for_user_turn: list[dict[str, Any]] = []
            session_finished = False
            finish_payload: dict[str, Any] | None = None

            for tb in tool_use_blocks:
                tool_calls_made += 1
                name = getattr(tb, "name", "")
                args = dict(getattr(tb, "input", {}) or {})
                tool_use_id = getattr(tb, "id", "") or ""

                await self._emit("tool_call", {
                    "tool": name, "args": args, "call_id": tool_use_id,
                })

                t0 = time.monotonic()
                result = await dispatch(ctx, name, args)
                duration_ms = int((time.monotonic() - t0) * 1000)

                # Special-case finish: capture and stop after this turn
                if name == "finish" and result.ok:
                    session_finished = True
                    finish_payload = result.payload or {}

                # Build tool_result block for the user-role turn
                if result.ok:
                    content_str = json.dumps(result.payload, default=str)[:8000]
                else:
                    content_str = f"ERROR: {result.error or 'unknown'}"

                tool_results_for_user_turn.append({
                    "type": "tool_result",
                    "tool_use_id": tool_use_id,
                    "content": content_str,
                    "is_error": not result.ok,
                })

                await self._emit("tool_result", {
                    "call_id": tool_use_id,
                    "ok": result.ok,
                    "preview": content_str[:300],
                    "duration_ms": duration_ms,
                    "error": result.error,
                })

            # Append assistant turn (the message containing tool_use blocks)
            messages.append({
                "role": "assistant",
                "content": [
                    _block_to_dict(b) for b in content_blocks
                ],
            })
            # Append user turn with tool_results
            messages.append({
                "role": "user",
                "content": tool_results_for_user_turn,
            })

            if session_finished and finish_payload:
                outcome = AgentSessionOutcome(
                    status=str(finish_payload.get("status", "fixed")),
                    summary=str(finish_payload.get("summary", "(no summary)")),
                )
                break

        elapsed_total = time.monotonic() - started
        finished_at = datetime.now(UTC).isoformat()

        # Files modified across the session — collected from any apply_diff
        # tool calls that stashed results on the context.
        files_modified: list[str] = []
        for r in ctx.apply_results:
            files_modified.extend(
                f.path for f in r.files if getattr(f, "applied", False)
            )

        if outcome is None:
            outcome = AgentSessionOutcome(
                status="could_not_fix",
                summary="Loop exited unexpectedly.",
            )

        outcome.tokens_in = tokens_in
        outcome.tokens_out = tokens_out
        outcome.cost_usd = cost_usd  # populated by cost_recorder upstream; left as 0 here
        outcome.tool_calls_made = tool_calls_made
        outcome.files_modified = files_modified
        outcome.finished_at = finished_at
        outcome.elapsed_s = elapsed_total

        await self._audit("SUPPORT_AGENT_SESSION_FINISHED", {
            "status": outcome.status,
            "summary": outcome.summary[:500],
            "tokens_in": tokens_in,
            "tokens_out": tokens_out,
            "tool_calls_made": tool_calls_made,
            "elapsed_s": round(elapsed_total, 2),
            "files_modified": files_modified,
        })
        await self._emit("session_finished", {
            "status": outcome.status,
            "summary": outcome.summary,
            "tokens_in": tokens_in,
            "tokens_out": tokens_out,
            "tool_calls_made": tool_calls_made,
            "elapsed_s": round(elapsed_total, 2),
            "files_modified": files_modified,
        })

        return outcome


def _block_to_dict(block) -> dict[str, Any]:
    """Best-effort serialization of an Anthropic content block to the
    dict shape the API expects on round-trip. Handles both real SDK
    objects + test stubs (attribute access OR dict access)."""
    if isinstance(block, dict):
        return dict(block)
    btype = getattr(block, "type", None)
    if btype == "text":
        return {"type": "text", "text": getattr(block, "text", "")}
    if btype == "tool_use":
        return {
            "type": "tool_use",
            "id": getattr(block, "id", ""),
            "name": getattr(block, "name", ""),
            "input": dict(getattr(block, "input", {}) or {}),
        }
    # Unknown block — pass through best-effort
    return {"type": btype or "unknown"}
