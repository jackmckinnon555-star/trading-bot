"""Strategies API.

Endpoints (per pivot plan §P.B.8):
  GET    /api/strategies              — list all registered + per-strategy state
  GET    /api/strategies/{id}         — single strategy detail (track record + history)
  POST   /api/strategies/{id}/enable  — re-enable a disabled strategy
  POST   /api/strategies/{id}/disable — operator manually disable
  POST   /api/strategies/{id}/sleeve/lock    — pin sleeve_pct
  POST   /api/strategies/{id}/sleeve/unlock  — release pin
  GET    /api/strategies/{id}/track-record   — historical snapshot series

When the orchestrator isn't wired (no broker), endpoints return empty
lists with `status: "no_orchestrator"` instead of 500.
"""
from __future__ import annotations

import asyncio
import contextlib
import math
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.db.repos.strategy_repo import StrategyRepo

router = APIRouter(prefix="/api/strategies", tags=["strategies"])


def _orchestrator(request: Request):
    return getattr(request.app.state, "orchestrator", None)


async def _persist_enabled_override(
    request: Request, strategy_id: str, enabled: bool
) -> None:
    """P.90 B1 — operator enable/disable choices survive a restart.
    Before this, `slot.enabled` was purely in-memory: the 2h keep-alive
    relaunch silently re-armed a deliberately-disabled strategy."""
    repo = getattr(request.app.state, "engine_state_repo", None)
    if repo is None:
        return
    with contextlib.suppress(Exception):
        cur = await repo.get("strategy_enabled_overrides")
        d = dict(cur) if isinstance(cur, dict) else {}
        d[strategy_id] = bool(enabled)
        await repo.set("strategy_enabled_overrides", d)


def _sleeve(request: Request):
    return getattr(request.app.state, "sleeve_allocator", None)


def _conviction(request: Request):
    """P.61 — the conviction gate (DEMO/PAPER overlay; None in LIVE/tests)."""
    return getattr(request.app.state, "conviction_gate", None)


def _conviction_row(gate, strategy_id: str) -> dict[str, Any] | None:
    """Per-strategy conviction block for the API: PROVEN holds primary capital,
    OBSERVING risks $0 until its realized record earns it.

    Conviction is a SCORED-strategy concept — non-scored stubs (the
    MOMENTUM_DEMO visual heartbeat, the HELLO_WORLD smoke test) have no edge to
    prove, so they carry no conviction block (avoids the contradictory
    holds_capital=True / status=OBSERVING the gate's non-scored bypass would
    otherwise surface)."""
    from app.modules.strategies.base import is_scored_strategy

    if gate is None or not is_scored_strategy(strategy_id):
        return None
    from app.modules.strategies.conviction_gate import (
        GRAD_SHARPE_MIN,
        GRAD_T_MIN,
        LOW_CADENCE_MIN_DAYS,
        LOW_CADENCE_MIN_N,
        LOW_CADENCE_SHARPE_MIN,
        LOW_CADENCE_T_MIN,
        MIN_TRADES,
        _t_stat,
    )

    snap = (getattr(gate, "snapshot", None) or {}).get(strategy_id) or {}
    raw_status = gate.status_for(strategy_id)  # PROVEN | OBSERVING | LIVE_GATED
    holds_capital = gate.is_proven(strategy_id)

    n = int(snap.get("n") or 0)
    exp = snap.get("expectancy")
    shp = snap.get("sharpe")
    exp_ok = exp is not None and exp > 0
    sharpe_ok = shp is not None and shp >= GRAD_SHARPE_MIN
    tstat = _t_stat(n, shp) if shp is not None else 0.0
    sig_ok = shp is not None and tstat >= GRAD_T_MIN
    # P.76 — "earned" = clears the strict graduation bar (a genuine
    # signal-to-noise edge): n>=MIN_TRADES AND expectancy>0 AND
    # Sharpe>=GRAD_SHARPE_MIN AND t-stat>=GRAD_T_MIN.
    # P.77.B1 — OR the low-cadence bar: a smaller sample admissible only over
    # a >=90-day record span with STRICTLY higher per-trade floors. Without
    # this, a low-cadence graduate (holds capital, evaluator judged it PROVEN)
    # would falsely render UNLOCKED here.
    # P.78.A1 — the evaluator now snapshots its OWN verdicts (span_qualified /
    # meets_bar, computed from raw values). Those are the single source of
    # truth: recomputing here from snapshot stats crossed rounding boundaries
    # (a raw 89.97-day span stored as 90.0 rendered a false PROVEN). The
    # recompute below survives ONLY as a fallback for snapshots that predate
    # the keys (test doubles / the first request after an upgrade).
    span_days = snap.get("span_days")
    span_qualified = snap.get("span_qualified")
    if span_qualified is None:
        span_qualified = (
            span_days is not None and span_days >= LOW_CADENCE_MIN_DAYS
        )
    meets_bar = snap.get("meets_bar")
    if meets_bar is None:
        meets_low_cadence = (
            span_qualified
            and n >= LOW_CADENCE_MIN_N
            and exp_ok
            and shp is not None
            and shp >= LOW_CADENCE_SHARPE_MIN
            and tstat >= LOW_CADENCE_T_MIN
        )
        meets_bar = (
            n >= MIN_TRADES and exp_ok and sharpe_ok and sig_ok
        ) or meets_low_cadence

    # P.76 — honest 3-way display status. A strategy holding paper capital via
    # the start-unlocked seed that has NOT earned the bar is UNLOCKED (trading
    # on probation), never "PROVEN" (which asserts a proven realized edge).
    # not-holding → LOCKED ($0). LIVE is governed by the stricter PromotionGate.
    if raw_status == "LIVE_GATED":
        status = "LIVE_GATED"
    elif not holds_capital:
        status = "LOCKED"
    elif meets_bar:
        status = "PROVEN"
    else:
        status = "UNLOCKED"

    row: dict[str, Any] = {
        "status": status,
        "holds_capital": holds_capital,
        "sample_n": snap.get("n"),
        # P.78.A1 — round at DISPLAY only; the snapshot stores raw values so
        # qualification never flips across a rounding boundary.
        "realized_expectancy": round(exp, 4) if exp is not None else None,
        "realized_sharpe": round(shp, 3) if shp is not None else None,
        "source": snap.get("source"),
        # P.77.B1 — which graduation bar governs this record + the record span
        # behind it (None until the evaluator has collected exit timestamps).
        "bar": snap.get("bar"),
        "span_days": round(span_days, 1) if span_days is not None else None,
        # P.78.A1 — the evaluator's own verdict, surfaced so a PROVEN pill can
        # always be traced to the bar it cleared (no display-side recompute).
        "meets_bar": bool(meets_bar),
    }
    # P.63.A / P.69 / P.76 — readiness (gap-to-PROVEN) for any not-yet-PROVEN
    # scored strategy: LOCKED (re-earn to trade again) and UNLOCKED (trading on
    # probation; will be marked PROVEN once it clears the bar). The strict rule
    # is n>=MIN_TRADES AND expectancy>0 AND Sharpe>=GRAD_SHARPE_MIN AND
    # t-stat>=GRAD_T_MIN.
    if status in ("LOCKED", "UNLOCKED"):
        # P.77.B1 — a span-qualified low-cadence record is judged against the
        # NEARER low-cadence bar (fewer trades, strictly higher per-trade
        # floors), so the readiness gap describes that path instead of an
        # unreachable n>=MIN_TRADES for a ~10-trades-per-180d strategy.
        use_low = span_qualified and n < MIN_TRADES
        eff_min_trades = LOW_CADENCE_MIN_N if use_low else MIN_TRADES
        eff_sharpe_min = LOW_CADENCE_SHARPE_MIN if use_low else GRAD_SHARPE_MIN
        eff_t_min = LOW_CADENCE_T_MIN if use_low else GRAD_T_MIN
        eff_sharpe_ok = shp is not None and shp >= eff_sharpe_min
        eff_sig_ok = shp is not None and tstat >= eff_t_min
        trades_needed = max(0, eff_min_trades - n)
        # P.75 (C2) — a per-trade Sharpe / t-stat computed on <5 closed trades
        # is statistical noise; surfacing "Sharpe must clear 0.10 (now +0.000)"
        # reads as a measured zero when there's really no sample yet. Below the
        # floor, let the honest "needs N more closed trade(s)" blocker stand as
        # the sole message; the Sharpe/significance blockers appear once there
        # are enough trades for the numbers to mean something.
        _SHARPE_MIN_N = 5
        enough_for_sharpe = n >= _SHARPE_MIN_N
        blockers: list[str] = []
        if trades_needed > 0:
            blockers.append(f"needs {trades_needed} more closed trade(s)")
        if not exp_ok:
            blockers.append(
                "expectancy must turn positive"
                + (f" (now {exp:+.2f})" if exp is not None else "")
            )
        if enough_for_sharpe and not eff_sharpe_ok:
            blockers.append(
                f"per-trade Sharpe must clear {eff_sharpe_min:.2f}"
                + (f" (now {shp:+.3f})" if shp is not None else "")
            )
        if enough_for_sharpe and not eff_sig_ok:
            blockers.append(
                f"edge must be significant (t-stat >= {eff_t_min:.1f}"
                + (f", now {tstat:+.2f})" if shp is not None else ")")
            )
        _lead = (
            "To re-earn (unlock): "
            if status == "LOCKED"
            else "To be marked PROVEN: "
        )
        if not blockers:
            # P.76 — this branch is reachable ONLY when the OVERALL snapshot
            # clears the strict bar. For an UNLOCKED strategy that means it's
            # PROVEN (no readiness block), so here status is always LOCKED: the
            # strategy was demoted on a RECENT window (trailing-30 / fast-10)
            # even though its overall record clears the bar. Don't claim "PROVEN
            # imminent" under a LOCKED pill — explain the recent-streak lock
            # honestly (it will re-unlock next eval, but flag the recency).
            summary = (
                "Overall record clears the bar (re-unlocks on the next "
                "conviction eval), but it was locked on a recent losing "
                "streak — still shadow-trading the validation book."
            )
        else:
            summary = _lead + "; ".join(blockers) + "."
        row["readiness"] = {
            "trades_needed": trades_needed,
            # P.77.B1 — the NEARER bar's requirements (low-cadence when the
            # record span qualifies and n < MIN_TRADES; standard otherwise).
            "min_trades": eff_min_trades,
            "bar": "low_cadence" if use_low else "standard",
            "expectancy_positive": exp_ok,
            "sharpe_ok": eff_sharpe_ok,
            "significant": eff_sig_ok,
            "blockers": blockers,
            "summary": summary,
        }
    return row


def _strategy_repo(request: Request) -> StrategyRepo | None:
    db = getattr(request.app.state, "db", None)
    if db is None:
        return None
    return StrategyRepo(db)


def _snapshot_metadata_stats(snapshot: Any) -> dict[str, Any]:
    """P.98 B3 — the TrackRecordWriter's turnover / realized_cost /
    pnl_by_regime sub-dicts from the latest snapshot's `metadata_json`.
    None-tolerant end to end: a pre-P.98 snapshot, a None column, a
    non-dict payload or a test double without the attribute all yield
    three None values — never a fabricated number."""
    meta = getattr(snapshot, "metadata_json", None)
    if not isinstance(meta, dict):
        meta = {}
    out: dict[str, Any] = {}
    for key in ("turnover", "realized_cost", "pnl_by_regime"):
        v = meta.get(key)
        out[key] = v if isinstance(v, dict) else None
    return out


# P.98 C — where a strategy DECLARES its holding horizon now lives in
# `risk.config` (P.98 review round 3: the orchestrator's max-hold exit audit
# reads it too, and a strategies module must not import the API layer).
# Re-exported here for the existing importers.
from app.modules.risk.config import (  # noqa: E402
    _HOLD_ATTR_SECONDS,  # noqa: F401
    registered_hold_seconds,
)


def _days(seconds: int | None) -> float | None:
    if seconds is None:
        return None
    return round(int(seconds) / 86_400, 3)


