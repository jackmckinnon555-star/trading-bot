"""Unit tests for the P.27.C DrawdownThrottle.

Drives the pure `evaluate()` logic + `apply()` side-effects against
fakes. Covers each tier, recovery counter, idempotent re-fire, kill
at level 3, and step-down behaviour.
"""
from __future__ import annotations
from types import SimpleNamespace
from typing import Any

import pytest

from app.modules.risk.drawdown_throttle import (
    DEFAULT_LEVELS,
    DrawdownThrottle,
    ThrottleDecision,
    apply_multiplier,
    compute_drawdown,
    pick_level,
)


def _row(c: float) -> SimpleNamespace:
    return SimpleNamespace(combined_pnl=c)


# ─────────────────────────── pure helpers ───────────────────────────


def test_compute_drawdown_basic():
    rows = [_row(100), _row(120), _row(110), _row(90)]
    dd, peak = compute_drawdown(rows)
    assert peak == 120
    # (120 - 90) / 120 = 0.25
    assert abs(dd - 0.25) < 1e-9


def test_compute_drawdown_no_rows():
    assert compute_drawdown([]) == (0.0, 0.0)


def test_compute_drawdown_negative_peak_returns_zero_dd():
    rows = [_row(-10), _row(-20)]
    dd, peak = compute_drawdown(rows)
    assert dd == 0.0
    assert peak == -10


def test_compute_drawdown_skips_none_rows():
    rows = [_row(100), SimpleNamespace(combined_pnl=None), _row(90)]
    dd, peak = compute_drawdown(rows)
    assert peak == 100
    assert abs(dd - 0.10) < 1e-9


def test_compute_drawdown_caps_at_one_when_current_negative():
    """P.46.G — when current combined_pnl crosses zero into negative
    territory and peak is small positive, the raw formula
    (peak - current) / peak can exceed 1.0. This is the exact bug
    the operator hit: peak=$102.35, current=-$36.46, raw dd=1.356
    (135.6%). The throttle's 10% threshold then false-fired the kill
    every boot. The cap pulls absurd values down to 1.0."""
    rows = [_row(102.35), _row(50.0), _row(-36.46)]
    dd, peak = compute_drawdown(rows)
    assert peak == 102.35
    assert dd == 1.0  # capped


def test_compute_drawdown_caps_with_extreme_negative():
    """An extremely negative current still caps at 1.0 — no NaN/Inf."""
    rows = [_row(10), _row(-1_000_000)]
    dd, _peak = compute_drawdown(rows)
    assert dd == 1.0


# ─────────────────────────── P.46.H — equity-based DD math ───────────────────────────


def test_compute_drawdown_equity_correctness_operator_scenario():
    """The operator hit peak_pnl=+$30, current_pnl=-$56 with $10k
    starting equity. Old PnL math: 284% (capped to 100%). New equity
    math: peak_account=$10030.50, current_account=$9943.93, DD≈0.86%."""
    from app.modules.risk.drawdown_throttle import compute_drawdown_equity
    rows = [_row(30.50), _row(-56.07)]
    dd, peak_acct, curr_acct = compute_drawdown_equity(
        rows, starting_equity=10_000.0,
    )
    assert peak_acct == 10_030.50
    assert curr_acct == 9_943.93
    # (10030.50 - 9943.93) / 10030.50 = 0.00863
    assert abs(dd - 0.00863) < 0.001


def test_compute_drawdown_equity_never_exceeds_one():
    """Even extreme losses cap at 100% (math invariant on equity)."""
    from app.modules.risk.drawdown_throttle import compute_drawdown_equity
    rows = [_row(1000), _row(-50_000)]
    dd, _peak, _curr = compute_drawdown_equity(
        rows, starting_equity=10_000.0,
    )
    assert dd <= 1.0


def test_compute_drawdown_equity_falls_back_to_pnl_when_starting_zero():
    """Legacy compatibility: starting_equity=0 uses old PnL math."""
    from app.modules.risk.drawdown_throttle import compute_drawdown_equity
    rows = [_row(100), _row(95)]
    dd, peak, curr = compute_drawdown_equity(rows, starting_equity=0.0)
    assert abs(dd - 0.05) < 1e-9
    assert peak == 100
    assert curr == 95


