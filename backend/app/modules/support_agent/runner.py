"""P.40 — Background runner that applies an approved SUPPORT_PATCH.

Triggered from `app/api/pending_review.py::_apply_meta_proposal` when
the operator approves a `proposal_type='SUPPORT_PATCH'` row. Runs
asynchronously so the HTTP response returns immediately; status is
surfaced via the support API's `/proposals/{review_id}/status`
endpoint backed by `engine_state.support_agent_apply_status`.

State machine:
  applying → tests_running → applied        (happy path)
  applying → tests_failed   → reverted      (rollback path)
  applying → apply_failed   → reverted      (mid-apply error)
  applying → tests_timeout  → reverted      (pytest timeout)

Every transition writes an audit row.
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import structlog
from pydantic import ValidationError

from app.modules.support_agent.patch_applier import apply, revert
from app.modules.support_agent.schema import HunkSpec, PatchProposal
from app.modules.support_agent.test_runner import run_pytest

log = structlog.get_logger("support_agent.runner")


_STATUS_STATE_KEY = "support_agent_apply_status"


async def _set_status(state, review_id: int, status: dict[str, Any]) -> None:
    """Persist status keyed by review_id so the frontend can poll."""
    repo = getattr(state, "engine_state_repo", None)
    if repo is None:
        return
    try:
        existing = await repo.get(_STATUS_STATE_KEY)
    except Exception:
        existing = None
    rows: dict[str, Any] = (
        dict(existing) if isinstance(existing, dict) else {}
    )
    rows[str(review_id)] = {
        **status,
        "updated_at": datetime.now(UTC).isoformat(),
    }
    # Keep at most 100 status entries to avoid unbounded growth
    if len(rows) > 100:
        # Drop the oldest by updated_at
        ordered = sorted(rows.items(), key=lambda kv: kv[1].get("updated_at", ""))
        rows = dict(ordered[-100:])
    try:
        await repo.set(_STATUS_STATE_KEY, rows)
    except Exception as e:
        log.warning("support_agent.runner.persist_err", err=str(e))


async def _audit(state, action: str, payload: dict[str, Any]) -> None:
    audit = getattr(state, "audit_logger", None)
    if audit is None:
        return
    try:
        await audit.record(action=action, user="support_agent", payload=payload)
    except Exception as e:
        log.warning("support_agent.runner.audit_err", err=str(e))


async def run_support_patch_apply(
    *,
    review_id: int,
    proposal_json: str,
    state,
) -> None:
    """Background task: apply patch → pytest → keep or revert."""
    await _set_status(state, review_id, {"phase": "applying", "review_id": review_id})

    # Parse the approved proposal back to PatchProposal
    try:
        proposal = PatchProposal.model_validate_json(proposal_json)
    except (ValidationError, ValueError) as e:
        await _set_status(state, review_id, {
            "phase": "apply_failed",
            "review_id": review_id,
            "reason": f"proposal parse failed: {e!s}"[:500],
        })
        await _audit(state, "SUPPORT_AGENT_PATCH_REVERTED_PARSE_ERROR", {
            "review_id": review_id, "err": str(e)[:300],
        })
        return

    all_hunks: list[HunkSpec] = list(proposal.hunks) + list(proposal.new_tests)

    # Apply
    apply_result = apply(all_hunks)
    if not apply_result.all_applied:
        first_failure = next(
            (f for f in apply_result.files if not f.applied),
            None,
        )
        await _set_status(state, review_id, {
            "phase": "apply_failed",
            "review_id": review_id,
            "reason": (first_failure.reason if first_failure else "unknown"),
            "files": [
                {"path": f.path, "applied": f.applied, "reason": f.reason}
                for f in apply_result.files
            ],
        })
        await _audit(state, "SUPPORT_AGENT_PATCH_REVERTED_APPLY_FAILED", {
            "review_id": review_id,
            "first_failure_reason": (first_failure.reason if first_failure else "unknown"),
            "first_failure_path": (first_failure.path if first_failure else None),
        })
        # Revert any partial application
        revert(apply_result)
        return

    await _set_status(state, review_id, {
        "phase": "tests_running",
        "review_id": review_id,
        "applied_files": [f.path for f in apply_result.files if f.applied],
    })

    # Run tests
    test_result = await run_pytest(timeout_s=300)

    if test_result.timed_out:
        await _set_status(state, review_id, {
            "phase": "tests_timeout",
            "review_id": review_id,
            "elapsed_s": test_result.elapsed_s,
            "output_tail": test_result.output_tail[-2000:],
        })
        await _audit(state, "SUPPORT_AGENT_PATCH_REVERTED_TESTS_TIMEOUT", {
            "review_id": review_id,
        })
        revert(apply_result)
        return

    if not test_result.passed:
        await _set_status(state, review_id, {
            "phase": "tests_failed",
            "review_id": review_id,
            "return_code": test_result.return_code,
            "elapsed_s": test_result.elapsed_s,
            "output_tail": test_result.output_tail[-2000:],
        })
        await _audit(state, "SUPPORT_AGENT_PATCH_REVERTED_TESTS_FAILED", {
            "review_id": review_id,
            "return_code": test_result.return_code,
            "tail_preview": test_result.output_tail[-300:],
        })
        revert(apply_result)
        return

    # Tests passed — patch sticks
    await _set_status(state, review_id, {
        "phase": "applied",
        "review_id": review_id,
        "elapsed_s": test_result.elapsed_s,
        "files_applied": [f.path for f in apply_result.files if f.applied],
    })
    await _audit(state, "SUPPORT_AGENT_PATCH_APPLIED", {
        "review_id": review_id,
        "elapsed_s": test_result.elapsed_s,
        "n_files": apply_result.applied_count,
        "files": [f.path for f in apply_result.files if f.applied],
    })
    # Persist originals on a separate key so the operator can one-click
    # revert later via the support API even after the runner returns.
    repo = getattr(state, "engine_state_repo", None)
    if repo is not None:
        try:
            originals_serialized = {
                p: (b.decode("utf-8", errors="replace") if b is not None else None)
                for p, b in apply_result.originals.items()
            }
            await repo.set(
                "support_agent_last_patch_originals",
                {
                    "review_id": review_id,
                    "applied_at": datetime.now(UTC).isoformat(),
                    "originals": originals_serialized,
                },
            )
        except Exception as e:
            log.warning("support_agent.runner.originals_persist_err", err=str(e))


async def get_status(*, review_id: int, state) -> dict[str, Any] | None:
    """Read the persisted status for a given review_id."""
    repo = getattr(state, "engine_state_repo", None)
    if repo is None:
        return None
    try:
        rows = await repo.get(_STATUS_STATE_KEY)
    except Exception:
        return None
    if not isinstance(rows, dict):
        return None
    return rows.get(str(review_id))


async def get_all_status(*, state, limit: int = 50) -> list[dict[str, Any]]:
    """Most-recent-first list of recent apply statuses."""
    repo = getattr(state, "engine_state_repo", None)
    if repo is None:
        return []
    try:
        rows = await repo.get(_STATUS_STATE_KEY)
    except Exception:
        return []
    if not isinstance(rows, dict):
        return []
    items = list(rows.values())
    items.sort(key=lambda d: d.get("updated_at", ""), reverse=True)
    return items[:limit]