def hold_horizon_row(strategy: Any, *, honor_multi_day: bool) -> dict[str, Any]:
    """P.98 C — the three observability fields for one strategy row.

    `registered_hold_days` is the design; `applied_hold_cap_days` is what the
    platform actually applies to a NEW position (the design, or the platform
    ceiling when it binds); `hold_truncated` says the ceiling shortened the
    design. All three are null when the design isn't discoverable — never
    substituted with the cap.
    """
    from app.modules.risk.config import resolve_hold_cap

    reg = registered_hold_seconds(strategy)
    tf = getattr(strategy, "timeframe", None)
    res = resolve_hold_cap(reg, tf, honor_multi_day=honor_multi_day)
    if res.registered_seconds is None:
        return {
            "registered_hold_days": None,
            "applied_hold_cap_days": None,
            "hold_truncated": None,
        }
    return {
        "registered_hold_days": _days(res.registered_seconds),
        "applied_hold_cap_days": _days(res.applied_seconds),
        "hold_truncated": bool(res.truncated),
    }


def honor_multi_day_from(orchestrator: Any, settings: Any) -> bool:
    """P.98 C — the operator hold toggle in force RIGHT NOW.

    The orchestrator's own sizing flag is the authority (it is what the sizer
    reads when it resolves a bracket); `settings` (kept in sync by
    apply_risk_flags and the boot restore) is the fallback for an app — or a
    report builder — without an orchestrator. P.98 review2 [C12]: shared by
    the API rows and the report builders so a report and the dashboard read
    the same toggle.
    """
    flags = getattr(orchestrator, "sizing_flags", None) or {}
    if isinstance(flags, dict) and "honor_registered_holds_multi_day" in flags:
        return bool(flags["honor_registered_holds_multi_day"])
    return bool(getattr(settings, "honor_registered_holds_multi_day", True))


def honor_multi_day_holds(request: Request) -> bool:
    """P.98 C — the operator toggle in force for this request's app."""
    return honor_multi_day_from(
        _orchestrator(request), getattr(request.app.state, "settings", None)
    )


@router.get("")
async def list_strategies(request: Request) -> dict[str, Any]:
    orch = _orchestrator(request)
    if orch is None:
        return {"status": "no_orchestrator", "strategies": []}

    sleeve = _sleeve(request)
    repo = _strategy_repo(request)

    rows = orch.list_strategies()

    # P.98 C — the designed vs applied holding horizon, per strategy. Makes
    # the multi-day cap decision observable where the operator reads the
    # roster (QUALITY / CROSS_ASSET / PAIRS were being round-tripped weekly
    # by the flat 7-day cap).
    _honor_holds = honor_multi_day_holds(request)
    _hold_slots = getattr(orch, "slots", {}) or {}
    for r in rows:
        _slot = _hold_slots.get(r["id"])
        r.update(
            hold_horizon_row(
                getattr(_slot, "strategy", None),
                honor_multi_day=_honor_holds,
            )
        )
    if repo is not None:
        latest = await repo.latest_per_strategy(tenant_id=orch.tenant_id)
        for r in rows:
            tr = latest.get(r["id"])
            if tr is not None:
                r["track_record"] = {
                    "n_trades": tr.n_trades,
                    "win_rate": tr.win_rate,
                    "total_pnl": tr.total_pnl,
                    "sharpe": tr.sharpe,
                    "profit_factor": tr.profit_factor,
                    "max_drawdown_pct": tr.max_drawdown_pct,
                    "snapshot_at": tr.snapshot_at.isoformat() if tr.snapshot_at else None,
                    # P.11 methodology — surface cost-honest deltas.
                    "backtest_sharpe": tr.backtest_sharpe,
                    "expected_vs_realized_sharpe_ratio": (
                        tr.expected_vs_realized_sharpe_ratio
                    ),
                    "cost_drag_bps_avg": tr.cost_drag_bps_avg,
                    "realized_slippage_bps_p50": tr.realized_slippage_bps_p50,
                    "realized_slippage_bps_p95": tr.realized_slippage_bps_p95,
                }
                # P.98 B3 — turnover / realized cost / P&L by regime as
                # first-class row fields (None until a post-P.98 snapshot).
                r.update(_snapshot_metadata_stats(tr))
            else:
                r["track_record"] = None
                r.update(_snapshot_metadata_stats(None))

    # P.97 post-ship audit — `sleeve_pct` is the APPLIED sleeve the sizer
    # honors (the orchestrator row already carries it). It used to be
    # overwritten with the allocator's whole-equity budget fraction, which
    # after the first weekly pass read e.g. "31%" for a strategy the sizer
    # ran at its 6% design — every UI surface (and the slider) then showed
    # a number the sizer never honored. The allocator/lock/design values
    # are exposed under their own keys instead.
    if sleeve is not None:
        _locks = getattr(sleeve, "_operator_locks", {}) or {}
        _slots = getattr(orch, "slots", {}) or {}
        for r in rows:
            sid = r["id"]
            r["allocator_pct"] = sleeve.get(sid)
            r["operator_lock_pct"] = _locks.get(sid)
            _slot = _slots.get(sid)
            r["design_sleeve_pct"] = (
                _base_sleeve_of(_slot.strategy) if _slot is not None else None
            )

    # P.61 — conviction status per strategy (PROVEN holds primary capital,
    # OBSERVING risks $0 until it proves an edge).
    gate = _conviction(request)
    if gate is not None:
        for r in rows:
            r["conviction"] = _conviction_row(gate, r["id"])

    # P.55 — capability-skipped strategies (never registered) appear
    # as explicit rows with their blocked_reason so the operator can
    # see WHY (e.g. LLM_EVENT: "needs Anthropic key — add in
    # Settings") instead of the strategy silently not existing.
    report = getattr(request.app.state, "registration_report", None)
    for sid, reason in (getattr(report, "skipped", None) or {}).items():
        rows.append(
            {
                "id": sid,
                "registered": False,
                "enabled": False,
                "blocked_reason": reason,
                "track_record": None,
                # P.98 C — a never-registered strategy has no discoverable
                # design; null, not a guess.
                "registered_hold_days": None,
                "applied_hold_cap_days": None,
                "hold_truncated": None,
            }
        )

    return {
        "status": "ok",
        "tenant_id": orch.tenant_id,
        "paused": orch.paused,
        "running": orch.running,
        "strategies": rows,
    }


@router.get("/{strategy_id}")
async def strategy_detail(strategy_id: str, request: Request) -> dict[str, Any]:
    orch = _orchestrator(request)
    if orch is None:
        raise HTTPException(status_code=404, detail="orchestrator not running")
    slot = orch.slots.get(strategy_id)
    if slot is None:
        raise HTTPException(status_code=404, detail=f"strategy {strategy_id} not registered")

    out: dict[str, Any] = {
        "id": strategy_id,
        "tenant_id": orch.tenant_id,
        "enabled": slot.enabled,
        "open_trades": list(slot.open_trade_ids),
        "last_emit_at": slot.last_emit_at.isoformat() if slot.last_emit_at else None,
        "error_count": slot.error_count,
        "last_error": slot.last_error,
        "health": slot.strategy.health(),
        "conviction": _conviction_row(_conviction(request), strategy_id),
    }
    # P.98 C — same designed-vs-applied hold horizon as the list row.
    out.update(
        hold_horizon_row(
            getattr(slot, "strategy", None),
            honor_multi_day=honor_multi_day_holds(request),
        )
    )

    repo = _strategy_repo(request)
    if repo is not None:
        latest = await repo.latest_snapshot(
            tenant_id=orch.tenant_id, strategy_id=strategy_id
        )
        if latest is not None:
            out["track_record"] = {
                "n_trades": latest.n_trades,
                "wins": latest.wins,
                "losses": latest.losses,
                "win_rate": latest.win_rate,
                "total_pnl": latest.total_pnl,
                "sharpe": latest.sharpe,
                "sortino": latest.sortino,
                "profit_factor": latest.profit_factor,
                "max_drawdown_pct": latest.max_drawdown_pct,
                "rolling_30d_pnl": latest.rolling_30d_pnl,
                "ic_score": latest.ic_score,
                "sleeve_pct": latest.sleeve_pct,
                "snapshot_at": latest.snapshot_at.isoformat() if latest.snapshot_at else None,
                # P.11 methodology — cost-honest deltas
                "backtest_sharpe": latest.backtest_sharpe,
                "expected_vs_realized_sharpe_ratio": (
                    latest.expected_vs_realized_sharpe_ratio
                ),
                "cost_drag_bps_avg": latest.cost_drag_bps_avg,
                "realized_slippage_bps_p50": latest.realized_slippage_bps_p50,
                "realized_slippage_bps_p95": latest.realized_slippage_bps_p95,
            }
            # P.98 B3 — same three sub-dicts as the list row.
            out.update(_snapshot_metadata_stats(latest))
        history = await repo.history(
            tenant_id=orch.tenant_id, strategy_id=strategy_id, limit=20
        )
        out["events"] = [
            {
                "ts": h.ts.isoformat() if h.ts else None,
                "event": h.event,
                "payload": h.payload_json,
            }
            for h in history
        ]

    sleeve = _sleeve(request)
    if sleeve is not None:
        # P.97 post-ship audit — see list_strategies: keep the APPLIED sleeve.
        out["allocator_pct"] = sleeve.get(strategy_id)
        out["operator_lock_pct"] = (
            getattr(sleeve, "_operator_locks", {}) or {}
        ).get(strategy_id)
        _slot = (
            getattr(orch, "slots", {}) or {}
        ).get(strategy_id) if orch is not None else None
        out["design_sleeve_pct"] = (
            _base_sleeve_of(_slot.strategy) if _slot is not None else None
        )
    return out


@router.get("/{strategy_id}/track-record")
async def track_record_history(
    strategy_id: str,
    request: Request,
    # P.67 — clamp the limit (was an unbounded int passed straight to .limit(),
    # so ?limit=99999999 would materialize a huge result). Mirrors the P.64.C
    # CSV-export bound.
    limit: int = Query(default=90, ge=1, le=1000),
) -> list[dict[str, Any]]:
    orch = _orchestrator(request)
    if orch is None:
        return []
    repo = _strategy_repo(request)
    if repo is None:
        return []
    rows = await repo.history_for_strategy(
        tenant_id=orch.tenant_id, strategy_id=strategy_id, limit=limit
    )
    return [
        {
            "snapshot_at": r.snapshot_at.isoformat() if r.snapshot_at else None,
            "n_trades": r.n_trades,
            "win_rate": r.win_rate,
            "total_pnl": r.total_pnl,
            "sharpe": r.sharpe,
            "profit_factor": r.profit_factor,
            "max_drawdown_pct": r.max_drawdown_pct,
            "sleeve_pct": r.sleeve_pct,
        }
        for r in rows
    ]


