"""Risk introspection endpoints (P.41.E E2).

Today's `live_pre_flight()` orchestrator runs all 8 safety checks in
fail-fast order but has zero callers in production (P.41.E F2). When
LIVE mode lands (P.G), an actual LiveExecutor will plug it in. Until
then this DRY-RUN endpoint exercises the harness against current
state so every check is battle-tested before it ever protects real
capital.

Operator can override symbol + qty via query params; sensible defaults
otherwise. Returns the raw `PreFlightReport` shape.
"""
from __future__ import annotations

from typing import Any

import structlog
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict

from app.modules.risk.daily_loss_breaker import BreakerTier
from app.modules.risk.live_ceilings import LiveCeilingConfig
from app.modules.risk.live_pre_flight import PreFlightInputs, live_pre_flight

router = APIRouter(prefix="/api/risk", tags=["risk"])
log = structlog.get_logger("api.risk")


# ─────────────────── P.91 — operator-editable LIVE limits ───────────────────


class LiveLimitsIn(BaseModel):
    """Partial update — every field optional; omitted fields keep their
    current value. Bounds are enforced by `LiveCeilingConfig.apply`.

    P.100 verification V16 — `max_risk_pct_per_trade` was missing, so a PUT
    carrying it was silently dropped (200, persisted=true, cap unchanged) or
    400'd as "no live-limit fields". Unknown keys now 422 instead of being
    silently ignored."""

    model_config = ConfigDict(extra="forbid")

    max_position_pct: float | None = None
    max_daily_risk_pct: float | None = None
    max_risk_pct_per_trade: float | None = None
    max_concurrent_positions: int | None = None
    max_trades_per_day: int | None = None
    max_qty_per_trade: int | None = None
    max_position_value_abs: float | None = None
    max_daily_dollar_risk_abs: float | None = None
    allow_shorts: bool | None = None
    pdt_rule_active: bool | None = None
    # Explicit "clear the absolute cap" switches (None in a partial update
    # means "unchanged", so clearing needs its own flag).
    clear_max_position_value_abs: bool = False
    clear_max_daily_dollar_risk_abs: bool = False


async def _live_equity(state: Any) -> float | None:
    """Best-effort current equity for the dollars-at-equity view. Reads
    the executor's broker only when it is a live-venue client (never
    probes the paper account for LIVE numbers)."""
    alpaca = getattr(state, "alpaca", None)
    if alpaca is None:
        return None
    # P.91 Batch 7 review — the docstring above promised this check; the code
    # did not have it. In PAPER the panel labelled "LIVE risk caps" was
    # rendering "At $100,000 equity: max position $5,000" from the PAPER
    # account — a real number attributed to the wrong account, the exact
    # class of honesty defect P.91 exists to remove. When the wired client
    # is not a live-venue client we return None and the panel says the
    # dollar values are unknown while the percentages still bind.
    is_paper = getattr(alpaca, "is_paper", None)
    if is_paper is None:
        is_paper = getattr(alpaca, "_paper", None)
    if is_paper is not False:  # True, or unknown → refuse to attribute
        return None
    try:
        acct = await alpaca.get_account()
        eq = float(getattr(acct, "equity", 0.0) or 0.0)
        return eq if eq > 0 else None
    except Exception:
        return None


def _limits_payload(cfg: LiveCeilingConfig, equity: float | None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "status": "ok",
        "limits": cfg.to_dict(),
        "bounds": {
            "max_position_pct": [0.0, 0.25],
            "max_daily_risk_pct": [0.0, 0.05],
            "max_risk_pct_per_trade": [0.0, 0.05],
            "max_concurrent_positions": [1, 10],
            "max_trades_per_day": [1, 50],
            "max_qty_per_trade": [1, 100_000],
        },
        "equity": equity,
        "dollars_at_equity": cfg.dollars_at(equity) if equity else None,
        "note": (
            "Equity-relative caps: the dollar values are recomputed from the "
            "live account equity on every order. Absolute caps (when set) "
            "bind as the MIN with the pct-derived cap."
        ),
    }
    return out


@router.get("/live-limits")
async def get_live_limits(request: Request) -> dict[str, Any]:
    """P.91 — the current operator-editable LIVE limits (+ what they mean
    in dollars at the current equity, when a broker account is readable)."""
    state = request.app.state
    cfg = getattr(state, "live_ceiling_config", None)
    if cfg is None:
        raise HTTPException(status_code=503, detail="live limits not wired")
    equity = await _live_equity(state)
    return _limits_payload(cfg, equity)