# ─────────────────────────── P.46.H — guards ───────────────────────────


def test_throttle_skips_when_peak_below_starting():
    """P.46.H — operator's scenario: peak_account_value = starting +
    a tiny gain. The throttle must NOT fire tier-3 on this.
    Returns STAY with reason `peak_below_starting`."""
    t = DrawdownThrottle(
        equity_repo=None,
        engine_state_repo=None,
        starting_equity=10_000.0,
        min_peak_fraction=1.005,  # peak must be > $10,050 to count
        min_history_rows=2,  # bypass the history guard
    )
    # Account peak = 10030, current = 9943 — both below 10050 threshold.
    rows = [_row(30), _row(-56)]
    out = t.evaluate(rows, prior_state={}, current_sleeves={"A": 0.20})
    assert out.kind == "STAY"
    assert any("peak_below_starting" in r for r in out.reasons)


def test_throttle_skips_when_history_thin():
    """With <min_history_rows of equity rows, the curve is too sparse
    to derive a reliable DD. STAY."""
    t = DrawdownThrottle(
        equity_repo=None,
        engine_state_repo=None,
        starting_equity=10_000.0,
        min_history_rows=12,
        min_peak_fraction=0.0,
    )
    rows = [_row(0), _row(-100)]  # only 2 rows
    out = t.evaluate(rows, prior_state={}, current_sleeves={"A": 0.20})
    assert out.kind == "STAY"
    assert any("insufficient_history" in r for r in out.reasons)


# ─────────────────────────── P.46.H — DEMO_LEVELS + cooldown ───────────────────────────


def test_demo_levels_used_in_demo_mode():
    """P.60.A — DEMO and PAPER both use the looser 20/35/50% ladder;
    only LIVE keeps the real-money 5/8/10%."""
    from app.modules.risk.drawdown_throttle import (
        DEFAULT_LEVELS,
        DEMO_LEVELS,
        PAPER_LEVELS,
    )
    t_demo = DrawdownThrottle(
        equity_repo=None, engine_state_repo=None, mode="DEMO",
    )
    t_paper = DrawdownThrottle(
        equity_repo=None, engine_state_repo=None, mode="PAPER",
    )
    t_live = DrawdownThrottle(
        equity_repo=None, engine_state_repo=None, mode="LIVE",
    )
    assert tuple(t_demo.levels) == DEMO_LEVELS
    assert tuple(t_paper.levels) == PAPER_LEVELS
    assert tuple(t_live.levels) == DEFAULT_LEVELS
    # DEMO + PAPER tier-1 threshold is 20%; LIVE's is 5%.
    assert t_demo.levels[0].pct_drawdown == 0.20
    assert t_paper.levels[0].pct_drawdown == 0.20
    assert t_live.levels[0].pct_drawdown == 0.05


def test_post_override_cooldown_prevents_immediate_refire():
    """After RECOVERY_OPERATOR_OVERRIDE, throttle must NOT re-fire on
    the same equity history within the cooldown window."""
    from datetime import UTC, datetime, timedelta
    t = DrawdownThrottle(
        equity_repo=None,
        engine_state_repo=None,
        starting_equity=0.0,
        min_history_rows=2,
        min_peak_fraction=0.0,
    )
    # 5% DD on the rows
    rows = [_row(100), _row(95)]
    # Prior state: operator just overrode 10 minutes ago.
    future = (datetime.now(UTC) + timedelta(minutes=20)).isoformat()
    prior = {
        "override_until_ts": future,
        "override_until_peak": 100,
        "active_level": None,
    }
    out = t.evaluate(rows, prior_state=prior, current_sleeves={"A": 0.20})
    assert out.kind == "STAY"
    assert any("post_override_cooldown" in r for r in out.reasons)