@router.get("/{strategy_id}/conviction-history")
async def conviction_history(
    strategy_id: str,
    request: Request,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """P.63.A — the persisted conviction snapshot time series for one strategy
    (oldest-first for charting), so the operator can see how realized
    expectancy/Sharpe trended and when the strategy graduated/demoted."""
    from app.db.repos.conviction_snapshot_repo import ConvictionSnapshotRepo

    db = getattr(request.app.state, "db", None)
    if db is None:
        return []
    orch = _orchestrator(request)
    tenant_id = orch.tenant_id if orch is not None else "default"
    # history_for_strategy returns MOST-RECENT-FIRST (ts desc); we reverse
    # below to oldest-first for charting. The two orderings are coupled — keep
    # them in sync if the repo's order_by ever changes.
    rows = await ConvictionSnapshotRepo(db).history_for_strategy(
        strategy_id, tenant_id=tenant_id, limit=limit
    )
    return [
        {
            "ts": r.ts.isoformat() if r.ts else None,
            "n": r.n,
            "expectancy": r.expectancy,
            "sharpe": r.sharpe,
            "source": r.source,
            "status": r.status,
            "proven": r.proven,
        }
        for r in reversed(rows)  # oldest-first for the chart
    ]


def _mode_of(request: Request) -> str:
    settings = getattr(request.app.state, "settings", None)
    return str(getattr(settings, "mode", "") or "").upper()


def _throttle_state_here(stored: Any, request: Request) -> dict:
    """P.101 review 15 — the persisted drawdown-throttle state when it
    belongs to the running mode (the throttle's own P.100 C9 filter), else
    {}. With no mode configured the state is read as before, unscoped."""
    from app.modules.risk.drawdown_throttle import throttle_state_for_mode

    mode = _mode_of(request)
    if not mode:
        return stored if isinstance(stored, dict) else {}
    return throttle_state_for_mode(stored, mode)


class EnableIn(BaseModel):
    """P.91 Batch 4 — LIVE enable body. Optional (DEMO/PAPER callers send
    nothing). In LIVE: `confirm=True` is required when the paper-consistency
    gate ALLOWS the strategy; a FAILING gate can only be overridden with
    `override=True` AND `typed == <strategy_id>` (audited CRITICAL as
    LIVE_PROMOTION_OVERRIDE)."""

    confirm: bool = False
    override: bool = False
    typed: str | None = Field(default=None, max_length=64)
    note: str | None = Field(default=None, max_length=200)


@router.get("/{strategy_id}/promotion-verdict")
async def promotion_verdict(strategy_id: str, request: Request) -> dict[str, Any]:
    """P.91 Batch 4 — the LIVE verdict for one strategy from REAL PAPER data:
    the paper-consistency gate (30d / 30 trades / realized ≥ 0.5× backtest /
    backtest ≥ 0.5 — NOT an edge claim), the record behind it (with `n`),
    structural blockers, the alert-channel status and the ramp week-1 size.
    Works in every mode so the readiness surface can show it in PAPER."""
    from app.modules.strategies.live_enable import live_verdict

    v = await live_verdict(request.app.state, strategy_id)
    if not v.registered:
        orch = _orchestrator(request)
        if orch is None:
            raise HTTPException(status_code=404, detail="orchestrator not running")
    return {"status": "ok", "verdict": v.as_dict()}


@router.post("/{strategy_id}/enable")
async def enable_strategy(
    strategy_id: str, request: Request, body: EnableIn | None = None
) -> dict[str, Any]:
    orch = _orchestrator(request)
    if orch is None:
        raise HTTPException(status_code=404, detail="orchestrator not running")
    mode = _mode_of(request)
    if mode == "LIVE":
        # P.91 Batch 4 — real money is armed ONLY through the guarded path.
        from app.modules.strategies.live_enable import guarded_enable

        b = body or EnableIn()
        outcome = await guarded_enable(
            request.app.state,
            strategy_id,
            confirm=b.confirm,
            override=b.override,
            typed=b.typed,
            user="operator",
            reason_note=b.note,
        )
        if not outcome.ok:
            if outcome.reasons and outcome.reasons[0] == "unknown_strategy":
                raise HTTPException(status_code=404, detail=f"strategy {strategy_id} not found")
            raise HTTPException(status_code=409, detail=outcome.as_dict())
        repo = _strategy_repo(request)
        if repo is not None:
            with contextlib.suppress(Exception):
                await repo.log_event(
                    tenant_id=orch.tenant_id,
                    strategy_id=strategy_id,
                    event="ENABLED",
                    payload={"mode": "LIVE", "override": outcome.override_used},
                )
        return {"ok": True, "enabled": True, **outcome.as_dict()}

    if strategy_id not in getattr(orch, "slots", {}):
        raise HTTPException(status_code=404, detail=f"strategy {strategy_id} not found")
    ok = orch.enable(strategy_id)
    if not ok:
        # P.91 review C6 — the slot exists but carries a STRUCTURAL disable
        # (no options routing / LIVE long-only): the operator cannot turn
        # it on from here. 409 with the reason, never a silent 200.
        reason = None
        dr = getattr(orch, "disabled_reason_for", None)
        if callable(dr):
            with contextlib.suppress(Exception):
                reason = dr(strategy_id)
        raise HTTPException(
            status_code=409,
            detail={
                "error": "structural_disable",
                "reason": reason or "structural",
                "note": (
                    "this strategy is disabled for a platform reason (no options "
                    "routing exists / LIVE is long-only) and cannot be enabled here"
                ),
            },
        )
    await _persist_enabled_override(request, strategy_id, True)
    repo = _strategy_repo(request)
    if repo is not None:
        await repo.log_event(
            tenant_id=orch.tenant_id,
            strategy_id=strategy_id,
            event="ENABLED",
        )
    return {"ok": True, "enabled": True}


class DisableIn(BaseModel):
    reason: str = Field(default="manual", min_length=1, max_length=200)


@router.post("/{strategy_id}/disable")
async def disable_strategy(
    strategy_id: str, body: DisableIn, request: Request
) -> dict[str, Any]:
    orch = _orchestrator(request)
    if orch is None:
        raise HTTPException(status_code=404, detail="orchestrator not running")
    if _mode_of(request) == "LIVE":
        # P.91 Batch 4 — LIVE disable also pauses the ramp + records the
        # decision under the LIVE-scoped override key.
        from app.modules.strategies.live_enable import guarded_disable

        res = await guarded_disable(
            request.app.state, strategy_id, reason=body.reason
        )
        # P.91 Batch 7 second-pass review — a 404 here used to cover BOTH
        # "no such strategy" and "disabled fine, but the record did not
        # persist". The second is not a 404: the strategy exists and IS
        # disabled now; what the operator needs to know is that a restart
        # may re-arm it.
        if getattr(res, "unknown", not res):
            raise HTTPException(
                status_code=404, detail=f"strategy {strategy_id} not found"
            )
        if not getattr(res, "persisted", True):
            return {
                "ok": True,
                "enabled": False,
                "reason": body.reason,
                "persisted": False,
                "warning": (
                    f"{strategy_id} is disabled now, but the stand-down could "
                    "NOT be saved — a restart may re-arm it. Check disk/"
                    "database health, then disable it again."
                ),
            }
    else:
        ok = orch.disable(strategy_id, reason=body.reason)
        if not ok:
            raise HTTPException(status_code=404, detail=f"strategy {strategy_id} not found")
        await _persist_enabled_override(request, strategy_id, False)
    repo = _strategy_repo(request)
    if repo is not None:
        await repo.log_event(
            tenant_id=orch.tenant_id,
            strategy_id=strategy_id,
            event="DISABLED",
            payload={"reason": body.reason},
        )
    return {"ok": True, "enabled": False, "reason": body.reason}


class SleeveLockIn(BaseModel):
    sleeve_pct: float = Field(ge=0.0, le=1.0)


def _base_sleeve_of(strategy: object) -> float:
    """The CLASS-default sleeve — the sizer's `_sleeve_risk_multiplier`
    divides the instance sleeve by this and clamps to [0,1], so a value
    ABOVE base can never up-size (it would just read 1.0)."""
    try:
        return float(getattr(type(strategy), "sleeve_pct", 0.0) or 0.0)
    except (TypeError, ValueError):
        return 0.0


async def _correlation_cut_cap(
    request: Request, strategy_id: str, strategy: object
) -> tuple[bool, float | None]:
    """P.101 review 5 — (store readable, cap) for a listed correlation cut.
    The lock and unlock endpoints wrote the slot without it, so a lock above
    the cut, or an unlock restoring a pre-cut value, raised a cut strategy."""
    from app.modules.strategies.correlation_cuts import (
        effective_level,
        read_cut_records,
    )

    got = await read_cut_records(getattr(request.app.state, "engine_state_repo", None))
    if got is None:
        return (False, None)
    listed, records = got
    if strategy_id not in listed:
        return (True, None)
    base = _base_sleeve_of(strategy)
    return (True, effective_level(records.get(strategy_id), base if base > 0 else None))


async def _cut_value_on_unlock(
    request: Request, strategy_id: str, strategy: object, restored: float
) -> float | None:
    """The sleeve an unlock may restore under a correlation cut. A cut that
    halved the released lock is re-derived from the restored sleeve (and
    re-recorded), so it does not keep the lock's value once the lock is gone;
    any other cut caps the restore at its level.

    P.101 review 6 — None when the cut store cannot be read (or the
    re-derived cut cannot be saved): the caller restores nothing and keeps
    the pre-lock record, instead of finishing the restore at the running
    sleeve and deleting the record."""
    from app.modules.strategies.correlation_cuts import (
        CUT_FACTOR,
        LEVELS_KEY,
        effective_level,
        make_record,
        read_cut_records,
    )

    repo = getattr(request.app.state, "engine_state_repo", None)
    got = await read_cut_records(repo)
    if got is None:
        return None
    listed, records = got
    if strategy_id not in listed:
        return restored
    base = _base_sleeve_of(strategy)
    rec = records.get(strategy_id)
    if rec is not None and rec.get("on_lock") is not None:
        level = restored * CUT_FACTOR
        try:
            stored = await repo.get(LEVELS_KEY)
            levels = dict(stored) if isinstance(stored, dict) else {}
            levels[strategy_id] = make_record(
                level, design=(base if base > 0 else None), on_lock=None
            )
            await repo.set(LEVELS_KEY, levels)
        except Exception:
            return None
        return min(restored, level)
    cap = effective_level(rec, base if base > 0 else None)
    return restored if cap is None else min(restored, cap)


async def _clear_cut_on_lock(request: Request, strategy_id: str) -> bool:
    """P.101 review 6 — a lock was released on a path that did not re-derive
    the cut. Drop the record's marker of the lock it sat on, keeping its
    level: left in place, a later lock and unlock halved the sleeve again
    with no new correlation evidence.

    P.101 review 7 — False when the store could not be read or written (True
    when there was nothing to clear). The failure used to be swallowed, so
    the marker stayed with nothing to say so."""
    from app.modules.strategies.correlation_cuts import (
        LEVELS_KEY,
        make_record,
        parse_record,
    )

    repo = getattr(request.app.state, "engine_state_repo", None)
    if repo is None:
        return True
    try:
        stored = await repo.get(LEVELS_KEY)
        if not isinstance(stored, dict):
            return True
        rec = parse_record(stored.get(strategy_id))
        if rec is None or rec.get("on_lock") is None:
            return True
        levels = dict(stored)
        levels[strategy_id] = make_record(
            rec["level"], design=rec.get("design"), on_lock=None
        )
        await repo.set(LEVELS_KEY, levels)
    except Exception:
        return False
    return True


async def _cut_marks_a_released_lock(request: Request, strategy_id: str) -> bool:
    """P.101 review 7 — True when a listed cut still carries the marker of a
    lock that is no longer held. An unlock that could not read the cut store
    leaves it, along with the pre-lock record that unlock still owes. An
    unreadable store reads False."""
    from app.modules.strategies.correlation_cuts import read_cut_records

    got = await read_cut_records(getattr(request.app.state, "engine_state_repo", None))
    if got is None:
        return False
    listed, records = got
    rec = records.get(strategy_id)
    return strategy_id in listed and rec is not None and rec.get("on_lock") is not None


async def _audit_sleeve(request: Request, action: str, payload: dict) -> None:
    audit = getattr(request.app.state, "audit_logger", None)
    if audit is None:
        return
    with contextlib.suppress(Exception):
        await audit.record(action=action, user="operator", payload=payload)


SLEEVE_LOCKS_KEY = "sleeve_operator_locks"
# P.97 post-ship audit — the sleeve each strategy had BEFORE its operator
# lock was applied, so `unlock` can restore it (the weekly reallocation is
# cut-only and could never raise a released sleeve back).
SLEEVE_PRELOCK_KEY = "sleeve_operator_prelock"
# P.101 review 14 — lock and unlock each read, change and write the
# shared pre-lock record (and the lock store) across several awaits; two
# at once lost one strategy's record. They now run one at a time.
_SLEEVE_OP_LOCK = asyncio.Lock()
SLEEVE_REALLOC_APPLIED_KEY = "sleeve_realloc_applied"


def _design_sleeve_from_registry(request: Request, strategy_id: str) -> float | None:
    """Design sleeve for a strategy that is NOT registered in the running
    engine (capability-skipped / typo) — resolved from the suite so a lock
    can still be clamped instead of stored raw."""
    try:
        from app.modules.strategies.registry import _build_suite

        settings = getattr(request.app.state, "settings", None)
        if settings is None:
            return None
        for strat in _build_suite(settings):
            if getattr(strat, "id", None) == strategy_id:
                return _base_sleeve_of(strat)
    except Exception:
        return None
    return None


def _usable_sleeve_value(val: Any) -> float | None:
    """P.101 review 9 — a saved sleeve an unlock may restore: a finite,
    non-negative number (a bool is not one). A NaN passed min() and a
    negative value passed the design clamp, so a corrupted value became the
    running sleeve."""
    if isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError, OverflowError):
        return None
    return f if math.isfinite(f) and f >= 0.0 else None


