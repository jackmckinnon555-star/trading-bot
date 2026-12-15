"""Lifecycle manager — Tier 3 of the four-tier learning architecture (P.26).

Tier 3 runs once per week. For each enabled strategy, it pulls the
`EdgeDecayMonitor` decision and applies one of three actions:

  * `OK` / `WATCH` — no change (informational only).
  * `DECAY_FLAG` — halve the strategy's sleeve % so capital flows
    toward healthier strategies.
  * `AUTO_DISABLE` — call `orchestrator.disable(strategy_id)` and
    audit the decision.

Per `learning_bounds.TIER_3` Tier 3 can:
  - disable a strategy (yes)
  - cut sleeve up to 50% per cycle (yes)
  - re-enable a previously disabled strategy (NO — operator manual)
  - promote to LIVE (NO — operator manual)
  - touch strategy params (NO — that's Tier 2)

Like `param_tuner`, the module is structured so each step is testable
independently:

  * `evaluate_strategy(decay_decision, current_sleeve)` → `LifecycleAction`
  * `apply_action(action, orchestrator, audit_logger)` → bool
  * `LifecycleManager.run_once()` ties it together with input fetching.
"""
from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

import structlog

from app.modules.strategies.edge_decay_monitor import (
    EdgeDecayDecision,
    EdgeDecayInputs,
    EdgeDecayMonitor,
)
from app.modules.strategies.correlation_cuts import (
    CUTS_KEY,
    LEVELS_KEY,
    effective_level,
    make_record,
    parse_record,
    read_cut_records,
)
from app.modules.strategies.learning_bounds import (
    TIER_3,
    assert_tier_can_write,
)

log = structlog.get_logger("strategies.lifecycle_manager")


ActionKind = Literal["NO_OP", "CUT_SLEEVE", "AUTO_DISABLE"]


@dataclass(slots=True, frozen=True)
class LifecycleAction:
    """A Tier-3 action to apply to one strategy.

    `sleeve_change_pct` is signed (negative = cut). For NO_OP it's 0.
    For AUTO_DISABLE the strategy is dropped wholesale; sleeve change
    isn't relevant.
    """

    strategy_id: str
    kind: ActionKind
    sleeve_from: float | None = None  # current sleeve %
    sleeve_to: float | None = None
    sleeve_change_pct: float = 0.0
    reason: str = ""
    decay_level: str = "OK"


@dataclass(slots=True, frozen=True)
class LifecycleSummary:
    """Returned from `run_once()` for telemetry + tests."""

    actions: list[LifecycleAction]
    skipped: list[str]
    n_strategies: int
    # P.27.C — correlation-aware sleeve cuts applied this cycle. Each
    # entry is a strategy whose sleeve was halved because it shared
    # ρ > 0.85 with a higher-Sharpe partner.
    correlation_cuts: list[CorrelationCut] = field(default_factory=list)


def evaluate_strategy(
    decay: EdgeDecayDecision,
    *,
    strategy_id: str,
    current_sleeve_pct: float,
) -> LifecycleAction:
    """Pure mapping: decay level → Tier-3 action. No side effects."""
    if decay.level == "AUTO_DISABLE":
        return LifecycleAction(
            strategy_id=strategy_id,
            kind="AUTO_DISABLE",
            reason="; ".join(decay.reasons) or "edge decay sustained",
            decay_level=decay.level,
        )
    if decay.level == "DECAY_FLAG":
        new_sleeve = max(0.0, current_sleeve_pct * 0.50)  # halve
        return LifecycleAction(
            strategy_id=strategy_id,
            kind="CUT_SLEEVE",
            sleeve_from=current_sleeve_pct,
            sleeve_to=new_sleeve,
            sleeve_change_pct=-0.50,
            reason="; ".join(decay.reasons) or "edge decayed",
            decay_level=decay.level,
        )
    return LifecycleAction(
        strategy_id=strategy_id,
        kind="NO_OP",
        reason=decay.reasons[0] if decay.reasons else "ok",
        decay_level=decay.level,
    )


