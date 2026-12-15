"""P.63.C — soft_restart state-parity regression test.

Codifies the P.61/P.62 re-wiring gotchas ([[project_tra_trading_risk_wiring_gotchas]]):
a runtime restart (mode switch / credential rebuild) rebuilds the orchestrator,
and the long-lived risk objects must be re-pointed onto the NEW orchestrator —
or they silently become None and every guard they enforce evaporates.

Asserts, after a DEMO `soft_restart`:
  * the conviction gate survives + is wired onto the rebuilt orchestrator
    (fail-closed since P.62.A — never None);
  * the daily-loss breaker is rebuilt + session-reset (P.43.2 regression);
  * the engine alias + orchestrator are repointed (P.49.A);
  * the executor's same-tick LIVE pending counters are zeroed (P.62.E1/E2);
  * every slot still carries its strategy's sleeve_pct (the P.61.6 sizer input).
"""
from __future__ import annotations

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from tests.integration.test_soft_restart_full_suite import _mk_app


@pytest_asyncio.fixture
async def app_demo(monkeypatch, tmp_path):
    app = await _mk_app(tmp_path, monkeypatch, mode="DEMO")
    from app.lifespan import lifespan as lifespan_cm

    async with lifespan_cm(app):
        yield app


# P.91 Batch 7 — each case boots the FULL lifespan (network-backed daily-cache
# backfill over ~60 symbols) and then runs a real soft_restart, which does it
# again. That is minutes, not seconds, so the suite-wide 30s per-test timeout
# clipped it and reported a HANG. Same class as the Batch-6 fix to
# `test_mode_persists_across_lifespan_restart`.
@pytest.mark.timeout(600)
@pytest.mark.asyncio
async def test_demo_soft_restart_keeps_risk_objects_wired(app_demo):
    state = app_demo.state

    # Pre-restart: the gate exists + is on the orchestrator.
    gate_before = getattr(state, "conviction_gate", None)
    assert gate_before is not None
    assert state.orchestrator.conviction_gate is gate_before
    # P.72 — capture the boot breaker to prove soft_restart replaces it by
    # IDENTITY (a brand-new object), which is exactly why the lifespan
    # `_breaker_loop` must read app.state.daily_loss_breaker FRESH each cycle
    # rather than the closure-captured boot instance (finding #5).
    breaker_before = getattr(state, "daily_loss_breaker", None)
    # P.91 review C11 — the LiveRampAllocator is built BEFORE the broker block
    # (lifespan §5.8), so it exists on EVERY boot (dashboard-only included)
    # and soft_restart must keep the SAME instance (the ramp endpoints +
    # `guarded_enable` mutate it by identity).
    ramp_before = getattr(state, "live_ramp", None)
    assert ramp_before is not None, "live_ramp missing at boot (review C11)"

    transport = ASGITransport(app=app_demo)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.post("/api/control/restart")
    assert r.status_code == 200, r.text
    assert r.json().get("ok") is True

    # 1) Conviction gate — never None (fail-closed) + on the NEW orchestrator.
    gate = getattr(state, "conviction_gate", None)
    assert gate is not None, "soft_restart dropped the conviction gate (fail-OPEN!)"
    assert state.orchestrator.conviction_gate is gate
    # P.73 — the real-price CUTOVER still fires on the first boot
    # (baseline_real_prices_since stamped). P.76 — but the start-unlocked seed
    # runs AFTER registration on both boot AND soft_restart, so every scored
    # strategy STARTS UNLOCKED (holds paper capital) rather than standing down
    # to $0. The gate's proven set is therefore the full scored roster, and the
    # seed is one-time per strategy (so the demote loop's locks stick across a
    # restart — covered by test_conviction_start_unlocked.py).
    assert getattr(state, "baseline_real_prices_since", None) is not None
    from app.modules.strategies.base import is_scored_strategy

    scored = {
        sid for sid in state.orchestrator.slots if is_scored_strategy(sid)
    }
    assert scored, "expected scored strategies in the DEMO roster"
    assert gate.proven == scored, (
        "start-unlocked seed should unlock every scored strategy after "
        "boot + soft_restart"
    )
    assert gate.is_proven("PAIRS_STAT_ARB")  # unlocked at boot
    # (P.84 retired MOMENTUM_V2 from the live suite; ORB is a stable
    # second example — the full-roster equality above is the real pin.)
    assert gate.is_proven("ORB_BREAKOUT")    # unlocked at boot

    # 2) Daily-loss breaker — rebuilt + session-reset (not left None).
    breaker = getattr(state, "daily_loss_breaker", None)
    assert breaker is not None, "soft_restart left the daily-loss breaker dead"
    from app.modules.risk.daily_loss_breaker import BreakerTier

    assert breaker.last_tier_fired == BreakerTier.OK
    # Replaced by identity (see breaker_before note) — the _breaker_loop
    # reads app.state each cycle so it follows the live instance.
    if breaker_before is not None:
        assert breaker is not breaker_before

    # 3) Engine alias + orchestrator both repointed (P.49.A).
    assert state.orchestrator is not None
    assert state.engine is state.orchestrator

    # 4) Executor same-tick LIVE pending counters zeroed (P.62.E1/E2).
    ex = state.executor
    assert getattr(ex, "_live_pending_opens", 0) == 0
    assert getattr(ex, "_live_pending_value", 0.0) == 0.0

    # 4b) P.91 (review B2-04) — the rebuilt executor holds the ONE shared
    # LiveTradingLock + the ONE shared LiveCeilingConfig by identity, and
    # the rebuilt orchestrator sees the same ceiling config + live ramp.
    # Dropping either kwarg from the soft_restart construction site would
    # make every LIVE submit fail closed ("live_lock_not_wired") or let the
    # executor fall back to self-built defaults — both must be pinned.
    assert getattr(state, "live_lock", None) is not None
    assert ex._live_lock is state.live_lock, "soft_restart executor lost the shared live_lock"
    assert getattr(state, "live_ceiling_config", None) is not None
    assert ex._live_ceilings is state.live_ceiling_config, (
        "soft_restart executor is not sharing app.state.live_ceiling_config by identity"
    )
    assert state.orchestrator.live_ceiling_config is state.live_ceiling_config
    # P.91 review C11 — ramp survives by IDENTITY + rides on the rebuilt engine.
    assert getattr(state, "live_ramp", None) is ramp_before, (
        "soft_restart replaced or dropped app.state.live_ramp"
    )
    assert state.orchestrator.live_ramp is state.live_ramp
    # P.91 review C1 — the untracked-notional counter is zeroed too.
    assert getattr(ex, "_untracked_pending_value", 0.0) == 0.0

    # 5) Every slot carries its sleeve_pct (the P.61.6 sizer input).
    for sid, slot in state.orchestrator.slots.items():
        assert isinstance(slot.strategy.sleeve_pct, (int, float)), sid
        assert slot.strategy.sleeve_pct >= 0.0

    # 6) P.70.A — the adaptive learner is re-attached onto the rebuilt
    # orchestrator (soft_restart drops long-lived objects unless re-wired).
    learner = getattr(state, "adaptive_learner", None)
    assert learner is not None
    assert state.orchestrator.adaptive_learner is learner

    # 7) P.92 — THE regression net for this entire bug class: the declared
    # wiring registry reports ZERO unacknowledged gaps after a real boot
    # followed by a real soft_restart. Any future component that gets
    # constructed without honoring its registry entry — or a registry entry
    # added without the wiring to back it — fails the suite here instead of
    # silently shipping a dead control.
    from app.modules.ops.wiring_check import evaluate_wiring

    report = evaluate_wiring(state)
    # P.95 — this net is about WIRING regressions (is object X still
    # attached to object Y). The registry also carries "config" checks (an
    # operator setup step not yet done, e.g. no verified alert channel) and
    # "runtime" checks (live-state signals). Those legitimately report gaps
    # on a bare test fixture and have their own dedicated tests; folding
    # them in here would either weaken this assertion or force every future
    # check to be wiring-shaped.
    wiring_gaps = [g for g in report.gaps if g.get("kind", "wiring") == "wiring"]
    assert not wiring_gaps, f"wiring gaps after soft_restart: {wiring_gaps}"
    # ... and soft_restart itself cached a fresh report for the health badge.
    cached = getattr(state, "wiring_report", None)
    assert isinstance(cached, dict)
    cached_wiring = [
        g for g in (cached.get("gaps") or []) if g.get("kind", "wiring") == "wiring"
    ]
    assert not cached_wiring, cached_wiring
    # The two documented deferred gaps stay VISIBLE as acknowledged.
    acked = {g.get("key") for g in (cached.get("acknowledged") or [])}
    assert {"track_record_repo", "strategy_repo"} <= acked

    # 8) P.97 A4 — the baseline runner ticks its OWN strategy instances,
    # never the primary orchestrator's slot objects (the shared-instance
    # bug burned TURN_OF_MONTH's monthly budget + raced CALENDAR's
    # fired-events + double-stepped PAIRS' Kalman), and each baseline
    # instance is engine-scoped so its persisted state keys are
    # namespaced away from the primary's.
    br = getattr(state, "baseline_runner", None)
    assert br is not None, "DEMO boot should construct the baseline runner"
    assert br.strategies, "baseline runner has no strategies after restart"
    primary_objs = {
        id(slot.strategy) for slot in state.orchestrator.slots.values()
    }
    for s in br.strategies:
        assert id(s) not in primary_objs, (
            f"{s.id} is SHARED between the primary and baseline engines "
            "after soft_restart (P.97 A4 regression)"
        )
        assert getattr(s, "engine_scope", "") == "baseline", s.id
    for slot in state.orchestrator.slots.values():
        assert getattr(slot.strategy, "engine_scope", "") == "", (
            f"{slot.strategy.id} primary instance lost its unsuffixed scope"
        )