async def _read_prelock(
    request: Request, unusable: dict[str, Any] | None = None
) -> dict[str, float] | None:
    """P.101 review 8 — None when the store cannot be read. It used to read
    as {} (no records): lock and unlock wrote that back, erasing every
    strategy's pre-lock record, and unlock rebuilt the design sleeve for a
    record that was only unreadable.

    P.101 review 9 — a NaN or negative value reads as no record, like any
    other unusable value.

    P.101 review 12 — such a value is left out and, when `unusable` is
    given, reported there raw. Unlock then restores nothing for it (as "no
    record" it rebuilt the design sleeve or the reallocator's cut; read as
    0 in round 11 it was reported as a restore), and write-backs keep other
    strategies' raw values as they are. A first lock overwrites it with the
    sleeve the strategy runs at."""
    repo = getattr(request.app.state, "engine_state_repo", None)
    if repo is None:
        return {}
    try:
        v = await repo.get(SLEEVE_PRELOCK_KEY)
        if isinstance(v, dict):
            out: dict[str, float] = {}
            for k, val in v.items():
                f = _usable_sleeve_value(val)
                if f is None:
                    if unusable is not None:
                        unusable[str(k)] = val
                    continue
                out[str(k)] = f
            return out
    except Exception:
        return None
    return {}


async def _write_prelock(
    request: Request,
    data: dict[str, float],
    keep_raw: dict[str, Any] | None = None,
) -> bool:
    """P.101 review 9 — False when the save failed. It was swallowed, so a
    lock applied with its pre-lock sleeve unrecorded. True with no store.

    P.101 review 12 — `keep_raw`: other strategies' unusable records, saved
    back exactly as read (the write-back used to erase them)."""
    repo = getattr(request.app.state, "engine_state_repo", None)
    if repo is None:
        return True
    payload: dict[str, Any] = {
        k: v for k, v in (keep_raw or {}).items() if k not in data
    }
    payload.update({k: float(v) for k, v in data.items()})
    try:
        await repo.set(SLEEVE_PRELOCK_KEY, payload)
    except Exception:
        return False
    return True


async def _read_realloc_target(
    request: Request, strategy_id: str
) -> tuple[bool, float | None]:
    """(store readable, the weekly reallocator's OWN persisted cut for
    `strategy_id`, if any) (review round 2 — the only other persisted owner
    of a below-design sleeve besides the throttle, which is checked
    separately).

    P.101 review 8 — a failed read (or an unusable value) used to read as
    "no cut", and unlock then rebuilt the design sleeve above that cut.

    P.101 review 9 — a saved map (or its `targets`) that is not a dict still
    read as "no cut", and a NaN or negative value was restored as the sleeve.
    Anything saved that is not usable now reads like a failed read; only no
    saved map, or a map without this strategy, is "no cut"."""
    repo = getattr(request.app.state, "engine_state_repo", None)
    if repo is None:
        return (True, None)
    try:
        v = await repo.get(SLEEVE_REALLOC_APPLIED_KEY)
    except Exception:
        return (False, None)
    if v is None:
        return (True, None)
    t = v.get("targets") if isinstance(v, dict) else None
    if not isinstance(t, dict):
        return (False, None)
    if strategy_id not in t:
        return (True, None)
    own = _usable_sleeve_value(t[strategy_id])
    return (False, None) if own is None else (True, own)


async def _throttle_snapshot_value(request: Request, strategy_id: str) -> float | None:
    """P.101 review 14 — the sleeve an active drawdown-throttle tier will
    restore this strategy to (its ENGAGE snapshot), when usable."""
    repo = getattr(request.app.state, "engine_state_repo", None)
    if repo is None:
        return None
    try:
        st = await repo.get("drawdown_throttle_state")
    except Exception:
        return None
    # P.101 review 15 — only this mode's tier (another mode's state is not
    # one this mode's throttle will ever restore).
    st = _throttle_state_here(st, request)
    if not isinstance(st, dict) or not st.get("active_level"):
        return None
    snap = st.get("pre_throttle_sleeves")
    if not isinstance(snap, dict):
        return None
    v = _usable_sleeve_value(snap.get(strategy_id))
    return v if v is not None and v <= 1.0 else None


async def _throttle_tier(
    request: Request, strategy_id: str
) -> tuple[str, float | None, float | None, str | None]:
    """P.101 review 17 — one read of this mode's drawdown-throttle state:
    ("none" | "active" | "unreadable", the strategy's usable snapshot entry,
    the sleeve the tier allows it: that entry x the tier's multiplier). An
    active tier with no usable entry for the strategy, or a level this
    mode's ladder does not know, has no known cap.

    P.103 (S2) — the 4th item: the stored level's name when this mode's
    ladder does not know it (else None). Such a tier stays "active" (a lock
    is still held no higher than the strategy runs), but the throttle never
    recovers it (it restores nothing) and a relaunch does not apply it
    (`reapply_active_tier` skips an unknown level), so no note may promise
    either."""
    repo = getattr(request.app.state, "engine_state_repo", None)
    if repo is None:
        return ("none", None, None, None)
    try:
        raw = await repo.get("drawdown_throttle_state")
    except Exception:
        return ("unreadable", None, None, None)
    st = _throttle_state_here(raw, request)
    if not isinstance(st, dict) or not st.get("active_level"):
        return ("none", None, None, None)
    from app.modules.risk.drawdown_throttle import levels_for_mode

    level = next(
        (lv for lv in levels_for_mode(_mode_of(request) or None)
         if lv.name == st.get("active_level")),
        None,
    )
    snap = st.get("pre_throttle_sleeves")
    v = _usable_sleeve_value(snap.get(strategy_id)) if isinstance(snap, dict) else None
    unknown = None if level is not None else str(st.get("active_level"))
    if level is None or v is None:
        return ("active", v, None, unknown)
    return ("active", v, max(0.0, v * float(level.sleeve_multiplier)), None)


async def _throttle_tier_cap(
    request: Request, strategy_id: str
) -> tuple[bool, float | None]:
    """P.101 review 16 — (a drawdown-throttle tier is active in this mode,
    the sleeve that tier allows this strategy: its snapshot entry x the
    tier's multiplier). An unreadable state is active with no known cap; so
    is a tier that recorded no usable value for the strategy, or a level
    this mode's ladder does not know."""
    state, _v, cap, _unknown = await _throttle_tier(request, strategy_id)
    return (state != "none", cap)


async def _rewrite_other_mode_snapshot(
    request: Request, strategy_id: str, value: float,
    released_lock: float | None = None,
) -> bool:
    """P.101 review 16 — an unlock restored the sleeve here (no tier in
    this mode), but another mode's tier, still active in the stored state,
    recorded this strategy's released lock: rewrite that entry to the
    restored value. Otherwise, after switching back, that tier's re-apply
    cut from the released lock and its RECOVERY restored it (round 15 made
    the unlock skip other modes' states). Correlation cuts cap every
    mode's snapshot the same way.

    P.101 review 17 — only an entry that holds the released lock (the unlock
    released one, and the entry equals it). Round 16 rewrote any entry the
    other tier had for the strategy, so an unlock here could lower, or
    raise, a recovery value that tier recorded from something else.

    P.101 review 18 — an entry that holds the released lock is set to the
    restored value; any other entry is only ever LOWERED to it (never
    raised). Round 17 left every other entry alone: a retried unlock (the
    lock already released, so no released value known), an entry holding
    the released lock's correlation cut, or one holding an earlier lock
    value kept a recovery value above what the strategy is restored to."""
    repo = getattr(request.app.state, "engine_state_repo", None)
    if repo is None:
        return False
    from app.modules.risk.drawdown_throttle import THROTTLE_STATE_LOCK

    try:
        async with THROTTLE_STATE_LOCK:
            st = await repo.get("drawdown_throttle_state")
            if not isinstance(st, dict) or not st.get("active_level"):
                return False
            if _throttle_state_here(st, request):
                return False
            snap = st.get("pre_throttle_sleeves")
            if not isinstance(snap, dict) or strategy_id not in snap:
                return False
            held = _usable_sleeve_value(snap.get(strategy_id))
            holds_lock = (
                held is not None and released_lock is not None
                and abs(held - float(released_lock)) <= 1e-9
            )
            if not holds_lock and (held is not None and held <= float(value) + 1e-9):
                return False
            snap = dict(snap)
            snap[strategy_id] = float(value)
            st = dict(st)
            st["pre_throttle_sleeves"] = snap
            await repo.set("drawdown_throttle_state", st)
            return True
    except Exception:
        return False


async def _refuse_unlock_over_unusable_prelock(
    request: Request,
    strategy_id: str,
    slot: Any,
    pre: dict[str, float],
    bad: dict[str, Any],
    *,
    had_lock: bool = True,
    lock_val: Any = None,
) -> None:
    """P.101 review 13 — the strategy's saved pre-lock sleeve is not a
    usable number. The unlock is refused and any lock kept; the record is
    replaced so the next unlock is an ordinary restore. Round 12 released
    the lock and restored nothing, but a retried unlock or a throttle
    recovery then raised the strategy, up to its full design sleeve.
    Always raises.

    P.101 review 14 — the replacement is the sleeve the strategy is
    LOCKED at when a lock is held (else the sleeve an active drawdown-
    throttle tier will restore it to, else the one it runs at now), no
    higher than its design sleeve or the weekly reallocator's readable
    cut. Round 13 used the running sleeve, which carries temporary cuts:
    a correlation cut that sat on the lock was applied again by the next
    unlock (the strategy halved twice), and a throttle tier's cut became
    the value its recovery restored. With no lock held, the refusal no
    longer says a lock was not released. Once released, the sleeve
    follows the usual rules: a relaunch rebuilds it from its design
    sleeve and the saved cuts, as after any unlock."""
    base = _base_sleeve_of(slot.strategy)
    source = "running"
    src: float | None = None
    # P.103 round 22 (surfaces#6) — a stored tier this mode's ladder does
    # not know never recovers (S2): its snapshot is not "what the throttle
    # will restore", and no recovery is promised below.
    _tier_unknown = (await _throttle_tier(request, strategy_id))[3]
    if had_lock:
        lv = _usable_sleeve_value(lock_val)
        if lv is not None and lv <= 1.0:
            src, source = lv, "lock"
    if src is None:
        tv = await _throttle_snapshot_value(request, strategy_id)
        if tv is not None:
            src, source = tv, "throttle"
    if src is None:
        cur = float(getattr(slot.strategy, "sleeve_pct", 0.0) or 0.0)
        if not math.isfinite(cur) or cur < 0.0:
            cur = 0.0
        src = cur
    repaired = min(src, base) if base > 0.0 else src
    own_readable, own = await _read_realloc_target(request, strategy_id)
    if own_readable and own is not None:
        repaired = min(repaired, own)
    raw = repr(bad.get(strategy_id))[:40]
    data = dict(pre)
    data[strategy_id] = repaired
    saved = await _write_prelock(
        request, data, {k: v for k, v in bad.items() if k != strategy_id}
    )
    await _audit_sleeve(request, "SLEEVE_UNLOCK_REFUSED", {
        "strategy_id": strategy_id,
        "reason": "prelock_unusable",
        "raw": raw,
        "repaired_to": repaired if saved else None,
        "repaired_from": source,
        "had_lock": bool(had_lock),
        "record_saved": saved,
    })
    lead = (
        f"The lock on {strategy_id} was not released: its"
        if had_lock
        else f"{strategy_id} holds no lock, and its"
    )
    if not saved:
        raise HTTPException(
            status_code=503,
            detail=(
                f"{lead} saved pre-lock sleeve is not a usable number and "
                "could not be replaced. Try again."
            ),
        )
    what = {
        "lock": "the sleeve it is locked at",
        "throttle": (
            "the sleeve the stored drawdown-throttle tier recorded for it"
            if _tier_unknown
            else "the sleeve the drawdown throttle will restore it to"
        ),
        "running": "the sleeve it runs at now",
    }[source]
    _action = (
        "release the lock and return the strategy to that sleeve"
        if had_lock
        else "return the strategy to that sleeve"
    )
    if _tier_unknown:
        tail = (
            f"Clear the stored drawdown-throttle tier ({_tier_unknown}) with the "
            "drawdown override (the Override button on the drawdown banner, or "
            "POST /api/learning/drawdown-recovery-confirm), then unlock again to "
            f"{_action}: that tier is not one of this mode's drawdown levels, so "
            "it never recovers on its own."
            # P.103 round 23 (surfaces#3) — say what the override also does.
            " The override also pauses the drawdown throttle (every tier, the kill "
            "tier included) for 30 minutes or until the account makes a new "
            "peak, and restores every sleeve that tier recorded."
        )
    else:
        tail = (
            f"Unlock again to {_action} (while a drawdown-throttle tier is "
            "active, it returns to that sleeve when the tier recovers)."
        )
    raise HTTPException(
        status_code=409,
        detail=(
            f"{lead} saved pre-lock sleeve ({raw}) is not a usable number, "
            f"so it was replaced with {repaired:.4f}, {what} (capped at its "
            "design sleeve and, when it can be read, the weekly reallocator's "
            "cut). " + tail
        ),
    )


