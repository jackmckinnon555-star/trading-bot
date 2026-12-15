"""P.40 — patch_applier: apply / revert / refuse-non-writable / pre-image-mismatch."""
from __future__ import annotations


from app.modules.support_agent.patch_applier import (
    _apply_hunks,
    _parse_unified_diff,
    apply,
    revert,
)
from app.modules.support_agent.schema import HunkSpec


# ─── pure parser/apply ──────────────────────────────────────────────


def test_parse_simple_hunk():
    diff = (
        "--- a/foo.py\n"
        "+++ b/foo.py\n"
        "@@ -1,3 +1,3 @@\n"
        " line one\n"
        "-line two\n"
        "+line two replaced\n"
        " line three\n"
    )
    hunks = _parse_unified_diff(diff)
    assert hunks is not None
    assert len(hunks) == 1
    assert hunks[0].old_start == 1
    assert hunks[0].old_count == 3


def test_apply_replace_succeeds():
    original = "line one\nline two\nline three\n"
    diff = (
        "@@ -1,3 +1,3 @@\n"
        " line one\n"
        "-line two\n"
        "+line two replaced\n"
        " line three\n"
    )
    hunks = _parse_unified_diff(diff)
    assert hunks is not None
    new_text, ok, reason = _apply_hunks(original, hunks)
    assert ok, reason
    assert "line two replaced" in new_text
    assert "line two\n" not in new_text or new_text.count("line two") == 1


def test_apply_pre_image_mismatch():
    original = "line one\nDIFFERENT\nline three\n"
    diff = (
        "@@ -1,3 +1,3 @@\n"
        " line one\n"
        "-line two\n"
        "+line two replaced\n"
        " line three\n"
    )
    hunks = _parse_unified_diff(diff)
    new_text, ok, reason = _apply_hunks(original, hunks)
    assert not ok
    assert reason.startswith("pre_image_mismatch")


# ─── full apply() with disk side effects ────────────────────────────


def test_apply_refuses_outside_writable_allowlist():
    # `pyproject.toml` is always-refused
    h = HunkSpec(
        file_path="pyproject.toml",
        unified_diff="@@ -0,0 +1 @@\n+# touched\n",
        line_count=1,
        rationale="should be refused",
    )
    result = apply([h])
    assert not result.all_applied
    assert result.files[0].applied is False
    assert "refused_not_writable" in result.files[0].reason


def test_apply_refuses_denylist_lifespan():
    h = HunkSpec(
        file_path="backend/app/lifespan.py",
        unified_diff="@@ -0,0 +1 @@\n+# nope\n",
        line_count=1,
        rationale="denylist test",
    )
    result = apply([h])
    assert not result.all_applied
    assert "refused_not_writable" in result.files[0].reason
    assert "denylist" in result.files[0].reason


def test_apply_refuses_oversized_diff(tmp_path):
    # 501 lines > 500 cap
    h = HunkSpec(
        file_path="backend/tests/_p40_oversized_test_file.txt",
        unified_diff="@@ -0,0 +1,501 @@\n" + "+x\n" * 501,
        line_count=501,
        rationale="too big",
    )
    result = apply([h], max_total_lines=500)
    assert not result.all_applied
    assert result.files[0].reason == "too_large"


def test_apply_creates_new_file_then_reverts():
    """End-to-end: apply a hunk creating a new test file, then revert."""
    new_path = "backend/tests/_p40_apply_test_artifact.tmp"
    h = HunkSpec(
        file_path=new_path,
        unified_diff=(
            "--- /dev/null\n"
            "+++ b/" + new_path + "\n"
            "@@ -0,0 +1,3 @@\n"
            "+# created by test\n"
            "+marker_line_alpha\n"
            "+marker_line_beta\n"
        ),
        line_count=3,
        rationale="test artifact",
    )
    from app.modules.support_agent.file_reader import _project_root
    target = _project_root() / new_path

    try:
        result = apply([h])
        assert result.all_applied, [(f.path, f.reason) for f in result.files]
        assert target.exists()
        body = target.read_text(encoding="utf-8")
        assert "marker_line_alpha" in body

        revert_ok = revert(result)
        assert revert_ok
        assert not target.exists()  # original was None → revert deletes
    finally:
        # Belt + suspenders: clean up if revert somehow didn't
        if target.exists():
            target.unlink()


def test_apply_atomic_rollback_on_partial_failure():
    """If hunk #2 fails, hunk #1's write must be reverted."""
    good_path = "backend/tests/_p40_atomic_good.tmp"
    bad_path = "pyproject.toml"  # always-refused
    hunks = [
        HunkSpec(
            file_path=good_path,
            unified_diff=(
                "--- /dev/null\n+++ b/" + good_path + "\n"
                "@@ -0,0 +1,1 @@\n+sentinel\n"
            ),
            line_count=1,
            rationale="will succeed alone",
        ),
        HunkSpec(
            file_path=bad_path,
            unified_diff="@@ -0,0 +1 @@\n+x\n",
            line_count=1,
            rationale="must be refused",
        ),
    ]
    from app.modules.support_agent.file_reader import _project_root
    good_target = _project_root() / good_path
    try:
        result = apply(hunks)
        assert not result.all_applied
        # The file should NOT exist after rollback
        assert not good_target.exists()
    finally:
        if good_target.exists():
            good_target.unlink()
