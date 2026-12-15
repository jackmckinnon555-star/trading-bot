"""P.41.A.3 — ErrorCaptureMiddleware behavior."""
from __future__ import annotations

from app.middleware.error_capture import _should_capture


def test_capture_5xx_on_api():
    assert _should_capture("/api/foo", 500) is True
    assert _should_capture("/api/foo/bar", 502) is True


def test_capture_4xx_on_api():
    assert _should_capture("/api/foo", 404) is True
    assert _should_capture("/api/bar", 400) is True


def test_skip_2xx():
    assert _should_capture("/api/foo", 200) is False
    assert _should_capture("/api/foo", 204) is False


def test_skip_auth_failures():
    assert _should_capture("/api/foo", 401) is False


def test_skip_validation_errors():
    assert _should_capture("/api/foo", 422) is False


def test_skip_method_not_allowed():
    assert _should_capture("/api/foo", 405) is False


def test_skip_non_api_path():
    assert _should_capture("/health", 500) is False
    assert _should_capture("/", 500) is False


def test_skip_support_paths_to_avoid_feedback():
    assert _should_capture("/api/support/diagnose", 500) is False
    assert _should_capture("/api/support/sessions", 500) is False
    assert _should_capture("/api/support/inbox", 404) is False


def test_skip_audit_and_health_noisy_paths():
    assert _should_capture("/api/audit/recent", 500) is False
    assert _should_capture("/api/health", 500) is False
    assert _should_capture("/api/health/tasks", 500) is False
    assert _should_capture("/api/metrics", 500) is False