async def _rewrite_throttle_snapshot(
    request: Request, strategy_id: str, value: float,
) -> bool:
    """Review round 2 — when a lock is released while a drawdown-throttle
    tier is active, the throttle's ENGAGE snapshot holds the LOCK value, so
    its RECOVERY would re-install the lock permanently. Rewrite that one
    snapshot entry to the pre-lock value so RECOVERY restores it instead.
    Returns False when there is no such entry to rewrite."""
    repo = getattr(request.app.state, "engine_state_repo", None)
    if repo is None:
        return False
    from app.modules.risk.drawdown_throttle import THROTTLE_STATE_LOCK

    try:
        # P.101 review 6 — the throttle writes this key too.
        async with THROTTLE_STATE_LOCK:
            st = await repo.get("drawdown_throttle_state")
            if not isinstance(st, dict):
                return False
            # P.101 review 15 — never rewrite another mode's snapshot.
            if not _throttle_state_here(st, request):
                return False
            if not st.get("active_level"):
                return False
            # P.101 review 16 — a strategy the tier recorded no value for
            # (registered after the tier engaged) is added, so the tier's
            # RECOVERY restores it like the rest, as the unlock and its 409
            # say. Round 15 left it out, and the recovery restored nothing.
            # Not into an EMPTY snapshot: the throttle then scales from every
            # current sleeve, and one entry would narrow its escalation to
            # this strategy alone (the pre-lock record is kept instead).
            snap = st.get("pre_throttle_sleeves")
            if not isinstance(snap, dict) or not snap:
                return False
            snap = dict(snap)
            snap[strategy_id] = float(value)
            st = dict(st)
            st["pre_throttle_sleeves"] = snap
            await repo.set("drawdown_throttle_state", st)
            return True
    except Exception:
        return False


async def _drawdown_throttle_here(request: Request) -> str:
    """P.101 review 17 — "none", "active" or "unreadable" for this mode's
    drawdown-throttle state (the unlock words an unreadable state as that,
    not as an active tier)."""
    repo = getattr(request.app.state, "engine_state_repo", None)
    if repo is None:
        return "none"
    try:
        st = await repo.get("drawdown_throttle_state")
        # P.101 review 15 — another mode's tier is not this mode's: LIVE's
        # throttle ignores a PAPER-stamped state, so an unlock must too.
        st = _throttle_state_here(st, request)
        return "active" if isinstance(st, dict) and st.get("active_level") else "none"
    except Exception:
        return "unreadable"


async def _drawdown_throttle_active(request: Request) -> bool:
    # Fail-safe: an unreadable throttle state is treated as ACTIVE so
    # unlock never resurrects capital mid-drawdown.
    return await _drawdown_throttle_here(request) != "none"


async def _persist_sleeve_locks(request: Request) -> None:
    """P.97 review [26] — persist operator sleeve locks so they survive a
    FULL process restart (the 2h keep-alive relaunch loses the in-memory
    `_operator_locks`). engine_state is the authoritative store; the
    soft_restart in-memory transfer is belt-and-suspenders."""
    state = request.app.state
    sleeve = getattr(state, "sleeve_allocator", None)
    repo = getattr(state, "engine_state_repo", None)
    if sleeve is None or repo is None:
        return
    with contextlib.suppress(Exception):
        await repo.set(
            SLEEVE_LOCKS_KEY,
            {k: float(v) for k, v in dict(sleeve._operator_locks).items()},
        )


@router.post("/{strategy_id}/sleeve/lock")
async def lock_sleeve(
    strategy_id: str, body: SleeveLockIn, request: Request
) -> dict[str, Any]:
    """P.101 review 14 — one lock or unlock at a time (_SLEEVE_OP_LOCK)."""
    async with _SLEEVE_OP_LOCK:
        return await _lock_sleeve(strategy_id, body, request)


