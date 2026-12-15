"""Learning-state API (P.26).

Surfaces the bot's self-improvement signals so the dashboard can show
the operator what's actually happening behind the scenes:

  GET /api/learning/state
      → {
          status,
          factor_ic: [{factor_id, rolling_ic, n_trades, muted}],
          recent_adjustments: [{ts, tier, target, change, reason}],
          tunable_params: [{strategy_id, name, default, current, band}],
          tier_bounds: {tier_1, tier_2, tier_3, tier_4},
        }

Tier-1 (per-trade weight adaptation via AdaptiveLearner) is wired as
of P.70.A: the orchestrator's central trade-close fan-out feeds each
closed trade's realized outcome into `AdaptiveLearner.on_trade_close`,
which accrues the per-context bucket WEIGHTS (regime / hour-of-day /
score / tags) and persists them to engine_state; a dormant-until-100-
trades, clamped [0.5, 1.5] multiplier folds into the sizer. The
IcTracker / per-factor auto-mute half is NOT yet live — it needs the
per-factor z-score breakdown persisted at submit (a follow-on change),
so `factor_ic` reflects only the accrued IC observations, not a wired
score-mute. Tier-2 / Tier-3 / Tier-4 entries appear in
`recent_adjustments` once those tiers are wired (Tier 2 via
`param_tuner.py`; Tier 3+4 are P.27+).

Read-only. Cheap (a couple of SQL hits + in-memory aggregation), so
the LearningCard polls this every 30s.
"""
from __future__ import annotations

import contextlib
from dataclasses import asdict
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.modules.strategies.learning_bounds import (
    TIER_1,
    TIER_2,
    TIER_3,
    TIER_4,
    TUNABLE_PARAMS,
    lookup_param,
    tier2_band,
)

router = APIRouter(prefix="/api/learning", tags=["learning"])


_RECENT_ADJUSTMENTS_LIMIT = 30


@router.get("/state")
async def learning_state(request: Request) -> dict[str, Any]:
    state = request.app.state

    # ── Factor IC (Tier 1) ──────────────────────────────────────────
    factor_ic: list[dict[str, Any]] = []
    learner = getattr(state, "adaptive_learner", None)
    if learner is not None and hasattr(learner, "ic"):
        try:
            factor_ic = learner.ic.snapshot()
        except Exception:
            factor_ic = []

    # ── Tunable params + their currently-effective values ───────────
    # Tier 2's param_tuner writes overrides into engine_state under
    # `strategy_<id>_tuned_params`. The endpoint reads those so the
    # operator can see "default 8.0 → tuned 7.2" inline.
    tuned_overrides: dict[str, dict[str, float]] = {}
    repo = getattr(state, "engine_state_repo", None)
    if repo is not None:
        # Aggregate by-strategy param overrides. One round-trip per
        # strategy in TUNABLE_PARAMS; cheap.
        seen_strategies: set[str] = set()
        for spec in TUNABLE_PARAMS:
            if spec.strategy_id in seen_strategies:
                continue
            seen_strategies.add(spec.strategy_id)
            try:
                v = await repo.get(f"strategy_{spec.strategy_id}_tuned_params")
            except Exception:
                v = None
            if isinstance(v, dict):
                tuned_overrides[spec.strategy_id] = {
                    k: float(val) for k, val in v.items()
                    if isinstance(val, (int, float))
                }

    tunable_payload: list[dict[str, Any]] = []
    for spec in TUNABLE_PARAMS:
        lo, hi = tier2_band(spec)
        current = tuned_overrides.get(spec.strategy_id, {}).get(spec.name)
        tunable_payload.append({
            "strategy_id": spec.strategy_id,
            "name": spec.name,
            "default": spec.default,
            "current": current if current is not None else spec.default,
            "band_lo": lo,
            "band_hi": hi,
            "min_value": spec.min_value,
            "max_value": spec.max_value,
            "desc": spec.desc,
        })

    # ── Recent auto-adjustments (Tier 1/2/3 audit trail) ────────────
    recent_adjustments: list[dict[str, Any]] = []
    audit_repo = getattr(state, "audit_repo", None)
    if audit_repo is not None:
        try:
            rows = await audit_repo.filter(
                actions=[
                    "FACTOR_AUTO_MUTED",
                    "FACTOR_AUTO_UNMUTED",
                    "PARAM_TUNED_TIER2",
                    "PARAM_TUNED_TIER3",
                    "STRATEGY_AUTO_DISABLED",
                    "PARAM_ADJUSTMENT_APPLIED",
                ],
                limit=_RECENT_ADJUSTMENTS_LIMIT,
            )
            recent_adjustments = [
                {
                    "id": int(r.id),
                    "ts": r.ts.isoformat() if r.ts else None,
                    "action": r.action,
                    "payload": r.payload_json or {},
                }
                for r in rows
            ]
        except Exception:
            recent_adjustments = []

    # ── Self-refine last-run blob (Tier 4) ─────────────────────────
    self_refine_last_run = None
    if repo is not None:
        try:
            v = await repo.get("self_refine_last_run")
            if isinstance(v, dict):
                self_refine_last_run = v
        except Exception:
            self_refine_last_run = None

    return {
        "status": "ok",
        "factor_ic": factor_ic,
        "tunable_params": tunable_payload,
        "recent_adjustments": recent_adjustments,
        "self_refine_last_run": self_refine_last_run,
        "tier_bounds": {
            "TIER_1": asdict(TIER_1),
            "TIER_2": asdict(TIER_2),
            "TIER_3": asdict(TIER_3),
            "TIER_4": asdict(TIER_4),
        },
    }


