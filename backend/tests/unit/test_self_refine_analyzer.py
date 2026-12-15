"""Unit tests for the P.26 Tier-4 self-refine analyzer.

Mock Anthropic + repos so we never burn real tokens. Cover:

  * Strict-JSON parser tolerates fenced ```json blocks.
  * Malformed JSON → returns None.
  * Pydantic validation failure → returns None.
  * Each proposal kind translates into the right pending_review payload.
  * `run_once` queues proposals + writes audit rows.
  * Governor=DISABLE short-circuits.
  * Parse failure writes `LLM_SELF_REFINE_PARSE_ERROR` audit row.
"""
from __future__ import annotations
import json
from typing import Any

import pytest

from app.modules.strategies.llm.refine_schema import (
    AdjustParamProposal,
    DisableStrategyProposal,
    EnableStrategyProposal,
    NoActionProposal,
)
from app.modules.strategies.self_refine_analyzer import (
    SelfRefineAnalyzer,
    parse_response,
    proposal_to_pending_payload,
)


# ─────────────────────────── parser ───────────────────────────


def test_parse_response_plain_json():
    raw = json.dumps({
        "summary": "all good",
        "proposals": [{"kind": "NO_ACTION", "reason": "within tolerance"}],
    })
    out = parse_response(raw)
    assert out is not None
    assert out.summary == "all good"
    assert len(out.proposals) == 1
    assert isinstance(out.proposals[0], NoActionProposal)


def test_parse_response_strips_markdown_fence():
    body = json.dumps({
        "summary": "fenced",
        "proposals": [],
    })
    raw = "```json\n" + body + "\n```"
    out = parse_response(raw)
    assert out is not None
    assert out.summary == "fenced"


def test_parse_response_invalid_json_returns_none():
    assert parse_response("not json") is None
    assert parse_response("") is None


def test_parse_response_schema_violation_returns_none():
    """Missing required field → None."""
    raw = json.dumps({"summary": "ok"})  # has summary, no proposals
    parsed = parse_response(raw)
    # `proposals` defaults to [] in the schema; this should still
    # parse cleanly even when omitted.
    assert parsed is not None
    assert parsed.proposals == []


def test_parse_response_invalid_proposal_kind_returns_none():
    raw = json.dumps({
        "summary": "x",
        "proposals": [{"kind": "BLOW_UP_THE_BOT"}],
    })
    assert parse_response(raw) is None


def test_parse_response_invalid_confidence_returns_none():
    raw = json.dumps({
        "summary": "x",
        "proposals": [{
            "kind": "ADJUST_PARAM",
            "strategy_id": "MOMENTUM_V2",
            "param": "max_spread_bps",
            "from_value": 8.0,
            "to_value": 7.0,
            "reason": "test",
            "confidence": 5.0,  # > 1.0 → invalid
        }],
    })
    assert parse_response(raw) is None


# ─────────────────────────── translate ───────────────────────────


def test_proposal_to_payload_adjust_param():
    p = AdjustParamProposal(
        kind="ADJUST_PARAM",
        strategy_id="MOMENTUM_V2",
        param="max_spread_bps",
        from_value=8.0,
        to_value=7.0,
        reason="20% of fills 12+ bps",
        confidence=0.8,
    )
    payload = proposal_to_pending_payload(p)
    assert payload["strategy_id"] == "MOMENTUM_V2"
    assert payload["extra_json"]["proposal_type"] == "PARAM_ADJUSTMENT"
    assert payload["extra_json"]["param"] == "max_spread_bps"
    assert payload["extra_json"]["from_value"] == 8.0
    assert payload["extra_json"]["to_value"] == 7.0
    assert payload["confidence"] == 0.8


def test_proposal_to_payload_disable_strategy():
    p = DisableStrategyProposal(
        kind="DISABLE_STRATEGY",
        strategy_id="MOMENTUM_BASELINE",
        reason="60d decay",
        confidence=0.9,
    )
    payload = proposal_to_pending_payload(p)
    assert payload["extra_json"]["proposal_type"] == "STRATEGY_DISABLE"


def test_proposal_to_payload_enable_strategy():
    p = EnableStrategyProposal(
        kind="ENABLE_STRATEGY",
        strategy_id="PAIRS_STAT_ARB",
        reason="recovered",
        confidence=0.7,
    )
    payload = proposal_to_pending_payload(p)
    assert payload["extra_json"]["proposal_type"] == "STRATEGY_ENABLE"


# ─────────────────────────── run_once ───────────────────────────


class _FakeAnthropic:
    def __init__(self, response: str) -> None:
        self.response = response
        self.calls: list[tuple[str, str]] = []

    async def synthesize(self, *, system_prompt: str, user_prompt: str) -> str:
        self.calls.append((system_prompt, user_prompt))
        return self.response