async def _lock_sleeve(
    strategy_id: str, body: SleeveLockIn, request: Request
) -> dict[str, Any]:
    """P.97 B1 — the operator lock now WRITES THROUGH to the field the
    sizer actually reads (`slot.strategy.sleeve_pct`). Before this, the
    lock landed only in the allocator's `_operator_locks` dict, which
    nothing on the sizing path consulted — the endpoint was display-only.

    The applied value is clamped to the strategy's class-default sleeve:
    `_sleeve_risk_multiplier` is contractually [0,1] (relative to base),
    so a lock above base cannot up-size and we say so honestly instead
    of pretending it took effect."""
    sleeve = _sleeve(request)
    if sleeve is None:
        raise HTTPException(status_code=404, detail="sleeve allocator not running")

    applied_pct: float | None = None
    before_pct: float | None = None
    clamped = False
    cut_capped = False
    tier_capped = False
    tier_no_entry = False
    # P.101 review 20 — the correlation cut's level when it capped the lock
    # (None: no cut capped it), whether the cut store could not be read (an
    # unreadable store is not a cut), and the tier's recorded sleeve for the
    # strategy and its cut of it when a tier capped the lock.
    cut_level: float | None = None
    cut_store_unreadable = False
    tier_entry: float | None = None
    tier_cut: float | None = None
    # P.103 (S2) — the capping tier's stored level when this mode's ladder
    # does not know it.
    tier_unknown: str | None = None
    # P.101 review 18 — why the lock runs no higher than the strategy ran
    # (the throttle state unreadable at the write, or a cut during the lock).
    running_capped: str | None = None
    prelock_kept = False
    orch = _orchestrator(request)
    slot = orch.slots.get(strategy_id) if orch is not None else None
    # P.97 review [31] — compute the CLAMPED value first, then store THAT
    # in the allocator. Storing the raw request let recompute() deduct a
    # phantom over-budget fraction and /api/strategies display a sleeve
    # the sizer never honored.
    lock_value = body.sleeve_pct
    already_locked = strategy_id in getattr(sleeve, "_operator_locks", {})
    if slot is not None:
        # P.101 review 19 — the reads that decide the lock and the slot
        # write run under the throttle's state lock. A throttle run cuts
        # the slot and then saves its tier under that lock; a lock that
        # ran in between read the tier as not active (not saved yet), took
        # the cut as its pre-lock sleeve and wrote the full lock over the
        # tier's cut, which then stood until a relaunch. Nothing awaited
        # here takes that lock (the throttle never takes _SLEEVE_OP_LOCK).
        from app.modules.risk.drawdown_throttle import THROTTLE_STATE_LOCK

        async with THROTTLE_STATE_LOCK:
            base = _base_sleeve_of(slot.strategy)
            before_pct = float(getattr(slot.strategy, "sleeve_pct", 0.0) or 0.0)
            applied_pct = body.sleeve_pct
            if base > 0.0 and applied_pct > base:
                applied_pct = base
                clamped = True
            lock_value = applied_pct
            # P.101 review 17 — one read of this mode's throttle state decides
            # both the pre-lock record and the running cap. While it cannot be
            # read the lock is refused: the record fell back to the running
            # sleeve (the tier's cut, when a tier is active), an unlock during
            # the tier then wrote that cut into the tier's snapshot and its
            # RECOVERY restored the cut; and the note blamed an active tier.
            _tier_state, _tier_entry, _tier_cap, _tier_unknown = await _throttle_tier(
                request, strategy_id
            )
            if _tier_state == "unreadable":
                await _audit_sleeve(request, "SLEEVE_LOCK_REFUSED", {
                    "strategy_id": strategy_id,
                    "requested_pct": body.sleeve_pct,
                    "before_pct": before_pct,
                    "reason": "throttle_state_unreadable",
                })
                raise HTTPException(
                    status_code=503,
                    detail=(
                        "sleeve lock refused: the drawdown-throttle state could "
                        "not be read, so whether a tier limits this strategy, and "
                        f"which sleeve an unlock should restore, is unknown. The "
                        f"lock was not applied and {strategy_id} stays at "
                        f"{before_pct:.4f}; try again. To cut this strategy's "
                        "risk now, disable it or pause trading."
                    ),
                )
            # P.97 post-ship audit — remember the PRE-lock sleeve (only on the
            # FIRST lock; re-locking keeps the original) so unlock can restore
            # it. The weekly reallocation is cut-only, so without this a
            # lock-then-unlock was a permanent one-way ratchet.
            if not already_locked:
                _bad_pre: dict[str, Any] = {}
                pre = await _read_prelock(request, _bad_pre)
                # P.101 review 7 — an unlock that could not read the cut store
                # released the lock but kept this record and the cut's marker of
                # the lock it halved. Replacing the record with the running (cut)
                # sleeve let the next unlock re-derive the cut from it and halve
                # the strategy again with no new evidence. Keep the record while
                # that marker is on the cut; otherwise (an unreadable store
                # included) record the running sleeve, which never raises it.
                # P.101 review 9 — the marker is the only evidence that a record
                # is still owed. An unlock that could not finish keeps one (an
                # unreadable pre-lock or cut store, a throttle with no snapshot
                # entry), but so do a failed write-back after a restore and a lock
                # whose saved lock set was lost at a restart; a record can also
                # predate a cut made since. Keeping every record would restore
                # above such a cut, so the unlock notes ask for the retry before
                # a re-lock instead.
                unrecorded: str | None = None
                if pre is None:
                    # P.101 review 8 — the pre-lock store itself could not be
                    # read. Writing back a map holding only this record erased
                    # every other strategy's record, and any record an unlock
                    # still owes. Write nothing.
                    # P.101 review 9 — and refuse the lock. Applied with nothing
                    # recorded, its unlock found no record and rebuilt the design
                    # sleeve (a strategy locked from 0.04 came back at 0.08); the
                    # note that warned of it is not shown by the UI.
                    unrecorded = "could not be read"
                elif strategy_id in pre and await _cut_marks_a_released_lock(
                    request, strategy_id
                ):
                    prelock_kept = True
                else:
                    # P.101 review 16 — during a tier the running sleeve is the
                    # tier's cut; the record is what the tier restores (its
                    # snapshot, capped at design). Round 15 recorded the cut, an
                    # unlock during the tier wrote it into the tier's snapshot,
                    # and a relaunch then cut it again (design x the multiplier
                    # squared, with no lock held).
                    _tier_ref = (
                        _tier_entry
                        if _tier_state == "active" and _tier_entry is not None
                        and _tier_entry <= 1.0
                        else None
                    )
                    pre[strategy_id] = (
                        before_pct if _tier_ref is None
                        else (min(_tier_ref, base) if base > 0.0 else _tier_ref)
                    )
                    # P.101 review 9 — a failed save was swallowed: the lock
                    # applied with no record (the same design rebuild), or with a
                    # stale record left that its unlock restored above a cut.
                    if not await _write_prelock(
                        request,
                        pre,
                        {k: v for k, v in _bad_pre.items() if k != strategy_id},
                    ):
                        unrecorded = "could not be saved"
                if unrecorded is not None:
                    await _audit_sleeve(request, "SLEEVE_LOCK_REFUSED", {
                        "strategy_id": strategy_id,
                        "requested_pct": body.sleeve_pct,
                        "before_pct": before_pct,
                        "reason": (
                            "prelock_store_unreadable" if pre is None
                            else "prelock_store_unwritable"
                        ),
                    })
                    raise HTTPException(
                        status_code=503,
                        detail=(
                            f"sleeve lock refused: the pre-lock store {unrecorded}, "
                            f"so the sleeve {strategy_id} runs at now "
                            f"({before_pct:.4f}) could not be recorded for an "
                            "unlock to restore. The lock was not applied and the "
                            "sleeve is unchanged; try again. To cut this "
                            "strategy's risk now, disable it or pause trading."
                        ),
                    )
            # P.101 review 5 — a correlation cut still applies under the lock:
            # the lock records the operator's value, the slot runs at the lower
            # of the two. An unreadable cut store never raises the sleeve.
            _readable, cut_cap = await _correlation_cut_cap(request, strategy_id, slot.strategy)
            if not _readable and applied_pct > before_pct + 1e-9:
                applied_pct = before_pct
                cut_capped = True
                cut_store_unreadable = True
            elif cut_cap is not None and applied_pct > cut_cap + 1e-9:
                applied_pct = cut_cap
                cut_capped = True
                cut_level = cut_cap
            # P.101 review 16 — a drawdown-throttle tier active in this mode still
            # applies under the lock: the lock records the operator's value, the
            # slot runs at no more than the tier allows (its snapshot x the
            # multiplier; where it runs now when the tier recorded no value for
            # it or the state cannot be read). Round 15 let a lock placed during
            # a tier raise the strategy above the tier's cut, and the next
            # relaunch then cut it back.
            # P.101 review 18 — re-read the tier right before the write (the
            # last await before it): a throttle run that engaged or escalated
            # during the lock's reads above cut the slot, and round 17 applied
            # the cap it had read first, above the new tier's cut. Unreadable
            # now: no higher than where the strategy runs; and never above a
            # running sleeve that dropped during those reads.
            _tier_state2, _e2, _tier_cap2, _unk2 = await _throttle_tier(
                request, strategy_id
            )
            _running_now = float(getattr(slot.strategy, "sleeve_pct", 0.0) or 0.0)
            if _tier_state2 == "active":
                _lim = _tier_cap2 if _tier_cap2 is not None else min(before_pct, _running_now)
                if applied_pct > _lim + 1e-9:
                    applied_pct = _lim
                    tier_capped = True
                    # P.101 review 18 — the tier recorded no sleeve for this
                    # strategy: its recovery restores nothing for it.
                    tier_no_entry = _e2 is None
                    tier_entry, tier_cut = _e2, _tier_cap2
                    tier_unknown = _unk2
            if _tier_state2 == "unreadable" or _running_now < before_pct - 1e-9:
                _lim = min(before_pct, _running_now)
                if applied_pct > _lim + 1e-9:
                    applied_pct = _lim
                    running_capped = (
                        "the drawdown-throttle state could not be read"
                        if _tier_state2 == "unreadable"
                        else "its sleeve was cut while the lock was being applied"
                    )
            slot.strategy.sleeve_pct = applied_pct
    else:
        # P.97 post-ship audit — an UNREGISTERED id (capability-skipped or a
        # typo) used to store the RAW request, which recompute() then
        # deducted from the whole budget. Clamp to the design sleeve from
        # the suite when resolvable.
        design = _design_sleeve_from_registry(request, strategy_id)
        if design is not None and design > 0.0 and lock_value > design:
            lock_value = design
            clamped = True
    sleeve.lock(strategy_id, lock_value)
    # P.97 review [26] — persist the operator locks so they survive a
    # FULL process restart (the 2h keep-alive relaunch), not just the
    # in-memory soft_restart transfer.
    await _persist_sleeve_locks(request)

    await _audit_sleeve(request, "SLEEVE_LOCKED", {
        "strategy_id": strategy_id,
        "requested_pct": body.sleeve_pct,
        "applied_pct": applied_pct,
        "before_pct": before_pct,
        "clamped": clamped,
        "correlation_cut_capped": cut_capped,
        "drawdown_tier_capped": tier_capped,
        "running_capped": running_capped,
        "prelock_kept": prelock_kept,
        # P.101 review 9 — always False: an unreadable store refuses the lock.
        "prelock_store_unreadable": False,
    })
    out: dict[str, Any] = {
        "ok": True,
        "strategy_id": strategy_id,
        "sleeve_pct": body.sleeve_pct,
        "applied_pct": applied_pct,
        "applied_to_slot": slot is not None,
    }
    if cut_capped:
        out["correlation_cut_capped"] = True
    if tier_capped:
        out["drawdown_tier_capped"] = True
    if running_capped:
        out["running_capped"] = running_capped
    # P.101 review 20 — a correlation cut that also capped the lock still
    # applies under it after the tier: at a relaunch (the rewire re-applies
    # it) and a re-lock. Round 19's tier notes said the lock applies in full
    # once the tier has recovered (THR-R19-4).
    if cut_level is not None:
        _after_tier: str | None = (
            "Once the tier has recovered, a relaunch or a re-lock runs it at "
            f"no more than the correlation cut on it, {cut_level:.4f}; the "
            "lock applies in full once nothing cuts it."
        )
    elif cut_store_unreadable:
        _after_tier = (
            "The correlation-cut store could not be read, so a correlation "
            "cut may still apply under the lock at a relaunch or a re-lock; "
            "the lock applies in full once nothing cuts it."
        )
    else:
        _after_tier = None
    if tier_capped and slot is not None and tier_unknown:
        # P.103 (S2) — a stored tier this mode's ladder does not know (a
        # damaged or foreign level name): the throttle never recovers it and
        # a relaunch does not apply it, so there is no tier's cut and no
        # recovery to promise (round 20 promised both when the tier had
        # recorded no sleeve for the strategy).
        if cut_level is not None:
            _cap_clause = f" (the correlation cut on it, {cut_level:.4f})"
        elif cut_store_unreadable:
            _cap_clause = (
                " (or a correlation cut under it: the correlation-cut store "
                "could not be read)"
            )
        else:
            _cap_clause = ""
        out["note"] = (
            f"lock recorded at {lock_value:.4f}; the strategy runs at "
            f"{applied_pct:.4f} because a drawdown-throttle tier is stored as "
            f"active. That tier ({tier_unknown}) is not one of this mode's "
            "drawdown levels, so the app cannot work out its cut and the "
            "throttle never recovers it or restores a sleeve for it. A "
            "relaunch does not apply it and runs the strategy at no more than "
            f"the lock{_cap_clause}; until then it stays at "
            f"{applied_pct:.4f}, and a re-lock keeps it there while that tier "
            "is stored."
        )
    elif tier_capped and slot is not None and tier_no_entry:
        # P.101 review 18 — a tier that recorded no sleeve for the strategy
        # restores nothing for it on RECOVERY: round 17's note promised a
        # return the tier cannot give.
        # P.101 review 19 — a relaunch while the tier is active re-applies
        # the tier to the lock (and records the lock for its recovery).
        # P.101 review 20 — to the lock under a correlation cut on it: the
        # rewire applies the cut before the tier, so the tier cuts, records
        # and restores the cut's level, not the lock.
        if cut_level is not None:
            _relaunch_note = (
                "a relaunch while the tier is active runs it at the tier's cut "
                f"of the correlation cut on it ({cut_level:.4f}, below the "
                f"lock), and the tier's recovery then restores {cut_level:.4f}. "
            )
        elif cut_store_unreadable:
            _relaunch_note = (
                "a relaunch while the tier is active runs it at the tier's cut "
                "of the lock, or of a correlation cut under it, and the tier's "
                "recovery then restores that sleeve. "
            )
        else:
            _relaunch_note = (
                "a relaunch while the tier is active runs it at the tier's cut "
                "of the lock, and the tier's recovery then restores the lock. "
            )
        out["note"] = (
            f"lock recorded at {lock_value:.4f}; the strategy runs at "
            f"{applied_pct:.4f} because a drawdown-throttle tier is active. "
            "The tier recorded no sleeve for this strategy, so if it recovers "
            f"before the next relaunch the strategy stays at {applied_pct:.4f}; "
            + _relaunch_note
            + (
                _after_tier
                or "The lock applies in full from a relaunch after the tier "
                "has recovered, or if you lock it again then."
            )
        )
    elif tier_capped and slot is not None:
        # P.101 review 17 — what happens when the tier ends: its RECOVERY
        # restores the sleeve it recorded at engage (never above the lock),
        # and the lock itself takes over at the next relaunch or re-lock.
        # P.101 review 20 — a relaunch during the tier cuts from the sleeve
        # the tier recorded for the strategy (reapply_active_tier), not from
        # the lock: round 19 said "the tier's cut of the lock" (0.03 for a
        # 0.06 lock at 50%), but a tier that recorded 0.08 keeps it at 0.04
        # and one that recorded 0.04 at 0.02.
        out["note"] = (
            f"lock recorded at {lock_value:.4f}; the strategy runs at "
            f"{applied_pct:.4f} because a drawdown-throttle tier is active. "
            "When the tier recovers the strategy returns to the sleeve the "
            "tier recorded before it engaged (no higher than the lock); "
            + (
                "a relaunch while a tier is active runs it at no more than "
                f"that tier's cut of the {tier_entry:.4f} it recorded for it "
                f"({tier_cut:.4f} at this tier; a less severe tier the "
                "throttle steps down to allows more)"
                + (
                    ", not of the lock"
                    if abs(tier_entry - lock_value) > 1e-9
                    else ""
                )
                + ". "
                if tier_cut is not None and tier_entry is not None
                else "a relaunch while the tier is active runs it at no more "
                "than the lock. "
            )
            + (
                _after_tier
                or "The lock applies in full once the tier has recovered, from "
                "the next relaunch, or if you lock it again then."
            )
        )
    elif running_capped and slot is not None:
        # P.101 review 19 — only once nothing cuts it: a correlation cut, or
        # a tier the unreadable state may hide, applies again under the lock
        # at a relaunch or a re-lock.
        out["note"] = (
            f"lock recorded at {lock_value:.4f}; the strategy runs at "
            f"{applied_pct:.4f}, no higher than it ran, because "
            f"{running_capped}"
            + (
                " (a drawdown-throttle tier may be active)"
                if running_capped.startswith("the drawdown-throttle state")
                else ""
            )
            + ". The lock applies in full once nothing cuts it: a correlation "
            "cut or a drawdown-throttle tier still applies under it at a "
            "relaunch or a re-lock."
        )
    elif cut_capped and slot is not None and cut_store_unreadable:
        # P.101 review 20 — an unreadable cut store is not a cut: round 19
        # said a correlation cut on it is still in place.
        out["note"] = (
            f"lock recorded at {lock_value:.4f}; the strategy runs at "
            f"{applied_pct:.4f}, no higher than it ran, because the "
            "correlation-cut store could not be read. The lock applies in full "
            "once nothing cuts it: a correlation cut or a drawdown-throttle "
            "tier still applies under it at a relaunch or a re-lock."
        )
    elif cut_capped and slot is not None:
        out["note"] = (
            f"lock recorded at {lock_value:.4f}; the strategy runs at "
            f"{applied_pct:.4f} because a correlation cut on it is still in "
            "place (the lower of the two applies)."
        )
    elif clamped and slot is not None:
        out["note"] = (
            f"requested {body.sleeve_pct:.4f} exceeds the strategy's "
            f"design sleeve {applied_pct:.4f}; the sizer's sleeve "
            "multiplier is capped at 1.0 (relative to design), so the "
            "lock was clamped to the design sleeve."
        )
    elif clamped:
        out["note"] = (
            f"lock recorded at {lock_value:.4f} (clamped to the strategy's "
            "design sleeve); the strategy is not registered in the running "
            "engine — it takes effect if/when it registers."
        )
    elif slot is None:
        out["note"] = (
            "lock recorded, but the strategy is not registered in the "
            "running engine — it takes effect if/when it registers."
        )
    return out


@router.post("/{strategy_id}/sleeve/unlock")
async def unlock_sleeve(strategy_id: str, request: Request) -> dict[str, Any]:
    """P.101 review 14 — one lock or unlock at a time (_SLEEVE_OP_LOCK)."""
    async with _SLEEVE_OP_LOCK:
        return await _unlock_sleeve(strategy_id, request)