@router.get("/attribution")
async def attribution(
    request: Request, window: str = "30d"
) -> dict[str, Any]:
    """Per-tier P&L attribution (P.27.E).

    Decomposes total P&L over `window` into Tier 0 (baseline) + Tier
    1-4 (learning contributions) + REGIME (residual). The headline
    operator surface for "is the bot actually working?".

    Implementation note: v1 uses decision-counting attribution
    (proportional split based on audit-row counts per tier).
    Replaceable with full counterfactual replay in P.27.E follow-up.
    """
    from app.modules.learning.attribution import build_attribution_report

    state = request.app.state
    trades_repo = getattr(state, "trades_repo", None)
    audit_repo = getattr(state, "audit_repo", None)
    if trades_repo is None or audit_repo is None:
        return {"status": "no_db"}
    report = await build_attribution_report(
        trades_repo=trades_repo,
        audit_repo=audit_repo,
        window=window,
    )
    # P.28.D4 — friendly method label for operator-facing UI.
    payload = {"status": "ok", **report.to_dict()}
    method_raw = payload.get("method", "")
    payload["method_label"] = {
        "decision_count_v1": "Approximate (decision-count v1)",
        "counterfactual_replay_v1": "Counterfactual replay (v1)",
    }.get(method_raw, method_raw)
    return payload


@router.get("/drawdown-status")
async def drawdown_status(request: Request) -> dict[str, Any]:
    """Current state of the P.27.C book-level drawdown throttle.

    Returns:
        status: 'ok' | 'no_state'
        active_level: 'DRAWDOWN_THROTTLE_50PCT' | ... | null
        current_dd_pct: float
        peak_combined_pnl: float
        pre_throttle_sleeves: {strategy_id: float}
        consecutive_recovery_evals: int
        recovery_required: int   (the threshold)
    """
    repo = getattr(request.app.state, "engine_state_repo", None)
    if repo is None:
        return {"status": "no_state"}
    try:
        state = await repo.get("drawdown_throttle_state")
    except Exception:
        state = None
    if not isinstance(state, dict):
        return {
            "status": "ok",
            "active_level": None,
            "current_dd_pct": 0.0,
            "peak_combined_pnl": 0.0,
            "pre_throttle_sleeves": {},
            "consecutive_recovery_evals": 0,
            "recovery_required": 5,
        }
    return {
        "status": "ok",
        "active_level": state.get("active_level"),
        "current_dd_pct": state.get("current_dd_pct") or 0.0,
        "peak_combined_pnl": state.get("peak_combined_pnl") or 0.0,
        "pre_throttle_sleeves": state.get("pre_throttle_sleeves") or {},
        "consecutive_recovery_evals": state.get(
            "consecutive_recovery_evals", 0
        )
        or 0,
        "recovery_required": 5,
    }