@router.put("/live-limits")
async def put_live_limits(body: LiveLimitsIn, request: Request) -> dict[str, Any]:
    """P.91 — edit the LIVE limits. Validated (bounds), applied to the
    SHARED `app.state.live_ceiling_config` IN PLACE (so the executor + the
    orchestrator + the registry all see the edit immediately), persisted to
    engine_state["live_limits"], and audited `LIVE_LIMITS_CHANGED{before,
    after}`. Note: flipping `allow_shorts` re-evaluates PAIRS' LIVE
    disable only at the next boot / mode switch (documented)."""
    state = request.app.state
    cfg = getattr(state, "live_ceiling_config", None)
    if cfg is None:
        raise HTTPException(status_code=503, detail="live limits not wired")

    updates: dict[str, Any] = {}
    for name in (
        "max_position_pct", "max_daily_risk_pct", "max_risk_pct_per_trade",
        "max_concurrent_positions",
        "max_trades_per_day", "max_qty_per_trade", "max_position_value_abs",
        "max_daily_dollar_risk_abs", "allow_shorts", "pdt_rule_active",
    ):
        val = getattr(body, name)
        if val is not None:
            updates[name] = val
    if body.clear_max_position_value_abs:
        updates["max_position_value_abs"] = None
    if body.clear_max_daily_dollar_risk_abs:
        updates["max_daily_dollar_risk_abs"] = None
    if not updates:
        raise HTTPException(status_code=400, detail="no live-limit fields supplied")

    before = cfg.to_dict()
    try:
        new_cfg = cfg.apply(updates)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    # Mutate the SHARED instance in place (identity is what the executor,
    # the orchestrator and the registry hold).
    for k, v in new_cfg.to_dict().items():
        setattr(cfg, k, v)
    # The margin monitor mirrors the PDT flag.
    im = getattr(state, "intraday_margin", None)
    if im is not None:
        try:
            im.pdt_rule_active = bool(cfg.pdt_rule_active)
        except Exception:
            pass
    after = cfg.to_dict()

    # P.91 Batch 4 review R7 — turning shorting OFF must actually stand the
    # already-armed short strategies DOWN. Nothing on the LIVE submit path
    # re-checks `allow_shorts` per strategy (the orchestrator veto only
    # inspects `proposal.side == "SELL"`), and `structural_blockers` is
    # evaluated on demand, so a strategy armed while shorts were allowed
    # kept trading real money after the operator revoked the posture.
    shorts_revoked = bool(before.get("allow_shorts")) and not bool(after.get("allow_shorts"))
    stood_down: list[str] = []
    # ... of which these are disabled in-process but NOT recorded, so a
    # restart could re-arm them (P.91 Batch 7 second-pass review).
    not_persisted: list[str] = []
    if shorts_revoked and (getattr(getattr(state, "settings", None), "mode", "") or "").upper() == "LIVE":
        orch = getattr(state, "orchestrator", None)
        slots = dict(getattr(orch, "slots", {}) or {}) if orch is not None else {}
        from app.modules.strategies.live_enable import guarded_disable

        for sid, slot in slots.items():
            strat = getattr(slot, "strategy", None)
            if not getattr(slot, "enabled", False):
                continue
            if not bool(getattr(strat, "requires_shorting", False)):
                continue
            try:
                _res = await guarded_disable(
                    state, str(sid),
                    reason="allow_shorts_revoked: LIVE is long-only",
                    user="operator",
                )
                # P.91 Batch 7 second-pass review — record the stand-down on
                # `ok`, not on full success. A strategy whose record failed to
                # persist IS stood down; dropping it from the list made the
                # permanent LIVE_LIMITS_CHANGED audit claim the revocation
                # stood nothing down when it had.
                if _res:
                    stood_down.append(str(sid))
                    if not getattr(_res, "persisted", True):
                        not_persisted.append(str(sid))
            except Exception:  # noqa: BLE001 — never fail the limits write
                log.warning("risk.short_standdown_err", strategy_id=str(sid))

    repo = getattr(state, "engine_state_repo", None)
    persisted = False
    if repo is not None:
        try:
            await repo.set("live_limits", after)
            persisted = True
        except Exception:
            persisted = False

    audit = getattr(state, "audit_logger", None)
    if audit is not None:
        try:
            await audit.record(
                action="LIVE_LIMITS_CHANGED",
                user="operator",
                payload={
                    "before": before,
                    "after": after,
                    "persisted": persisted,
                    "shorts_revoked_stood_down": stood_down,
                    "shorts_standdown_not_persisted": not_persisted,
                },
            )
        except Exception:
            pass

    equity = await _live_equity(state)
    out = _limits_payload(cfg, equity)
    out["persisted"] = persisted
    out["changed"] = sorted(k for k in after if before.get(k) != after.get(k))
    out["stood_down"] = stood_down
    if not_persisted:
        out["warning"] = (
            "Stood down "
            + ", ".join(not_persisted)
            + " but could NOT save the stand-down — a restart may re-arm "
            "them. Check disk/database health, then disable them again."
        )
    return out