async def _unlock_sleeve(strategy_id: str, request: Request) -> dict[str, Any]:
    """P.97 B1 + review [24] + post-ship audit — release the operator pin
    and RESTORE the sleeve the strategy had before the lock.

    Review [24] made unlock a no-write so it could never resurrect capital
    a DrawdownThrottle tier or the LifecycleManager deliberately cut. But
    the weekly reallocation is CUT-ONLY (review [29]), so an unlocked
    sleeve had NO path back — lock-then-unlock was a permanent one-way
    ratchet, while the response note promised a restore that never came.

    Now: the pre-lock sleeve recorded at lock time is restored (clamped to
    the design sleeve, never above), UNLESS a drawdown-throttle tier is
    active — then the sleeve is left where it is and the throttle's own
    RECOVERY snapshot governs. A cut that pre-dated the lock is preserved
    by construction (it IS the pre-lock value)."""
    sleeve = _sleeve(request)
    if sleeve is None:
        raise HTTPException(status_code=404, detail="sleeve allocator not running")
    had_lock = strategy_id in getattr(sleeve, "_operator_locks", {})
    orch = _orchestrator(request)
    slot = orch.slots.get(strategy_id) if orch is not None else None
    _bad_pre: dict[str, Any] = {}
    pre = await _read_prelock(request, _bad_pre)
    # P.101 review 13 — read before the lock is released: an unusable
    # record refuses the unlock (see _refuse_unlock_over_unusable_prelock).
    if pre is not None and strategy_id in _bad_pre and slot is not None:
        await _refuse_unlock_over_unusable_prelock(
            request, strategy_id, slot, pre, _bad_pre,
            had_lock=had_lock,
            lock_val=(getattr(sleeve, "_operator_locks", {}) or {}).get(strategy_id),
        )
    # P.101 review 17 — the lock being released (another mode's tier entry
    # is rewritten only when it holds this value).
    _released_lock = (
        (getattr(sleeve, "_operator_locks", {}) or {}).get(strategy_id)
        if had_lock else None
    )
    sleeve.unlock(strategy_id)
    await _persist_sleeve_locks(request)
    # P.101 review 8 — an unreadable store is not an empty one. Restore
    # nothing, rebuild nothing and write nothing back: the {} written back
    # erased every strategy's record, and the design sleeve was rebuilt for
    # a record that was only unreadable.
    prelock_unreadable = pre is None
    pre_lock_pct = pre.pop(strategy_id, None) if pre is not None else None
    recorded_prelock = pre_lock_pct

    restored = False
    # P.101 review 20 — the sleeve the restore wrote, and whether a
    # correlation cut brought it below the value it aimed at, decided when
    # it was written: a throttle run waiting on THROTTLE_STATE_LOCK can
    # engage and cut the slot before the note is written (THR-R19-1).
    restored_pct: float | None = None
    restored_under_cut = False
    snapshot_rewritten = False
    # P.101 review 6 — the correlation-cut store could not be read, so no
    # restore was decided; and whether the cut was re-derived for the lock.
    cut_unreadable = False
    cut_consulted = False
    prelock_synthesized: str | None = None
    realloc_unreadable = False
    _throttle_here = await _drawdown_throttle_here(request)
    throttle_active = _throttle_here != "none"
    throttle_unreadable = _throttle_here == "unreadable"
    # P.101 review 17 — the running sleeve cut to what the tier allows for
    # the value the unlock wrote into its snapshot.
    tier_recut: float | None = None
    base = _base_sleeve_of(slot.strategy) if slot is not None else 0.0
    if (
        slot is not None and pre_lock_pct is None and not throttle_active
        and not prelock_unreadable
    ):
        # Review round 2 — a lock placed before this build has no recorded
        # pre-lock value. The only OTHER persisted owner of a below-design
        # sleeve is the weekly reallocator (the throttle is checked above),
        # so restore the reallocator's own cut when it has one, else the
        # design sleeve — never leave the sleeve parked at the released
        # lock value (the old note's "re-lock at design and unlock again"
        # recipe just circled back to it).
        # P.101 review 8 — an unreadable reallocator map rebuilt the design
        # sleeve above its cut; restore nothing instead.
        own_readable, own = await _read_realloc_target(request, strategy_id)
        if not own_readable:
            realloc_unreadable = True
        elif own is not None:
            pre_lock_pct, prelock_synthesized = own, "reallocator_cut"
        elif base > 0.0:
            pre_lock_pct, prelock_synthesized = base, "design"
    if slot is not None and pre_lock_pct is not None and not throttle_active:
        val = float(pre_lock_pct)
        if base > 0.0:
            val = min(val, base)
        cut_val = await _cut_value_on_unlock(request, strategy_id, slot.strategy, val)
        if cut_val is None:
            cut_unreadable = True
        else:
            cut_consulted = True
            # P.101 review 19 — decide and write the restore under the
            # throttle's state lock: a throttle run that cut the slot and had
            # not yet saved its tier read as no tier, and the unlock restored
            # far above the tier's cut. A tier seen now takes the tier path
            # (its snapshot is rewritten below, after the lock is released).
            from app.modules.risk.drawdown_throttle import THROTTLE_STATE_LOCK

            async with THROTTLE_STATE_LOCK:
                _here_now = await _drawdown_throttle_here(request)
                if _here_now == "none":
                    slot.strategy.sleeve_pct = cut_val
                    restored = True
                    restored_pct = cut_val
                    restored_under_cut = cut_val < val - 1e-9
            if restored:
                await _rewrite_other_mode_snapshot(
                    request, strategy_id, cut_val, _released_lock,
                )
            elif _here_now == "unreadable":
                throttle_active = True
                throttle_unreadable = True
            else:
                throttle_active = True
                snapshot_rewritten = await _rewrite_throttle_snapshot(
                    request, strategy_id, cut_val,
                )
                if snapshot_rewritten:
                    _ts, _te, _tc, _tu = await _throttle_tier(request, strategy_id)
                    _run = float(getattr(slot.strategy, "sleeve_pct", 0.0) or 0.0)
                    if _ts == "active" and _tc is not None and _run > _tc + 1e-9:
                        slot.strategy.sleeve_pct = _tc
                        tier_recut = _tc
    elif slot is not None and pre_lock_pct is not None and throttle_active:
        # Review round 2 — the throttle's ENGAGE snapshot captured the LOCK
        # value, so its RECOVERY would restore the lock permanently. Rewrite
        # the snapshot entry to the pre-lock value so RECOVERY restores
        # THAT; if there is no snapshot entry to rewrite, keep the pre-lock
        # record so a later unlock (after recovery) can still restore it.
        val = float(pre_lock_pct)
        if base > 0.0:
            val = min(val, base)
        cut_val = await _cut_value_on_unlock(request, strategy_id, slot.strategy, val)
        if cut_val is None:
            # Never the throttled running sleeve as a recovery value.
            cut_unreadable = True
        else:
            cut_consulted = True
            snapshot_rewritten = await _rewrite_throttle_snapshot(
                request, strategy_id, cut_val,
            )
            # P.101 review 17 — the strategy kept running at the released
            # lock's tier cut: above what the tier now allows for the value
            # just recorded (and above a reallocator cut under it) until the
            # tier moved or a relaunch. Cut it to that (never a raise).
            if snapshot_rewritten:
                _ts, _te, _tc, _tu = await _throttle_tier(request, strategy_id)
                _run = float(getattr(slot.strategy, "sleeve_pct", 0.0) or 0.0)
                if _ts == "active" and _tc is not None and _run > _tc + 1e-9:
                    slot.strategy.sleeve_pct = _tc
                    tier_recut = _tc
    if pre is not None and recorded_prelock is not None and (
        cut_unreadable or (throttle_active and not snapshot_rewritten)
    ):
        # Nothing was restored from it: keep it for a later unlock.
        pre[strategy_id] = float(recorded_prelock)
    if pre is not None:
        await _write_prelock(
            request, pre, {k: v for k, v in _bad_pre.items() if k != strategy_id}
        )
    # P.101 review 7 — not gated on had_lock: no lock is held after the
    # unlock above, so a marker still on the record is stale, and a retried
    # unlock (had_lock False) is the only call that can clear one a failed
    # clear left behind.
    # P.101 review 8 — nor when the pre-lock record or the reallocator's
    # cut could not be read: nothing was decided, and the retry the note
    # asks for may re-derive the cut from that marker.
    cut_marker_uncleared = False
    # P.101 review 18 — nor when the throttle state could not be read: the
    # unlock restored nothing, and the retry its note asks for re-derives
    # the cut from that marker (round 17 cleared it, and the retry restored
    # above the cut).
    if (
        not cut_consulted and not cut_unreadable
        and not prelock_unreadable and not realloc_unreadable
        and not throttle_unreadable
    ):
        cut_marker_uncleared = not await _clear_cut_on_lock(request, strategy_id)

    current_pct = (
        float(getattr(slot.strategy, "sleeve_pct", 0.0) or 0.0)
        if slot is not None
        else None
    )
    # P.101 review 19 — what the restore aimed at (clamped to design), and
    # whether a correlation cut brought it lower.
    # P.101 review 20 — decided from what the restore computed and wrote,
    # not from the sleeve read here: a tier that engaged after the restore
    # was named a correlation cut (THR-R19-1).
    _restore_ref = (
        (min(float(pre_lock_pct), base) if base > 0.0 else float(pre_lock_pct))
        if pre_lock_pct is not None
        else None
    )
    _under_cut = bool(restored and restored_under_cut and _restore_ref is not None)
    _wrote = restored_pct if restored_pct is not None else current_pct
    # P.103 (S2) — a stored tier this mode's ladder does not know never
    # recovers, so no note may promise its RECOVERY restores anything.
    unlock_tier_unknown: str | None = None
    if throttle_active and not throttle_unreadable and not restored:
        with contextlib.suppress(Exception):
            unlock_tier_unknown = (await _throttle_tier(request, strategy_id))[3]
    if prelock_unreadable:
        note = (
            "lock released, but the pre-lock record could not be read, so "
            "nothing was restored and no saved record was changed. Call "
            "unlock again to finish."
        )
    elif realloc_unreadable:
        # P.101 review 9 — the saved cut may be unusable, not just unread.
        note = (
            "lock released; no pre-lock sleeve was recorded and the weekly "
            "reallocator's saved cut could not be read or is not usable, so "
            "nothing was restored. Call unlock again to restore it; a saved "
            "cut that is not usable restores nothing until the weekly "
            "reallocation rewrites it."
        )
    elif cut_unreadable:
        note = (
            "lock released, but the correlation-cut store could not be read, "
            "so the pre-lock sleeve was NOT restored. "
            + (
                "The pre-lock value is kept on record; call unlock again to "
                "restore it."
                if recorded_prelock is not None
                else "Call unlock again to restore it."
            )
        )
    elif restored and _under_cut and prelock_synthesized == "reallocator_cut":
        # P.101 review 19 — the correlation cut applied under the restore:
        # the result is not the reallocator's own cut.
        note = (
            f"lock released; no pre-lock sleeve was recorded (lock placed "
            f"before this build) — restored to {_wrote:.4f}: the weekly "
            f"reallocator's own cut {_restore_ref:.4f}, under the correlation "
            "cut that still applies to it."
        )
    elif restored and _under_cut and prelock_synthesized == "design":
        note = (
            f"lock released; no pre-lock sleeve was recorded (lock placed "
            f"before this build) — restored to {_wrote:.4f}: the design "
            f"sleeve {_restore_ref:.4f}, under the correlation cut that still "
            "applies to it."
        )
    elif restored and _under_cut:
        note = (
            f"lock released; sleeve restored to {_wrote:.4f}: its "
            f"pre-lock value {_restore_ref:.4f} (clamped to design), under the "
            "correlation cut that still applies to it."
        )
    elif restored and prelock_synthesized == "reallocator_cut":
        note = (
            f"lock released; no pre-lock sleeve was recorded (lock placed "
            f"before this build) — restored to the weekly reallocator's own "
            f"cut {_wrote:.4f}, which it re-derives from evidence."
        )
    elif restored and prelock_synthesized == "design":
        note = (
            f"lock released; no pre-lock sleeve was recorded (lock placed "
            f"before this build) — restored to the design sleeve "
            f"{_wrote:.4f}."
        )
    elif restored:
        note = (
            f"lock released; sleeve restored to its pre-lock value "
            f"{_wrote:.4f} (clamped to design)."
        )
    elif throttle_active and unlock_tier_unknown:
        # P.103 round 22 (surfaces#3) — name the remedy. The drawdown
        # override clears any stored tier (this one included) and restores
        # the sleeves it recorded; a value kept on record is then restored by
        # a second unlock. Round 21 named none, and the retry clause appended
        # below ("Do this before re-locking") referred to nothing.
        _kept = pre_lock_pct is not None and not snapshot_rewritten
        _override = (
            "the drawdown override (the Override button on the drawdown "
            "banner, or POST /api/learning/drawdown-recovery-confirm)"
        )
        note = (
            "lock released; a drawdown-throttle tier is stored as active, so "
            f"the sleeve is left where it is. That tier ({unlock_tier_unknown}) "
            "is not one of this mode's drawdown levels, so the throttle never "
            "recovers it and nothing restores "
            + (
                "the pre-lock value (kept on record) "
                if _kept
                else "the pre-lock value "
            )
            + "while it is stored; a relaunch does not apply that tier. "
            + (
                f"To restore it, clear that tier with {_override}, then call "
                "unlock again."
                if _kept
                else f"Clearing that tier with {_override} restores the sleeves "
                "it recorded"
                + (
                    ", this strategy's pre-lock value included."
                    if snapshot_rewritten
                    else "."
                )
            )
            # P.103 round 23 (surfaces#3) — the override is not only a clear:
            # it suspends the whole throttle for its cooldown.
            + (
                " The override also pauses the drawdown throttle (every tier, "
                "the kill tier included) for 30 minutes or until the account "
                "makes a new peak, and restores every sleeve that tier recorded."
            )
        )
    elif throttle_active and snapshot_rewritten and tier_recut is not None:
        note = (
            f"lock released; a drawdown-throttle tier is active, so the "
            f"strategy now runs at {tier_recut:.4f}, what the tier allows for "
            "its pre-lock value — its RECOVERY snapshot now carries the "
            "pre-lock value and restores it when the drawdown clears."
        )
    elif throttle_active and snapshot_rewritten:
        note = (
            "lock released; a drawdown-throttle tier is active, so the "
            "sleeve is left where it is — its RECOVERY snapshot now carries "
            "the pre-lock value and restores it when the drawdown clears."
        )
    elif throttle_unreadable and pre_lock_pct is not None:
        # P.101 review 17 — an unreadable state is not an active tier.
        note = (
            "lock released; the drawdown-throttle state could not be read, "
            "so the sleeve is left where it is. The pre-lock value is kept "
            "on record — call unlock again to restore it."
        )
    elif throttle_unreadable:
        note = (
            "lock released; the drawdown-throttle state could not be read, "
            "so the sleeve is left where it is — call unlock again to "
            "restore it."
        )
    elif throttle_active and pre_lock_pct is not None:
        note = (
            "lock released; a drawdown-throttle tier is active, so the "
            "sleeve is left where it is. The pre-lock value "
            "is kept on record — call unlock again after the throttle "
            "recovers to restore it."
        )
    elif throttle_active:
        note = (
            "lock released; a drawdown-throttle tier is active, so the "
            "sleeve is left where it is — its RECOVERY restores the "
            "pre-throttle snapshot when the drawdown clears."
        )
    elif pre_lock_pct is None:
        note = (
            "lock released; no pre-lock sleeve was recorded and the "
            "strategy is not registered, so nothing was written."
        )
    else:
        note = "lock released."
    # P.101 review 20 — the sleeve changed after the restore wrote it (a
    # throttle run that waited on THROTTLE_STATE_LOCK engaged and cut it).
    if (
        restored and restored_pct is not None and current_pct is not None
        and abs(current_pct - restored_pct) > 1e-9
    ):
        note += (
            f" It runs at {current_pct:.4f} now: its sleeve was changed after "
            "the restore"
            + (
                " (a drawdown-throttle tier that engaged since, or another cut)"
                if current_pct < restored_pct
                else ""
            )
            + "."
        )
    if cut_marker_uncleared:
        note += (
            " The correlation cut's record of the released lock could not "
            "be cleared; call unlock again before re-locking this strategy, "
            "or a later lock and unlock halves its sleeve a second time."
        )
    elif prelock_unreadable or realloc_unreadable or cut_unreadable or (
        throttle_active and not snapshot_rewritten and pre_lock_pct is not None
    ) or (throttle_unreadable and not cut_consulted):
        # P.101 review 19 — an unreadable throttle state leaves the cut's
        # lock marker in place (review 18), so the retry comes first too.
        # P.101 review 20 — only when the cut was not consulted (no pre-lock
        # sleeve to restore): a consulted cut re-derived its marker, and a
        # snapshot rewrite then left nothing owed (THR-R19-2); a record kept
        # is covered by the clause above.
        # P.101 review 9 — this unlock still owes a restore. A fresh lock
        # keeps an owed record only while a correlation cut marks the
        # released lock (review 7 C7); otherwise it records the sleeve the
        # strategy runs at now and its unlock restores that (halving it again
        # under such a marker when there was no record), so the retry has to
        # come first.
        note += (
            " Do this before re-locking this strategy: a lock placed first "
            "can record the sleeve it runs at now in place of what this "
            "unlock owes, and its unlock would then restore less."
        )

    await _audit_sleeve(request, "SLEEVE_UNLOCKED", {
        "strategy_id": strategy_id,
        "had_lock": had_lock,
        "current_pct": current_pct,
        "pre_lock_pct": pre_lock_pct,
        "restored": restored,
        "restored_pct": restored_pct,
        "throttle_active": throttle_active,
        "throttle_state_unreadable": throttle_unreadable,
        "tier_recut_pct": tier_recut,
        "snapshot_rewritten": snapshot_rewritten,
        "prelock_synthesized": prelock_synthesized,
        "correlation_cut_store_unreadable": cut_unreadable,
        "correlation_cut_lock_marker_uncleared": cut_marker_uncleared,
        "prelock_store_unreadable": prelock_unreadable,
        "realloc_store_unreadable": realloc_unreadable,
    })
    return {
        "ok": True,
        "strategy_id": strategy_id,
        "current_pct": current_pct,
        "applied_to_slot": slot is not None,
        "restored": restored,
        "snapshot_rewritten": snapshot_rewritten,
        "prelock_synthesized": prelock_synthesized,
        "note": note,
    }


