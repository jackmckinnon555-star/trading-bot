"""P.97 B2 — scheduled, evidence-based sleeve reallocation.

`SleeveAllocator.recompute()` shipped in the pivot plan and then sat
with ZERO callers — capital allocation stayed flat at the design
sleeves (an explicit P.84 operator choice, explicitly REVERSED by the
operator on Sep 1 2026: "turn on auto reallocation").

`run_sleeve_reallocation(state)` is one pass of the weekly lifespan
loop:

  * builds `StrategyMetrics` per scored registered strategy from the
    conviction gate's `last_pnls` (the combined realized per-strategy
    P&L series the 6h conviction eval already fetches — no new
    queries);
  * calls the allocator's `recompute()` (operator locks always win —
    the P.97 B1 write-through recorded them there);
  * APPLIES the result to `slot.strategy.sleeve_pct` — the field the
    sizer actually reads via `_sleeve_risk_multiplier`.

Conservatism is structural, not aspirational:
  * the loop can only CUT below a strategy's class-default sleeve, never
    up-size (matching the sizer's [0,1] relative-to-base clamp). P.97
    post-ship audit — the allocator emits fractions of TOTAL equity that
    sum to ~1 across the eligible set, while design sleeves are
    per-strategy class attrs whose sum is far above 1, so comparing the
    two directly cut every strategy by HEAD-COUNT (12 equal strategies →
    0.083 each → a 0.15 design cut 45% on no evidence). The allocation is
    now normalised RELATIVE to the roster's equal share:
    `mult = min(1, alloc / equal_share)` — a strategy at or above the
    roster's average evidence keeps its full design sleeve; only relative
    under-performance (beyond a 10% dead-band) cuts, proportionally. A
    neutral evidence set is a no-op; locked strategies are set to
    `min(design, lock)`. The loop's OWN cuts are re-derived from design
    on every pass (a strategy whose evidence recovers gets its design
    sleeve back), while a cut made by ANOTHER controller (DrawdownThrottle,
    LifecycleManager, an operator lock) is never raised — the persisted
    applied map is how the loop tells its own prior cut from someone
    else's;
  * the applied cuts are PERSISTED (`engine_state.sleeve_realloc_applied`)
    and re-applied at boot / soft_restart by `_rewire_sleeve_locks` —
    they were memory-only, so a relaunch reset every cut to design and
    the loop watermark deferred re-application by up to 7 days;
  * the drawdown input is scaled to the equity the judged series was
    actually sized against (the account for primary/combined evidence,
    the $10k book for baseline-only) — measuring a primary-account
    drawdown against $10k read a 2% real drawdown as 20%;
  * a strategy that structurally CANNOT trade the primary book (a slot
    disabled for a STRUCTURAL reason — BASELINE_ONLY_PROBE,
    OPTIONS_ROUTING_UNAVAILABLE, LIVE long-only — or a `baseline_only` /
    `requires_options_routing` declaration) is EXCLUDED: no metrics, no
    `equal_share` membership, its slot never written (P.98 review2 [C8]:
    ORB_SIP's $10k validation-book record was moving real sleeves both ways);
  * a strategy with fewer than `min_trades_per_strategy` closed trades
    is SKIPPED (its current sleeve is left untouched — thin evidence
    is not a reason to punish, and the conviction gate's probation
    multiplier already handles unproven strategies);
  * fail-safe: the target list is computed in full BEFORE any slot is
    mutated, and any exception leaves every sleeve exactly as it was;
  * every applied change lands in ONE `SLEEVE_REALLOCATED` audit row
    with before/after per strategy.
"""
from __future__ import annotations

import math
from datetime import UTC, datetime
from typing import Any

import structlog

from app.modules.strategies.base import is_scored_strategy
from app.modules.strategies.correlation_cuts import read_cut_caps
from app.modules.strategies.orchestrator import (
    BASELINE_ONLY_PROBE,
    OPTIONS_ROUTING_UNAVAILABLE,
    REQUIRES_SHORTING_LIVE_LONG_ONLY,
    is_structural_disable_reason,
)
from app.modules.strategies.sleeve_allocator import (
    StrategyMetrics,
    max_drawdown_pct,
    profit_factor,
    rolling_sharpe,
)

log = structlog.get_logger("strategies.sleeve_realloc")