def test_post_override_cooldown_lifts_after_expiry():
    """Cooldown ts in the past → throttle re-eligible to fire."""
    from datetime import UTC, datetime, timedelta
    t = DrawdownThrottle(
        equity_repo=None,
        engine_state_repo=None,
        starting_equity=0.0,
        min_history_rows=2,
        min_peak_fraction=0.0,
        levels=DEFAULT_LEVELS,  # P.60.A — pin the 5/8/10 ladder
    )
    rows = [_row(100), _row(95)]  # 5% DD
    # Cooldown expired 5 minutes ago.
    past = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    prior = {
        "override_until_ts": past,
        "override_until_peak": 100,
        "active_level": None,
    }
    out = t.evaluate(rows, prior_state=prior, current_sleeves={"A": 0.20})
    # Cooldown lifted → tier-1 engages.
    assert out.kind == "ENGAGE_LEVEL_N"


@pytest.mark.asyncio
async def test_apply_kill_audit_payload_has_rich_context():
    """P.46.H — every fire audit row carries peak_account/current_account
    /starting_equity/absolute_loss/threshold_levels so the operator
    sees the math in plain English without DB archaeology."""
    state = _FakeStateRepo()
    audit = _FakeAudit()
    t = DrawdownThrottle(
        equity_repo=None,
        engine_state_repo=state,
        audit_logger=audit,
        sleeve_setter=lambda sid, sl: None,
        kill_switch=_FakeKillSwitch(),
        starting_equity=10_000.0,
        mode="DEMO",
        min_history_rows=2,
        min_peak_fraction=0.0,
    )
    kill_level = t.levels[2]  # DRAWDOWN_KILL
    decision = ThrottleDecision(
        kind="ENGAGE_LEVEL_N",
        new_level=kill_level,
        prior_level=t.levels[1],
        current_dd_pct=0.55,
        peak_combined_pnl=10_500.0,  # equity-based: peak account
        consecutive_recovery_evals=0,
        pre_throttle_sleeves={"A": 0.20},
        new_sleeves={"A": 0.0},
    )
    await t.apply(decision)
    skipped = [
        r for r in audit.records
        if r["action"] == "DRAWDOWN_KILL_SKIPPED_DEMO"
    ]
    assert skipped, "DRAWDOWN_KILL_SKIPPED_DEMO audit row missing"
    p = skipped[0]["payload"]
    assert p["peak_account_value"] == 10_500.00
    assert p["starting_equity"] == 10_000.00
    assert p["mode"] == "DEMO"
    assert isinstance(p["threshold_levels"], list)
    assert any(lv["name"] == "DRAWDOWN_KILL" for lv in p["threshold_levels"])


def test_pick_level_below_threshold():
    assert pick_level(0.03) is None


def test_pick_level_at_first_threshold():
    lvl = pick_level(0.05)
    assert lvl is not None
    assert lvl.name == "DRAWDOWN_THROTTLE_50PCT"


def test_pick_level_at_kill():
    lvl = pick_level(0.12)
    assert lvl is not None
    assert lvl.name == "DRAWDOWN_KILL"


def test_pick_level_picks_most_severe():
    """At 9% DD, level 2 should win (8% threshold)."""
    lvl = pick_level(0.09)
    assert lvl is not None
    assert lvl.name == "DRAWDOWN_THROTTLE_25PCT"


def test_apply_multiplier_halves_sleeves():
    out = apply_multiplier({"a": 0.20, "b": 0.30}, multiplier=0.5)
    assert out == {"a": 0.10, "b": 0.15}


def test_apply_multiplier_floors_at_zero():
    out = apply_multiplier({"a": 0.20}, multiplier=-1.0)
    assert out["a"] == 0.0


# ─────────────────────────── fakes for evaluate/apply ───────────────


class _FakeEquityRepo:
    def __init__(self, rows: list[Any]):
        self._rows = list(rows)

    async def list_recent(self, *, limit: int = 100):
        return list(self._rows)


