"""Mode API — DEMO / PAPER / LIVE switching at runtime.

Per pivot plan §T1.0.3 / §T1.0.4:

  GET   /api/mode                — current mode + capabilities
  POST  /api/mode/demo           — flip to DEMO (virtual fills)
  POST  /api/mode/paper          — flip to PAPER (Alpaca paper acct)
  POST  /api/mode/live           — flip to LIVE (requires unlock + quiz)

Each POST persists `engine_state.mode`, updates the in-memory settings
object, and triggers the existing soft-restart machinery so the broker
stack rewires with the new mode-aware tier.

The LIVE switch is intentionally guarded — it refuses unless the
existing live-trading lock has been satisfied (see
`live_trading_lock.py`). Operator must complete quiz, set
`LIVE_TRADING_ENABLED=1`, and have positive validation harness output
before switching.
"""
from __future__ import annotations

import contextlib
from typing import Any, Literal

import structlog
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

log = structlog.get_logger("api.mode")

router = APIRouter(prefix="/api/mode", tags=["mode"])


Mode = Literal["DEMO", "PAPER", "LIVE"]


def engine_down_note(old_mode: str | None) -> str:
    """P.103 round 22 (the round-21 review's critic) — what a failed switch
    back means: the rebuild tore the engine down, so KILL answers 503 and
    the daily-loss breaker and the reconciler do not run.

    P.103 round 23 (surfaces#0) — round 22 said an open position "keeps its
    stop and target orders at the broker". An intraday bracket's legs are
    day orders that expire at the close (paper.py `tif`), and an entry order
    still resting can fill; with the engine down nothing closes the one or
    cancels the other. DEMO's positions are virtual (no broker order)."""
    head = (
        "nothing is trading. KILL, the daily-loss breaker and the reconciler "
        "do not run."
    )
    if str(old_mode or "").upper() == "DEMO":
        return head + (
            " DEMO's positions are virtual, so no real money is at risk; "
            "relaunch the app to trade again."
        )
    return head + (
        " Open positions keep only the stop and target orders already at the "
        "broker (an intraday position's expire at the close), and an entry "
        "order still resting there can fill. Relaunch the app now, or close "
        "positions and cancel open orders at your broker."
    )


class ModeStatus(BaseModel):
    current: Mode
    persisted: Mode | None  # the value in engine_state, if any
    can_demo: bool
    can_paper: bool
    can_live: bool
    blockers: dict[str, list[str]]
    broker: str | None  # "demo" | "alpaca" | None
    # P.107 — the open book in the CURRENT mode. Leaving the mode abandons
    # these rows (see `_open_position_brief`), so the switcher can warn
    # before the click instead of the operator finding out afterwards.
    open_positions: OpenPositionBrief | None = None


class OpenPositionBrief(BaseModel):
    """P.107 — what a mode switch is about to walk away from."""

    count: int
    symbols: list[str]
    virtual: bool  # DEMO rows are virtual: no broker order, no real money


async def _open_position_brief(state: Any, mode: str) -> OpenPositionBrief:
    """Open rows belonging to `mode`, best-effort.

    P.107 — leaving a mode tears down its executor/reconciler/kill-switch
    and rebuilds them on the new venue, and EVERY exit path downstream is
    mode-scoped (`orchestrator._own_mode_rows`, `reconciler.list_open(
    source=...)`, `KillSwitch(mode=...)`). So a row left open in the old
    mode stops being managed by this app entirely: no max-hold sweep, no
    15:55 flatten, no kill. The broker-side bracket legs are all that
    remain, and an intraday bracket's legs are DAY orders that expire at
    the close. The operator has to be told BEFORE, not discover it after.
    """
    mode = (mode or "").upper()
    trades = getattr(state, "trades_repo", None) or getattr(state, "trades", None)
    if trades is None:
        return OpenPositionBrief(count=0, symbols=[], virtual=mode == "DEMO")
    try:
        rows = await trades.list_open(source=mode)
    except Exception:
        log.exception("mode.open_position_brief_failed", mode=mode)
        return OpenPositionBrief(count=0, symbols=[], virtual=mode == "DEMO")
    syms: list[str] = []
    for r in rows or []:
        sym = str(getattr(r, "symbol", "") or "")
        if sym and sym not in syms:
            syms.append(sym)
    return OpenPositionBrief(
        count=len(rows or []), symbols=syms, virtual=mode == "DEMO"
    )


