"""P.91 Batch 6 — the LIVE readiness REPORT (read-only aggregator).

Everything the operator needs to answer "what is between me and real money?"
in one payload, assembled from the machinery Batches 1-5 already built:

  * gates            — LiveTradingLock's seven-gate report (the SINGLE
                       evaluator, also consulted on the mode switch and on
                       every LIVE order). `connect_ready` = the five gates
                       required to CONNECT; `orders_ready` = all six,
                       including "armed for today".
  * account          — the broker profile (last-4 only, never the full
                       account number): status, margin-vs-cash, PDT flag,
                       shorting/options entitlements, equity. Read live when
                       the client is on the live venue; otherwise the
                       verified snapshot persisted by the credential test.
  * limits           — LiveCeilingConfig plus what those percentages mean in
                       DOLLARS at the account's current equity.
  * alerts           — whether a notification channel was actually verified
                       recently AND is still configured right now.
  * strategies       — per scored strategy: registration, enable state, the
                       structural refusals (options routing / shorting), the
                       ramp week, and the PromotionGate verdict from REAL
                       paper data.
  * pdt              — day-trade headroom for a sub-$25k margin account.
  * migration_note   — the one-time note from the retired-credential boot
                       migration.

HONESTY (binding, from the phase mandate):
  * The gate verdict is the PAPER-CONSISTENCY gate — 30 days / 30 trades /
    realized >= 0.5x backtest / backtest >= 0.5. It is NOT an edge claim and
    is labelled as such in the payload (`gate_label`, carried through from
    `live_enable.LiveVerdict.as_dict`). Nothing here has cleared DSR >= 0.95.
  * Every Sharpe travels with its `n`; the record block is emitted verbatim
    from the real record, never smoothed or filled in.
  * A field we cannot read is `None` with a reason — never a placeholder
    number. A failed broker read degrades the block, it does not fabricate.

This module NEVER mutates state: no persistence, no enable/disable, no
broker writes. The write actions live in `app/api/live_readiness.py`.
"""
from __future__ import annotations

import contextlib
import time
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import structlog

log = structlog.get_logger("executor.live_readiness")

#: The report fans out one PromotionGate evaluation per scored strategy, each
#: of which reads the trades table. A drawer that polls would otherwise hammer
#: the DB, so a short shared cache sits in front. Well under the operator's
#: perception of "live", far above the per-poll cost.
CACHE_TTL_S: float = 10.0

#: Module-scoped clock indirection so a test can advance time WITHOUT
#: monkeypatching the process-global `time.monotonic` (P.52.F: freezing the
#: global clock also stops pytest-timeout's timer thread and the asyncio
#: loop, which is how that sweep earned an access violation).
_monotonic = time.monotonic

# P.95 A7 — hoisted to a module constant so the shipped operator README
# (SHARE.md) can carry this VERBATIM and a test can assert the two never
# drift. The README used to make edge claims this note explicitly denies.
_HONESTY_NOTE = (
    "The per-strategy verdict is a PAPER-CONSISTENCY gate (30 days, "
    "30 trades, realized Sharpe >= 0.5x backtest, backtest >= 0.5) - "
    "it is NOT a claim that a strategy has an edge. Nothing here has "
    "cleared the DSR >= 0.95 bar. Every Sharpe is shown with its n."
)


_CACHE: dict[str, Any] = {"at": 0.0, "payload": None, "mode": None}


def invalidate_cache() -> None:
    """Drop the memoized report — called by every readiness ACTION so the
    next poll reflects the change immediately."""
    _CACHE["at"] = 0.0
    _CACHE["payload"] = None


def _mode(state: Any) -> str:
    return (getattr(getattr(state, "settings", None), "mode", None) or "PAPER").upper()


async def _gates_block(state: Any) -> dict[str, Any]:
    """The seven-gate lock report. A lock that cannot be read is reported as
    NOT ready with the failure named — never as ready."""
    lock = getattr(state, "live_lock", None)
    if lock is None:
        return {
            "gates": [],
            "connect_ready": False,
            "orders_ready": False,
            "blockers": ["live lock unavailable (engine not wired)"],
            "error": "no_lock",
        }
    try:
        report = await lock.report_cached()
    except Exception as e:  # noqa: BLE001 — fail CLOSED
        log.warning("live_readiness.lock_read_failed", err=str(e))
        return {
            "gates": [],
            "connect_ready": False,
            "orders_ready": False,
            "blockers": [f"lock evaluation failed: {type(e).__name__}"],
            "error": type(e).__name__,
        }
    return {
        "gates": [g.as_dict() for g in report.gates],
        "connect_ready": bool(report.connect_ready),
        # P.96 review — this emitted the PRE-P.95 definitions
        # (`report.unlocked` / `report.failed`) while the executor decides
        # on `report.orders_ready` / `order_blockers()`. P.95 A5 existed
        # precisely to stop those two notions drifting apart; this call
        # site was missed. `blockers` now carries gate LABELS (operator
        # language) rather than machine codes.
        "orders_ready": bool(report.orders_ready),
        "blockers": list(report.order_blockers()),
        "error": None,
    }