class _FakeStateRepo:
    def __init__(self, store: dict[str, Any] | None = None) -> None:
        self.store: dict[str, Any] = dict(store or {})

    async def get(self, key: str):
        return self.store.get(key)

    async def set(self, key: str, value):
        self.store[key] = value


class _FakeAudit:
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

    async def record(self, *, action, user, payload):
        self.records.append({"action": action, "user": user, "payload": payload})


class _FakeKillSwitch:
    def __init__(self) -> None:
        self.engaged: list[str] = []

    def engage(self, *, reason: str = "") -> None:
        self.engaged.append(reason)


# ─────────────────────────── evaluate ───────────────────────────


def _throttle(**kwargs) -> DrawdownThrottle:
    """P.46.H — existing tests test the tier logic with combined_pnl
    values like (100, 95) and expect old PnL-based DD math (5%).
    Disable the new minimum-history (12 rows) + minimum-peak (0.5%
    above starting) guards so the tier logic stays testable in
    isolation. Set starting_equity=0 so compute_drawdown_equity
    falls back to the original PnL math (preserves test
    expectations exactly)."""
    base = dict(
        equity_repo=None,
        engine_state_repo=None,
        starting_equity=0.0,
        min_history_rows=2,
        min_peak_fraction=0.0,
        # P.60.A — these tests exercise the 5/8/10 tier MECHANICS. PAPER
        # now defaults to the looser 20/35/50 ladder, so pin the real-money
        # DEFAULT_LEVELS explicitly here to keep the tier-transition
        # assertions valid (mode→levels mapping is covered separately by
        # test_demo_levels_used_in_demo_mode).
        levels=DEFAULT_LEVELS,
    )
    base.update(kwargs)
    return DrawdownThrottle(**base)


# ───────────── P.60 readiness — sleeve_setter wiring (was inert) ─────────────


@pytest.mark.asyncio
async def test_set_sleeves_applies_via_orchestrator_slot_setter():
    """The throttle de-risks by writing `slot.strategy.sleeve_pct` — the field
    the orchestrator sizes from. Uses a REAL StrategySlot (slots=True) so that
    writing the WRONG attribute (`slot.sleeve_pct`) raises AttributeError and
    fails this test — the p41.9.4 regression a SimpleNamespace mock masked."""
    from app.modules.strategies.orchestrator import StrategySlot

    slots = {
        "MOMENTUM_V2": StrategySlot(strategy=SimpleNamespace(sleeve_pct=0.20)),
        "ORB_BREAKOUT": StrategySlot(strategy=SimpleNamespace(sleeve_pct=0.15)),
    }
    orch = SimpleNamespace(slots=slots)

    async def _setter(sid: str, sleeve: float) -> None:
        slot = orch.slots.get(sid)
        if slot is not None:
            slot.strategy.sleeve_pct = float(sleeve)

    t = _throttle(sleeve_setter=_setter)
    await t._set_sleeves({"MOMENTUM_V2": 0.05, "ORB_BREAKOUT": 0.0})

    assert slots["MOMENTUM_V2"].strategy.sleeve_pct == pytest.approx(0.05)
    assert slots["ORB_BREAKOUT"].strategy.sleeve_pct == pytest.approx(0.0)


@pytest.mark.asyncio
async def test_set_sleeves_with_no_setter_does_not_raise():
    """A None setter must fall back to engine_state (or no-op when that's also
    None) — never raise on the risk-control path."""
    t = _throttle(sleeve_setter=None)
    await t._set_sleeves({"X": 0.05})  # must not raise


