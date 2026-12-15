"""P.72 lock-in — patch_applier / file_reader security surface.

The support agent can APPLY code patches, so the writable-allowlist +
pre-image + revert guarantees are the security boundary. This file pins
the traversal/allowlist variants (incl. the P.72 Windows case-insensitivity
denylist fix), pre-image mismatch rollback, the line-cap boundary,
byte-exact revert, and CRLF handling.

Distinct filename from the pre-existing test_support_agent_patch_applier.py
(no collision). Writes go to real allowlisted paths under a tmp project
root via monkeypatching `_project_root`.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from app.modules.support_agent import file_reader, patch_applier
from app.modules.support_agent.file_reader import is_writable_path
from app.modules.support_agent.schema import HunkSpec


@pytest.fixture
def project_root(monkeypatch, tmp_path: Path) -> Path:
    """Point both modules at an isolated tmp 'repo' with an allowlisted
    file already present."""
    monkeypatch.setattr(file_reader, "_project_root", lambda: tmp_path)
    monkeypatch.setattr(patch_applier, "_project_root", lambda: tmp_path)
    src = tmp_path / "backend" / "app" / "modules" / "strategies"
    src.mkdir(parents=True)
    (src / "demo.py").write_text("line1\nline2\nline3\n", encoding="utf-8")
    return tmp_path


def _hunk(path: str, diff: str, line_count: int = 3) -> HunkSpec:
    return HunkSpec(
        file_path=path, unified_diff=diff, line_count=line_count,
        rationale="test",
    )


# ─────────────────────── writable-allowlist gating ───────────────────────


def test_writable_rejects_traversal_absolute_and_drive():
    assert is_writable_path("../etc/passwd")[0] is False
    assert is_writable_path("backend/app/../../etc/x")[0] is False
    assert is_writable_path("/etc/passwd")[0] is False
    assert is_writable_path("C:/Windows/system32/x")[0] is False
    assert is_writable_path("")[0] is False


def test_writable_allows_a_normal_allowlisted_path():
    ok, reason = is_writable_path("backend/app/modules/strategies/demo.py")
    assert ok is True
    assert reason == "allowlist"


@pytest.mark.parametrize(
    "path",
    [
        "backend/app/modules/risk/guardrails.py",
        "backend/app/lifespan.py",
        "backend/app/modules/executor/kill_switch.py",
        "backend/app/modules/audit/audit_logger.py",
        "backend/alembic/versions/0001_init.py",
    ],
)
def test_writable_refuses_denylisted_risk_paths(path):
    ok, reason = is_writable_path(path)
    assert ok is False
    assert reason == "denylist"


@pytest.mark.parametrize(
    "path",
    [
        # P.72 — case variants must NOT slip past the denylist on a
        # case-insensitive filesystem (they resolve to the same file).
        "backend/app/modules/RISK/guardrails.py",
        "backend/app/modules/Risk/guardrails.py",
        "backend/app/Lifespan.py",
        "BACKEND/APP/LIFESPAN.PY",
        "backend/app/modules/executor/KILL_SWITCH.py",
    ],
)
def test_writable_denylist_is_case_insensitive(path):
    ok, reason = is_writable_path(path)
    assert ok is False, f"{path} bypassed the denylist"
    assert reason == "denylist"


@pytest.mark.parametrize(
    "path",
    ["data/trading.db", "DATA/trading.db", "installer/x.iss", "Installer/x.iss",
     ".git/config", "backend/.venv/pyvenv.cfg"],
)
def test_writable_always_refused_is_case_insensitive(path):
    ok, _ = is_writable_path(path)
    assert ok is False


def test_backslash_paths_are_normalized_before_gating():
    # Windows-style separators must classify the same as forward slashes.
    ok, _ = is_writable_path(r"backend\app\modules\risk\guardrails.py")
    assert ok is False  # still denylisted after \ -> / normalization


def test_apply_refuses_when_any_hunk_targets_a_denylisted_case_variant(
    project_root,
):
    diff = "@@ -1,1 +1,1 @@\n-line1\n+HACKED\n"
    result = patch_applier.apply([_hunk("backend/app/modules/RISK/x.py", diff)])
    assert result.applied_count == 0
    assert result.files[0].reason.startswith("refused_not_writable")


# ─────────────────────── pre-image + rollback ───────────────────────


def test_pre_image_mismatch_refuses_and_writes_nothing(project_root):
    demo = project_root / "backend/app/modules/strategies/demo.py"
    diff = "@@ -1,1 +1,1 @@\n-WRONG_CONTENT\n+changed\n"
    result = patch_applier.apply(
        [_hunk("backend/app/modules/strategies/demo.py", diff)]
    )
    assert result.applied_count == 0
    assert "pre_image_mismatch" in result.files[0].reason
    # File on disk is untouched.
    assert demo.read_text(encoding="utf-8") == "line1\nline2\nline3\n"


def test_atomic_rollback_when_second_hunk_fails(project_root):
    src = project_root / "backend/app/modules/strategies"
    (src / "a.py").write_text("aaa\n", encoding="utf-8")
    (src / "b.py").write_text("bbb\n", encoding="utf-8")
    good = _hunk(
        "backend/app/modules/strategies/a.py",
        "@@ -1,1 +1,1 @@\n-aaa\n+AAA\n",
    )
    bad = _hunk(
        "backend/app/modules/strategies/b.py",
        "@@ -1,1 +1,1 @@\n-WRONG\n+BBB\n",
    )
    result = patch_applier.apply([good, bad])
    assert result.all_applied is False
    assert result.rolled_back is True
    # The first (already-written) file was reverted byte-exact.
    assert (src / "a.py").read_text(encoding="utf-8") == "aaa\n"
    assert (src / "b.py").read_text(encoding="utf-8") == "bbb\n"


def test_oversized_patch_refused_at_the_line_cap(project_root):
    diff = "@@ -1,1 +1,1 @@\n-line1\n+x\n"
    over = _hunk(
        "backend/app/modules/strategies/demo.py", diff, line_count=501
    )
    result = patch_applier.apply([over], max_total_lines=500)
    assert result.applied_count == 0
    assert result.files[0].reason == "too_large"
    # Exactly at the cap is allowed through the size gate.
    at_cap = _hunk(
        "backend/app/modules/strategies/demo.py", diff, line_count=500
    )
    result = patch_applier.apply([at_cap], max_total_lines=500)
    assert result.files[0].reason != "too_large"


# ─────────────────────── apply + revert round-trip ───────────────────────


def test_apply_then_revert_is_byte_exact(project_root):
    demo = project_root / "backend/app/modules/strategies/demo.py"
    before = demo.read_bytes()
    diff = "@@ -2,1 +2,1 @@\n-line2\n+LINE_TWO\n"
    result = patch_applier.apply(
        [_hunk("backend/app/modules/strategies/demo.py", diff)]
    )
    assert result.all_applied is True
    assert demo.read_text(encoding="utf-8") == "line1\nLINE_TWO\nline3\n"
    assert patch_applier.revert(result) is True
    assert demo.read_bytes() == before
    # revert() is idempotent.
    assert patch_applier.revert(result) is True


def test_new_file_creation_then_revert_deletes_it(project_root):
    new_rel = "backend/app/modules/strategies/brand_new.py"
    diff = "@@ -0,0 +1,1 @@\n+created\n"
    result = patch_applier.apply([_hunk(new_rel, diff, line_count=1)])
    assert result.all_applied is True
    assert (project_root / new_rel).exists()
    assert patch_applier.revert(result) is True
    assert not (project_root / new_rel).exists()


def test_crlf_source_preserves_content_semantics(project_root):
    # A CRLF file: the applier splits on universal newlines; the changed
    # line's content matches after the split, and the write succeeds.
    crlf = project_root / "backend/app/modules/strategies/crlf.py"
    crlf.write_bytes(b"alpha\r\nbeta\r\ngamma\r\n")
    diff = "@@ -2,1 +2,1 @@\n-beta\n+BETA\n"
    result = patch_applier.apply(
        [_hunk("backend/app/modules/strategies/crlf.py", diff)]
    )
    assert result.all_applied is True
    assert "BETA" in crlf.read_text(encoding="utf-8")