@pytest.mark.timeout(600)
@pytest.mark.asyncio
async def test_demo_soft_restart_clears_stale_per_strategy_throttle(app_demo):
    """P.68.A1 — the PerStrategyThrottle must not carry a stale `_throttled`
    set across a mode switch. Before P.68 the throttle kept its membership, so
    a strategy marked throttled pre-restart was 'already throttled' and its NEW
    instance (micro_throttle_mult=1.0) was never re-de-risked even in drawdown.
    After soft_restart the set must be cleared, the current slots' levers reset,
    and the mode/thresholds re-pointed."""
    from app.modules.risk.per_strategy_throttle import PerStrategyThrottle

    state = app_demo.state

    # Seed a throttle on app.state (the conviction loop's ~10-min boot delay
    # means it isn't created yet) with a stale throttled strategy + a reduced
    # lever on a current slot.
    sid = next(iter(state.orchestrator.slots))
    pst = PerStrategyThrottle(mode="PAPER")  # deliberately wrong (boot) mode
    pst._throttled.add(sid)
    pst._throttled.add("A_GHOST_STRATEGY")
    state.per_strategy_throttle = pst
    state.orchestrator.slots[sid].strategy.micro_throttle_mult = 0.75

    transport = ASGITransport(app=app_demo)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.post("/api/control/restart")
    assert r.status_code == 200, r.text

    # Same instance, re-pointed: stale set cleared, mode + thresholds = DEMO.
    pst2 = state.per_strategy_throttle
    assert pst2 is pst, "rewire replaced the throttle instead of re-pointing it"
    assert pst2._throttled == set(), "stale throttled set survived soft_restart"
    assert pst2.mode == "DEMO"
    assert (pst2.throttle_at, pst2.restore_below) == (0.20, 0.13)

    # Every current slot's lever reset to full size (so a cleared set can't
    # strand a strategy at the reduced mult).
    for s_id, slot in state.orchestrator.slots.items():
        assert getattr(slot.strategy, "micro_throttle_mult", 1.0) == 1.0, s_id