@pytest.mark.asyncio
async def test_run_once_actually_reduces_real_strategy_sleeve_end_to_end():
    """p41.9.4 END-TO-END: a REAL StrategySlot (slots=True) + a WRITING setter
    through run_once. A drawdown must actually drop `strategy.sleeve_pct` from
    0.20 → 0.10. Proves the whole de-risk loop (read real sleeve → decide →
    write real sleeve) works against the production structure — the bug class
    where the setter targeted a phantom slot.sleeve_pct and silently no-op'd."""
    from app.modules.strategies.orchestrator import StrategySlot

    slot = StrategySlot(strategy=SimpleNamespace(sleeve_pct=0.20))
    orch = SimpleNamespace(slots={"MOMENTUM_V2": slot})

    async def _setter(sid: str, sl: float) -> None:
        s = orch.slots.get(sid)
        if s is not None:
            s.strategy.sleeve_pct = float(sl)

    t = DrawdownThrottle(
        equity_repo=_FakeEquityRepo([_row(100), _row(95)]),  # 5% DD
        engine_state_repo=_FakeStateRepo(),
        orchestrator=orch,
        audit_logger=_FakeAudit(),
        sleeve_setter=_setter,
        starting_equity=0.0,
        min_history_rows=2,
        min_peak_fraction=0.0,
        levels=DEFAULT_LEVELS,
    )
    decision = await t.run_once()
    assert decision.kind == "ENGAGE_LEVEL_N"
    # The REAL strategy sleeve was halved, not silently discarded.
    assert slot.strategy.sleeve_pct == pytest.approx(0.10)


def test_evaluate_no_data():
    t = _throttle()
    out = t.evaluate([], prior_state={}, current_sleeves={"X": 0.20})
    assert out.kind == "NO_DATA"


def test_evaluate_healthy_below_recovery_with_no_prior_returns_stay():
    """Healthy DD with no prior level → STAY (no engagement)."""
    t = _throttle()
    rows = [_row(100), _row(101)]
    out = t.evaluate(
        rows, prior_state={}, current_sleeves={"X": 0.20}
    )
    assert out.kind == "STAY"


def test_evaluate_engage_level_1_at_5pct():
    t = _throttle()
    # 100 peak, 95 current → 5% DD exactly.
    rows = [_row(100), _row(95)]
    out = t.evaluate(
        rows, prior_state={}, current_sleeves={"A": 0.20, "B": 0.30}
    )
    assert out.kind == "ENGAGE_LEVEL_N"
    assert out.new_level is not None
    assert out.new_level.name == "DRAWDOWN_THROTTLE_50PCT"
    assert out.new_sleeves == {"A": 0.10, "B": 0.15}
    assert out.pre_throttle_sleeves == {"A": 0.20, "B": 0.30}


def test_evaluate_escalate_level_1_to_level_2():
    """When already at level 1 and DD worsens to ≥ 8%, escalate.
    The new sleeves are 25% of pre-throttle (NOT 25% of current
    halved sleeves — compounding correctly)."""
    t = _throttle()
    rows = [_row(100), _row(91)]  # 9% DD
    prior_state = {
        "active_level": "DRAWDOWN_THROTTLE_50PCT",
        "pre_throttle_sleeves": {"A": 0.20, "B": 0.30},
    }
    out = t.evaluate(
        rows, prior_state=prior_state, current_sleeves={"A": 0.10, "B": 0.15}
    )
    assert out.kind == "ENGAGE_LEVEL_N"
    assert out.new_level is not None
    assert out.new_level.name == "DRAWDOWN_THROTTLE_25PCT"
    # 25% × pre_throttle, not 25% × current.
    assert out.new_sleeves == {"A": 0.05, "B": 0.075}


def test_evaluate_escalate_to_kill_at_10pct():
    t = _throttle()
    rows = [_row(100), _row(89)]  # 11% DD
    prior_state = {
        "active_level": "DRAWDOWN_THROTTLE_50PCT",
        "pre_throttle_sleeves": {"A": 0.20},
    }
    out = t.evaluate(
        rows, prior_state=prior_state, current_sleeves={"A": 0.10}
    )
    assert out.new_level is not None
    assert out.new_level.name == "DRAWDOWN_KILL"
    assert out.new_sleeves == {"A": 0.0}


