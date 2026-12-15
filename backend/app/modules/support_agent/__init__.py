"""P.40 — In-app support agent (Claude-powered diagnose + patch + feature).

This package wraps the existing AnthropicClient + LlmCostGovernor +
pending_review + audit_logger primitives into an operator-facing
"support team in the app" surface. See pivot plan §P.40 for the full
architecture; this package implements the backend half.

Three modes:
  * DIAGNOSE — read-only; Claude reads code/audit/health, answers in
    plain English. Always available, including in LIVE.
  * PROPOSE_PATCH — Claude generates a unified diff for a bug fix,
    queued through pending_review. Refused in LIVE.
  * PROPOSE_FEATURE — same, but for additive work. Two-stage scope-then-diff.

Every action is hash-chain-audited; every patch passes a pytest gate
before applying; every patch is operator-approved through the existing
HITL queue.
"""
from app.modules.support_agent.schema import (
    DiagnoseAnswer,
    FeatureProposal,
    FileRead,
    HunkSpec,
    PatchProposal,
    SupportResponseKind,
)

__all__ = [
    "DiagnoseAnswer",
    "FeatureProposal",
    "FileRead",
    "HunkSpec",
    "PatchProposal",
    "SupportResponseKind",
]