@router.get("")
async def get_mode(request: Request) -> ModeStatus:
    """Snapshot of current runtime mode + which transitions are allowed."""
    state = request.app.state
    settings = state.settings
    current: Mode = (settings.mode or "PAPER").upper()  # type: ignore[assignment]

    persisted: Mode | None = None
    es = getattr(state, "engine_state_repo", None)
    if es is not None:
        try:
            v = await es.get("mode")
            if v in {"DEMO", "PAPER", "LIVE"}:
                persisted = v
        except Exception:
            pass

    # LIVE has its own gate — surface why it's blocked instead of just
    # silently disabling the button in the UI.
    live_blockers = await _live_blockers(request, fresh=False)

    broker = None
    alp = getattr(state, "alpaca", None)
    if alp is not None:
        broker = "demo" if alp.__class__.__name__ == "DemoBroker" else "alpaca"

    open_positions = await _open_position_brief(state, current)

    return ModeStatus(
        current=current,
        persisted=persisted,
        can_demo=True,
        can_paper=True,
        can_live=len(live_blockers) == 0,
        blockers={"live": live_blockers},
        broker=broker,
        open_positions=open_positions,
    )


@router.post("/demo")
async def switch_to_demo(request: Request) -> dict[str, Any]:
    return await _switch_mode(request, "DEMO")


@router.post("/paper")
async def switch_to_paper(request: Request) -> dict[str, Any]:
    return await _switch_mode(request, "PAPER")


@router.post("/live")
async def switch_to_live(request: Request) -> dict[str, Any]:
    # P.96 B3 — the refusal CONDITION is untouched; the payload gains
    # per-gate `details` (label/detail/hint) so the toast can say what to
    # DO, not just which gate failed.
    blockers, details = await _live_blockers_detailed(request, fresh=True)
    if blockers:
        raise HTTPException(
            status_code=409,
            detail={
                "error": "live_unlocked_failed",
                "blockers": blockers,
                "details": details,
            },
        )
    return await _switch_mode(request, "LIVE")


# ─────────────────────────── implementation ───────────────────────────


async def _switch_mode(request: Request, new_mode: Mode) -> dict[str, Any]:
    """P.103 (S1) — the switch runs with `state.mode_switch_in_progress`
    raised (a count: switches can overlap), from before the new mode is set
    until the rebuild, or the switch back, is over. The drawdown throttle
    decides nothing while it is raised."""
    state = request.app.state
    state.mode_switch_in_progress = int(getattr(state, "mode_switch_in_progress", 0) or 0) + 1
    try:
        return await _switch_mode_inner(request, new_mode)
    finally:
        state.mode_switch_in_progress = max(
            0, int(getattr(state, "mode_switch_in_progress", 1) or 1) - 1
        )