def test_evaluate_step_down_when_dd_eases():
    """8% → 5.5% DD steps down level 2 → level 1."""
    t = _throttle()
    rows = [_row(100), _row(94.5)]  # 5.5% DD
    prior_state = {
        "active_level": "DRAWDOWN_THROTTLE_25PCT",
        "pre_throttle_sleeves": {"A": 0.20},
    }
    out = t.evaluate(
        rows, prior_state=prior_state, current_sleeves={"A": 0.05}
    )
    assert out.kind == "STEP_DOWN"
    assert out.new_level is not None
    assert out.new_level.name == "DRAWDOWN_THROTTLE_50PCT"
    # 50% × 0.20 = 0.10
    assert out.new_sleeves == {"A": 0.10}


def test_evaluate_recovery_pending_until_5_evals():
    """DD < 2% but only 1 eval — RECOVERY_PENDING, not RECOVERY."""
    t = _throttle()
    rows = [_row(100), _row(99)]  # 1% DD
    prior_state = {
        "active_level": "DRAWDOWN_THROTTLE_50PCT",
        "pre_throttle_sleeves": {"A": 0.20},
        "consecutive_recovery_evals": 0,
    }
    out = t.evaluate(
        rows, prior_state=prior_state, current_sleeves={"A": 0.10}
    )
    assert out.kind == "RECOVERY_PENDING"
    assert out.consecutive_recovery_evals == 1
    # New level still the prior level.
    assert out.new_level is not None
    assert out.new_level.name == "DRAWDOWN_THROTTLE_50PCT"


def test_evaluate_recovery_fires_after_5_evals():
    t = _throttle()
    rows = [_row(100), _row(99)]
    prior_state = {
        "active_level": "DRAWDOWN_THROTTLE_50PCT",
        "pre_throttle_sleeves": {"A": 0.20, "B": 0.30},
        "consecutive_recovery_evals": 4,  # one more eval crosses threshold
    }
    out = t.evaluate(
        rows, prior_state=prior_state, current_sleeves={"A": 0.10, "B": 0.15}
    )
    assert out.kind == "RECOVERY"
    assert out.new_level is None
    # Restores pre-throttle.
    assert out.new_sleeves == {"A": 0.20, "B": 0.30}


def test_evaluate_recovery_counter_resets_on_re_engagement():
    """If DD spikes again before recovery completes, counter resets
    and we re-engage the appropriate tier."""
    t = _throttle()
    rows = [_row(100), _row(94)]  # 6% DD
    prior_state = {
        "active_level": "DRAWDOWN_THROTTLE_50PCT",
        "pre_throttle_sleeves": {"A": 0.20},
        "consecutive_recovery_evals": 3,  # was almost recovered
    }
    out = t.evaluate(
        rows, prior_state=prior_state, current_sleeves={"A": 0.10}
    )
    assert out.kind == "STAY"
    assert out.consecutive_recovery_evals == 0


# ─────────────────────────── apply (side-effects) ───────────────────


@pytest.mark.asyncio
async def test_apply_engage_writes_audit_and_sets_sleeves():
    state = _FakeStateRepo()
    audit = _FakeAudit()
    sleeves_set: list[tuple[str, float]] = []

    async def setter(sid: str, sl: float) -> None:
        sleeves_set.append((sid, sl))

    t = DrawdownThrottle(
        equity_repo=None,
        engine_state_repo=state,
        audit_logger=audit,
        sleeve_setter=setter,
    )
    decision = ThrottleDecision(
        kind="ENGAGE_LEVEL_N",
        new_level=DEFAULT_LEVELS[0],
        prior_level=None,
        current_dd_pct=0.06,
        peak_combined_pnl=100,
        consecutive_recovery_evals=0,
        pre_throttle_sleeves={"A": 0.20},
        new_sleeves={"A": 0.10},
    )
    await t.apply(decision)
    assert sleeves_set == [("A", 0.10)]
    assert any(
        r["action"] == "DRAWDOWN_THROTTLE_50PCT" for r in audit.records
    )
    new_state = state.store["drawdown_throttle_state"]
    assert new_state["active_level"] == "DRAWDOWN_THROTTLE_50PCT"
    assert new_state["pre_throttle_sleeves"] == {"A": 0.20}


