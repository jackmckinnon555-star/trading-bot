"""Live-trading 7-check lock status (P.21.F3 → P.91).

Read-only endpoint that lets the UI show the operator how many of the
seven gates are passing. P.91 — reads the ONE shared evaluator on
`app.state.live_lock` (the same instance `POST /api/mode/live` and every
LIVE `PaperExecutor.submit` consult), so the panel can never disagree
with what the app would actually do. A fresh (uncached) evaluation runs
on each GET; the executor's cached report is invalidated afterwards so a
gate the operator just fixed is picked up by the next order.

  GET /api/live-trading/lock-status
      → { unlocked, connect_ready, failed: [...], details: {...},
          gates: [{key, label, passing, hint, required_for_connect,
                   detail}, ...],
          kill_flag: {until, expired, tier?, reason?, loss_pct?, written_at?} | null }

P.45.AA adds:
  POST /api/live-trading/clear-kill-flag
      body: {"confirm": true}
      → clears the kill flag + audit row + returns the refreshed
        lock-status payload.
"""
from __future__ import annotations

import contextlib
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.modules.executor.live_trading_lock import (
    GATE_HINTS,
    GATE_LABELS,
    REQUIRED_FOR_CONNECT,
    LiveTradingLock,
)

router = APIRouter(prefix="/api/live-trading", tags=["live-trading"])


def _kill_flag_block() -> dict[str, Any] | None:
    """P.45.AA — return a UI-friendly view of the on-disk kill flag.

    Strips the raw file text and the mtime fallback when the file
    carries a richer `written_at` line. Returns ``None`` when the
    flag does not exist.
    """
    meta = LiveTradingLock.read_kill_flag_meta()
    if meta is None:
        return None
    out: dict[str, Any] = {
        "until": meta.get("until"),
        "expired": bool(meta.get("expired", False)),
    }
    for opt in ("tier", "reason", "loss_pct"):
        if opt in meta:
            out[opt] = meta[opt]
    # Prefer the explicit `written_at` line; fall back to mtime when
    # we only have a legacy single-line flag from a prior version.
    written = meta.get("written_at") or meta.get("written_at_mtime")
    if written:
        out["written_at"] = written
    return out


def _lock_for(request: Request) -> LiveTradingLock:
    """The shared evaluator. Falls back to a bare lock (no callables →
    gates 2 and 6 fail honestly) only when lifespan hasn't wired one —
    e.g. a test app without the state attribute."""
    lock = getattr(request.app.state, "live_lock", None)
    if lock is None:
        lock = LiveTradingLock()
    return lock


async def _build_lock_status(request: Request) -> dict[str, Any]:
    lock = _lock_for(request)
    report = await lock.is_unlocked()
    # The executor caches ≤30 s; a fresh evaluation here should become
    # the cached one so "the panel says green" == "the next order sees
    # green" (and vice-versa).
    with contextlib.suppress(Exception):
        lock.invalidate()
    gates = [g.as_dict() for g in report.gates]
    if not gates:  # defensive — a report without gates (should not happen)
        gates = [
            {
                "key": k,
                "label": GATE_LABELS[k],
                "passing": False,
                "hint": GATE_HINTS[k],
                "required_for_connect": k in REQUIRED_FOR_CONNECT,
                "detail": None,
            }
            for k in GATE_LABELS
        ]
    return {
        "status": "ok",
        "unlocked": report.unlocked,
        "connect_ready": report.connect_ready,
        "failed": report.failed,
        "details": report.details,
        "gates": gates,
        "passing_count": sum(1 for g in gates if g["passing"]),
        "total_count": len(gates),
        "kill_flag": _kill_flag_block(),
    }


@router.get("/lock-status")
async def lock_status(request: Request) -> dict[str, Any]:
    return await _build_lock_status(request)


class ClearKillFlagBody(BaseModel):
    confirm: bool = False


@router.post("/clear-kill-flag")
async def clear_kill_flag(
    body: ClearKillFlagBody, request: Request
) -> dict[str, Any]:
    """P.45.AA — operator-initiated kill-flag clear.

    Destructive: removes the kill flag if present. The request body must
    include ``{"confirm": true}`` to proceed. Captures the parsed flag
    metadata to the audit log so the cleared state stays auditable.

    Returns the refreshed lock-status payload (mirrors GET /lock-status)
    so the caller can update the UI in-place.
    """
    if not body.confirm:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "confirm_required",
                "msg": "POST /api/live-trading/clear-kill-flag requires {\"confirm\": true}",
            },
        )

    meta_before = LiveTradingLock.read_kill_flag_meta()
    LiveTradingLock.clear_kill_flag()
    # P.91 — the executor's cached report must forget the kill flag.
    with contextlib.suppress(Exception):
        _lock_for(request).invalidate()

    audit_logger = getattr(request.app.state, "audit_logger", None)
    if audit_logger is not None:
        with contextlib.suppress(Exception):
            await audit_logger.record(
                action="LIVE_TRADING_KILL_FLAG_CLEARED",
                user="operator",
                payload={
                    "had_flag": meta_before is not None,
                    "until": (meta_before or {}).get("until"),
                    "tier": (meta_before or {}).get("tier"),
                    "reason": (meta_before or {}).get("reason"),
                    "loss_pct": (meta_before or {}).get("loss_pct"),
                    "written_at": (meta_before or {}).get("written_at")
                    or (meta_before or {}).get("written_at_mtime"),
                    "mode": (
                        getattr(request.app.state.settings, "mode", None)
                        or "PAPER"
                    ).upper(),
                },
            )

    return await _build_lock_status(request)
