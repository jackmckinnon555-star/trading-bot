"""P.28.A3 — PendingReview API uses lifespan-owned repo on app.state.

Without this fix, every request constructs a fresh PendingReviewRepo
ad hoc, bypassing the centralized instance built in lifespan.
"""
from __future__ import annotations
from types import SimpleNamespace


from app.api.pending_review import _repo


def test_repo_helper_prefers_app_state_instance() -> None:
    """When `request.app.state.pending_review_repo` is set, _repo
    returns that instance, not a freshly-constructed one."""
    sentinel = object()  # any object — repo identity is what matters
    request = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                pending_review_repo=sentinel,
                db=SimpleNamespace(),
            )
        )
    )
    got = _repo(request)
    assert got is sentinel


def test_repo_helper_falls_back_when_state_missing() -> None:
    """Backward compatibility: when pending_review_repo not on
    app.state, fall back to constructing a new one from db."""
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(db=SimpleNamespace()))
    )
    got = _repo(request)
    # Got a freshly-constructed repo, not None
    assert got is not None
    # And not the sentinel — verifies it's a real PendingReviewRepo
    from app.db.repos.pending_review_repo import PendingReviewRepo

    assert isinstance(got, PendingReviewRepo)


def test_repo_helper_returns_none_when_no_db() -> None:
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
    assert _repo(request) is None