async def _switch_mode_inner(request: Request, new_mode: Mode) -> dict[str, Any]:
    state = request.app.state
    settings = state.settings
    old_mode: Mode = (settings.mode or "PAPER").upper()  # type: ignore[assignment]

    if new_mode == old_mode:
        return {
            "ok": True,
            "old_mode": old_mode,
            "new_mode": new_mode,
            "no_op": True,
        }

    # P.53 — pre-validate TRADING credentials BEFORE persisting the
    # mode. Previously a keyless PAPER switch persisted "PAPER", the
    # rebuild silently returned no_credentials, and the operator sat
    # in a dead engine with no error. PAPER passes via the built-in
    # paper key (the operator's "connected to the app as a whole"
    # account); LIVE requires the user's own key.
    if new_mode in ("PAPER", "LIVE"):
        # P.91 — the venue is derived from the target MODE: PAPER resolves
        # the paper slot / built-in paper key, LIVE resolves ONLY the
        # LIVE-slot key (paper=False). No flag can cross the two.
        try:
            from app.api.settings import resolve_trading_credentials

            _tc = resolve_trading_credentials(settings, new_mode)
            _present = _tc.present
        except Exception:
            _present = False
        if not _present:
            raise HTTPException(
                status_code=409,
                detail=(
                    "LIVE trading requires your own LIVE-account Alpaca keys "
                    "in the 'LIVE account' slot (Settings → Credentials). The "
                    "paper slot and the built-in shared key are paper-only."
                    if new_mode == "LIVE"
                    else "No Alpaca key available for PAPER. Add keys in "
                    "Settings → Credentials, then switch again."
                ),
            )

    # P.107 — read the OLD mode's open book BEFORE anything is torn down.
    # Leaving a mode does NOT flatten: every exit path downstream is
    # mode-scoped, so these rows stop being managed the moment the rebuild
    # lands. We deliberately do NOT refuse the switch — blocking the way
    # OUT of LIVE would be its own hazard — but the operator is told, and
    # the abandonment is recorded.
    abandoned = await _open_position_brief(state, old_mode)

    # Persist BEFORE restart so a crash mid-restart leaves the right
    # mode pinned.
    es = getattr(state, "engine_state_repo", None)
    if es is not None:
        with contextlib.suppress(Exception):
            await es.set("mode", new_mode)

    # Update the in-memory settings so lifespan rebuild reads the new mode.
    with contextlib.suppress(Exception):
        settings.mode = new_mode

    # Reuse the existing soft-restart helper — same teardown + rebuild
    # path we already use when credentials change. The lifespan rebuild
    # honors `settings.mode` and selects DemoBroker vs AlpacaClient.
    try:
        from app.api.settings import soft_restart as _soft_restart  # type: ignore[attr-defined]
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail={"error": "soft_restart_unavailable", "msg": str(e)},
        )
    rebuild_result = await _soft_restart(request)

    # P.53 — a failed rebuild must NOT leave the operator in a dead
    # engine with the new mode pinned. Revert + fail loudly.
    rebuild_ok = (
        isinstance(rebuild_result, dict)
        and bool(rebuild_result.get("ok"))
        and bool(rebuild_result.get("rebuilt"))
    )
    async def _revert_and_fail(reason: str, *, status_code: int = 502) -> None:
        with contextlib.suppress(Exception):
            settings.mode = old_mode
        if es is not None:
            with contextlib.suppress(Exception):
                await es.set("mode", old_mode)
        # Best-effort: rebuild the engine for the REVERTED mode so the
        # app isn't left torn down. P.54 — if THIS rebuild also fails,
        # log loudly: the engine is dead until relaunch.
        # P.103 (M1) — and say so: a CRITICAL audit row (red badge,
        # incident, alert) and a 502 that tells the operator nothing is
        # trading until the app is relaunched. Before, only a log line did.
        revert_ok = False
        try:
            revert_rebuild = await _soft_restart(request)
            revert_ok = bool(
                isinstance(revert_rebuild, dict)
                and revert_rebuild.get("rebuilt")
            )
            if not revert_ok:
                log.error(
                    "mode_switch.revert_rebuild_failed",
                    old_mode=old_mode,
                    attempted_mode=new_mode,
                    revert_result=str(revert_rebuild)[:300],
                )
        except Exception:
            log.exception("mode_switch.revert_rebuild_err")
        audit_logger = getattr(state, "audit_logger", None)
        if audit_logger is not None:
            with contextlib.suppress(Exception):
                await audit_logger.record(
                    action="MODE_SWITCH_FAILED",
                    user="operator",
                    payload={
                        "old_mode": old_mode,
                        "attempted_mode": new_mode,
                        "reason": str(reason),
                        # P.103 round 22 — whether the switch back rebuilt
                        # the old mode. The feed says "back on <old mode>"
                        # only when it did (round 21 said it next to the
                        # MODE_SWITCH_REVERT_FAILED row too).
                        "revert_ok": revert_ok,
                    },
                )
            if not revert_ok:
                with contextlib.suppress(Exception):
                    await audit_logger.record(
                        action="MODE_SWITCH_REVERT_FAILED",
                        user="operator",
                        payload={
                            "old_mode": old_mode,
                            "attempted_mode": new_mode,
                            "reason": str(reason),
                            "mode": old_mode,
                            # P.103 round 22 (the review's critic) — an
                            # emergency, not a pause: the rebuild tore the
                            # engine down, so KILL answers 503 and the loss
                            # breaker and reconciler do not run.
                            "note": (
                                f"the switch to {new_mode} failed and the engine "
                                f"could not be rebuilt for {old_mode} either: "
                                + engine_down_note(old_mode)
                            ),
                        },
                    )
        if not revert_ok:
            raise HTTPException(
                status_code=status_code,
                detail=(
                    f"Mode switch to {new_mode} failed ({reason}), and the "
                    f"engine could not be rebuilt for {old_mode} either: "
                    + engine_down_note(old_mode)
                ),
            )
        raise HTTPException(
            status_code=status_code,
            detail=(
                f"Mode switch to {new_mode} failed ({reason}); "
                f"reverted to {old_mode}."
            ),
        )

    if not rebuild_ok:
        reason = (
            rebuild_result.get("reason") or rebuild_result.get("error")
            if isinstance(rebuild_result, dict)
            else str(rebuild_result)
        ) or "unknown"
        await _revert_and_fail(f"engine rebuild: {reason}")

    # P.91 — LIVE only: one fresh account probe against the real-money
    # host AFTER the rebuild. A blocked / non-ACTIVE / zero-equity /
    # unreadable account REVERTS the switch — "connected" must mean the
    # book can actually reconcile against a usable account.
    if new_mode == "LIVE":
        blocker = await _probe_live_account_after_switch(request)
        if blocker:
            await _revert_and_fail(blocker, status_code=409)
        # The executor's cached gate report predates the rebuild.
        lock = getattr(state, "live_lock", None)
        if lock is not None:
            with contextlib.suppress(Exception):
                lock.invalidate()

    # P.46.B.3 — persistent audit row for the mode switch so the
    # operator's mode history is visible in LIVE DECISIONS.
    audit_logger = getattr(state, "audit_logger", None)
    if audit_logger is not None:
        with contextlib.suppress(Exception):
            await audit_logger.record(
                action="MODE_SWITCHED",
                user="operator",
                payload={
                    "old_mode": old_mode,
                    "new_mode": new_mode,
                    "rebuild_ok": bool(
                        rebuild_result and rebuild_result.get("ok")
                    )
                    if isinstance(rebuild_result, dict)
                    else None,
                },
            )

    # P.107 — a successful switch that walked away from open rows is a
    # real-money event, not a routine one. Record it CRITICAL (badge +
    # incident + alert) and hand the symbols back so the UI can keep
    # saying so. Nothing else in the app reported cross-mode orphans.
    if abandoned.count and not abandoned.virtual:
        audit_logger = getattr(state, "audit_logger", None)
        if audit_logger is not None:
            with contextlib.suppress(Exception):
                await audit_logger.record(
                    action="MODE_SWITCH_ORPHANED_POSITIONS",
                    user="operator",
                    payload={
                        "old_mode": old_mode,
                        "new_mode": new_mode,
                        "count": abandoned.count,
                        "symbols": abandoned.symbols,
                        "note": (
                            f"{abandoned.count} position(s) were open in "
                            f"{old_mode} and are NOT managed by this app any "
                            f"more: the max-hold sweep, the end-of-day "
                            f"flatten and KILL are all scoped to the running "
                            f"mode. Only the stop and target orders already "
                            f"at the broker remain, and an intraday "
                            f"bracket's legs expire at the close. Close them "
                            f"at your broker, or switch back to {old_mode}."
                        ),
                    },
                )
        log.warning(
            "mode_switch.orphaned_positions",
            old_mode=old_mode,
            new_mode=new_mode,
            count=abandoned.count,
            symbols=abandoned.symbols,
        )

    return {
        "ok": True,
        "old_mode": old_mode,
        "new_mode": new_mode,
        "rebuild": rebuild_result,
        "orphaned_positions": abandoned.model_dump(),
    }