class DrawdownRecoveryConfirmIn(BaseModel):
    by: str = Field(default="operator", max_length=50)
    reason: str | None = Field(default=None, max_length=500)


@router.post("/drawdown-recovery-confirm")
async def drawdown_recovery_confirm(
    body: DrawdownRecoveryConfirmIn, request: Request
) -> dict[str, Any]:
    """Operator override — manually clear an active drawdown throttle.

    Reads the persisted `pre_throttle_sleeves` and restores them via
    the wired `sleeve_setter` (when available). Always audited as
    `DRAWDOWN_RECOVERY_OPERATOR_OVERRIDE` so the action is traceable.

    Use cases: operator believes the drawdown was driven by a
    transient event (single bad print, broker glitch) and wants to
    skip the 5-eval recovery counter.
    """
    state_repo = getattr(request.app.state, "engine_state_repo", None)
    audit = getattr(request.app.state, "audit_logger", None)
    throttle = getattr(request.app.state, "drawdown_throttle", None)
    if state_repo is None:
        raise HTTPException(status_code=503, detail="state repo not wired")

    # P.100 verification V14/V23 — the throttle reads its state through
    # `throttle_state_for_mode`, which IGNORES a record that is unstamped
    # (in LIVE) or stamped for another mode. An unstamped cleared_state
    # therefore made LIVE forget the override's cooldown on its very next
    # run and re-engage the tier (the kill tier included). Read the record
    # the same way the throttle does, and always stamp the running mode.
    from app.modules.risk.drawdown_throttle import (
        THROTTLE_STATE_LOCK,
        throttle_state_for_mode,
    )

    # P.101 review 6 — the read through the write below runs under the lock
    # every writer of the throttle state takes.
    async with THROTTLE_STATE_LOCK:
        return await _override_locked(
            body, state_repo, audit, throttle, request, throttle_state_for_mode
        )


async def _override_locked(
    body: Any, state_repo: Any, audit: Any, throttle: Any, request: Request,
    throttle_state_for_mode: Any,
) -> dict[str, Any]:
    running_mode = str(
        getattr(throttle, "mode", None)
        or getattr(getattr(request.app.state, "settings", None), "mode", None)
        or "PAPER"
    ).upper()
    try:
        stored = await state_repo.get("drawdown_throttle_state")
    except Exception:
        stored = None
    state = throttle_state_for_mode(stored, running_mode)
    if not state.get("active_level"):
        return {"ok": True, "no_active_throttle": True}

    pre = state.get("pre_throttle_sleeves") or {}
    # Restore sleeves.
    if throttle is not None and pre:
        with contextlib.suppress(Exception):
            await throttle._set_sleeves(pre)
    # P.46.H — record post-override cooldown so the throttle does
    # not immediately re-fire on the same equity history. Cooldown
    # lifts after 30 min OR a new account peak above the current.
    from datetime import UTC, datetime, timedelta
    cooldown_s = (
        getattr(throttle, "override_cooldown_s", 30 * 60)
        if throttle is not None
        else 30 * 60
    )
    override_until_ts = (
        datetime.now(UTC) + timedelta(seconds=cooldown_s)
    ).isoformat()
    override_until_peak = state.get("peak_combined_pnl") or 0.0
    cleared_state = {
        "active_level": None,
        "engaged_at": None,
        "pre_throttle_sleeves": {},
        "consecutive_recovery_evals": 0,
        "current_dd_pct": state.get("current_dd_pct") or 0.0,
        "peak_combined_pnl": state.get("peak_combined_pnl") or 0.0,
        "override_until_ts": override_until_ts,
        "override_until_peak": override_until_peak,
        "mode": running_mode,
    }
    try:
        await state_repo.set("drawdown_throttle_state", cleared_state)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"persist failed: {e}")

    if audit is not None:
        with contextlib.suppress(Exception):
            await audit.record(
                action="DRAWDOWN_RECOVERY_OPERATOR_OVERRIDE",
                user=body.by,
                payload={
                    "from_level": state.get("active_level"),
                    "restored_sleeves": pre,
                    "reason": body.reason,
                    # P.46.H — operator-visible cooldown info.
                    "override_until_ts": override_until_ts,
                    "override_until_peak": override_until_peak,
                    "note": (
                        "Throttle will not re-fire for 30 min OR until "
                        "a new account peak above the current."
                    ),
                },
            )
    return {
        "ok": True,
        "from_level": state.get("active_level"),
        "restored_sleeves": pre,
    }


