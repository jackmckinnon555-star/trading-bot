"""Strict-JSON schema for support-agent Claude outputs (P.40).

Mirrors `app/modules/strategies/llm/refine_schema.py` exactly — pydantic
strict mode, `extra="ignore"`, malformed responses dropped silently
(audited as `SUPPORT_AGENT_PARSE_ERROR`).

Three response kinds:
  * DIAGNOSE — read-only answer to operator question.
  * PATCH    — proposes a unified-diff patch; queued through HITL.
  * FEATURE  — two-stage: scope first, then patch.

The `confidence` field is 0..1 self-reported by Claude. The UI sorts
proposals by confidence so high-confidence ones surface first.

All paths in `HunkSpec.file_path` MUST be in the support-agent allowlist
— enforced by `patch_applier.apply()`, NOT by the schema (so we can
audit denylist-attempt rows for system-prompt regression detection).
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

SupportResponseKind = Literal["DIAGNOSE", "PATCH", "FEATURE"]


# ---------------------------------------------------------------------------
# Building blocks


class FileRead(BaseModel):
    """Record of a file Claude read during the session.

    Used both as a request shape (Claude says "read these files")
    and as an audit shape (after-the-fact log of what was read).
    """

    model_config = ConfigDict(extra="ignore")

    path: str = Field(..., min_length=1, max_length=500)
    reason: str = Field(..., min_length=1, max_length=300)


class HunkSpec(BaseModel):
    """One unified-diff hunk targeted at a single file.

    `file_path` is verified against the support-agent allowlist at
    apply time. `unified_diff` is standard `--- a/...`/`+++ b/...`
    format with `@@ -A,B +C,D @@` hunk headers — same format
    `git diff` produces.
    """

    model_config = ConfigDict(extra="ignore")

    file_path: str = Field(..., min_length=1, max_length=500)
    unified_diff: str = Field(..., min_length=1, max_length=20_000)
    line_count: int = Field(..., ge=1, le=2000)
    rationale: str = Field(..., min_length=1, max_length=500)


# ---------------------------------------------------------------------------
# DIAGNOSE — read-only answer


class DiagnoseAnswer(BaseModel):
    """Read-only answer to an operator question. No state mutations."""

    model_config = ConfigDict(extra="ignore")

    kind: Literal["DIAGNOSE"] = "DIAGNOSE"
    question_summary: str = Field(..., min_length=1, max_length=200)
    answer_md: str = Field(..., min_length=1, max_length=4000)
    files_read: list[FileRead] = Field(default_factory=list, max_length=20)
    audit_rows_consulted: list[int] = Field(default_factory=list, max_length=50)
    health_signals: dict[str, Any] = Field(default_factory=dict)
    confidence: float = Field(..., ge=0.0, le=1.0)


# ---------------------------------------------------------------------------
# PATCH — propose a code-edit; queued through HITL


class PatchProposal(BaseModel):
    """Unified-diff patch proposal. Goes to `pending_review` with
    `proposal_type='SUPPORT_PATCH'`. Operator approves the diff,
    `_apply_meta_proposal` runs `patch_applier.apply` + `test_runner.run`
    + signals soft-reload on green.

    Constraints enforced at apply time (NOT here):
      * Every `hunks[i].file_path` must be in the allowlist
      * Total `sum(hunks[i].line_count) <= 500` (refuses oversized diffs)
      * `new_tests` must contain at least 1 hunk targeting `backend/tests/`
        (for any code-change patch — operator-asked-for-tests-only patches
        are an explicit exception flagged via `is_test_only`)
    """

    model_config = ConfigDict(extra="ignore")

    kind: Literal["PATCH"] = "PATCH"
    summary: str = Field(..., min_length=1, max_length=200)
    bug_description: str = Field(..., min_length=1, max_length=2000)
    hunks: list[HunkSpec] = Field(..., min_length=1, max_length=20)
    new_tests: list[HunkSpec] = Field(default_factory=list, max_length=10)
    is_test_only: bool = Field(default=False)
    requires_restart: bool = Field(default=False)
    impact_areas: list[str] = Field(default_factory=list, max_length=10)
    confidence: float = Field(..., ge=0.0, le=1.0)


# ---------------------------------------------------------------------------
# FEATURE — additive work; two-stage scope-then-patch


class FeatureProposal(BaseModel):
    """Scope-first feature proposal. Operator approves scope, then a
    follow-up call produces the actual `PatchProposal`. Only the scope
    stage is represented here; the implementation stage reuses
    `PatchProposal` directly.
    """

    model_config = ConfigDict(extra="ignore")

    kind: Literal["FEATURE"] = "FEATURE"
    title: str = Field(..., min_length=1, max_length=120)
    scope_md: str = Field(..., min_length=1, max_length=4000)
    file_plan: list[FileRead] = Field(..., min_length=1, max_length=30)
    estimated_diff_lines: int = Field(..., ge=1, le=2000)
    risks: list[str] = Field(default_factory=list, max_length=10)
    confidence: float = Field(..., ge=0.0, le=1.0)