# The validation books run $10k per strategy — the scale a BASELINE-only
# series' drawdown is measured against. Primary / combined series are
# scaled to the account equity (see `_dd_scale_for`).
_BOOK_EQUITY = 10_000.0
_ACCOUNT_EQUITY_FALLBACK = 100_000.0
_APPLIED_KEY = "sleeve_realloc_applied"
# A strategy within 10% of the roster's average evidence keeps its full
# design sleeve (no churn on noise).
_RELATIVE_DEADBAND = 0.90
# Ownership tolerance: the slot value and the persisted target are the SAME
# 6-dp-rounded float, so half a unit of that rounding is the honest match.
_OWN_TOL = 5e-7


def _account_equity(state: Any, orch: Any) -> float:
    """Best-effort account scale: the orchestrator's cached equity, else
    the mode-anchored throttle starting_equity, else the config default."""
    try:
        v = float(getattr(orch, "_cached_equity", 0.0) or 0.0)
        if v > 0.0:
            return v
    except (TypeError, ValueError):
        pass
    thr = getattr(state, "drawdown_throttle", None)
    try:
        v = float(getattr(thr, "starting_equity", 0.0) or 0.0)
        if v > 0.0:
            return v
    except (TypeError, ValueError):
        pass
    return _ACCOUNT_EQUITY_FALLBACK