@pytest.mark.asyncio
async def test_apply_kill_engages_kill_switch():
    state = _FakeStateRepo()
    audit = _FakeAudit()
    ks = _FakeKillSwitch()

    async def setter(sid: str, sl: float) -> None:
        pass

    t = DrawdownThrottle(
        equity_repo=None,
        engine_state_repo=state,
        audit_logger=audit,
        sleeve_setter=setter,
        kill_switch=ks,
    )
    decision = ThrottleDecision(
        kind="ENGAGE_LEVEL_N",
        new_level=DEFAULT_LEVELS[2],  # DRAWDOWN_KILL
        prior_level=DEFAULT_LEVELS[1],
        current_dd_pct=0.11,
        peak_combined_pnl=100,
        consecutive_recovery_evals=0,
        pre_throttle_sleeves={"A": 0.20},
        new_sleeves={"A": 0.0},
    )
    await t.apply(decision)
    assert len(ks.engaged) == 1
    assert "drawdown_kill" in ks.engaged[0]
    assert any(r["action"] == "DRAWDOWN_KILL" for r in audit.records)


@pytest.mark.asyncio
async def test_apply_kill_demo_bypass_does_not_engage_kill_switch():
    """P.46.G — in DEMO, level-3 DRAWDOWN_KILL still throttles sleeves
    to 0 (no new positions) but DOES NOT call kill_switch.engage. The
    kill switch is a real-money safety device; in DEMO it just locks
    the operator out of their virtual session for no gain — and the
    persisted drawdown_throttle_state re-engages it on every boot."""
    state = _FakeStateRepo()
    audit = _FakeAudit()
    ks = _FakeKillSwitch()
    sleeves_set: list[tuple[str, float]] = []

    async def setter(sid: str, sl: float) -> None:
        sleeves_set.append((sid, sl))

    t = DrawdownThrottle(
        equity_repo=None,
        engine_state_repo=state,
        audit_logger=audit,
        sleeve_setter=setter,
        kill_switch=ks,
        mode="DEMO",
    )
    decision = ThrottleDecision(
        kind="ENGAGE_LEVEL_N",
        new_level=DEFAULT_LEVELS[2],  # DRAWDOWN_KILL
        prior_level=DEFAULT_LEVELS[1],
        current_dd_pct=0.11,
        peak_combined_pnl=100,
        consecutive_recovery_evals=0,
        pre_throttle_sleeves={"A": 0.20},
        new_sleeves={"A": 0.0},
    )
    await t.apply(decision)
    # CRITICAL: kill switch NOT engaged.
    assert ks.engaged == [], "kill engaged in DEMO; P.46.G bypass failed"
    # Sleeves STILL throttled to 0 — safety net intact.
    assert sleeves_set == [("A", 0.0)]
    # Audit row records the bypass.
    skipped = [
        r for r in audit.records
        if r["action"] == "DRAWDOWN_KILL_SKIPPED_DEMO"
    ]
    assert skipped, "DRAWDOWN_KILL_SKIPPED_DEMO audit row missing"


@pytest.mark.asyncio
async def test_apply_kill_paper_still_engages_kill_switch():
    """REGRESSION GUARD — PAPER mode still triggers the kill cascade."""
    state = _FakeStateRepo()
    audit = _FakeAudit()
    ks = _FakeKillSwitch()

    async def setter(sid: str, sl: float) -> None:
        pass

    t = DrawdownThrottle(
        equity_repo=None,
        engine_state_repo=state,
        audit_logger=audit,
        sleeve_setter=setter,
        kill_switch=ks,
        mode="PAPER",
    )
    decision = ThrottleDecision(
        kind="ENGAGE_LEVEL_N",
        new_level=DEFAULT_LEVELS[2],  # DRAWDOWN_KILL
        prior_level=DEFAULT_LEVELS[1],
        current_dd_pct=0.11,
        peak_combined_pnl=100,
        consecutive_recovery_evals=0,
        pre_throttle_sleeves={"A": 0.20},
        new_sleeves={"A": 0.0},
    )
    await t.apply(decision)
    assert ks.engaged == ["drawdown_kill: 0.110"]


