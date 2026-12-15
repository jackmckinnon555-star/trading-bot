"""P.92 Part A — the wiring self-check.

The registry declares every safety-critical handoff; these tests pin that
the evaluator catches exactly the staleness class that has recurred through
P.61 / P.68 / P.79 / P.91: a consumer holding a DIFFERENT object than
app.state's live one, or a control that was never attached at all — and
that a legitimate DEMO / dashboard-only boot never reads as a gap.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.modules.ops import wiring_check
from app.modules.ops.wiring_check import (
    WiringExpectation,
    evaluate_wiring,
    run_wiring_check,
)


@pytest.fixture(autouse=True)
def _fresh_audited_set():
    """The audited-once set is process-global by design; isolate tests."""
    wiring_check._AUDITED_GAPS.clear()
    yield
    wiring_check._AUDITED_GAPS.clear()


def _healthy_state(mode: str = "PAPER") -> SimpleNamespace:
    """A fully-wired app.state double: every identity handoff holds."""
    orch = SimpleNamespace(
        conviction_gate=object(),
        adaptive_learner=object(),
        live_ramp=object(),
    )
    executor = SimpleNamespace(
        _live_lock=object(), _live_ceilings=object(), _intraday_margin=object()
    )
    ks = SimpleNamespace(executor=executor, trades_repo=object())
    s = SimpleNamespace(
        settings=SimpleNamespace(mode=mode),
        orchestrator=orch,
        engine=orch,
        conviction_gate=orch.conviction_gate,
        adaptive_learner=orch.adaptive_learner,
        live_ramp=orch.live_ramp,
        drawdown_throttle=SimpleNamespace(orchestrator=orch),
        lifecycle_manager=SimpleNamespace(orchestrator=orch),
        lifecycle_loop_started=False,  # unit tests never start the loop
        emit_watchdog_holder={"orchestrator": orch},
        executor=executor,
        live_lock=executor._live_lock,
        live_ceiling_config=executor._live_ceilings,
        intraday_margin=executor._intraday_margin,
        kill_switch=ks,
        alpaca=object(),
        reconciler=object() if mode in ("PAPER", "LIVE") else None,
        daily_loss_breaker=object(),
        audit_logger=SimpleNamespace(alert_hook=object()),
        # the two ACKNOWLEDGED gaps stay absent, as in production
    )
    return s


def _gap_keys(report) -> set[str]:
    return {g["key"] for g in report.gaps}


def test_healthy_paper_state_has_zero_unacknowledged_gaps():
    report = evaluate_wiring(_healthy_state("PAPER"))
    assert report.status == "ok", report.gaps
    assert report.gaps == []
    # ... while the two documented deferred gaps are VISIBLE, not hidden.
    acked = {g["key"] for g in report.acknowledged}
    assert acked == {"track_record_repo", "strategy_repo"}


def test_stale_orchestrator_references_are_caught():
    """The historical bug class: soft_restart rebuilt the orchestrator and
    a long-lived control kept the DEAD one. Truthiness passes; identity
    must not."""
    s = _healthy_state("PAPER")
    dead = SimpleNamespace(
        conviction_gate=s.conviction_gate,
        adaptive_learner=s.adaptive_learner,
        live_ramp=s.live_ramp,
    )
    s.drawdown_throttle.orchestrator = dead      # P.79 R4
    s.lifecycle_manager.orchestrator = dead      # P.79 R8
    s.emit_watchdog_holder["orchestrator"] = dead  # P.79 R10
    s.engine = dead                              # P.49.A
    report = evaluate_wiring(s)
    assert {
        "drawdown_throttle_orchestrator",
        "lifecycle_manager_orchestrator",
        "emit_watchdog_target",
        "engine_alias",
    } <= _gap_keys(report)


def test_executor_on_self_built_live_objects_is_a_gap():
    """P.91: the executor must consult THE shared lock/limits/monitor —
    a self-built default is exactly how app.state edits became inert."""
    s = _healthy_state("LIVE")
    s.executor._live_lock = object()       # not app.state.live_lock
    s.executor._live_ceilings = object()   # not the shared config
    report = evaluate_wiring(s)
    keys = _gap_keys(report)
    assert "executor_live_lock" in keys
    assert "executor_live_ceilings" in keys
    # ... and in LIVE those are RED (real-money control not attached).
    sev = {g["key"]: g["severity"] for g in report.gaps}
    assert sev["executor_live_lock"] == "red"


def test_live_red_severity_degrades_to_amber_outside_live():
    s = _healthy_state("PAPER")
    s.executor._live_lock = object()
    report = evaluate_wiring(s)
    sev = {g["key"]: g["severity"] for g in report.gaps}
    assert sev["executor_live_lock"] == "amber"


def test_demo_reconciler_none_is_correct_and_paper_missing_is_a_gap():
    demo = _healthy_state("DEMO")
    demo.reconciler = None
    assert "reconciler_mode" not in _gap_keys(evaluate_wiring(demo))
    # a reconciler PRESENT in DEMO is the inverse defect (P.49.A class)
    demo.reconciler = object()
    assert "reconciler_mode" in _gap_keys(evaluate_wiring(demo))

    paper = _healthy_state("PAPER")
    paper.reconciler = None
    assert "reconciler_mode" in _gap_keys(evaluate_wiring(paper))


def test_dashboard_only_boot_reads_clean():
    """LIVE with no key: no broker → no orchestrator/executor/kill switch.
    That is the documented day-1 state, not a wiring failure."""
    s = SimpleNamespace(
        settings=SimpleNamespace(mode="LIVE"),
        orchestrator=None,
        executor=None,
        kill_switch=None,
        alpaca=None,
        reconciler=None,
        audit_logger=SimpleNamespace(alert_hook=object()),
    )
    report = evaluate_wiring(s)
    assert report.status == "ok", report.gaps


def test_missing_breaker_with_a_running_engine_is_a_gap():
    s = _healthy_state("PAPER")
    s.daily_loss_breaker = None
    assert "breaker_present" in _gap_keys(evaluate_wiring(s))


def test_unhooked_audit_alerts_is_a_gap():
    s = _healthy_state("PAPER")
    s.audit_logger.alert_hook = None
    assert "audit_alert_hook" in _gap_keys(evaluate_wiring(s))


def test_a_broken_check_is_a_gap_not_a_crash():
    def _boom(_s):
        raise RuntimeError("check exploded")

    reg = [
        WiringExpectation(
            key="exploding", label="x", applies=lambda s: True, check=_boom
        )
    ]
    report = evaluate_wiring(SimpleNamespace(), registry=reg)
    assert report.status == "gaps"
    assert report.gaps[0]["reason"].startswith("check_error(")


def test_a_broken_applies_predicate_is_a_gap_not_a_crash():
    def _boom(_s):
        raise RuntimeError("predicate exploded")

    reg = [
        WiringExpectation(
            key="bad_pred", label="x", applies=_boom, check=lambda s: True
        )
    ]
    report = evaluate_wiring(SimpleNamespace(), registry=reg)
    assert report.gaps[0]["reason"].startswith("applies_error(")


def test_wiring_a_deferred_gap_makes_it_drop_off():
    """The moment someone assigns track_record_repo, the acknowledged gap
    disappears — the allowlist never hides a FIXED state."""
    s = _healthy_state("PAPER")
    s.track_record_repo = object()
    report = evaluate_wiring(s)
    acked = {g["key"] for g in report.acknowledged}
    assert "track_record_repo" not in acked
    assert "strategy_repo" in acked


@pytest.mark.asyncio
async def test_run_wiring_check_caches_audits_once_and_never_raises():
    class _Audit:
        def __init__(self):
            self.rows = []

        async def record(self, *, action, user, payload):
            self.rows.append((action, payload["key"]))

    s = _healthy_state("PAPER")
    s.daily_loss_breaker = None  # one gap
    audit = _Audit()
    r1 = await run_wiring_check(s, audit_logger=audit, source="test")
    assert isinstance(s.wiring_report, dict)
    assert s.wiring_report["status"] == "gaps"
    # audited exactly once, even across repeated runs
    await run_wiring_check(s, audit_logger=audit, source="test")
    breaker_rows = [r for r in audit.rows if r[1] == "breaker_present"]
    assert len(breaker_rows) == 1
    assert breaker_rows[0][0] == "WIRING_GAP"
    assert r1.status == "gaps"


@pytest.mark.asyncio
async def test_red_gap_audits_as_critical():
    class _Audit:
        def __init__(self):
            self.rows = []

        async def record(self, *, action, user, payload):
            self.rows.append((action, payload["key"]))

    s = _healthy_state("LIVE")
    s.executor._intraday_margin = object()  # red in LIVE
    audit = _Audit()
    await run_wiring_check(s, audit_logger=audit, source="test")
    acts = {k: a for a, k in audit.rows}
    assert acts.get("executor_intraday_margin") == "WIRING_GAP_CRITICAL"