async def apply_action(
    action: LifecycleAction,
    *,
    orchestrator,
    audit_logger=None,
    sleeve_setter=None,
) -> bool:
    """Apply one Tier-3 action.

    `sleeve_setter` is an optional async callable
    `(strategy_id, sleeve_pct) -> None` so tests can inject a fake.
    Production wires it to `sleeve_allocator.set_sleeve(...)` if
    available; otherwise persists to engine_state.
    """
    if action.kind == "NO_OP":
        return False  # nothing to apply

    if action.kind == "AUTO_DISABLE":
        try:
            assert_tier_can_write(TIER_3, is_disable=True)
        except ValueError as e:
            log.error("lifecycle.bounds_violation", err=str(e))
            return False
        if orchestrator is None:
            return False
        try:
            orchestrator.disable(
                action.strategy_id,
                reason=f"tier3_auto_disable: {action.reason}",
            )
        except Exception as e:
            log.error(
                "lifecycle.disable_err",
                strategy=action.strategy_id,
                err=str(e),
            )
            return False
        if audit_logger is not None:
            try:
                await audit_logger.record(
                    action="STRATEGY_AUTO_DISABLED",
                    user="lifecycle_manager",
                    payload={
                        "strategy_id": action.strategy_id,
                        "reason": action.reason,
                        "decay_level": action.decay_level,
                    },
                )
            except Exception as e:
                log.warning("lifecycle.audit_err", err=str(e))
        log.info(
            "lifecycle.auto_disabled",
            strategy=action.strategy_id,
            reason=action.reason,
        )
        return True

    if action.kind == "CUT_SLEEVE":
        try:
            assert_tier_can_write(
                TIER_3, sleeve_change_pct=action.sleeve_change_pct
            )
        except ValueError as e:
            log.error("lifecycle.bounds_violation", err=str(e))
            return False
        if sleeve_setter is None:
            log.warning("lifecycle.no_sleeve_setter")
            return False
        try:
            await sleeve_setter(action.strategy_id, action.sleeve_to or 0.0)
        except Exception as e:
            log.error(
                "lifecycle.sleeve_set_err",
                strategy=action.strategy_id,
                err=str(e),
            )
            return False
        if audit_logger is not None:
            try:
                await audit_logger.record(
                    action="PARAM_TUNED_TIER3",
                    user="lifecycle_manager",
                    payload={
                        "strategy_id": action.strategy_id,
                        "param": "sleeve_pct",
                        "from_value": action.sleeve_from,
                        "to_value": action.sleeve_to,
                        "reason": action.reason,
                        "decay_level": action.decay_level,
                    },
                )
            except Exception as e:
                log.warning("lifecycle.audit_err", err=str(e))
        log.info(
            "lifecycle.sleeve_cut",
            strategy=action.strategy_id,
            from_=action.sleeve_from,
            to=action.sleeve_to,
            reason=action.reason,
        )
        return True

    return False


_CORRELATION_THRESHOLD = 0.85
_CORRELATION_CUT_FACTOR = 0.50  # halve the lower-Sharpe sleeve
# P.101 B2 — correlation is measured on daily P&L over SHARED trading days
# within this window; a pair needs this many shared days to count.
_CORRELATION_WINDOW_DAYS = 120
_CORRELATION_MIN_DAYS = 10


@dataclass(slots=True, frozen=True)
class CorrelationCut:
    """One pairwise sleeve cut due to high correlation (P.27.C)."""

    strategy_id: str        # the loser (sleeve gets halved)
    paired_with: str        # the higher-Sharpe partner
    rho: float
    sleeve_from: float
    sleeve_to: float
    reason: str = ""