@router.get("/backtest-validation-history")
async def backtest_validation_history(
    request: Request, limit: int = 50
) -> dict[str, Any]:
    """Last N Tier-5 backtest verdicts for the operator audit pane.

    Returned shape mirrors `BacktestVerdict.to_dict()` plus a top-level
    `n_pass`/`n_fail`/`n_insufficient`/`n_needs_bars` summary so the UI
    doesn't have to re-aggregate.
    """
    cache = getattr(request.app.state, "backtest_cache", None)
    if cache is None:
        return {"status": "no_cache", "items": [], "summary": {}}
    items = await cache.history(limit=limit)
    payload = [v.to_dict() for v in items]
    summary = {
        "n_pass": sum(1 for v in items if v.verdict == "PASS"),
        "n_fail": sum(1 for v in items if v.verdict == "FAIL"),
        "n_insufficient": sum(
            1 for v in items if v.verdict == "INSUFFICIENT_DATA"
        ),
        "n_needs_bars": sum(
            1 for v in items if v.verdict == "NEEDS_BAR_REPLAY"
        ),
        "total": len(items),
    }
    return {"status": "ok", "items": payload, "summary": summary}


@router.get("/bucket-cis")
async def bucket_credible_intervals(request: Request) -> dict[str, Any]:
    """P.28.B3 — Bayesian bucket credible intervals.

    Returns per-bucket (α, β, mean, CI) when the Bayesian learner is
    enabled (env `LEARNING_USE_BAYESIAN_BUCKETS=1`). Otherwise returns
    `feature_flag: ewma_legacy` so the operator UI knows the EWMA
    path is still canonical.
    """
    from app.modules.adaptive.bayesian_buckets import (
        BayesianBucketLearner,
        _is_enabled,
    )

    state = request.app.state
    learner = getattr(state, "bayesian_bucket_learner", None)
    if learner is None:
        # Try to construct one on the fly so the endpoint at least
        # returns the empty/default shape during early lifespan boot.
        engine_state_repo = getattr(state, "engine_state_repo", None)
        if engine_state_repo is not None:
            learner = BayesianBucketLearner(
                engine_state_repo=engine_state_repo
            )
            with contextlib.suppress(Exception):
                await learner.restore()

    if learner is None:
        return {
            "status": "ok",
            "feature_flag": "ewma_legacy",
            "buckets": {},
        }

    buckets = {b["key"]: b for b in learner.snapshot()}
    return {
        "status": "ok",
        "feature_flag": "bayesian" if _is_enabled() else "ewma_legacy",
        "buckets": buckets,
    }


