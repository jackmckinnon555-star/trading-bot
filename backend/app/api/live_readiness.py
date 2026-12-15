"""P.91 — LIVE readiness ACTIONS (the in-app writers for the seven-gate lock).

Every gate the operator can satisfy from the UI has an endpoint here; none
of them require a shell script anymore. All are audited; all invalidate the
shared `app.state.live_lock` report cache so the next order / poll sees the
change immediately.

  POST /api/live-readiness/arm-today
      → writes today's date to the unlock flag (gate 3, ORDER-time gate)
      audit LIVE_ARMED_FOR_TODAY

  POST /api/live-readiness/live-trading-enabled  {enabled, typed}
      → persists engine_state.live_trading_enabled (gate 1). Turning it ON
        requires typed == "ENABLE LIVE" (exact); turning it OFF needs no
        typed confirm. audit LIVE_TRADING_TOGGLED

  GET  /api/live-readiness/quiz
      → the 5 questions (ids + text; answers never leave the server)
  POST /api/live-readiness/quiz  {answers: {id: text}}
      → grades; ALL five correct writes the quiz flag (gate 4, valid 30 d)
        audit LIVE_QUIZ_PASSED / LIVE_QUIZ_FAILED (no answers in payload)

  GET  /api/live-readiness
      → P.91 Batch 6: the full read-only readiness REPORT (gates, broker
        profile, dollar limits, alert channel, PDT headroom, per-strategy
        promotion verdicts). Never mutates anything.
"""
from __future__ import annotations

import contextlib
from datetime import UTC, datetime
from typing import Any

import structlog
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.modules.executor import live_quiz
from app.modules.executor.live_trading_lock import LiveTradingLock

log = structlog.get_logger("api.live_readiness")

router = APIRouter(prefix="/api/live-readiness", tags=["live-readiness"])

ENABLE_LIVE_TYPED = "ENABLE LIVE"


async def _audit(request: Request, action: str, payload: dict[str, Any]) -> None:
    audit_logger = getattr(request.app.state, "audit_logger", None)
    if audit_logger is None:
        return
    with contextlib.suppress(Exception):
        await audit_logger.record(action=action, user="operator", payload=payload)


def _invalidate_lock(request: Request) -> None:
    lock = getattr(request.app.state, "live_lock", None)
    if lock is not None:
        with contextlib.suppress(Exception):
            lock.invalidate()
    # P.91 Batch 6 — the readiness REPORT memoizes for a few seconds. Every
    # action that changes a gate must drop it too, or the panel shows the
    # operator the pre-action state right after they acted.
    with contextlib.suppress(Exception):
        from app.modules.executor.live_readiness import invalidate_cache

        invalidate_cache()


def _mode(request: Request) -> str:
    return (getattr(getattr(request.app.state, "settings", None), "mode", None) or "PAPER").upper()


async def _lock_report(request: Request) -> dict[str, Any]:
    """The refreshed seven-gate view (mirrors /api/live-trading/lock-status)."""
    lock = getattr(request.app.state, "live_lock", None)
    if lock is None:
        return {"gates": [], "unlocked": False, "connect_ready": False}
    try:
        report = await lock.is_unlocked()
    except Exception as e:  # noqa: BLE001
        return {"gates": [], "unlocked": False, "connect_ready": False,
                "error": type(e).__name__}
    with contextlib.suppress(Exception):
        lock.invalidate()
    return {
        "gates": [g.as_dict() for g in report.gates],
        "unlocked": report.unlocked,
        "connect_ready": report.connect_ready,
        "failed": report.failed,
    }


# ─────────────────────────── the readiness report ───────────────────────────


@router.get("")
async def live_readiness_report(request: Request) -> dict[str, Any]:
    """P.91 Batch 6 — everything between the operator and real money, in one
    read-only payload.

    Available in EVERY mode, deliberately: the point of the surface is to
    show a PAPER operator exactly what LIVE would require, long before they
    switch. Nothing here enables anything; the writers are the POST routes
    below.

    Honesty: the per-strategy verdict is the paper-consistency gate, not an
    edge claim — the payload carries that label and its own `honesty_note`,
    and every Sharpe travels with its `n`."""
    from app.modules.executor.live_readiness import build_live_readiness

    try:
        return await build_live_readiness(request.app.state)
    except Exception as e:  # noqa: BLE001 — a broken panel must never be a
        # broken app, and it must never render as "ready".
        log.exception("live_readiness.report_failed")
        raise HTTPException(
            status_code=503,
            detail={"error": "readiness_unavailable", "msg": type(e).__name__},
        ) from e