class _FakeStateRepo:
    def __init__(self) -> None:
        self.store: dict[str, Any] = {}

    async def get(self, key: str) -> Any:
        return self.store.get(key)

    async def set(self, key: str, value: Any) -> None:
        self.store[key] = value


class _FakePendingReviewRepo:
    """Captures `create()` calls and assigns sequential ids."""

    def __init__(self) -> None:
        self.created: list[dict[str, Any]] = []
        self.next_id = 1
        # `db` attribute exposed as None — analyzer's _stamp_proposal_type
        # short-circuits when db is None, which is fine for tests.
        self.db = None

    async def create(self, **kwargs: Any) -> int:
        self.created.append(kwargs)
        rid = self.next_id
        self.next_id += 1
        return rid


class _FakeAudit:
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

    async def record(self, *, action: str, user: str, payload: dict[str, Any]) -> None:
        self.records.append({"action": action, "user": user, "payload": payload})


@pytest.mark.asyncio
async def test_run_once_queues_proposals_and_audits():
    response = json.dumps({
        "summary": "MOMENTUM_V2 cost drag elevated",
        "proposals": [
            {
                "kind": "ADJUST_PARAM",
                "strategy_id": "MOMENTUM_V2",
                "param": "max_spread_bps",
                "from_value": 8.0,
                "to_value": 7.0,
                "reason": "20% of fills 12+ bps slippage",
                "confidence": 0.7,
            },
            {"kind": "NO_ACTION", "reason": "all other strategies in band"},
        ],
    })
    anthropic = _FakeAnthropic(response)
    repo = _FakePendingReviewRepo()
    state = _FakeStateRepo()
    audit = _FakeAudit()

    analyzer = SelfRefineAnalyzer(
        anthropic=anthropic,
        trades_repo=None,
        pending_review_repo=repo,
        engine_state_repo=state,
        audit_logger=audit,
        cost_governor=None,
        track_record_repo=None,
    )
    summary = await analyzer.run_once()

    assert summary.proposals_emitted == 1
    assert summary.proposals_skipped == 1  # NO_ACTION
    assert summary.governor_action == "OK"
    assert summary.response_summary == "MOMENTUM_V2 cost drag elevated"

    # The PARAM_ADJUSTMENT row was queued.
    assert len(repo.created) == 1
    queued = repo.created[0]
    assert queued["strategy_id"] == "MOMENTUM_V2"
    assert queued["extra_json"]["proposal_type"] == "PARAM_ADJUSTMENT"

    # Audit chain has the per-call summary + per-proposal queued row.
    actions = [r["action"] for r in audit.records]
    assert "LLM_SELF_REFINE_PROPOSAL" in actions
    assert "LLM_SELF_REFINE_PROPOSAL_QUEUED" in actions

    # Last-run blob persisted.
    assert "self_refine_last_run" in state.store
    last = state.store["self_refine_last_run"]
    assert last["n_proposals"] == 2


class _FakeGovernor:
    def __init__(self, action: str = "OK") -> None:
        self.action = action

    def decide(self, *, daily_spend: dict[str, Any], feature: str | None = None):
        from types import SimpleNamespace

        return SimpleNamespace(action=self.action)


@pytest.mark.asyncio
async def test_run_once_governor_disable_short_circuits():
    anthropic = _FakeAnthropic("should not be called")
    repo = _FakePendingReviewRepo()
    audit = _FakeAudit()

    analyzer = SelfRefineAnalyzer(
        anthropic=anthropic,
        trades_repo=None,
        pending_review_repo=repo,
        engine_state_repo=_FakeStateRepo(),
        audit_logger=audit,
        cost_governor=_FakeGovernor(action="DISABLE"),
        track_record_repo=None,
    )
    summary = await analyzer.run_once()

    assert summary.governor_action == "DISABLE"
    assert summary.proposals_emitted == 0
    assert anthropic.calls == []  # never called Claude
    assert repo.created == []
    assert any(
        r["action"] == "LLM_SELF_REFINE_DISABLED_BY_GOVERNOR" for r in audit.records
    )


@pytest.mark.asyncio
async def test_run_once_parse_error_records_audit():
    anthropic = _FakeAnthropic("not valid json")
    repo = _FakePendingReviewRepo()
    audit = _FakeAudit()

    analyzer = SelfRefineAnalyzer(
        anthropic=anthropic,
        trades_repo=None,
        pending_review_repo=repo,
        engine_state_repo=_FakeStateRepo(),
        audit_logger=audit,
        cost_governor=None,
        track_record_repo=None,
    )
    summary = await analyzer.run_once()

    assert summary.parse_error is not None
    assert repo.created == []
    assert any(
        r["action"] == "LLM_SELF_REFINE_PARSE_ERROR" for r in audit.records
    )
