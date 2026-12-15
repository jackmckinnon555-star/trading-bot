"""P.40 — SupportAgent end-to-end with mocked Anthropic + repo."""
from __future__ import annotations

import json

import pytest

from app.modules.support_agent.agent import SupportAgent, _extract_json
from app.modules.support_agent.history import SupportHistory


class FakeRepo:
    def __init__(self) -> None:
        self.store: dict[str, object] = {}

    async def get(self, key):
        return self.store.get(key)

    async def set(self, key, value):
        self.store[key] = value


class FakeAudit:
    def __init__(self) -> None:
        self.records: list[tuple[str, dict]] = []

    async def record(self, *, action, user="system", payload=None):
        self.records.append((action, dict(payload or {})))


class FakeAnthropic:
    def __init__(self, response: str | None) -> None:
        self.response = response
        self.calls: list[dict] = []

    @property
    def available(self) -> bool:
        return self.response is not None

    async def synthesize(self, **kwargs):
        self.calls.append(kwargs)
        return self.response


def test_extract_json_bare():
    assert _extract_json('{"x":1}') == '{"x":1}'


def test_extract_json_fenced():
    raw = "Here you go:\n```json\n{\"x\":1}\n```\n"
    assert _extract_json(raw) == '{"x":1}'


def test_extract_json_first_to_last():
    raw = "preamble {\"x\":1} suffix"
    assert _extract_json(raw) == '{"x":1}'


def test_extract_json_none_when_no_braces():
    assert _extract_json("no json here") is None


@pytest.mark.asyncio
async def test_diagnose_happy_path():
    repo = FakeRepo()
    audit = FakeAudit()
    response = json.dumps({
        "kind": "DIAGNOSE",
        "question_summary": "why /api/foo 404?",
        "answer_md": "the router isn't mounted in main.py.",
        "files_read": [{"path": "backend/app/main.py", "reason": "router list"}],
        "audit_rows_consulted": [],
        "health_signals": {},
        "confidence": 0.8,
    })
    agent = SupportAgent(
        anthropic_client=FakeAnthropic(response),
        engine_state_repo=repo,
        audit_logger=audit,
        history=SupportHistory(engine_state_repo=repo),
    )
    res = await agent.diagnose(question="why /api/foo 404?")
    assert res.ok
    assert res.answer is not None
    assert res.answer.confidence == 0.8
    # Audit row written + history appended
    assert any(a == "SUPPORT_AGENT_DIAGNOSE" for a, _ in audit.records)
    rows = await repo.get("support_agent_history")
    assert isinstance(rows, list) and len(rows) == 1


@pytest.mark.asyncio
async def test_diagnose_parse_error_audited():
    repo = FakeRepo()
    audit = FakeAudit()
    agent = SupportAgent(
        anthropic_client=FakeAnthropic("not json at all"),
        engine_state_repo=repo,
        audit_logger=audit,
        history=SupportHistory(engine_state_repo=repo),
    )
    res = await agent.diagnose(question="x")
    assert res.ok is False
    assert res.parse_error == "no_json_block"
    assert any(a == "SUPPORT_AGENT_PARSE_ERROR" for a, _ in audit.records)


@pytest.mark.asyncio
async def test_propose_patch_refused_in_live():
    audit = FakeAudit()
    repo = FakeRepo()
    agent = SupportAgent(
        anthropic_client=FakeAnthropic('{"kind":"PATCH"}'),
        engine_state_repo=repo,
        audit_logger=audit,
        history=SupportHistory(engine_state_repo=repo),
    )
    res = await agent.propose_patch(bug_report="fix x", mode="LIVE")
    assert res.ok is False
    assert res.refused_reason == "live_mode"
    assert any(a == "SUPPORT_AGENT_REFUSED_LIVE_MODE" for a, _ in audit.records)


@pytest.mark.asyncio
async def test_propose_patch_queues_to_pending_review():
    repo = FakeRepo()
    audit = FakeAudit()
    response = json.dumps({
        "kind": "PATCH",
        "summary": "add unrealized_pnl field",
        "bug_description": "operator wants kpi field",
        "hunks": [{
            "file_path": "backend/app/api/analytics_stats.py",
            "unified_diff": "@@ -1 +1,2 @@\n line\n+new\n",
            "line_count": 2,
            "rationale": "add field",
        }],
        "new_tests": [{
            "file_path": "backend/tests/unit/test_kpis_unrealized.py",
            "unified_diff": "@@ -0,0 +1 @@\n+# test\n",
            "line_count": 1,
            "rationale": "regression",
        }],
        "is_test_only": False,
        "requires_restart": False,
        "impact_areas": ["api", "tests"],
        "confidence": 0.9,
    })
    pending_calls: list[dict] = []

    class FakePR:
        async def create(self, **kw):
            pending_calls.append(kw)
            return 7

    agent = SupportAgent(
        anthropic_client=FakeAnthropic(response),
        engine_state_repo=repo,
        audit_logger=audit,
        pending_review_repo=FakePR(),
        history=SupportHistory(engine_state_repo=repo),
    )
    res = await agent.propose_patch(bug_report="add unrealized_pnl", mode="DEMO")
    assert res.ok
    assert res.review_id == 7
    assert pending_calls[0]["proposal_type"] == "SUPPORT_PATCH"
    assert any(a == "SUPPORT_AGENT_PATCH_PROPOSED" for a, _ in audit.records)


@pytest.mark.asyncio
async def test_governor_disable_blocks_propose_patch():
    repo = FakeRepo()
    audit = FakeAudit()

    class FakeGovernor:
        class _Policy:
            feature_caps_usd: dict = {"support_agent": 30.0}
        policy = _Policy()
        def decide(self, *, daily_spend, feature=None):
            class D:
                action = "DISABLE"
                cumulative_usd = 31.0
            return D()

    agent = SupportAgent(
        anthropic_client=FakeAnthropic('{"kind":"PATCH"}'),
        cost_governor=FakeGovernor(),
        engine_state_repo=repo,
        audit_logger=audit,
        history=SupportHistory(engine_state_repo=repo),
    )
    res = await agent.propose_patch(bug_report="x", mode="DEMO")
    assert res.ok is False
    assert res.refused_reason == "governor_disabled"
    assert res.governor_action == "DISABLE"
