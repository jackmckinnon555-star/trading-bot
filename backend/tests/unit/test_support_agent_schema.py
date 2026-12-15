"""P.40 — strict-JSON schema parse for support-agent responses."""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.modules.support_agent.schema import (
    DiagnoseAnswer,
    FeatureProposal,
    HunkSpec,
    PatchProposal,
)


def test_diagnose_round_trip():
    payload = {
        "kind": "DIAGNOSE",
        "question_summary": "why is /api/foo 404?",
        "answer_md": "The handler isn't mounted in main.py.",
        "files_read": [{"path": "backend/app/main.py", "reason": "router registry"}],
        "audit_rows_consulted": [123],
        "health_signals": {"foo": "bar"},
        "confidence": 0.7,
    }
    a = DiagnoseAnswer.model_validate(payload)
    assert a.confidence == 0.7
    assert a.files_read[0].path == "backend/app/main.py"


def test_diagnose_rejects_oversized_answer():
    with pytest.raises(ValidationError):
        DiagnoseAnswer.model_validate({
            "kind": "DIAGNOSE",
            "question_summary": "q",
            "answer_md": "x" * 4001,
            "confidence": 0.5,
        })


def test_diagnose_rejects_bad_confidence():
    with pytest.raises(ValidationError):
        DiagnoseAnswer.model_validate({
            "kind": "DIAGNOSE",
            "question_summary": "q",
            "answer_md": "a",
            "confidence": 1.5,
        })


def test_patch_minimal():
    p = PatchProposal.model_validate({
        "kind": "PATCH",
        "summary": "fix endpoint",
        "bug_description": "missing return statement",
        "hunks": [{
            "file_path": "backend/app/api/foo.py",
            "unified_diff": "@@ -1 +1 @@\n-pass\n+return 1\n",
            "line_count": 2,
            "rationale": "missing return",
        }],
        "new_tests": [{
            "file_path": "backend/tests/unit/test_foo.py",
            "unified_diff": "@@ -0,0 +1 @@\n+# test\n",
            "line_count": 1,
            "rationale": "regression test",
        }],
        "confidence": 0.85,
    })
    assert len(p.hunks) == 1
    assert len(p.new_tests) == 1
    assert p.is_test_only is False


def test_patch_rejects_empty_hunks():
    with pytest.raises(ValidationError):
        PatchProposal.model_validate({
            "kind": "PATCH",
            "summary": "x",
            "bug_description": "y",
            "hunks": [],
            "confidence": 0.5,
        })


def test_patch_rejects_too_many_hunks():
    too_many = [
        {
            "file_path": f"backend/app/api/f{i}.py",
            "unified_diff": "@@ -0,0 +1 @@\n+x\n",
            "line_count": 1,
            "rationale": "r",
        }
        for i in range(25)
    ]
    with pytest.raises(ValidationError):
        PatchProposal.model_validate({
            "kind": "PATCH",
            "summary": "x", "bug_description": "y",
            "hunks": too_many,
            "confidence": 0.5,
        })


def test_feature_minimal():
    f = FeatureProposal.model_validate({
        "kind": "FEATURE",
        "title": "add notes endpoint",
        "scope_md": "scope...",
        "file_plan": [{"path": "backend/app/api/notes.py", "reason": "new endpoint"}],
        "estimated_diff_lines": 80,
        "risks": ["needs migration"],
        "confidence": 0.6,
    })
    assert f.estimated_diff_lines == 80


def test_hunk_spec_line_count_bounds():
    HunkSpec.model_validate({
        "file_path": "backend/tests/x.py",
        "unified_diff": "@@ -0,0 +1 @@\n+x\n",
        "line_count": 1,
        "rationale": "r",
    })
    with pytest.raises(ValidationError):
        HunkSpec.model_validate({
            "file_path": "backend/tests/x.py",
            "unified_diff": "@@ -0,0 +1 @@\n+x\n",
            "line_count": 5000,  # > max 2000
            "rationale": "r",
        })
