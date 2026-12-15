"""P.41.A — agent_session tool-use loop tests.

Mocks AnthropicClient.messages_create_with_tools() with a programmable
script of responses, then drives the loop and asserts:
  * tool_use → dispatch → tool_result → next anthropic call
  * finish() terminates
  * budgets enforced (token / time / tool_call)
  * synthetic nudge fires once on no-finish, then terminates
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest

from app.modules.support_agent.agent_session import AgentSession
from app.modules.support_agent.tools._dispatch import ToolBudgets


# ---------------------------------------------------------------------------
# Mock Anthropic SDK shape (just enough surface for the loop)


@dataclass
class _Block:
    type: str
    text: str = ""
    id: str = ""
    name: str = ""
    input: dict[str, Any] | None = None


@dataclass
class _Usage:
    input_tokens: int = 100
    output_tokens: int = 50
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0


@dataclass
class _Resp:
    content: list[_Block]
    stop_reason: str = "tool_use"
    usage: _Usage = None  # type: ignore[assignment]


class FakeAnthropic:
    """Programmable Anthropic stub. Construct with a list of `_Resp`
    objects; each call to `messages_create_with_tools` pops the next.
    """

    def __init__(self, responses: list[_Resp]):
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    @property
    def available(self) -> bool:
        return True

    async def messages_create_with_tools(self, **kwargs):
        self.calls.append(kwargs)
        if not self._responses:
            return None
        resp = self._responses.pop(0)
        if resp.usage is None:
            resp.usage = _Usage()
        return resp


# ---------------------------------------------------------------------------
# Tests


@pytest.mark.asyncio
async def test_loop_calls_finish_and_terminates():
    """Single-turn happy path: Claude calls finish, loop exits cleanly."""
    anthro = FakeAnthropic([
        _Resp(
            content=[_Block(
                type="tool_use",
                id="toolu_1",
                name="finish",
                input={"status": "fixed", "summary": "all good"},
            )],
            stop_reason="tool_use",
        ),
    ])
    sess = AgentSession(
        anthropic_client=anthro,
        system_prompt="x" * 1100,  # cache-eligible
        request_text="fix the thing",
    )
    outcome = await sess.run()
    assert outcome.status == "fixed"
    assert "all good" in outcome.summary
    assert outcome.tool_calls_made == 1
    assert len(anthro.calls) == 1


@pytest.mark.asyncio
async def test_loop_handles_read_file_then_finish():
    """Two-turn: Claude reads a file (which exists in this repo),
    then calls finish."""
    anthro = FakeAnthropic([
        _Resp(content=[_Block(
            type="tool_use", id="toolu_1",
            name="read_file",
            input={"path": "README.md", "start_line": 1, "end_line": 5},
        )]),
        _Resp(content=[_Block(
            type="tool_use", id="toolu_2",
            name="finish",
            input={"status": "fixed", "summary": "read it"},
        )]),
    ])
    sess = AgentSession(
        anthropic_client=anthro,
        system_prompt="x" * 1100,
        request_text="read readme",
    )
    outcome = await sess.run()
    assert outcome.status == "fixed"
    assert outcome.tool_calls_made == 2
    assert len(anthro.calls) == 2

    # Second call's messages should include the assistant's tool_use
    # turn AND a user turn with the tool_result block.
    second_call_msgs = anthro.calls[1]["messages"]
    assert any(
        isinstance(m["content"], list)
        and any(c.get("type") == "tool_result" for c in m["content"])
        for m in second_call_msgs
    )


@pytest.mark.asyncio
async def test_loop_terminates_on_no_finish_after_synthetic_nudge():
    """If Claude ends turn with text only (no tool calls), the loop
    pushes a synthetic nudge once. If Claude STILL doesn't call finish
    on the next turn, terminate as `no_finish_called`."""
    anthro = FakeAnthropic([
        _Resp(content=[_Block(type="text", text="I'm done?")],
              stop_reason="end_turn"),
        _Resp(content=[_Block(type="text", text="still done")],
              stop_reason="end_turn"),
    ])
    sess = AgentSession(
        anthropic_client=anthro,
        system_prompt="x" * 1100,
        request_text="x",
    )
    outcome = await sess.run()
    assert outcome.status == "no_finish_called"
    assert len(anthro.calls) == 2  # nudge then give up


@pytest.mark.asyncio
async def test_loop_terminates_when_anthropic_returns_none():
    anthro = FakeAnthropic([])  # empty queue → returns None
    sess = AgentSession(
        anthropic_client=anthro,
        system_prompt="x" * 1100,
        request_text="x",
    )
    outcome = await sess.run()
    assert outcome.status == "could_not_fix"
    assert "unavailable" in outcome.summary.lower()


@pytest.mark.asyncio
async def test_loop_token_budget_enforced():
    """Pre-load a response that itself doesn't exceed budget, but the
    second call should be refused because cumulative tokens exceeded."""
    anthro = FakeAnthropic([
        _Resp(
            content=[_Block(
                type="tool_use", id="toolu_1",
                name="read_file",
                input={"path": "README.md"},
            )],
            usage=_Usage(input_tokens=60_000, output_tokens=50_000),
        ),
        _Resp(content=[_Block(
            type="tool_use", id="toolu_2",
            name="finish",
            input={"status": "fixed", "summary": "won't reach"},
        )]),
    ])
    sess = AgentSession(
        anthropic_client=anthro,
        system_prompt="x" * 1100,
        request_text="x",
        max_tokens=100_000,
    )
    outcome = await sess.run()
    assert outcome.status == "token_budget_exceeded"


@pytest.mark.asyncio
async def test_loop_tool_call_budget_enforced():
    """Force max_tool_calls=2; loop terminates after exceeding."""
    # 5 read_file responses, no finish — each iteration burns 1 tool call
    anthro = FakeAnthropic([
        _Resp(content=[_Block(
            type="tool_use", id=f"toolu_{i}",
            name="read_file",
            input={"path": "README.md", "start_line": 1, "end_line": 1},
        )])
        for i in range(5)
    ])
    sess = AgentSession(
        anthropic_client=anthro,
        system_prompt="x" * 1100,
        request_text="x",
        max_tool_calls=2,
    )
    outcome = await sess.run()
    assert outcome.status == "tool_call_budget_exceeded"


@pytest.mark.asyncio
async def test_loop_per_tool_budget_enforced_via_dispatcher():
    """Dispatcher refuses tool calls beyond per-tool budget. Call
    `read_file` 3 times with budget=2 → third call returns ok=False
    and an error in the tool_result; Claude continues."""
    anthro = FakeAnthropic([
        _Resp(content=[_Block(
            type="tool_use", id="t1",
            name="read_file",
            input={"path": "README.md"},
        )]),
        _Resp(content=[_Block(
            type="tool_use", id="t2",
            name="read_file",
            input={"path": "README.md"},
        )]),
        _Resp(content=[_Block(
            type="tool_use", id="t3",
            name="read_file",
            input={"path": "README.md"},
        )]),
        _Resp(content=[_Block(
            type="tool_use", id="t_finish",
            name="finish",
            input={"status": "fixed", "summary": "done after budget"},
        )]),
    ])
    budgets = ToolBudgets(read_file=2)  # only 2 calls allowed
    sess = AgentSession(
        anthropic_client=anthro,
        system_prompt="x" * 1100,
        request_text="x",
        budgets=budgets,
    )
    outcome = await sess.run()
    assert outcome.status == "fixed"
    # 4 tool calls attempted; the 3rd was rejected by the dispatcher
    assert outcome.tool_calls_made == 4


@pytest.mark.asyncio
async def test_event_callback_emitted():
    """on_event is called for session_started / tool_call / tool_result / session_finished."""
    events: list[dict] = []

    async def on_evt(e):
        events.append(e)

    anthro = FakeAnthropic([
        _Resp(content=[_Block(
            type="tool_use", id="t1",
            name="finish",
            input={"status": "fixed", "summary": "x"},
        )]),
    ])
    sess = AgentSession(
        anthropic_client=anthro,
        system_prompt="x" * 1100,
        request_text="x",
        on_event=on_evt,
    )
    await sess.run()
    kinds = [e["kind"] for e in events]
    assert "session_started" in kinds
    assert "tool_call" in kinds
    assert "tool_result" in kinds
    assert "session_finished" in kinds


@pytest.mark.asyncio
async def test_audit_rows_written():
    """SUPPORT_AGENT_SESSION_STARTED + tool calls + SUPPORT_AGENT_SESSION_FINISHED audited."""
    audited: list[tuple[str, dict]] = []

    class FakeAudit:
        async def record(self, *, action, user="system", payload=None):
            audited.append((action, dict(payload or {})))

    anthro = FakeAnthropic([
        _Resp(content=[_Block(
            type="tool_use", id="t1",
            name="finish",
            input={"status": "fixed", "summary": "x"},
        )]),
    ])
    sess = AgentSession(
        anthropic_client=anthro,
        system_prompt="x" * 1100,
        request_text="x",
        audit_logger=FakeAudit(),
    )
    await sess.run()
    actions = [a for a, _ in audited]
    assert "SUPPORT_AGENT_SESSION_STARTED" in actions
    assert "SUPPORT_AGENT_SESSION_FINISHED" in actions
    assert "SUPPORT_AGENT_TOOL_CALLED" in actions


@pytest.mark.asyncio
async def test_unknown_tool_returns_error_not_crash():
    anthro = FakeAnthropic([
        _Resp(content=[_Block(
            type="tool_use", id="t1",
            name="nonexistent_tool",
            input={},
        )]),
        _Resp(content=[_Block(
            type="tool_use", id="t2",
            name="finish",
            input={"status": "fixed", "summary": "recovered"},
        )]),
    ])
    sess = AgentSession(
        anthropic_client=anthro,
        system_prompt="x" * 1100,
        request_text="x",
    )
    outcome = await sess.run()
    # Loop continued after the unknown-tool error, finish reached
    assert outcome.status == "fixed"


@pytest.mark.asyncio
async def test_loop_handles_text_block_alongside_tool_use():
    """Claude can intersperse `text` blocks (narration) with `tool_use`
    blocks. The loop should emit text via on_event and process tools."""
    events: list[dict] = []

    async def on_evt(e):
        events.append(e)

    anthro = FakeAnthropic([
        _Resp(content=[
            _Block(type="text", text="I'll check the readme."),
            _Block(
                type="tool_use", id="t1",
                name="read_file",
                input={"path": "README.md", "start_line": 1, "end_line": 3},
            ),
        ]),
        _Resp(content=[_Block(
            type="tool_use", id="t2",
            name="finish",
            input={"status": "fixed", "summary": "checked"},
        )]),
    ])
    sess = AgentSession(
        anthropic_client=anthro,
        system_prompt="x" * 1100,
        request_text="x",
        on_event=on_evt,
    )
    outcome = await sess.run()
    assert outcome.status == "fixed"
    text_events = [e for e in events if e["kind"] == "assistant_text"]
    assert len(text_events) == 1
    assert "readme" in text_events[0]["text"].lower()