@pytest.mark.asyncio
async def test_apply_recovery_restores_pre_throttle_sleeves():
    state = _FakeStateRepo({
        "drawdown_throttle_state": {
            "active_level": "DRAWDOWN_THROTTLE_50PCT",
            "pre_throttle_sleeves": {"A": 0.20, "B": 0.30},
            "consecutive_recovery_evals": 4,
        }
    })
    audit = _FakeAudit()
    sleeves_set: list[tuple[str, float]] = []

    async def setter(sid: str, sl: float) -> None:
        sleeves_set.append((sid, sl))

    t = DrawdownThrottle(
        equity_repo=None,
        engine_state_repo=state,
        audit_logger=audit,
        sleeve_setter=setter,
    )
    decision = ThrottleDecision(
        kind="RECOVERY",
        new_level=None,
        prior_level=DEFAULT_LEVELS[0],
        current_dd_pct=0.01,
        peak_combined_pnl=100,
        consecutive_recovery_evals=0,
        pre_throttle_sleeves={"A": 0.20, "B": 0.30},
        new_sleeves={"A": 0.20, "B": 0.30},
    )
    await t.apply(decision)
    assert sorted(sleeves_set) == [("A", 0.20), ("B", 0.30)]
    assert any(r["action"] == "DRAWDOWN_RECOVERY" for r in audit.records)
    new_state = state.store["drawdown_throttle_state"]
    assert new_state["active_level"] is None
    assert new_state["pre_throttle_sleeves"] == {}


@pytest.mark.asyncio
async def test_apply_stay_is_noop():
    state = _FakeStateRepo()
    audit = _FakeAudit()
    t = DrawdownThrottle(
        equity_repo=None, engine_state_repo=state, audit_logger=audit
    )
    decision = ThrottleDecision(
        kind="STAY",
        new_level=None,
        prior_level=None,
        current_dd_pct=0.01,
        peak_combined_pnl=100,
        consecutive_recovery_evals=0,
    )
    await t.apply(decision)
    # No state write, no audit row.
    assert state.store == {}
    assert audit.records == []


# ─────────────────────────── run_once orchestration ─────────────────


@pytest.mark.asyncio
async def test_run_once_pulls_equity_and_evaluates():
    rows = [_row(100), _row(95)]  # 5% DD
    state = _FakeStateRepo()
    audit = _FakeAudit()
    sleeves_set: list[tuple[str, float]] = []

    async def setter(sid: str, sl: float) -> None:
        sleeves_set.append((sid, sl))

    # p41.9.4 — mirror the REAL StrategySlot: the sleeve lives on
    # slot.strategy.sleeve_pct, not on the slot itself.
    orch = SimpleNamespace(
        slots={
            "MOMENTUM_V2": SimpleNamespace(
                strategy=SimpleNamespace(sleeve_pct=0.20)
            ),
            "CALENDAR_SEASONALITY": SimpleNamespace(
                strategy=SimpleNamespace(sleeve_pct=0.30)
            ),
        }
    )
    t = DrawdownThrottle(
        equity_repo=_FakeEquityRepo(rows),
        engine_state_repo=state,
        orchestrator=orch,
        audit_logger=audit,
        sleeve_setter=setter,
        # P.46.H — use legacy PnL math + disable new guards so this
        # test continues to assert the tier logic in isolation.
        starting_equity=0.0,
        min_history_rows=2,
        min_peak_fraction=0.0,
        levels=DEFAULT_LEVELS,  # P.60.A — pin the 5/8/10 ladder
    )
    decision = await t.run_once()
    assert decision.kind == "ENGAGE_LEVEL_N"
    assert decision.new_level is not None
    assert decision.new_level.name == "DRAWDOWN_THROTTLE_50PCT"
    # Both sleeves halved.
    assert ("MOMENTUM_V2", 0.10) in sleeves_set
    assert ("CALENDAR_SEASONALITY", 0.15) in sleeves_set