class LifecycleManager:
    """Periodic Tier-3 evaluator. Lifespan instantiates and awaits
    `run_once()` weekly."""

    def __init__(
        self,
        *,
        orchestrator,
        trades_repo=None,
        track_record_repo=None,
        engine_state_repo=None,
        audit_logger=None,
        sleeve_setter=None,
        decay_monitor: EdgeDecayMonitor | None = None,
        correlation_threshold: float = _CORRELATION_THRESHOLD,
    ):
        self.orchestrator = orchestrator
        # Trades repo only needed for correlation-aware cuts (P.27.C).
        self.trades_repo = trades_repo
        self.track_record_repo = track_record_repo
        self.engine_state_repo = engine_state_repo
        self.audit_logger = audit_logger
        self.sleeve_setter = sleeve_setter
        self.decay_monitor = decay_monitor or EdgeDecayMonitor()
        self.correlation_threshold = correlation_threshold

    async def _build_decay_inputs(
        self, strategy_id: str
    ) -> EdgeDecayInputs | None:
        """Pull the latest track-record snapshot from the DB and
        translate into `EdgeDecayInputs`. Returns None when no track
        record exists yet (tests pass a stub track_record_repo)."""
        if self.track_record_repo is None:
            return None
        try:
            latest = await self.track_record_repo.latest(strategy_id)
        except Exception:
            return None
        if latest is None:
            return None
        first_flag = None
        if self.engine_state_repo is not None:
            try:
                v = await self.engine_state_repo.get(
                    f"decay_first_flag_{strategy_id}"
                )
                if isinstance(v, str):
                    first_flag = datetime.fromisoformat(v)
                    if first_flag.tzinfo is None:
                        first_flag = first_flag.replace(tzinfo=UTC)
            except Exception:
                pass
        return EdgeDecayInputs(
            strategy_id=strategy_id,
            realized_sharpe_30=getattr(latest, "realized_sharpe_30", None),
            realized_sharpe_100=getattr(latest, "realized_sharpe_100", None),
            backtest_sharpe=getattr(latest, "backtest_sharpe", None),
            first_decay_flag_at=first_flag,
            n_trades_30d=getattr(latest, "n_trades_30d", 0) or 0,
        )

    async def run_once(
        self,
        *,
        decay_inputs: Iterable[EdgeDecayInputs] | None = None,
        sleeves: dict[str, float] | None = None,
    ) -> LifecycleSummary:
        """One Tier-3 evaluation cycle.

        Tests pass `decay_inputs` + `sleeves` directly. Production
        leaves both None and the manager fetches them from the
        orchestrator + track_record_repo + engine_state_repo.
        """
        actions: list[LifecycleAction] = []
        skipped: list[str] = []

        # Resolve inputs.
        if decay_inputs is None:
            decay_inputs = []
            if self.orchestrator is not None and hasattr(self.orchestrator, "slots"):
                for sid in self.orchestrator.slots:
                    inp = await self._build_decay_inputs(sid)
                    if inp is not None:
                        decay_inputs.append(inp)
                    else:
                        skipped.append(f"{sid}:no_track_record")
        decay_inputs = list(decay_inputs)
        if sleeves is None:
            sleeves = {}
            if self.orchestrator is not None and hasattr(self.orchestrator, "slots"):
                for sid, slot in self.orchestrator.slots.items():
                    # p41.9.4 — sleeve lives on slot.strategy, not the slot.
                    sleeves[sid] = float(
                        getattr(slot.strategy, "sleeve_pct", 0.0)
                    )

        for inp in decay_inputs:
            decision = self.decay_monitor.evaluate(inp)
            current_sleeve = float(sleeves.get(inp.strategy_id, 0.0))
            action = evaluate_strategy(
                decision,
                strategy_id=inp.strategy_id,
                current_sleeve_pct=current_sleeve,
            )
            if action.kind == "NO_OP":
                skipped.append(f"{inp.strategy_id}:{decision.level.lower()}")
                continue
            ok = await apply_action(
                action,
                orchestrator=self.orchestrator,
                audit_logger=self.audit_logger,
                sleeve_setter=self.sleeve_setter,
            )
            if ok:
                actions.append(action)
            else:
                skipped.append(f"{inp.strategy_id}:apply_failed")

        # P.27.C — correlation-aware sleeve cuts. Run AFTER the
        # decay-driven actions so any auto-disabled strategies are
        # already excluded from the correlation graph.
        correlation_cuts = await self._correlation_aware_cuts(
            sleeves=sleeves, decay_inputs=decay_inputs
        )

        return LifecycleSummary(
            actions=actions,
            skipped=skipped,
            n_strategies=len(decay_inputs),
            correlation_cuts=correlation_cuts,
        )

    # ───────────────────── correlation-aware cuts (P.27.C) ─────────

    async def _correlation_aware_cuts(
        self,
        *,
        sleeves: dict[str, float],
        decay_inputs: list[Any],
    ) -> list[CorrelationCut]:
        """Pull pairwise correlation across enabled strategies.
        For pairs with ρ > threshold, halve the lower-Sharpe one's
        sleeve (idempotent — already-halved cuts don't re-fire).
        """
        cuts: list[CorrelationCut] = []
        # P.101 review 5 — the listed cuts are read before anything can
        # return early, so a run that cannot evaluate correlation still
        # brings a raised cut back down (nothing is lifted on such a run).
        prior_cuts, prior_raw, prior_records = await self._read_prior_cuts()
        if self.trades_repo is None:
            await self._audit_correlation_skipped("no_trades_repo")
            await self._reapply_cuts(prior_cuts, prior_records, sleeves)
            return cuts
        # P.101 B2 — build per-strategy DAILY realized P&L from THIS mode's
        # own book, and correlate each pair over the days both actually
        # traded. The old series paired trades by list position across every
        # mode (RECONCILED rows and other modes included), so a "ρ" that
        # measured nothing about co-movement could halve a sleeve.
        from datetime import UTC, datetime, timedelta

        from app.modules.analytics.stats import (
            aligned_pair_correlations,
            daily_pnl_by_et_exit_date,
        )

        mode = str(
            getattr(getattr(self.orchestrator, "executor", None), "mode", "") or ""
        ).upper()
        try:
            own_since = getattr(self.trades_repo, "own_closed_trades_since", None)
            if mode and own_since is not None:
                recent = await own_since(
                    source=mode,
                    since=(datetime.now(UTC) - timedelta(days=_CORRELATION_WINDOW_DAYS)).replace(tzinfo=None),
                )
            else:
                recent = await self.trades_repo.list_recent(limit=2000)
                if mode:
                    recent = [
                        t for t in recent
                        if str(getattr(t, "source", "") or "").upper() == mode
                    ]
        except Exception as e:
            log.warning("lifecycle.correlation_recent_err", err=str(e))
            await self._audit_correlation_skipped(
                "trade_read_error", error=type(e).__name__
            )
            await self._reapply_cuts(prior_cuts, prior_records, sleeves)
            return cuts
        series = daily_pnl_by_et_exit_date(recent, strategy_of=self._strategy_id_of)

        if len(series) < 2:
            await self._audit_correlation_skipped(
                "fewer_than_two_strategies_with_trades", n_strategies=len(series)
            )
            await self._reapply_cuts(prior_cuts, prior_records, sleeves)
            return cuts

        # Build Sharpe ranking from decay_inputs (which carries 30-day
        # realized Sharpe from track records). Strategies missing
        # sharpe info default to 0.
        sharpe_by_sid: dict[str, float] = {}
        for inp in decay_inputs:
            v = getattr(inp, "realized_sharpe_30", None)
            sharpe_by_sid[inp.strategy_id] = float(v) if v is not None else 0.0

        try:
            matrix = aligned_pair_correlations(series, min_days=_CORRELATION_MIN_DAYS)
        except Exception as e:
            log.warning("lifecycle.correlation_matrix_err", err=str(e))
            await self._audit_correlation_skipped(
                "matrix_error", error=type(e).__name__
            )
            await self._reapply_cuts(prior_cuts, prior_records, sleeves)
            return cuts
        if self.audit_logger is not None:
            pairs_out = []
            for a, inner in matrix.items():
                for b, cell in inner.items():
                    if a < b:
                        pairs_out.append({
                            "a": a, "b": b,
                            "rho": round(float(cell.get("rho", 0.0)), 4),
                            "n_days": int(cell.get("n_days", 0)),
                        })
            try:
                await self.audit_logger.record(
                    action="LIFECYCLE_CORRELATION_EVALUATED",
                    user="lifecycle_manager",
                    payload={
                        "basis": "daily realized P&L by ET exit date, shared days only",
                        "mode": mode or None,
                        "window_days": _CORRELATION_WINDOW_DAYS,
                        "min_days": _CORRELATION_MIN_DAYS,
                        "threshold": self.correlation_threshold,
                        "pairs": pairs_out,
                    },
                )
            except Exception as e:
                log.warning("lifecycle.correlation_eval_audit_err", err=str(e))

        # Track which strategies already had their sleeve halved this
        # cycle so we don't double-cut a strategy that's correlated
        # with multiple partners.
        cut_already: set[str] = set()
        # (The persisted "already cut" set and each cut's level were read
        # at the top.)
        new_levels: dict[str, dict[str, Any]] = {}
        # P.101 review 5 — a cut made while a drawdown-throttle tier is
        # active halves the throttled sleeve now, but its LEVEL comes from
        # the un-throttled sleeve, and the throttle's recovery snapshot is
        # rewritten to that level. Recording the throttled value pinned the
        # strategy at throttle x 0.5 for good, and the recovery raised it
        # back above the cut in the meantime.
        throttle_snap = await self._active_throttle_snapshot()
        operator_locks = await self._operator_locks()

        for sid_a, inner in matrix.items():
            for sid_b, cell in inner.items():
                if sid_a >= sid_b:
                    continue  # avoid double-processing pairs
                rho = float(cell.get("rho", 0.0)) if isinstance(cell, dict) else 0.0
                # Only POSITIVE correlation triggers a cut. Anti-
                # correlated strategies are desirable for
                # diversification — they hedge each other.
                if rho < self.correlation_threshold:
                    continue
                # Pick the lower-Sharpe one as the loser.
                loser, winner = (
                    (sid_a, sid_b)
                    if sharpe_by_sid.get(sid_a, 0.0)
                    <= sharpe_by_sid.get(sid_b, 0.0)
                    else (sid_b, sid_a)
                )
                if loser in cut_already:
                    continue
                if loser in prior_cuts:
                    # Already cut in a prior cycle; re-applied after the
                    # loop if the running sleeve is above its cut level.
                    continue
                # The live sleeve, not the snapshot taken before this run's
                # awaits: a throttle cut made meanwhile must not be undone.
                current_sleeve = self._live_sleeve(loser, sleeves)
                if current_sleeve <= 0:
                    continue
                new_sleeve = max(0.0, current_sleeve * _CORRELATION_CUT_FACTOR)
                # Defence-in-depth — Tier-3 sleeve change ≤ 50%.
                try:
                    assert_tier_can_write(
                        TIER_3,
                        sleeve_change_pct=-(_CORRELATION_CUT_FACTOR),
                    )
                except ValueError as e:
                    log.error("lifecycle.bounds_violation", err=str(e))
                    continue

                cut = CorrelationCut(
                    strategy_id=loser,
                    paired_with=winner,
                    rho=rho,
                    sleeve_from=current_sleeve,
                    sleeve_to=new_sleeve,
                    reason=(
                        f"ρ={rho:.2f} ≥ {self.correlation_threshold} "
                        f"with {winner}; lower-Sharpe — halving"
                    ),
                )
                # Apply.
                if self.sleeve_setter is not None:
                    try:
                        await self.sleeve_setter(loser, new_sleeve)
                    except Exception as e:
                        log.error(
                            "lifecycle.correlation_sleeve_err",
                            strategy=loser,
                            err=str(e),
                        )
                        continue
                # Audit row.
                if self.audit_logger is not None:
                    try:
                        await self.audit_logger.record(
                            action="SLEEVE_CUT_CORRELATION",
                            user="lifecycle_manager",
                            payload={
                                "strategy_id": loser,
                                "paired_with": winner,
                                "rho": rho,
                                "sleeve_from": current_sleeve,
                                "sleeve_to": new_sleeve,
                                "reason": cut.reason,
                            },
                        )
                    except Exception as e:
                        log.warning("lifecycle.correlation_audit_err", err=str(e))
                cut_already.add(loser)
                level = new_sleeve
                if throttle_snap is not None and loser in throttle_snap:
                    # P.101 review 6 — from what the throttle's recovery will
                    # actually restore: its snapshot, held down by any lock
                    # the operator placed meanwhile. A level from the
                    # snapshot alone sat above the lock the cut halved, and
                    # recovery put the strategy back at the lock.
                    restore_to = float(throttle_snap[loser])
                    lock = operator_locks.get(loser)
                    if lock is not None:
                        restore_to = min(restore_to, float(lock))
                    level = max(0.0, restore_to * _CORRELATION_CUT_FACTOR)
                # Cuts are global (one key, applied in every mode), so any
                # active recovery snapshot, another mode's included, must not
                # restore above the cut: the same rule as a prior cut.
                await self._cap_throttle_snapshot(loser, level)
                new_levels[loser] = make_record(
                    level,
                    design=self._design_sleeve(loser),
                    on_lock=operator_locks.get(loser),
                )
                cuts.append(cut)

        # P.28.A4 — auto-clear strategies whose correlation has dropped
        # below threshold. Without this, a strategy added to the set
        # stays at half-sleeve indefinitely even after correlations
        # break down. Cleared strategies emit a `SLEEVE_RESTORED` audit
        # row but the sleeve restore itself is left to the operator
        # (or a future Tier-3 recovery action) — Tier-3 doesn't
        # auto-grow sleeves without explicit signal.
        cleared: set[str] = set()
        if prior_cuts:
            for sid in prior_cuts:
                # Check the strategy's max ρ against any other strategy
                # in the current correlation matrix. If max ρ < threshold,
                # the cut is no longer justified.
                paired = matrix.get(sid, {})
                # P.101 B2 — no pair with enough SHARED days is not evidence
                # the correlation broke down; it is no evidence at all. Keep
                # the cut (the smaller sleeve is the safe side) and say so.
                if not paired:
                    if self.audit_logger is not None:
                        try:
                            await self.audit_logger.record(
                                action="LIFECYCLE_CORRELATION_CUT_KEPT",
                                user="lifecycle_manager",
                                payload={
                                    "strategy_id": sid,
                                    "reason": "correlation_cut_kept_insufficient_overlap",
                                    "min_days": _CORRELATION_MIN_DAYS,
                                },
                            )
                        except Exception as e:
                            log.warning("lifecycle.correlation_keep_audit_err", err=str(e))
                    continue
                max_rho = 0.0
                for other_sid, cell in paired.items():
                    if other_sid == sid:
                        continue
                    rho = (
                        float(cell.get("rho", 0.0))
                        if isinstance(cell, dict) else 0.0
                    )
                    if rho > max_rho:
                        max_rho = rho
                if max_rho < self.correlation_threshold:
                    cleared.add(sid)
                    if self.audit_logger is not None:
                        try:
                            await self.audit_logger.record(
                                action="SLEEVE_RESTORED",
                                user="lifecycle_manager",
                                payload={
                                    "strategy_id": sid,
                                    "reason": "correlation_dropped_below_threshold",
                                    "max_rho_observed": float(max_rho),
                                    "threshold": self.correlation_threshold,
                                },
                            )
                        except Exception as e:
                            log.warning(
                                "lifecycle.correlation_restore_audit_err",
                                err=str(e),
                            )

        # Persist the (merged - cleared) set. Newly-cut + still-cut
        # remains; cleared strategies drop out.
        # A cut lives only on the running strategy object, so a relaunch or
        # mode switch can undo it. Every listed cut that was not lifted is
        # brought back to its level here (boot and soft_restart do the same).
        await self._reapply_cuts(
            prior_cuts - cleared - cut_already, prior_records, sleeves
        )

        if self.engine_state_repo is not None and (
            cut_already or prior_cuts or cleared
        ):
            merged = (cut_already | prior_cuts) - cleared
            levels: dict[str, Any] = {
                sid: prior_raw[sid] for sid in merged if sid in prior_raw
            }
            levels.update(new_levels)
            # P.101 review 5 — levels first: a level for an unlisted id is
            # ignored by every reader, while a listed cut without its level
            # falls back to half the design sleeve (losing a cut that sat on
            # a lock). Failures are logged, not swallowed.
            if levels or prior_raw:
                try:
                    await self.engine_state_repo.set(LEVELS_KEY, levels)
                except Exception as e:
                    log.error("lifecycle.correlation_levels_persist_err", err=str(e))
            try:
                await self.engine_state_repo.set(CUTS_KEY, sorted(merged))
            except Exception as e:
                log.error("lifecycle.correlation_cuts_persist_err", err=str(e))

        return cuts

    def _correlation_mode(self) -> str | None:
        mode = str(
            getattr(getattr(self.orchestrator, "executor", None), "mode", "") or ""
        ).upper()
        return mode or None

    async def _audit_correlation_skipped(self, skipped_reason: str, **extra: Any) -> None:
        """A run that could not evaluate correlation says why, so "evaluated,
        nothing to do" is never confused with "never evaluated"."""
        if self.audit_logger is None:
            return
        try:
            await self.audit_logger.record(
                action="LIFECYCLE_CORRELATION_EVALUATED",
                user="lifecycle_manager",
                payload={
                    "basis": "daily realized P&L by ET exit date, shared days only",
                    "mode": self._correlation_mode(),
                    "window_days": _CORRELATION_WINDOW_DAYS,
                    "min_days": _CORRELATION_MIN_DAYS,
                    "threshold": self.correlation_threshold,
                    "pairs": [],
                    "skipped_reason": skipped_reason,
                    **extra,
                },
            )
        except Exception as e:
            log.warning("lifecycle.correlation_eval_audit_err", err=str(e))

    def _design_sleeve(self, sid: str) -> float | None:
        slots = getattr(self.orchestrator, "slots", None)
        slot = slots.get(sid) if hasattr(slots, "get") else None
        strat = getattr(slot, "strategy", None)
        if strat is None:
            return None
        try:
            design = float(getattr(type(strat), "sleeve_pct", 0.0) or 0.0)
        except (TypeError, ValueError):
            return None
        return design if design > 0 else None

    def _live_sleeve(self, sid: str, sleeves: dict[str, float]) -> float:
        slots = getattr(self.orchestrator, "slots", None)
        slot = slots.get(sid) if hasattr(slots, "get") else None
        strat = getattr(slot, "strategy", None)
        if strat is not None:
            try:
                return float(getattr(strat, "sleeve_pct", 0.0) or 0.0)
            except (TypeError, ValueError):
                pass
        return float(sleeves.get(sid, 0.0))

    async def _read_prior_cuts(
        self,
    ) -> tuple[set[str], dict[str, Any], dict[str, dict[str, Any]]]:
        """(listed ids, raw stored levels, parsed levels). An unreadable
        store reads as no cuts, as before."""
        repo = self.engine_state_repo
        if repo is None:
            return (set(), {}, {})
        got = await read_cut_records(repo)
        if got is None:
            return (set(), {}, {})
        listed, records = got
        # P.101 review 6 — never less than the parsed records cover. If the
        # second read fails, re-save the parsed records (same level, design
        # and lock); an empty map dropped every carried cut to half design.
        raw: dict[str, Any] = {sid: dict(rec) for sid, rec in records.items()}
        try:
            stored = await repo.get(LEVELS_KEY)
            if isinstance(stored, dict):
                for k, v in stored.items():
                    if str(k) in records and parse_record(v) is not None:
                        raw[str(k)] = v
        except Exception:  # noqa: BLE001
            pass
        return (set(listed), raw, records)

    async def _reapply_cuts(
        self,
        sids: set[str],
        records: dict[str, dict[str, Any]],
        sleeves: dict[str, float],
    ) -> None:
        for sid in sorted(sids):
            await self._reapply_prior_cut(
                sid, record=records.get(sid), sleeves=sleeves
            )

    async def _active_throttle_snapshot(self) -> dict[str, float] | None:
        """This mode's drawdown-throttle recovery snapshot while a tier is
        active, else None."""
        repo = self.engine_state_repo
        if repo is None:
            return None
        from app.modules.risk.drawdown_throttle import throttle_state_for_mode

        try:
            st = throttle_state_for_mode(
                await repo.get("drawdown_throttle_state"), self._correlation_mode()
            )
        except Exception:
            return None
        snap = st.get("pre_throttle_sleeves") if st.get("active_level") else None
        if not isinstance(snap, dict):
            return None
        out: dict[str, float] = {}
        for k, v in snap.items():
            try:
                out[str(k)] = float(v)
            except (TypeError, ValueError):
                continue
        return out

    async def _cap_throttle_snapshot(self, sid: str, cap: float) -> None:
        """Lower one entry of the active throttle's recovery snapshot to the
        cut, so its recovery restores the cut rather than the pre-cut sleeve."""
        repo = self.engine_state_repo
        if repo is None:
            return
        from app.modules.risk.drawdown_throttle import THROTTLE_STATE_LOCK

        try:
            # P.101 review 6 — the throttle writes this key too; a write-back
            # of a stale copy brought a cleared tier back.
            async with THROTTLE_STATE_LOCK:
                st = await repo.get("drawdown_throttle_state")
                if not isinstance(st, dict) or not st.get("active_level"):
                    return
                snap = st.get("pre_throttle_sleeves")
                if not isinstance(snap, dict) or sid not in snap:
                    return
                if float(snap[sid]) <= cap + 1e-9:
                    return
                snap = dict(snap)
                snap[sid] = round(float(cap), 6)
                st = dict(st)
                st["pre_throttle_sleeves"] = snap
                await repo.set("drawdown_throttle_state", st)
        except Exception as e:
            log.warning("lifecycle.correlation_throttle_snapshot_err", strategy=sid, err=str(e))

    async def _operator_locks(self) -> dict[str, float]:
        repo = self.engine_state_repo
        if repo is None:
            return {}
        try:
            stored = await repo.get("sleeve_operator_locks")
        except Exception:
            return {}
        out: dict[str, float] = {}
        if isinstance(stored, dict):
            for k, v in stored.items():
                # P.101 review 11 — a saved lock that is not a usable
                # sleeve reads as 0, the value the relaunch rewire holds the
                # strategy at. A NaN lock was ignored by min() and a text
                # one skipped, so a cut restored above the operator's lock.
                try:
                    f = float("nan") if isinstance(v, bool) else float(v)
                except (TypeError, ValueError, OverflowError):
                    f = float("nan")
                # A lock above 1.0 is not one the allocator can hold either.
                out[str(k)] = f if math.isfinite(f) and 0.0 <= f <= 1.0 else 0.0
        return out

    async def _reapply_prior_cut(
        self, sid: str, *, record: dict[str, Any] | None, sleeves: dict[str, float]
    ) -> None:
        cut_level = effective_level(record, self._design_sleeve(sid))
        if cut_level is None:
            return
        # A throttle tier active meanwhile must not restore it above the cut.
        await self._cap_throttle_snapshot(sid, cut_level)
        current_sleeve = self._live_sleeve(sid, sleeves)
        if current_sleeve <= cut_level + 1e-9 or self.sleeve_setter is None:
            return
        try:
            await self.sleeve_setter(sid, cut_level)
        except Exception as e:
            log.error("lifecycle.correlation_reapply_err", strategy=sid, err=str(e))
            return
        if self.audit_logger is not None:
            try:
                await self.audit_logger.record(
                    action="SLEEVE_CUT_CORRELATION_REAPPLIED",
                    user="lifecycle_manager",
                    payload={
                        "strategy_id": sid,
                        "sleeve_from": current_sleeve,
                        "sleeve_to": cut_level,
                        "reason": "an earlier correlation cut was no longer applied",
                    },
                )
            except Exception as e:
                log.warning("lifecycle.correlation_audit_err", err=str(e))

    @staticmethod
    def _strategy_id_of(t: Any) -> str | None:
        tags = getattr(t, "signal_tags", None) or []
        for tag in tags:
            if isinstance(tag, str) and tag.startswith("strat:"):
                return tag.split(":", 1)[1]
        return None