# ─────────────────────────── P.G — live ramp endpoints ───────────────────────────


def _ramp(request: Request):
    return getattr(request.app.state, "live_ramp", None)


def _persist_ramp(request: Request) -> None:
    """Best-effort persistence of ramp state via engine_state_repo."""
    state = request.app.state
    ramp = getattr(state, "live_ramp", None)
    repo = getattr(state, "engine_state_repo", None)
    if ramp is None or repo is None:
        return
    import asyncio as _asyncio
    with contextlib.suppress(Exception):
        _asyncio.create_task(repo.set("live_ramp_state", ramp.dump()))


@router.get("/ramp/status")
async def ramp_status(request: Request) -> dict[str, Any]:
    """Per-strategy ramp status. Returns empty rows when ramp hasn't
    been wired yet (no orchestrator)."""
    ramp = _ramp(request)
    if ramp is None:
        return {"status": "no_ramp", "rows": []}
    orch = _orchestrator(request)
    ids = list(orch.slots.keys()) if orch is not None else None
    return {
        "status": "ok",
        "week_caps": list(ramp.week_caps),
        "rows": ramp.status(ids),
    }


class RampStartIn(BaseModel):
    """Empty body — `today` defaults to UTC today."""


async def _audit_ramp_change(
    request: Request,
    strategy_id: str,
    *,
    action: str,
    before: float | None,
    after: float | None,
    detail: dict[str, Any] | None = None,
) -> None:
    """P.107 — the LIVE ramp endpoints move REAL-MONEY per-trade risk and
    were the only real-money controls in the app with no audit trail at
    all: no row, no typed confirm, no gate. Best-effort — an audit failure
    must never break the control itself."""
    audit = getattr(request.app.state, "audit_logger", None)
    if audit is None:
        return
    with contextlib.suppress(Exception):
        await audit.record(
            action="LIVE_RAMP_CHANGED",
            user="operator",
            payload={
                "strategy_id": strategy_id,
                "change": action,
                "pct_before": before,
                "pct_after": after,
                **(detail or {}),
            },
        )


@router.post("/{strategy_id}/ramp/start")
async def ramp_start(
    strategy_id: str, request: Request
) -> dict[str, Any]:
    ramp = _ramp(request)
    if ramp is None:
        raise HTTPException(status_code=404, detail="ramp allocator not running")
    before = ramp.current_pct(strategy_id)
    ramp.start(strategy_id)
    _persist_ramp(request)
    after = ramp.current_pct(strategy_id)
    await _audit_ramp_change(
        request, strategy_id, action="start", before=before, after=after
    )
    return {"ok": True, "strategy_id": strategy_id, "current_pct": after}


@router.post("/{strategy_id}/ramp/pause")
async def ramp_pause(
    strategy_id: str, request: Request
) -> dict[str, Any]:
    ramp = _ramp(request)
    if ramp is None:
        raise HTTPException(status_code=404, detail="ramp allocator not running")
    before = ramp.current_pct(strategy_id)
    ramp.pause(strategy_id)
    _persist_ramp(request)
    await _audit_ramp_change(
        request, strategy_id, action="pause", before=before,
        after=ramp.current_pct(strategy_id),
    )
    return {"ok": True, "strategy_id": strategy_id, "paused": True}


@router.post("/{strategy_id}/ramp/resume")
async def ramp_resume(
    strategy_id: str, request: Request
) -> dict[str, Any]:
    ramp = _ramp(request)
    if ramp is None:
        raise HTTPException(status_code=404, detail="ramp allocator not running")
    before = ramp.current_pct(strategy_id)
    ramp.resume(strategy_id)
    _persist_ramp(request)
    await _audit_ramp_change(
        request, strategy_id, action="resume", before=before,
        after=ramp.current_pct(strategy_id),
    )
    return {"ok": True, "strategy_id": strategy_id, "paused": False}


@router.post("/{strategy_id}/ramp/revert")
async def ramp_revert(
    strategy_id: str,
    request: Request,
    # P.107 — was a bare `int = 1`. A negative value walked the ramp
    # FORWARD (see LiveRampAllocator.revert), quadrupling per-trade
    # real-money risk under the name "revert".
    weeks: int = Query(1, ge=1, le=52),
) -> dict[str, Any]:
    ramp = _ramp(request)
    if ramp is None:
        raise HTTPException(status_code=404, detail="ramp allocator not running")
    before = ramp.current_pct(strategy_id)
    ramp.revert(strategy_id, weeks=weeks)
    _persist_ramp(request)
    after = ramp.current_pct(strategy_id)
    await _audit_ramp_change(
        request, strategy_id, action="revert", before=before, after=after,
        detail={"weeks": weeks},
    )
    return {"ok": True, "strategy_id": strategy_id, "current_pct": after}


class RampOverrideIn(BaseModel):
    pct: float = Field(gt=0.0, le=0.05)


@router.post("/{strategy_id}/ramp/override")
async def ramp_override(
    strategy_id: str, body: RampOverrideIn, request: Request
) -> dict[str, Any]:
    ramp = _ramp(request)
    if ramp is None:
        raise HTTPException(status_code=404, detail="ramp allocator not running")
    before = ramp.current_pct(strategy_id)
    ramp.set_override(strategy_id, body.pct)
    _persist_ramp(request)
    await _audit_ramp_change(
        request, strategy_id, action="override", before=before,
        after=ramp.current_pct(strategy_id), detail={"override_pct": body.pct},
    )
    return {"ok": True, "strategy_id": strategy_id, "override_pct": body.pct}


@router.post("/{strategy_id}/ramp/clear-override")
async def ramp_clear_override(
    strategy_id: str, request: Request
) -> dict[str, Any]:
    ramp = _ramp(request)
    if ramp is None:
        raise HTTPException(status_code=404, detail="ramp allocator not running")
    before = ramp.current_pct(strategy_id)
    ramp.clear_override(strategy_id)
    _persist_ramp(request)
    await _audit_ramp_change(
        request, strategy_id, action="clear_override", before=before,
        after=ramp.current_pct(strategy_id),
    )
    return {"ok": True, "strategy_id": strategy_id}