@router.get("/preflight-dry-run")
async def preflight_dry_run(
    request: Request,
    symbol: str = Query("AAPL", min_length=1, max_length=10),
    qty: int = Query(10, ge=1, le=10_000),
    entry_price: float | None = Query(
        None,
        description=(
            "Override proposed entry price. When omitted, the dry-run uses "
            "$200 as a representative mid-cap price — purely for sanity "
            "checking the harness, NOT for real sizing."
        ),
    ),
    stop_pct: float = Query(
        0.025,
        ge=0.001,
        le=0.10,
        description="Stop offset from entry as a fraction (default 2.5%).",
    ),
) -> dict[str, Any]:
    """Run all 8 preflight safety checks against current state.

    Returns:
        {
          "passed": bool,
          "failed": [str, ...],
          "notes": [str, ...],
          "inputs": { ... },          # echoed back for transparency
          "infra_ready": bool,        # false when live_lock / breaker / etc unwired
        }
    """
    state = request.app.state
    live_lock = getattr(state, "live_lock", None)
    intraday = getattr(state, "intraday_margin", None)
    getattr(state, "daily_loss_breaker", None)
    ceilings = getattr(state, "live_ceiling_config", None)
    alpaca = getattr(state, "alpaca", None)
    engine_state_repo = getattr(state, "engine_state_repo", None)

    if not all([live_lock, intraday, ceilings]):
        return {
            "passed": False,
            "failed": ["infra_unwired"],
            "notes": [
                "live_lock / intraday_margin / live_ceiling_config not on "
                "app.state — wire in lifespan.py before E2 can run."
            ],
            "infra_ready": False,
        }

    # Pull current breaker tier from engine_state (set by P.41.E F1
    # `_breaker_loop`). Default to OK when not yet evaluated.
    breaker_tier = BreakerTier.OK
    if engine_state_repo is not None:
        try:
            row = await engine_state_repo.get("breaker_tier")
            if isinstance(row, dict) and row.get("tier"):
                tier_name = str(row["tier"])
                if hasattr(BreakerTier, tier_name):
                    breaker_tier = getattr(BreakerTier, tier_name)
        except Exception:
            pass

    # Current account snapshot — live equity, open positions count,
    # today's cumulative dollar risk. Fall back to safe defaults when
    # broker unavailable (DEMO mode).
    equity = 50_000.0
    sum_open_market_value = 0.0
    current_open_positions = 0
    if alpaca is not None:
        try:
            acct = await alpaca.get_account()
            equity = float(getattr(acct, "equity", 0) or equity)
        except Exception:
            pass
        try:
            positions = await alpaca.list_positions()
            current_open_positions = len(positions or [])
            sum_open_market_value = sum(
                float(getattr(p, "market_value", 0) or 0)
                for p in positions or []
            )
        except Exception:
            pass

    # Synthesize a representative proposal at the given symbol/qty.
    proposed_entry_price = float(entry_price) if entry_price else 200.0
    proposed_stop_price = proposed_entry_price * (1.0 - stop_pct)
    proposed_position_value = float(qty) * proposed_entry_price
    proposed_dollar_risk = proposed_position_value * stop_pct

    inputs = PreFlightInputs(
        proposed_position_value=proposed_position_value,
        proposed_qty=qty,
        proposed_dollar_risk=proposed_dollar_risk,
        proposed_entry_price=proposed_entry_price,
        proposed_stop_price=proposed_stop_price,
        equity=equity,
        sum_open_market_value=sum_open_market_value,
        current_open_positions=current_open_positions,
        cumulative_dollar_risk_today=0.0,  # not yet tracked in v1
        trades_today=0,
    )

    report = await live_pre_flight(
        inputs=inputs,
        live_lock=live_lock,
        breaker_tier=breaker_tier,
        intraday=intraday,
        ceilings=ceilings,
        wash_sale_check=None,
        broker_legacy_pdt=False,
    )

    return {
        "passed": report.passed,
        "failed": list(report.failed),
        "notes": list(report.notes),
        "inputs": {
            "symbol": symbol,
            "qty": qty,
            "entry_price": proposed_entry_price,
            "stop_price": proposed_stop_price,
            "position_value": proposed_position_value,
            "dollar_risk": proposed_dollar_risk,
            "equity": equity,
            "open_positions": current_open_positions,
            "breaker_tier": breaker_tier.name,
        },
        "infra_ready": True,
    }


@router.get("/portfolio-stress")
async def portfolio_stress(request: Request, shock: float = -0.20) -> dict[str, Any]:
    """P.101 F — read-only risk + stress view of this system's own book.
    `shock` is clamped to [-0.50, -0.01]; results are cached for 60 s."""
    from app.modules.analytics.portfolio_stress import build_portfolio_stress

    return await build_portfolio_stress(request.app.state, shock=shock)