def _design_sleeve(strategy: object) -> float:
    """CLASS-default sleeve (the instance attr may already be cut)."""
    try:
        return float(getattr(type(strategy), "sleeve_pct", 0.0) or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _primary_exclusion_reason(slot: Any) -> str | None:
    """P.98 review2 [C8] — why a registered slot structurally CANNOT trade
    the primary book (None when it can).

    Such a slot must neither RECEIVE nor PERTURB primary capital allocation.
    ORB_SIP (BASELINE_ONLY_PROBE) accrues a $10k validation-book record the
    conviction gate stashes in `last_pnls`; in the roster it took a share of
    the allocator's proportional split AND entered the `equal_share` mean,
    so virtual money cut and loosened every real strategy's sleeve.

    Structural = a DISABLED slot carrying one of the orchestrator's
    STRUCTURAL_DISABLE_REASONS (the same view as `orch.disabled_reason_for`:
    an enabled slot has no disable reason), or the strategy's own all-modes
    declaration (`baseline_only`, `requires_options_routing`) that the
    registry turns into those reasons. `is True` / `is False` so a MagicMock
    attribute never reads as a declaration. A NON-structural disable
    (operator/manual, LIVE's operator-enable-required) is a judgment that can
    be lifted at any time, so that strategy stays in the roster.
    """
    strategy = getattr(slot, "strategy", None)
    if getattr(strategy, "baseline_only", False) is True:
        return BASELINE_ONLY_PROBE
    if getattr(strategy, "requires_options_routing", False) is True:
        return OPTIONS_ROUTING_UNAVAILABLE
    if getattr(slot, "enabled", True) is False:
        reason = getattr(slot, "disabled_reason", None)
        if isinstance(reason, str) and is_structural_disable_reason(reason):
            return reason
    return None


async def run_sleeve_reallocation(state: Any) -> dict[str, Any]:
    """One reallocation pass. Returns a status dict (for logs/tests).

    Raises nothing in normal operation; an internal exception before
    the apply step propagates to the caller with sleeves untouched.
    """
    orch = getattr(state, "orchestrator", None)
    allocator = getattr(state, "sleeve_allocator", None)
    gate = getattr(state, "conviction_gate", None)
    if orch is None or allocator is None:
        return {"status": "skipped", "reason": "not_wired"}

    # Never fight an ACTIVE DrawdownThrottle tier: its sleeve cuts are a
    # risk control and this loop must not restore capital mid-drawdown.
    # Fail-safe: an unreadable throttle state also skips (retry later).
    es_repo = getattr(state, "engine_state_repo", None)
    if es_repo is not None:
        try:
            tstate = await es_repo.get("drawdown_throttle_state")
            if isinstance(tstate, dict) and tstate.get("active_level"):
                return {
                    "status": "skipped",
                    "reason": (
                        "drawdown_throttle_active:"
                        f"{tstate.get('active_level')}"
                    ),
                }
        except Exception:
            return {"status": "skipped", "reason": "throttle_state_unreadable"}

    pnls_by_sid: dict[str, list[float]] = dict(
        getattr(gate, "last_pnls", None) or {}
    )
    if not pnls_by_sid:
        # The conviction loop hasn't produced an evidence set yet
        # (~10-min boot delay + 6h cadence). No evidence → no change.
        return {"status": "skipped", "reason": "no_evidence_yet"}

    # ── build metrics for every scored, registered strategy ──
    snap: dict[str, Any] = dict(getattr(gate, "snapshot", None) or {})
    account_scale = _account_equity(state, orch)
    metrics: list[StrategyMetrics] = []
    # P.98 review2 [C8] — a strategy that structurally cannot trade the
    # primary book is kept OUT of the evidence set entirely: no metrics (so
    # it takes no share of the allocator's budget, and a lock on it is not
    # charged to that budget), no `equal_share` membership, and its slot is
    # never written. Reported in `skipped` with the structural reason.
    excluded: dict[str, str] = {}
    for sid in orch.slots:
        if not is_scored_strategy(sid):
            continue
        why = _primary_exclusion_reason(orch.slots.get(sid))
        if why is not None:
            excluded[sid] = why
            continue
        # last_pnls is most-recent-first; drawdown needs chronology.
        # P.97 review [30] — for a 'combined'-source strategy this is
        # list(primary)+list(baseline), so reversed() interleaves the two
        # series' chronologies imperfectly. Accepted approximation: the
        # series carries no exit timestamps to interleave on, and the
        # max-DD is only ONE light input to the allocator's max_dd
        # penalty — a mildly-mis-ordered drawdown never inverts a cut
        # decision (and B2 is cut-only, review [29]).
        pnls = list(pnls_by_sid.get(sid, []) or [])
        # P.97 post-ship audit (review round 2) — scale EACH pnl to the
        # equity it was sized against BEFORE the drawdown walk. The
        # conviction gate stamps only "primary" (≥ PRIMARY_TRUST_N real
        # fills → the whole series is account-sized) or "combined"
        # (list(primary) + list(baseline), primary FIRST; `n_primary` says
        # how many). A "combined" series with no split info is treated as
        # book-sized — the honest default: it is dominated by $10k-book
        # fills, and a smaller scale means a LARGER drawdown fraction, i.e.
        # more penalty, never less. (The old `src == "baseline"` branch was
        # unreachable — the gate never stamps that source — so a shadow-
        # book-only 30% drawdown read as 3% of the account and the
        # allocator's max-DD penalty never fired.)
        meta = snap.get(sid) or {}
        src = str(meta.get("source") or "")
        n_prim = meta.get("n_primary")
        acct = account_scale if account_scale > 0.0 else _BOOK_EQUITY
        if src == "primary":
            scaled = [p / acct for p in pnls]
        elif isinstance(n_prim, int) and not isinstance(n_prim, bool) and 0 < n_prim < len(pnls):
            scaled = [p / acct for p in pnls[:n_prim]] + [
                p / _BOOK_EQUITY for p in pnls[n_prim:]
            ]
        else:
            scaled = [p / _BOOK_EQUITY for p in pnls]
        chron_scaled = list(reversed(scaled))
        metrics.append(StrategyMetrics(
            strategy_id=sid,
            n_trades=len(pnls),
            sharpe=rolling_sharpe(pnls),
            profit_factor=profit_factor(pnls),
            max_drawdown_pct=max_drawdown_pct(chron_scaled, starting_equity=1.0),
            last_30d_pnl=sum(pnls),
        ))
    if not metrics:
        return {"status": "skipped", "reason": "no_scored_strategies"}

    allocations = allocator.recompute(metrics)
    n_by_sid = {m.strategy_id: m.n_trades for m in metrics}
    min_n = int(allocator.config.min_trades_per_strategy)

    # Our OWN previously-applied cuts (persisted last pass) — the only way
    # to tell "this sleeve is below design because WE cut it" (safe to
    # re-derive from design) from "another controller cut it" (respect).
    own_prev: dict[str, float] = {}
    # P.98 review 3 — a FAILED read of the prior map is not an empty map. The
    # whole map is rewritten at the end of the pass, so persisting after a
    # failed read would erase every carried cut (PAIRS' cut, excluded in LIVE,
    # would be gone after the next LIVE -> PAPER switch — the silent up-size
    # the carry exists to prevent). With the read failed, the pass still
    # applies (our own cuts read as foreign and are respected, never raised)
    # but the persisted map is left exactly as it was.
    own_prev_read_ok = True
    if es_repo is not None:
        try:
            prev = await es_repo.get(_APPLIED_KEY)
            if isinstance(prev, dict) and isinstance(prev.get("targets"), dict):
                for k, v in prev["targets"].items():
                    # P.101 review 11 — a saved target that is not a
                    # usable sleeve reads as 0, the value the relaunch
                    # rewire applies for it, so this pass recognises that
                    # 0 as its own cut and re-derives it. float() let NaN
                    # and negatives through and skipped text.
                    try:
                        f = float("nan") if isinstance(v, bool) else float(v)
                    except (TypeError, ValueError, OverflowError):
                        f = float("nan")
                    own_prev[str(k)] = f if math.isfinite(f) and f >= 0.0 else 0.0
        except Exception:
            own_prev = {}
            own_prev_read_ok = False
            log.warning("sleeve_realloc.prior_map_read_err", exc_info=True)

    # P.101 review 5 — a listed correlation cut caps what this pass may
    # write (both the locked and the re-derived branch raised a cut strategy
    # above its cut until the next lifecycle run or relaunch). An
    # unreadable cut store raises nothing at all this pass.
    cut_caps: dict[str, float] | None = (
        await read_cut_caps(es_repo, orch.slots) if es_repo is not None else {}
    )

    # ── relative-to-equal-share normalisation (post-ship audit) ──
    unlocked_eligible = [
        sid for sid, a in allocations.items()
        if not a.locked
        and sid in orch.slots
        and sid not in excluded  # [C8] only strategies that can trade
        and n_by_sid.get(sid, 0) >= min_n
    ]
    equal_share = 0.0
    if unlocked_eligible:
        tot = sum(float(allocations[sid].sleeve_pct) for sid in unlocked_eligible)
        equal_share = tot / len(unlocked_eligible) if tot > 0 else 0.0

    # ── plan the applies FIRST (fail-safe), then mutate ──
    planned: list[
        tuple[Any, str, float, float, float, str, bool, float | None, bool, bool]
    ] = []
    skipped: list[dict[str, Any]] = [
        {
            "strategy_id": sid,
            "reason": (
                f"structural_disable({why}) — cannot trade the primary book;"
                " excluded from allocation, sleeve untouched"
            ),
        }
        for sid, why in excluded.items()
    ]
    for sid, alloc in allocations.items():
        slot = orch.slots.get(sid)
        if slot is None or sid in excluded:
            # [C8] an operator lock on an excluded slot still comes back as a
            # locked allocation; the lock endpoint already wrote it through,
            # and this loop never writes a slot that cannot trade the primary
            # book. A permanent DECLARATION (baseline_only /
            # requires_options_routing) drops any prior own cut: it is only
            # lifted by re-registration (fresh instance), which must not
            # inherit a cut derived while the slot could not trade. An
            # exclusion by the LIVE long-only POSTURE keeps its prior own cut
            # (carried after this loop).
            continue
        if not alloc.locked and n_by_sid.get(sid, 0) < min_n:
            skipped.append({
                "strategy_id": sid,
                "reason": (
                    f"insufficient_history(n={n_by_sid.get(sid, 0)}"
                    f"<{min_n}) — sleeve untouched"
                ),
            })
            continue
        base = _design_sleeve(slot.strategy)
        if base <= 0.0:
            continue
        before = float(
            getattr(slot.strategy, "sleeve_pct", base) or 0.0
        )
        # P.97 review [29] — structural conservatism, both directions:
        # never above the DESIGN sleeve, AND never above the CURRENT
        # instance sleeve (which another risk control — DrawdownThrottle,
        # LifecycleManager — may have deliberately cut below design). An
        # OPERATOR LOCK is the one exception: its recorded value IS the
        # intended sleeve, so a locked strategy is set to the lock (still
        # clamped to design), letting the operator restore capital the
        # automatic loop otherwise would not.
        derived = True  # the target below is the loop's OWN derivation
        if alloc.locked:
            target = round(min(base, float(alloc.sleeve_pct)), 6)
            mult: float | None = None
        else:
            mult = 1.0
            if equal_share > 0.0:
                mult = max(0.0, min(1.0, float(alloc.sleeve_pct) / equal_share))
            if mult >= _RELATIVE_DEADBAND:
                mult = 1.0  # within the dead-band of the roster average
            # Round ONCE, here, so the value written to the slot is
            # byte-identical to the value persisted as ours — the ownership
            # test below compares the two. (Review round 2: an UNROUNDED
            # slot vs a 6-dp persisted target never matched, so the loop's
            # own cuts read as foreign and were never restored in-process —
            # the p49.6 ratchet in a new coat.)
            target = round(base * mult, 6)
            # Respect a cut made by someone else: only OUR prior cut may be
            # re-derived upward. `before` equals our persisted target when
            # we were the last writer (tolerance = half a 6-dp unit).
            mine = sid in own_prev and abs(before - own_prev[sid]) <= _OWN_TOL
            if before < target and not mine:
                target = before
                derived = False  # respected, not derived — never claim it
        keep_own = False
        if cut_caps is None:
            if target > before + 1e-9:
                # P.101 review 6 — only the raise is deferred. A cut this
                # loop made itself stays its own: dropping it from the map
                # left the strategy at the cut for good once the store read
                # again (the p49.6 ratchet, from one failed read).
                keep_own = (
                    not alloc.locked
                    and sid in own_prev
                    and abs(before - own_prev[sid]) <= _OWN_TOL
                )
                target = before
                derived = False
        elif sid in cut_caps and target > cut_caps[sid] + 1e-9:
            target = round(max(0.0, cut_caps[sid]), 6)
            derived = False  # the lifecycle's cut, not this loop's
        planned.append(
            (slot, sid, base, before, target, alloc.reason, alloc.locked, mult,
             derived, keep_own)
        )

    applied: list[dict[str, Any]] = []
    persist_targets: dict[str, float] = {}
    for slot, sid, base, before, target, reason, locked, mult, derived, keep_own in planned:
        slot.strategy.sleeve_pct = target
        if locked:
            # Review round 2 — a lock freezes the sleeve, but the loop's OWN
            # prior cut must survive the lock: unlock restores the pre-lock
            # value (= that cut), and the loop must still recognise it as
            # its own afterwards or it becomes a permanent "foreign" cut.
            if sid in own_prev:
                persist_targets[sid] = own_prev[sid]
        elif derived and target < base - 1e-9:
            # Only targets the loop DERIVED are persisted as its own. A
            # respected foreign cut (DrawdownThrottle / LifecycleManager)
            # must never be laundered into "ours" — it would be raised to
            # design on the very next pass.
            persist_targets[sid] = target
        elif keep_own:
            persist_targets[sid] = own_prev[sid]
        if abs(target - before) > 1e-9:
            applied.append({
                "strategy_id": sid,
                "before_pct": round(before, 6),
                "after_pct": round(target, 6),
                "design_pct": round(base, 6),
                "relative_mult": (round(mult, 4) if mult is not None else None),
                "reason": reason,
                "operator_locked": locked,
            })

    # P.98 review round 3 — a slot excluded only by the LIVE long-only
    # POSTURE (REQUIRES_SHORTING_LIVE_LONG_ONLY, e.g. PAIRS in LIVE) keeps the
    # loop's prior own cut in the persisted map. That cut was derived while
    # the strategy could trade the primary book; because the whole map is
    # rewritten each pass, dropping it would reset the sleeve to design for up
    # to a week after a LIVE -> PAPER switch (a silent up-size). The slot is
    # still never written. A permanent DECLARATION (baseline_only /
    # requires_options_routing) still drops the cut — see the excluded branch.
    for sid, why in excluded.items():
        if why == REQUIRES_SHORTING_LIVE_LONG_ONLY and sid in own_prev:
            persist_targets[sid] = own_prev[sid]

    # P.97 post-ship audit — persist the applied cuts so a relaunch /
    # soft_restart re-applies them (see `_rewire_sleeve_locks`). The
    # whole map is rewritten each pass, so a strategy no longer cut drops
    # out automatically.
    if es_repo is not None and own_prev_read_ok:
        try:
            await es_repo.set(_APPLIED_KEY, {
                "targets": persist_targets,
                "ts": datetime.now(UTC).isoformat(),
            })
        except Exception:
            log.warning("sleeve_realloc.persist_err", exc_info=True)
    elif es_repo is not None:
        log.warning(
            "sleeve_realloc.persist_skipped",
            reason="prior_map_read_failed",
        )

    audit = getattr(state, "audit_logger", None)
    if audit is not None and applied:
        try:
            await audit.record(
                action="SLEEVE_REALLOCATED",
                user="system",
                payload={
                    "applied": applied,
                    "skipped": skipped,
                    "n_evaluated": len(metrics),
                    "min_trades_per_strategy": min_n,
                    "equal_share": round(equal_share, 6),
                    "account_scale": round(account_scale, 2),
                },
            )
        except Exception:
            # P.46.B.2 — audit failure never blocks the reallocation.
            log.exception("sleeve_realloc.audit_emit_failed")

    log.info(
        "sleeve_realloc.cycle",
        n_evaluated=len(metrics),
        n_applied=len(applied),
        n_skipped=len(skipped),
        changes={
            c["strategy_id"]: (c["before_pct"], c["after_pct"])
            for c in applied
        },
    )
    return {
        "status": "ok",
        "applied": applied,
        "skipped": skipped,
        "n_evaluated": len(metrics),
        "equal_share": equal_share,
    }