async def _account_block(state: Any) -> dict[str, Any]:
    """Broker profile + where it came from.

    Prefers a LIVE read when the wired client is actually on the live venue
    (that is the account real money would trade); otherwise falls back to the
    profile the credential test persisted, clearly labelled `verified_snapshot`
    with its timestamp so a stale figure is never shown as current."""
    # P.107 — ship the stamp's AGE and the age it is allowed to reach.
    # `LIVE_PROFILE_MAX_AGE_S` (24 h) expiring is the ONE way the account
    # gate goes red with no operator mistake: set everything up in the
    # evening, see CAN CONNECT, come back next morning and the mode switch
    # refuses. Nothing counted down to it, and nothing distinguished it
    # from "my setup reverted" — the same failure mode P.105 D closed for
    # the LIVE toggle. Sent from here so the UI never hardcodes the limit.
    from app.lifespan import LIVE_PROFILE_MAX_AGE_S

    out: dict[str, Any] = {
        "profile": None,
        "source": "none",
        "as_of": None,
        "error": None,
        "age_s": None,
        "max_age_s": float(LIVE_PROFILE_MAX_AGE_S),
    }
    alpaca = getattr(state, "alpaca", None)
    venue = str(getattr(alpaca, "venue", "") or "") if alpaca is not None else ""
    if alpaca is not None and venue == "live":
        try:
            from app.api.settings import account_profile

            acct = await alpaca.get_account()
            out["profile"] = account_profile(acct)
            out["source"] = "live"
            out["as_of"] = datetime.now(UTC).isoformat()
            out["age_s"] = 0.0
            return out
        except Exception as e:  # noqa: BLE001
            out["error"] = type(e).__name__
            log.warning("live_readiness.account_read_failed", err=str(e))

    es = getattr(state, "engine_state_repo", None)
    if es is not None:
        stored: Any = None
        with contextlib.suppress(Exception):
            stored = await es.get("live_key_verified")
        if isinstance(stored, dict) and isinstance(stored.get("profile"), dict):
            out["profile"] = dict(stored["profile"])
            out["source"] = "verified_snapshot"
            out["as_of"] = stored.get("at")
            # An unparseable stamp leaves age_s None — the UI then says
            # "verified snapshot" with no countdown rather than guessing.
            with contextlib.suppress(Exception):
                at = datetime.fromisoformat(str(stored.get("at")))
                if at.tzinfo is None:
                    at = at.replace(tzinfo=UTC)
                out["age_s"] = max(
                    0.0, (datetime.now(UTC) - at).total_seconds()
                )
    return out


def _equity_from(account_block: dict[str, Any], state: Any) -> float | None:
    prof = account_block.get("profile") or {}
    eq = prof.get("equity")
    try:
        if eq is not None and float(eq) > 0:
            return float(eq)
    except (TypeError, ValueError):
        pass
    # Fall back to the orchestrator's cached equity (the number the sizer
    # itself is working from) rather than inventing one.
    orch = getattr(state, "orchestrator", None)
    cached = getattr(orch, "_cached_equity", None) if orch is not None else None
    try:
        if cached is not None and float(cached) > 0:
            return float(cached)
    except (TypeError, ValueError):
        pass
    return None


def _limits_block(state: Any, equity: float | None) -> dict[str, Any]:
    cfg = getattr(state, "live_ceiling_config", None)
    if cfg is None:
        return {"config": None, "dollars": None, "equity": equity,
                "error": "live limits not wired"}
    try:
        config = cfg.to_dict()
    except Exception as e:  # noqa: BLE001
        return {"config": None, "dollars": None, "equity": equity,
                "error": type(e).__name__}
    dollars = None
    if equity is not None:
        with contextlib.suppress(Exception):
            dollars = cfg.dollars_at(equity)
    return {"config": config, "dollars": dollars, "equity": equity, "error": None}