@router.get("/walk-forward-history")
async def walk_forward_history(
    request: Request, limit: int = 30
) -> dict[str, Any]:
    """P.28.C1 — Last N walk-forward CV outcomes (KEPT or REVERTED).

    Reads from the audit log (filtered to WALK_FORWARD_KEPT /
    WALK_FORWARD_REVERTED). Returns chronological newest-first.
    """
    audit_repo = getattr(request.app.state, "audit_repo", None)
    if audit_repo is None:
        return {"status": "no_audit", "items": [], "summary": {}}
    try:
        # Pull a generous window then filter — audit_repo APIs vary by
        # tenant; this avoids assuming a specific filter signature.
        all_recent = await audit_repo.list_recent(limit=max(500, limit * 10))
    except Exception:
        return {"status": "no_audit", "items": [], "summary": {}}

    wanted_actions = {"WALK_FORWARD_KEPT", "WALK_FORWARD_REVERTED"}
    items: list[dict[str, Any]] = []
    for row in all_recent:
        action = getattr(row, "action", None)
        if action not in wanted_actions:
            continue
        payload = getattr(row, "payload", None) or getattr(row, "payload_json", None) or {}
        items.append({
            "ts": (
                row.ts.isoformat() if getattr(row, "ts", None) else None
            ),
            "action": action,
            "strategy_id": payload.get("strategy_id"),
            "param": payload.get("param"),
            "tuned_value": payload.get("tuned_value"),
            "default_value": payload.get("default_value"),
            "verdict": payload.get("verdict"),
            "reasons": payload.get("reasons", []),
        })
        if len(items) >= limit:
            break
    summary = {
        "n_kept": sum(1 for it in items if it["action"] == "WALK_FORWARD_KEPT"),
        "n_reverted": sum(
            1 for it in items if it["action"] == "WALK_FORWARD_REVERTED"
        ),
        "total": len(items),
    }
    return {"status": "ok", "items": items, "summary": summary}


@router.get("/refine-history")
async def refine_history(
    request: Request, limit: int = 16
) -> dict[str, Any]:
    """P.28.C2 — Last K Tier-4 critique entries.

    Reads from `engine_state.refine_history` (capped 16 by default per
    P.27.D + P.28.B6 byte cap). Each entry carries summary, n_proposals,
    kinds, and outcomes (backfilled by record_outcome on operator
    decisions).
    """
    engine_state_repo = getattr(request.app.state, "engine_state_repo", None)
    if engine_state_repo is None:
        return {"status": "no_state", "items": []}
    try:
        rows = await engine_state_repo.get("refine_history")
    except Exception:
        rows = None
    if not isinstance(rows, list):
        return {"status": "ok", "items": []}
    # Most-recent-first slice
    sliced = list(rows)[-max(0, limit):]
    sliced.reverse()
    return {"status": "ok", "items": sliced}


@router.get("/freeze-windows")
async def list_freeze_windows(request: Request) -> dict[str, Any]:
    """P.28.C4 — List active + expired freeze windows."""
    repo = getattr(request.app.state, "freeze_windows_repo", None)
    if repo is None:
        return {"status": "no_repo", "active": [], "expired": []}
    active = await repo.list_active()
    all_rows = await repo.list_all()
    active_ids = {r.id for r in active}
    expired = [r for r in all_rows if r.id not in active_ids]
    return {
        "status": "ok",
        "active": [r.to_dict() for r in active],
        "expired": [r.to_dict() for r in expired],
    }


class AddFreezeIn(BaseModel):
    strategy_id: str | None = None
    param: str | None = None
    from_iso: str = Field(..., min_length=1)
    until_iso: str = Field(..., min_length=1)
    reason: str | None = Field(default=None, max_length=500)
    by: str = Field(default="operator", max_length=50)