# ─────────────────────────── arm for today ───────────────────────────


@router.post("/arm-today")
async def arm_today(request: Request) -> dict[str, Any]:
    """Gate 3 — 'Armed for today'. Required for every real-money ORDER (not
    to connect); expires at the next calendar day."""
    LiveTradingLock.write_unlock_flag()
    _invalidate_lock(request)
    # P.95 P2 — ET, matching the lock's reader and the LIVE daily
    # counters. Machine-local rolled mid-session east of ET.
    from app.modules.executor.live_trading_lock import et_today

    today = et_today().isoformat()
    await _audit(request, "LIVE_ARMED_FOR_TODAY", {"date": today, "mode": _mode(request)})
    log.info("live_readiness.armed_for_today", date=today)
    return {"ok": True, "armed_for": today, "lock": await _lock_report(request)}


@router.post("/disarm")
async def disarm(request: Request) -> dict[str, Any]:
    """Remove today's arm flag (no confirm — disarming is always safe)."""
    LiveTradingLock.clear_unlock_flag()
    _invalidate_lock(request)
    await _audit(request, "LIVE_DISARMED", {"mode": _mode(request)})
    return {"ok": True, "lock": await _lock_report(request)}


# ─────────────────────────── in-app enable toggle ───────────────────────────


class LiveEnabledBody(BaseModel):
    enabled: bool
    typed: str = ""


@router.post("/live-trading-enabled")
async def set_live_trading_enabled(body: LiveEnabledBody, request: Request) -> dict[str, Any]:
    """Gate 1 — the persisted in-app toggle (env `LIVE_TRADING_ENABLED=1`
    is the other way to satisfy it). Turning ON demands the exact typed
    phrase; turning OFF is always allowed."""
    es = getattr(request.app.state, "engine_state_repo", None)
    if es is None:
        raise HTTPException(status_code=503, detail="engine state store not available")
    if body.enabled and (body.typed or "").strip() != ENABLE_LIVE_TYPED:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "typed_confirm_required",
                "msg": f"Type exactly '{ENABLE_LIVE_TYPED}' to enable real-money trading.",
            },
        )
    await es.set(
        "live_trading_enabled",
        {"enabled": bool(body.enabled), "at": datetime.now(UTC).isoformat()},
    )
    _invalidate_lock(request)
    await _audit(
        request,
        "LIVE_TRADING_TOGGLED",
        {"enabled": bool(body.enabled), "mode": _mode(request)},
    )
    log.warning("live_readiness.live_trading_toggled", enabled=body.enabled)
    return {"ok": True, "enabled": bool(body.enabled), "lock": await _lock_report(request)}


# ─────────────────────────── quiz ───────────────────────────


@router.get("/quiz")
async def get_quiz() -> dict[str, Any]:
    return {
        "questions": live_quiz.public_questions(),
        "validity_days": 30,
        "note": "Type every answer exactly (case- and space-insensitive). All five must be correct.",
    }


class QuizBody(BaseModel):
    answers: dict[str, str] = Field(default_factory=dict)


@router.post("/quiz")
async def submit_quiz(body: QuizBody, request: Request) -> dict[str, Any]:
    passed, per_question = live_quiz.grade(body.answers)
    n_correct = sum(1 for r in per_question if r.get("correct"))
    if passed:
        LiveTradingLock.write_quiz_completed()
        _invalidate_lock(request)
        await _audit(
            request, "LIVE_QUIZ_PASSED",
            {"correct": n_correct, "total": len(per_question), "mode": _mode(request)},
        )
    else:
        await _audit(
            request, "LIVE_QUIZ_FAILED",
            {"correct": n_correct, "total": len(per_question), "mode": _mode(request)},
        )
    return {
        "ok": passed,
        "passed": passed,
        "correct": n_correct,
        "total": len(per_question),
        "results": per_question,
        "lock": await _lock_report(request) if passed else None,
    }