async def _live_blockers(request: Request, *, fresh: bool = False) -> list[str]:
    """Why LIVE is blocked, per the ONE shared evaluator. Empty list = the
    operator may CONNECT (gates 1, 2, 4, 5, 6 pass). "Armed for today"
    (gate 3) is NOT required to connect — every real-money ORDER requires
    it (enforced in `PaperExecutor.submit`).

    P.91 — pre-P.91 this read a non-existent `state.live_trading_lock`
    with the wrong call shape, so the six-gate branch was dead and the
    ONLY gate on `POST /api/mode/live` was the env flag.
    """
    blockers, _details = await _live_blockers_detailed(request, fresh=fresh)
    return blockers


async def _live_blockers_detailed(
    request: Request, *, fresh: bool = False
) -> tuple[list[str], list[dict[str, Any]]]:
    """P.96 B3 — the blockers PLUS each failing gate's detail + hint.

    The label names the gate; the `detail`/`hint` say what to DO about it
    — previously that lived only in the readiness payload, so a 409 from
    the mode switch named the gate but not the fix (e.g. gate 6's stamp
    silently expires after 24h and the remedy — press Test connection —
    never reached the toast). Fail-closed branches return (msgs, []).
    """
    state = request.app.state
    lock = getattr(state, "live_lock", None)
    if lock is None:
        # No evaluator wired (should never happen after lifespan) → refuse.
        return (["LIVE gate evaluator is not wired — restart the app"], [])
    try:
        # GET /api/mode polls often → the ≤30 s cached report is plenty
        # (advisory); the POST /live decision evaluates FRESH.
        report = await (lock.is_unlocked() if fresh else lock.report_cached())
    except Exception as e:  # noqa: BLE001 — fail CLOSED
        return ([f"LIVE gate check failed ({type(e).__name__}) — refusing"], [])
    # Duck-typed defensively: a report double without `gates` (several
    # test harnesses) simply yields no details — the blockers themselves
    # still come from `connect_blockers()` exactly as before.
    details = [
        {
            "label": g.label,
            "detail": getattr(g, "detail", None),
            "hint": getattr(g, "hint", None),
        }
        for g in getattr(report, "gates", []) or []
        if g.required_for_connect and not g.passing
    ]
    return (list(report.connect_blockers()), details)


async def _probe_live_account_after_switch(request: Request) -> str | None:
    """P.91 — after a LIVE rebuild, one fresh `get_account()` against the
    real-money host. Returns a blocker string when the account is unusable
    (blocked / not ACTIVE / no equity / unreadable) so `_switch_mode` can
    REVERT instead of leaving the app 'connected' to an account that can't
    trade. None == ok."""
    state = request.app.state
    alp = getattr(state, "alpaca", None)
    if alp is None:
        return "no LIVE broker client after rebuild"
    try:
        import asyncio as _asyncio

        acct = await _asyncio.wait_for(alp.get_account(), timeout=10.0)
    except Exception as e:  # noqa: BLE001
        return f"live account probe failed ({type(e).__name__})"
    status = str(getattr(acct, "status", "") or "").upper()
    if getattr(acct, "trading_blocked", False) or getattr(acct, "account_blocked", False):
        return "live account is BLOCKED by the broker"
    if status and status != "ACTIVE":
        return f"live account status is {status} (not ACTIVE)"
    if float(getattr(acct, "equity", 0.0) or 0.0) <= 0.0:
        return "live account equity is not positive"
    return None