@router.post("/freeze-windows")
async def add_freeze_window(
    body: AddFreezeIn, request: Request
) -> dict[str, Any]:
    """P.28.C4 — Declare a new freeze window."""
    from datetime import datetime as _dt

    repo = getattr(request.app.state, "freeze_windows_repo", None)
    if repo is None:
        raise HTTPException(status_code=503, detail="freeze_windows_repo not wired")
    # Validation
    try:
        from_dt = _dt.fromisoformat(body.from_iso)
        until_dt = _dt.fromisoformat(body.until_iso)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"invalid iso ts: {e}") from e
    if until_dt <= from_dt:
        raise HTTPException(
            status_code=400, detail="until_iso must be after from_iso"
        )
    if (until_dt - from_dt).days > 90:
        raise HTTPException(
            status_code=400, detail="freeze window must be ≤ 90 days"
        )
    fid = await repo.add(
        strategy_id=body.strategy_id,
        param=body.param,
        from_iso=body.from_iso,
        until_iso=body.until_iso,
        reason=body.reason,
        by=body.by,
    )
    audit = getattr(request.app.state, "audit_logger", None)
    if audit is not None:
        with contextlib.suppress(Exception):
            await audit.record(
                action="FREEZE_WINDOW_DECLARED",
                user=body.by,
                payload={
                    "freeze_id": fid,
                    "strategy_id": body.strategy_id,
                    "param": body.param,
                    "from_iso": body.from_iso,
                    "until_iso": body.until_iso,
                    "reason": body.reason,
                },
            )
    return {"status": "ok", "freeze_id": fid}


@router.delete("/freeze-windows/{freeze_id}")
async def delete_freeze_window(
    freeze_id: int, request: Request
) -> dict[str, Any]:
    """P.28.C4 — Remove a freeze window."""
    repo = getattr(request.app.state, "freeze_windows_repo", None)
    if repo is None:
        raise HTTPException(status_code=503, detail="freeze_windows_repo not wired")
    deleted = await repo.delete(freeze_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"freeze {freeze_id} not found")
    audit = getattr(request.app.state, "audit_logger", None)
    if audit is not None:
        with contextlib.suppress(Exception):
            await audit.record(
                action="FREEZE_WINDOW_DELETED",
                user="operator",
                payload={"freeze_id": freeze_id},
            )
    return {"status": "ok", "deleted": True}


class RevertIn(BaseModel):
    strategy_id: str = Field(..., min_length=1, max_length=64)
    param: str = Field(..., min_length=1, max_length=64)
    by: str = Field(default="operator", max_length=50)


@router.post("/revert")
async def revert_param(body: RevertIn, request: Request) -> dict[str, Any]:
    """Revert a tuned param back to its previously-stored prior value.

    The Tier-2 tuner + Tier-4 apply path both stash `<name>_prior`
    alongside the new value. This endpoint pulls that prior, writes
    it back as the active value, and audits the revert.
    """
    spec = lookup_param(body.strategy_id, body.param)
    if spec is None:
        raise HTTPException(
            status_code=404,
            detail=f"unknown tunable param {body.strategy_id}.{body.param}",
        )
    repo = getattr(request.app.state, "engine_state_repo", None)
    if repo is None:
        raise HTTPException(status_code=503, detail="engine_state_repo not wired")

    key = f"strategy_{body.strategy_id}_tuned_params"
    try:
        existing = await repo.get(key)
    except Exception:
        existing = None
    overrides = dict(existing) if isinstance(existing, dict) else {}
    prior = overrides.get(f"{body.param}_prior", spec.default)
    if not isinstance(prior, (int, float)):
        prior = spec.default
    current = overrides.get(body.param, spec.default)
    if not isinstance(current, (int, float)):
        current = spec.default
    overrides[body.param] = float(prior)
    overrides[f"{body.param}_prior"] = float(current)
    try:
        await repo.set(key, overrides)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"persist failed: {e}")

    audit = getattr(request.app.state, "audit_logger", None)
    if audit is not None:
        with contextlib.suppress(Exception):
            await audit.record(
                action="PARAM_REVERTED",
                user=body.by,
                payload={
                    "strategy_id": body.strategy_id,
                    "param": body.param,
                    "from_value": current,
                    "to_value": prior,
                },
            )

    return {
        "ok": True,
        "strategy_id": body.strategy_id,
        "param": body.param,
        "from_value": current,
        "to_value": prior,
    }