async def _pdt_block(
    state: Any, account_block: dict[str, Any], equity: float | None
) -> dict[str, Any]:
    """Day-trade headroom for a sub-$25k margin account.

    `applies` is the honest answer to "does the PDT rule bind me today?" —
    it needs the rule active, a margin account, and equity under $25k. The
    count prefers the BROKER's own `daytrade_count` (it sees the operator's
    manual day trades too); this install's own same-day round trips are a
    FLOOR used only when the broker doesn't report one."""
    cfg = getattr(state, "live_ceiling_config", None)
    active = bool(getattr(cfg, "pdt_rule_active", True)) if cfg is not None else True
    prof = account_block.get("profile") or {}
    acct_type = prof.get("account_type")
    under_25k = bool(equity is not None and equity < 25_000.0)

    # P.107 — DELEGATE to the executor's own view rather than recomputing.
    # This block used to diverge from the gate that actually refuses orders
    # (`PaperExecutor._live_pdt_headroom_block`) in two ways, both of which
    # OVERSTATED what the operator could do:
    #   1. it computed `3 - count` and ignored `pending` entirely — the
    #      open LIVE rows entered today that will close before the bell. With
    #      two such positions the panel said "2 left" while the gate allowed
    #      none.
    #   2. it exempted cash accounts (`acct_type != "cash"`); the gate has no
    #      such exemption, so a sub-$25k cash account was told PDT "does not
    #      bind" while every intraday entry was refused.
    # `pdt_headroom_view` is the gate's own arithmetic, pinned to it by a
    # parity test (P.101 H). If it is unavailable we report headroom as
    # UNKNOWN rather than computing a second, softer answer.
    ex = getattr(state, "executor", None)
    view_fn = getattr(ex, "pdt_headroom_view", None)
    if callable(view_fn):
        try:
            _acct = SimpleNamespace(
                pattern_day_trader=bool(prof.get("pattern_day_trader") or False),
                daytrade_count=prof.get("daytrade_count"),
            )
            view = await view_fn(acct=_acct, equity=equity)
            return {
                "applies": bool(view.get("applies")),
                "rule_active": bool(view.get("rule_active", active)),
                "equity": equity,
                "under_25k": under_25k,
                "account_type": acct_type,
                "pattern_day_trader": bool(prof.get("pattern_day_trader") or False),
                "count": view.get("count"),
                "count_source": view.get("count_source") or "unknown",
                # P.107 — the two fields that were missing. `pending` is why
                # the panel and the gate disagreed; `block_reason` is the
                # exact sentence the refusal will use.
                "pending": view.get("pending"),
                "headroom": view.get("headroom"),
                "block_reason": view.get("block_reason"),
                "max_day_trades": view.get("max_day_trades", 3),
                "window": view.get("window", "5 rolling business days"),
                "source": "executor",
            }
        except Exception as e:  # noqa: BLE001
            log.warning("live_readiness.pdt_view_failed", err=str(e))
            return {
                "applies": bool(active and under_25k),
                "rule_active": active,
                "equity": equity,
                "under_25k": under_25k,
                "account_type": acct_type,
                "pattern_day_trader": bool(prof.get("pattern_day_trader") or False),
                "count": None,
                "count_source": "unavailable",
                "pending": None,
                "headroom": None,
                "block_reason": f"pdt:view_unavailable({type(e).__name__})",
                "max_day_trades": 3,
                "window": "5 rolling business days",
                "source": "unavailable",
            }

    # No executor wired (dashboard-only boot). Report UNKNOWN headroom — a
    # locally-computed number here is exactly the divergence P.107 removed.
    applies = bool(active and under_25k)

    count: int | None = None
    source = "unknown"
    raw = prof.get("daytrade_count")
    if raw is not None:
        with contextlib.suppress(TypeError, ValueError):
            count = int(raw)
            source = "broker"
    if count is None:
        trades = getattr(state, "trades_repo", None)
        fn = getattr(trades, "count_same_day_round_trips", None)
        if fn is not None:
            try:
                count = int(await fn(days=5, source="LIVE"))
                source = "own_book_floor"
            except Exception as e:  # noqa: BLE001
                log.warning("live_readiness.pdt_count_failed", err=str(e))

    # No executor: the pending-day-trade term is unknowable here, so the
    # headroom is too. Say so rather than publishing an optimistic number.
    return {
        "applies": applies,
        "rule_active": active,
        "equity": equity,
        "under_25k": under_25k,
        "account_type": acct_type,
        "pattern_day_trader": bool(prof.get("pattern_day_trader") or False),
        "count": count,
        "count_source": source,
        "pending": None,
        "headroom": None,
        "block_reason": "pdt:engine_not_running",
        "max_day_trades": 3,
        "window": "5 rolling business days",
        "source": "no_executor",
    }


