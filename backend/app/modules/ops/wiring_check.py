"""P.92 Part A — the wiring self-check ("every handoff checked").

The single most recurring defect class in this codebase is an UNCHECKED
HANDOFF: a safety control constructed but never attached, or attached at
boot and left pointing at a dead object after a soft_restart. The history:
P.61 (conviction gate dropped on soft_restart — every strategy resumed full
capital), P.68 (stale PerStrategyThrottle), P.79 R8/R10 (LifecycleManager +
EmitWatchdog on a dead orchestrator), P.91 Batch 7 (lifecycle loop closed
over a boot local; emit watchdog absent on dashboard-only boots;
`track_record_repo` never assigned so the decay tier never ran).

This module DECLARES the expected handoffs and verifies them live:
identity checks (`consumer-held ref is app.state ref`) catch exactly the
staleness that truthiness checks cannot. It runs at the end of boot, at the
end of both soft_restart branches, and on a 10-minute loop.

Honesty rules:
  * fail-safe — an exception inside a check records THAT check as a gap;
    an exception in the evaluator itself reports ``status="unknown"``.
    The checker never fabricates "ok".
  * known, deliberately-deferred gaps ship in the registry as ACKNOWLEDGED
    (with the documented reason) so they are visible without alarming
    forever — and the moment someone wires them, they drop off.
  * the per-strategy micro-throttle is NOT in the registry on purpose: it
    is lazily constructed inside the conviction loop (P.63.D), so its
    absence at boot is by design, not a gap.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Callable

import structlog

log = structlog.get_logger("ops.wiring")

# Audited-once bookkeeping — one audit row per (gap key, severity) per
# CONTIGUOUS occurrence, never per 10-minute cycle. Three review-driven
# rules (P.92 diff review, all confirmed 2/2):
#   * keyed on (key, severity), not key alone — a gap that was amber in
#     PAPER and turns RED on the switch to LIVE must re-announce as
#     WIRING_GAP_CRITICAL, or the alert fan-out is muted exactly when the
#     control starts guarding real money;
#   * an entry is added only AFTER the audit record SUCCEEDS — a transient
#     audit-write failure must not permanently mute that gap;
#   * a gap that HEALS has its entries cleared, so a genuine recurrence
#     later in the same process announces again.
_AUDITED_GAPS: set[tuple[str, str]] = set()


def _mode(state: Any) -> str:
    return str(
        getattr(getattr(state, "settings", None), "mode", "") or ""
    ).upper()


def _has(state: Any, name: str) -> bool:
    return getattr(state, name, None) is not None


@dataclass
class WiringExpectation:
    key: str
    label: str
    applies: Callable[[Any], bool]
    check: Callable[[Any], "bool | str"]
    # "amber" | "red" | "live_red" (red only while mode == LIVE, else amber)
    severity: str = "amber"
    acknowledged_note: str | None = None
    # P.95 — what KIND of problem this detects. The registry started as
    # pure wiring checks ("is object X still attached to object Y"), which
    # is what `test_soft_restart_parity` uses as its permanent regression
    # net for the re-wiring bug class. Later entries detect different
    # things: "config" is an operator setup step not yet done, "runtime"
    # is a live-state signal. Tagging them keeps the parity net meaningful
    # instead of forcing every new check to be either wiring-shaped or
    # excluded by name.
    kind: str = "wiring"

    def effective_severity(self, state: Any) -> str:
        if self.severity == "live_red":
            return "red" if _mode(state) == "LIVE" else "amber"
        return self.severity


@dataclass
class WiringReport:
    status: str  # "ok" | "gaps" | "unknown"
    gaps: list[dict] = field(default_factory=list)
    acknowledged: list[dict] = field(default_factory=list)
    checked: int = 0
    skipped: int = 0
    ts: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "gaps": list(self.gaps),
            "acknowledged": list(self.acknowledged),
            "checked": self.checked,
            "skipped": self.skipped,
            "ts": self.ts,
        }


def _task_running(name: str) -> "bool | str":
    """True when an asyncio task with this name exists on the running loop.

    Outside a running loop (sync unit tests) this is unverifiable — return
    the string reason so it surfaces as a gap rather than a fabricated ok;
    callers gate applicability with a lifespan-set marker so tests that
    never started the loop skip the check entirely.
    """
    try:
        tasks = asyncio.all_tasks()
    except RuntimeError:
        return "no_running_event_loop"
    for t in tasks:
        try:
            if t.get_name() == name and not t.done():
                return True
        except Exception:  # noqa: BLE001
            continue
    return f"task_{name}_not_running"


def _identity(
    holder: Any, attr: str, state: Any, state_attr: str
) -> "bool | str":
    theirs = getattr(holder, attr, None)
    ours = getattr(state, state_attr, None)
    if theirs is None:
        return f"{attr}_is_None"
    if ours is not None and theirs is not ours:
        return f"{attr}_is_a_STALE_object (not app.state.{state_attr})"
    return True


def build_registry() -> list[WiringExpectation]:
    """The declared handoffs. Each `applies` predicate is mode/broker-aware
    so a legitimate dashboard-only or DEMO boot never reads as a gap."""
    reg: list[WiringExpectation] = []

    reg.append(WiringExpectation(
        key="engine_alias",
        label="app.state.engine is the live orchestrator (P.49.A class)",
        applies=lambda s: _has(s, "orchestrator"),
        check=lambda s: (
            True
            if getattr(s, "engine", None) is s.orchestrator
            else "engine_alias_points_at_a_dead_orchestrator"
        ),
    ))

    reg.append(WiringExpectation(
        key="conviction_gate",
        label="conviction gate attached to the live orchestrator (P.61 class)",
        applies=lambda s: _has(s, "orchestrator"),
        check=lambda s: _identity(
            s.orchestrator, "conviction_gate", s, "conviction_gate"
        ),
    ))

    reg.append(WiringExpectation(
        key="drawdown_throttle_orchestrator",
        label="DrawdownThrottle re-pointed at the live orchestrator (P.79 R4)",
        applies=lambda s: _has(s, "drawdown_throttle") and _has(s, "orchestrator"),
        check=lambda s: (
            True
            if getattr(s.drawdown_throttle, "orchestrator", None)
            is s.orchestrator
            else "throttle.orchestrator_is_stale"
        ),
    ))

    reg.append(WiringExpectation(
        key="lifecycle_manager_orchestrator",
        label="LifecycleManager on the live orchestrator (P.79 R8)",
        applies=lambda s: _has(s, "lifecycle_manager") and _has(s, "orchestrator"),
        check=lambda s: (
            True
            if getattr(s.lifecycle_manager, "orchestrator", None)
            is s.orchestrator
            else "lifecycle_manager.orchestrator_is_stale"
        ),
    ))

    reg.append(WiringExpectation(
        key="lifecycle_loop_running",
        label="the lifecycle loop task is alive (P.91 Batch 7 class)",
        # Gated on the marker lifespan sets right after create_task so unit
        # tests (no loop started) skip rather than false-gap.
        applies=lambda s: bool(getattr(s, "lifecycle_loop_started", False)),
        check=lambda s: _task_running("lifecycle_manager"),
    ))

    reg.append(WiringExpectation(
        key="emit_watchdog_target",
        label="emit-storm watchdog disables on the LIVE orchestrator (P.79 R10)",
        applies=lambda s: _has(s, "emit_watchdog_holder") and _has(s, "orchestrator"),
        check=lambda s: (
            True
            if (s.emit_watchdog_holder or {}).get("orchestrator")
            is s.orchestrator
            else "watchdog_holder_targets_a_dead_orchestrator"
        ),
    ))

    # ── executor real-money handoffs (P.91: shared, never self-built) ──
    for attr, state_attr, key, label in (
        ("_live_lock", "live_lock", "executor_live_lock",
         "executor consults THE shared seven-gate live lock"),
        ("_live_ceilings", "live_ceiling_config", "executor_live_ceilings",
         "executor enforces THE shared operator-editable LIVE limits"),
        ("_intraday_margin", "intraday_margin", "executor_intraday_margin",
         "executor uses THE shared margin monitor"),
    ):
        reg.append(WiringExpectation(
            key=key,
            label=label,
            applies=lambda s, a=attr, sa=state_attr: (
                _has(s, "executor") and _has(s, sa)
            ),
            check=lambda s, a=attr, sa=state_attr: _identity(
                s.executor, a, s, sa
            ),
            severity="live_red",
        ))

    # ── P.95 A3 — the loop that actually trades ──
    #
    # `heartbeat_repo.bump` has ~30 call sites and EVERY one is in
    # lifespan.py: every auxiliary loop was supervised and the trading
    # loop was not. That is why the P.95 LIVE-submit deadlock — which
    # stops `_run_exit_management`, i.e. the max-hold sweep AND the 15:55
    # EOD flatten — was invisible to every indicator: tray green, health
    # summary green, this check green, engine dead.
    #
    # `last_tick_at` is stamped in memory on every completed tick (a DB
    # heartbeat at a ~5-8s cadence would be ~10k engine_state writes/day).
    # Reading it here costs nothing and inherits the whole existing path:
    # a red gap is audited WIRING_GAP_CRITICAL, which is already in
    # `_CRITICAL_EXACT` and already fans out to the alert sink and the
    # incident ledger. Runs at boot, on both soft_restart branches, and on
    # the 10-minute loop — so "the engine stopped trading" is detected
    # within ~10 minutes instead of never.
    def _tick_fresh(state: Any) -> "bool | str":
        orch = getattr(state, "orchestrator", None)
        # P.95 review (HIGH): read LOOP liveness, not the last TRADING
        # tick. `last_tick_at` only advances when strategies actually
        # evaluate, so it stops every night, every weekend, and whenever
        # the engine is paused or the kill switch is engaged — states in
        # which the loop is perfectly alive. Reading it here fired a
        # CRITICAL "dead trading loop" on a nightly schedule (and ~2 min
        # after the daily-loss breaker's `pause()`), which both cries wolf
        # and burns the per-title email rate-limit slot that a GENUINE red
        # gap would need. `last_loop_at` advances on every completed pass
        # including the idle ones, and still stops dead if the tick itself
        # hangs — which is the condition this check exists to catch.
        last = getattr(orch, "last_loop_at", None) or getattr(
            orch, "last_tick_at", None
        )
        first_pass = False
        if last is None:
            # Fresh boot: the loop has not completed its first tick yet.
            # Not a gap while it has had less than the budget to finish it —
            # P.101 review 19: measured from when the loop STARTED, so a
            # loop that hangs in its first pass (the exit-management / clock
            # path, most loaded right after a restart) is reported instead
            # of exempt forever. An orchestrator that predates the stamp
            # keeps the old exemption.
            last = getattr(orch, "loop_started_at", None)
            if last is None:
                return True
            first_pass = True
        try:
            from datetime import UTC, datetime

            tick_s = float(getattr(orch, "tick_seconds", 5.0) or 5.0)
            budget = max(3.0 * tick_s, 120.0)
            age = (datetime.now(UTC) - last).total_seconds()
        except Exception as e:  # noqa: BLE001
            return f"tick_freshness_check_error({type(e).__name__}: {e})"
        if age <= budget:
            return True
        if first_pass:
            return (
                f"the trading loop started {age:.0f}s ago and has not "
                f"completed its first pass (budget {budget:.0f}s) - exit "
                f"management, the max-hold sweep and the EOD flatten all "
                f"run on this tick"
            )
        return (
            f"the trading loop has not completed a pass for {age:.0f}s "
            f"(budget {budget:.0f}s) - exit management, the max-hold sweep "
            f"and the EOD flatten all run on this tick"
        )

    # ── P.95 P1 — is anyone reachable when this thing goes wrong? ──
    #
    # A verified alert channel is a HARD refusal for arming any strategy
    # in LIVE (`live_enable.guarded_enable`). But CONNECTING a live
    # account is not gated on it, so an operator can be attached to a
    # real-money account with no way to hear about a kill switch or a
    # breaker fire while they are away from the dashboard — and nothing
    # told them until an arming attempt was refused.
    #
    # Reads a cached attribute, not the DB: `evaluate_wiring` is
    # contractually pure (attribute reads only, never raises).
    # `run_wiring_check` refreshes the cache before evaluating.
    def _alert_channel(state: Any) -> "bool | str":
        from app.modules.strategies.live_enable import ALERT_MAX_AGE_DAYS

        stamp = getattr(state, "alert_channel_verified", None)
        if not isinstance(stamp, dict):
            return (
                "no alert channel has been verified - CRITICAL events "
                "(kill switch, daily-loss breaker) reach the dashboard and "
                "the audit log only. Settings -> Alerts, then press Test."
            )
        raw = stamp.get("at")
        try:
            from datetime import UTC, datetime

            at = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            if at.tzinfo is None:
                at = at.replace(tzinfo=UTC)
            age_days = (datetime.now(UTC) - at).total_seconds() / 86_400.0
        except Exception:  # noqa: BLE001 — unparsable stamp is NOT a pass
            return f"alert channel verification stamp is unreadable ({raw!r})"
        if age_days < -1:
            return "alert channel verification is stamped in the future"
        if age_days > ALERT_MAX_AGE_DAYS:
            return (
                f"alert channel verification is {age_days:.0f} days old "
                f"(expires after {ALERT_MAX_AGE_DAYS}) - re-test it in Settings"
            )
        return True

    reg.append(WiringExpectation(
        key="alert_channel_verified",
        kind="config",
        label="a verified alert channel can reach the operator off-dashboard",
        # Only evaluable when there is a store the stamp could have been
        # read from; every other expectation in this registry gates on
        # `_has` the same way. A state with no engine_state_repo has a
        # bigger problem than alerting, and guessing here would be
        # noise, not safety.
        applies=lambda s: _has(s, "engine_state_repo"),
        check=_alert_channel,
        severity="live_red",
    ))

    reg.append(WiringExpectation(
        key="engine_tick_fresh",
        kind="runtime",
        label="the trading loop has ticked recently (a hung tick stops exits)",
        applies=lambda s: (
            _has(s, "orchestrator")
            and bool(getattr(s.orchestrator, "running", False))
        ),
        check=_tick_fresh,
        severity="live_red",
    ))

    reg.append(WiringExpectation(
        key="kill_switch_executor",
        label="kill switch can recognize our bracket legs via the executor "
              "(P.91 Batch 5 §F)",
        applies=lambda s: _has(s, "kill_switch") and _has(s, "executor"),
        check=lambda s: (
            True
            if getattr(s.kill_switch, "executor", None) is s.executor
            else "kill_switch.executor_is_stale"
        ),
        severity="live_red",
    ))

    reg.append(WiringExpectation(
        key="kill_switch_own_book",
        label="kill switch is own-book scoped on a shared/real account (P.90 A4)",
        applies=lambda s: (
            _has(s, "kill_switch")
            and _has(s, "alpaca")
            and _mode(s) in ("PAPER", "LIVE")
        ),
        check=lambda s: (
            True
            if getattr(s.kill_switch, "trades_repo", None) is not None
            else "kill_switch_has_no_trades_repo (account-wide flatten!)"
        ),
        severity="live_red",
    ))

    reg.append(WiringExpectation(
        key="reconciler_mode",
        label="reconciler present exactly when a real broker is (None in DEMO)",
        applies=lambda s: _mode(s) in ("DEMO", "PAPER", "LIVE"),
        check=lambda s: (
            (True if getattr(s, "reconciler", None) is None
             else "reconciler_present_in_DEMO")
            if _mode(s) == "DEMO"
            else (
                True
                if (not _has(s, "alpaca"))
                or getattr(s, "reconciler", None) is not None
                else "no_reconciler_with_a_real_broker"
            )
        ),
    ))

    reg.append(WiringExpectation(
        key="breaker_present",
        label="daily-loss breaker constructed for the running engine (P.43.2)",
        applies=lambda s: _has(s, "orchestrator") and _has(s, "kill_switch"),
        check=lambda s: (
            True
            if getattr(s, "daily_loss_breaker", None) is not None
            else "daily_loss_breaker_is_None"
        ),
        severity="live_red",
    ))

    reg.append(WiringExpectation(
        key="orchestrator_adaptive_learner",
        label="adaptive learner attached to the live orchestrator (P.70.A)",
        applies=lambda s: _has(s, "orchestrator") and _has(s, "adaptive_learner"),
        check=lambda s: _identity(
            s.orchestrator, "adaptive_learner", s, "adaptive_learner"
        ),
    ))

    reg.append(WiringExpectation(
        key="orchestrator_live_ramp",
        label="LIVE ramp attached to the live orchestrator (P.91 Batch 3)",
        applies=lambda s: (
            _mode(s) == "LIVE"
            and _has(s, "orchestrator")
            and _has(s, "live_ramp")
        ),
        check=lambda s: _identity(s.orchestrator, "live_ramp", s, "live_ramp"),
        severity="live_red",
    ))

    reg.append(WiringExpectation(
        key="audit_alert_hook",
        label="critical audits fan out to alerts (P.90 B9)",
        applies=lambda s: _has(s, "audit_logger"),
        check=lambda s: (
            True
            if getattr(s.audit_logger, "alert_hook", None) is not None
            else "audit_logger.alert_hook_is_None (criticals reach nobody)"
        ),
    ))

    # ── P.101 review 19 — the loops that enforce real-money controls ──
    # A heartbeat only says when a loop last beat; these say the loop is
    # still RUNNING (and for the reconciler, that its task has not ended).
    def _reconciler_alive(s: Any) -> "bool | str":
        t = getattr(s.reconciler, "_task", None)
        if t is None:
            return (
                "the reconciler was never started - fills and closes are "
                "not being synced from the broker"
            )
        if t.done():
            return (
                "the reconciler task has ended - fills and closes are not "
                "being synced from the broker"
            )
        return True

    reg.append(WiringExpectation(
        key="reconciler_task_alive",
        kind="runtime",
        label="the reconciler (REST fill/close sync) is running",
        applies=lambda s: (
            _has(s, "reconciler") and hasattr(s.reconciler, "_task")
        ),
        check=_reconciler_alive,
        severity="live_red",
    ))
    for task_name, key, label, sev in (
        ("daily_loss_breaker", "breaker_loop_running",
         "the daily-loss breaker loop is running", "live_red"),
        ("drawdown_throttle", "drawdown_throttle_loop_running",
         "the drawdown throttle loop is running", "live_red"),
        ("override_expiry", "override_expiry_loop_running",
         "the LIVE override-expiry loop is running", "live_red"),
        ("conviction_loop", "conviction_loop_running",
         "the conviction evaluator loop is running", "amber"),
    ):
        reg.append(WiringExpectation(
            key=key,
            kind="runtime",
            label=label,
            # Gated on the names lifespan records as it creates the tasks,
            # so unit tests that never started them skip.
            applies=lambda s, n=task_name: n in (
                getattr(s, "lifespan_loops_started", None) or ()
            ),
            check=lambda s, n=task_name: _task_running(n),
            severity=sev,
        ))

    # P.101 review 19 — soft_restart rebuilt the engine but never re-pointed
    # these three, so they kept the boot mode / the torn-down orchestrator.
    reg.append(WiringExpectation(
        key="refine_dispatcher_orchestrator",
        label="self-refine rotation reads the live orchestrator",
        applies=lambda s: _has(s, "refine_dispatcher") and _has(s, "orchestrator"),
        check=lambda s: _identity(
            s.refine_dispatcher, "orchestrator", s, "orchestrator"
        ),
    ))
    # P.101 review 20 (LOOPS19-6) — and the drawdown throttle (a risk
    # control): on a keyless auto-DEMO boot it stayed on PAPER and never
    # evaluated, while this report read clean.
    for obj_name in ("param_tuner", "walk_forward_cv", "drawdown_throttle"):
        reg.append(WiringExpectation(
            key=f"{obj_name}_mode",
            label=f"{obj_name} runs for the current mode",
            applies=lambda s, o=obj_name: (
                _has(s, o) and hasattr(getattr(s, o), "mode") and bool(_mode(s))
            ),
            check=lambda s, o=obj_name: (
                True
                if str(getattr(getattr(s, o), "mode", "") or "").upper()
                == _mode(s)
                else f"{o}.mode={getattr(getattr(s, o), 'mode', None)!r} "
                f"but the app runs {_mode(s)}"
            ),
        ))

    # ── ACKNOWLEDGED gaps (documented, deliberately deferred) ──
    reg.append(WiringExpectation(
        key="track_record_repo",
        label="app.state.track_record_repo is never assigned",
        applies=lambda s: True,
        check=lambda s: (
            True
            if getattr(s, "track_record_repo", None) is not None
            else "never_assigned"
        ),
        acknowledged_note=(
            "Documented deferred gap: the LifecycleManager edge-decay tier "
            "has never run in production. P.95 — assigning this repo alone "
            "would NOT fix it; there are three dead links. (1) this attr is "
            "never assigned; (2) _build_decay_inputs reads "
            "realized_sharpe_30/100 + n_trades_30d, which are not columns "
            "on StrategyTrackRecordModel and nothing writes them; (3) "
            "AUTO_DISABLE needs days_in_decay >= 60 from "
            "engine_state['decay_first_flag_<sid>'], which is read but "
            "written nowhere, so the tier is unreachable by construction. "
            "It would also be inert while every backtest_sharpe is None. "
            "Build it standalone and SHADOW-FIRST."
        ),
    ))
    reg.append(WiringExpectation(
        key="strategy_repo",
        label="app.state.strategy_repo is never assigned",
        applies=lambda s: True,
        check=lambda s: (
            True
            if getattr(s, "strategy_repo", None) is not None
            else "never_assigned"
        ),
        acknowledged_note=(
            "Documented P.83 follow-up: the conviction evaluator's "
            "strategy_repo enrichment has never run in production."
        ),
    ))
    return reg


WIRING_REGISTRY: list[WiringExpectation] = build_registry()


def evaluate_wiring(
    state: Any, *, registry: list[WiringExpectation] | None = None
) -> WiringReport:
    """Pure evaluation — attribute reads only, no I/O, never raises."""
    reg = registry if registry is not None else WIRING_REGISTRY
    ts = datetime.now(UTC).isoformat()
    try:
        gaps: list[dict] = []
        acknowledged: list[dict] = []
        checked = 0
        skipped = 0
        for exp in reg:
            try:
                if not exp.applies(state):
                    skipped += 1
                    continue
            except Exception as e:  # noqa: BLE001 — a broken predicate is a gap
                gaps.append({
                    "key": exp.key, "label": exp.label,
                    "reason": f"applies_error({type(e).__name__})",
                    "severity": "amber",
                    "kind": exp.kind,
                })
                continue
            checked += 1
            try:
                verdict = exp.check(state)
            except Exception as e:  # noqa: BLE001 — a broken check is a gap
                verdict = f"check_error({type(e).__name__})"
            if verdict is True:
                continue
            entry = {
                "key": exp.key,
                "label": exp.label,
                "reason": verdict if isinstance(verdict, str) else "failed",
                "severity": exp.effective_severity(state),
                "kind": exp.kind,
            }
            if exp.acknowledged_note:
                entry["note"] = exp.acknowledged_note
                acknowledged.append(entry)
            else:
                gaps.append(entry)
        return WiringReport(
            status="gaps" if gaps else "ok",
            gaps=gaps,
            acknowledged=acknowledged,
            checked=checked,
            skipped=skipped,
            ts=ts,
        )
    except Exception as e:  # noqa: BLE001 — the evaluator must never lie "ok"
        log.exception("wiring.evaluator_error")
        return WiringReport(
            status="unknown",
            gaps=[{
                "key": "_evaluator", "label": "wiring evaluator",
                "reason": f"evaluator_error({type(e).__name__})",
                "severity": "amber",
            }],
            ts=ts,
        )


async def run_wiring_check(
    state: Any,
    *,
    audit_logger: Any = None,
    source: str = "boot",
    force: bool = False,
) -> WiringReport:
    """Evaluate, cache the report on app.state, audit NEW gaps. Fail-safe
    end to end — never raises into the caller.

    P.92 diff review (confirmed) — the 10-minute ops loop could land MID
    soft_restart: after the orchestrator is re-pointed but before the
    `_rewire_*` helpers run (there is an awaited broker call in between),
    every identity check against the half-rebuilt state reads as a gap —
    false audits, and dedupe entries consumed for the REAL regressions
    those checks exist to catch. soft_restart sets
    `state.soft_restart_in_progress` around the rebuild; a non-forced call
    during that window returns the previous report untouched. The
    soft_restart branches themselves pass force=True for their own final
    check, which runs on the fully re-wired state."""
    if not force and bool(getattr(state, "soft_restart_in_progress", False)):
        log.debug("wiring.skipped_mid_restart", source=source)
        prev = getattr(state, "wiring_report", None)
        if isinstance(prev, dict):
            return WiringReport(
                status=str(prev.get("status") or "unknown"),
                gaps=list(prev.get("gaps") or []),
                acknowledged=list(prev.get("acknowledged") or []),
                ts=str(prev.get("ts") or ""),
            )
        return WiringReport(status="unknown", ts=datetime.now(UTC).isoformat())
    # P.95 P1 — refresh the cached alert-channel stamp before evaluating.
    # `evaluate_wiring` is pure by contract, so the DB read happens here.
    es = getattr(state, "engine_state_repo", None)
    if es is not None:
        try:
            state.alert_channel_verified = await es.get("alert_channel_verified")
        except Exception:  # noqa: BLE001 — never break the check on a read
            log.debug("wiring.alert_stamp_read_failed", exc_info=True)
    report = evaluate_wiring(state)
    try:
        state.wiring_report = report.as_dict()
    except Exception:  # noqa: BLE001
        pass
    try:
        if report.gaps:
            log.warning(
                "wiring.gaps",
                source=source,
                gaps=[g["key"] for g in report.gaps],
            )
        # Healed gaps re-arm their announcements (see _AUDITED_GAPS notes).
        current = {g["key"] for g in report.gaps}
        for entry in [e for e in _AUDITED_GAPS if e[0] not in current]:
            _AUDITED_GAPS.discard(entry)
        al = audit_logger or getattr(state, "audit_logger", None)
        if al is not None:
            for g in report.gaps:
                sev = str(g.get("severity") or "amber")
                if (g["key"], sev) in _AUDITED_GAPS:
                    continue
                action = (
                    "WIRING_GAP_CRITICAL" if sev == "red" else "WIRING_GAP"
                )
                try:
                    await al.record(
                        action=action,
                        user="system",
                        payload={**g, "source": source},
                    )
                    # Only a SUCCESSFUL record consumes the announcement.
                    _AUDITED_GAPS.add((g["key"], sev))
                except Exception as e:  # noqa: BLE001
                    log.warning("wiring.audit_err", err=str(e))
    except Exception:  # noqa: BLE001
        log.exception("wiring.report_err")
    return report
