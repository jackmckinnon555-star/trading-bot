"""P.40 — file_reader allowlist + denylist semantics."""
from __future__ import annotations


from app.modules.support_agent.file_reader import (
    is_writable_path,
    read_file,
)


def test_allowlist_read_existing_file():
    # README.md is on the allowlist + always-exists in this repo
    res = read_file("README.md")
    assert res.verdict == "ok"
    assert res.content is not None
    assert res.line_count > 0


def test_denylist_returns_denylist_verdict_but_content():
    # lifespan.py is denylisted (write-refused) but read-allowed
    res = read_file("backend/app/lifespan.py")
    assert res.verdict == "denylist"
    assert res.content is not None  # DIAGNOSE can still see it


def test_outside_root_rejected_via_traversal():
    res = read_file("../../etc/passwd")
    assert res.verdict in ("outside_root", "always_refused", "not_found")
    assert res.content is None


def test_absolute_path_rejected():
    # Both POSIX and Windows-style absolute paths
    for p in ("/etc/passwd", "C:\\Windows\\System32\\drivers\\etc\\hosts"):
        res = read_file(p)
        assert res.verdict == "outside_root", f"failed for {p}: {res.verdict}"


def test_always_refused_data_dir():
    res = read_file("data/trading.db")
    assert res.verdict == "always_refused"
    assert res.content is None


def test_max_lines_truncation():
    # README is short; force truncation with max_lines=1
    res = read_file("README.md", max_lines=1)
    assert res.verdict == "ok"
    assert res.line_count == 1
    assert res.truncated is True


def test_is_writable_path_allowlist_ok():
    ok, reason = is_writable_path("backend/app/api/health.py")
    assert ok is True


def test_is_writable_path_denylist_blocked():
    ok, reason = is_writable_path("backend/app/lifespan.py")
    assert ok is False
    assert reason == "denylist"


def test_is_writable_path_always_refused():
    ok, reason = is_writable_path("pyproject.toml")
    assert ok is False
    assert reason == "always_refused"


def test_is_writable_path_outside_root():
    ok, reason = is_writable_path("../../some/file")
    assert ok is False
    assert reason in ("outside_root", "always_refused")