async def _strategies_block(state: Any, *, now: datetime) -> list[dict[str, Any]]:
    """One row per SCORED strategy: what it is, whether it may be enabled in
    LIVE, and why not. Non-scored ids (the DEMO heartbeat, the smoke stub)
    are excluded — they never hold capital and would only add noise."""
    from app.modules.strategies.base import is_scored_strategy
    from app.modules.strategies.live_enable import live_verdict

    orch = getattr(state, "orchestrator", None)
    if orch is None:
        return []
    try:
        slot_ids = [s for s in orch.slots.keys() if is_scored_strategy(s)]
    except Exception:  # noqa: BLE001
        return []

    ramp = getattr(state, "live_ramp", None)
    ramp_by_id: dict[str, dict[str, Any]] = {}
    if ramp is not None:
        with contextlib.suppress(Exception):
            ramp_by_id = {r["strategy_id"]: r for r in ramp.status(slot_ids)}

    rows: list[dict[str, Any]] = []
    for sid in sorted(slot_ids):
        slot = orch.slots.get(sid)
        strategy = getattr(slot, "strategy", None)
        try:
            verdict = await live_verdict(state, sid, now=now)
            v = verdict.as_dict()
        except Exception as e:  # noqa: BLE001 — one bad strategy must not
            # blank the whole panel; say so on ITS row instead.
            log.warning("live_readiness.verdict_failed", strategy=sid, err=str(e))
            v = {"strategy_id": sid, "error": type(e).__name__}
        rows.append({
            "strategy_id": sid,
            "timeframe": getattr(strategy, "timeframe", None),
            "sleeve_pct": getattr(strategy, "sleeve_pct", None),
            "requires_shorting": bool(
                getattr(strategy, "requires_shorting", False)
            ),
            "requires_options_routing": bool(
                getattr(strategy, "requires_options_routing", False)
            ),
            "enabled": bool(getattr(slot, "enabled", False)) if slot else False,
            "ramp": ramp_by_id.get(sid) or v.get("ramp") or {},
            "verdict": v,
        })
    return rows


async def build_live_readiness(
    state: Any, *, now: datetime | None = None, use_cache: bool = True
) -> dict[str, Any]:
    """Assemble the full readiness report. Never raises: any block that
    cannot be read degrades to a null/error field so the panel still renders
    the parts that ARE known."""
    now = now or datetime.now(UTC)
    mode = _mode(state)

    if use_cache:
        fresh = (
            _CACHE["payload"] is not None
            and _CACHE["mode"] == mode
            and (_monotonic() - float(_CACHE["at"])) < CACHE_TTL_S
        )
        if fresh:
            cached = dict(_CACHE["payload"])
            cached["cached"] = True
            return cached

    gates = await _gates_block(state)
    account = await _account_block(state)
    equity = _equity_from(account, state)
    limits = _limits_block(state, equity)
    pdt = await _pdt_block(state, account, equity)

    alerts: dict[str, Any]
    try:
        from app.modules.strategies.live_enable import alert_channel_status

        alerts = await alert_channel_status(state, now=now)
    except Exception as e:  # noqa: BLE001
        alerts = {"ok": False, "reason": f"unavailable:{type(e).__name__}"}

    strategies = await _strategies_block(state, now=now)

    migration_note = None
    es = getattr(state, "engine_state_repo", None)
    if es is not None:
        with contextlib.suppress(Exception):
            migration_note = await es.get("credential_migration_note")

    payload: dict[str, Any] = {
        "status": "ok",
        "mode": mode,
        "now": now.isoformat(),
        "cached": False,
        "gates": gates["gates"],
        "connect_ready": gates["connect_ready"],
        "orders_ready": gates["orders_ready"],
        "blockers": gates["blockers"],
        "gates_error": gates["error"],
        "account": account,
        "limits": limits,
        "alerts": alerts,
        "pdt": pdt,
        "strategies": strategies,
        "enabled_live_count": sum(1 for s in strategies if s["enabled"]),
        "migration_note": migration_note,
        # P.105 C — set when TRA_DATA_DIR / DATABASE_URL is redirecting a
        # frozen build's state. Every gate below is then reading a different
        # machine's answers, and a virgin panel must not read as the truth.
        "state_redirect_note": getattr(state, "state_redirect_note", None),
        # P.105 D — the LIVE toggle could not be READ (gate 1 fails closed).
        # Distinct from "not enabled", and the panel says so.
        "live_toggle_unreadable": getattr(state, "live_toggle_unreadable", None),
        # The one line that keeps this surface honest. Do not soften it.
        "honesty_note": _HONESTY_NOTE,
    }

    _CACHE["at"] = _monotonic()
    _CACHE["payload"] = payload
    _CACHE["mode"] = mode
    return dict(payload)
