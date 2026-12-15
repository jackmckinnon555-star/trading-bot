"""P.91 Batch 4 — regression pins for the adversarial-review findings.

The review ran 5 finder dimensions x 2 skeptics each over the Batch-4 diff.
These pin the fixes for everything that survived verification:

  R1 (CRITICAL) — an AUTOMATED LIVE stand-down (Tier-3 lifecycle auto-disable,
      LLM cost governor, emit-storm watchdog, approved self-refine disable)
      only mutated in-memory slot state, so the persisted operator arming
      record still said `enabled: True` and the next boot / ~2h keep-alive
      relaunch REPLAYED it back on. Real money resumed ~2h after a safety
      control switched it off, with the audit trail reading as a legitimate
      replay. Now the stand-down is PERSISTED and the replay leaves it off.
  R3 — realized (per-trade) vs backtest (annualized) Sharpe were divided as a
      ratio: different units, which deflated every ratio by ~sqrt(trades/yr)
      and made criterion 4 unsatisfiable for any normal-cadence strategy.
      Criterion 4 now compares annualized-to-annualized, built from a DAILY
      series with the harness's own formula.
  R4 — the PAPER window was all-time, so a year-stale record satisfied both
      "30 paper days" and "30 trades".
  R5 — an unreadable breaker history returned 0 ("none fired"), SATISFYING a
      real-money criterion. It now fails closed.

R2 (replay honours the alert-channel gate) is pinned in
`test_live_boot_replay.py`; R6 (reconciler mode tagging) and R7
(allow_shorts revoke) have their own pins alongside their subjects.
"""
from __future__ import annotations

import asyncio
import statistics as st
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.modules.strategies.live_enable import (
    LIVE_OVERRIDES_KEY,
    is_safety_disable_reason,
    make_live_disable_sink,
    record_live_safety_disable,
)
from app.modules.strategies.orchestrator import (
    OPTIONS_ROUTING_UNAVAILABLE,
    StrategyOrchestrator,
    StrategySlot,
)
from app.modules.strategies.promotion_gate import (
    PromotionGate,
    PromotionPolicy,
    StrategyPromotionInputs,
)
from app.modules.strategies.promotion_inputs import (
    BREAKER_FIRES_UNKNOWN,
    PaperRecord,
    count_breaker_fires,
)


class _ES:
    def __init__(self, **initial):
        self.d: dict = dict(initial)

    async def get(self, key):
        return self.d.get(key)

    async def set(self, key, value):
        self.d[key] = value


class _Audit:
    def __init__(self):
        self.rows: list[tuple[str, dict]] = []

    async def record(self, *, action, user, payload):
        self.rows.append((action, payload))

    def actions(self):
        return [a for a, _ in self.rows]


class _Strat:
    requires: list = []
    sleeve_pct = 0.1
    timeframe = "MULTI_DAY"
    requires_options_routing = False
    requires_shorting = False

    def __init__(self, sid):
        self.id = sid

    def health(self):
        return {}


def _orch(sid: str = "A", *, enabled: bool = True) -> StrategyOrchestrator:
    o = StrategyOrchestrator.__new__(StrategyOrchestrator)
    o.slots = {sid: StrategySlot(strategy=_Strat(sid), enabled=enabled)}
    o.on_disable = None
    return o


def _armed_state(sid: str = "A", *, audit=None, override: bool = True):
    es = _ES(**{
        LIVE_OVERRIDES_KEY: {
            sid: {
                "enabled": True,
                "override": override,
                "reasons": [],
                "at": datetime.now(UTC).isoformat(),
                "user": "operator",
            }
        }
    })
    return SimpleNamespace(
        settings=SimpleNamespace(mode="LIVE"),
        orchestrator=_orch(sid),
        engine_state_repo=es,
        audit_logger=audit if audit is not None else _Audit(),
        live_ramp=None,
    )


def _inp(**over) -> StrategyPromotionInputs:
    now = over.pop("now", None) or datetime.now(UTC)
    base = dict(
        strategy_id="A",
        paper_start_date=now - timedelta(days=40),
        paper_trades_count=40,
        realized_sharpe=0.5,
        realized_sharpe_annualized=0.9,
        realized_slippage_bps_p50=4.0,
        backtest_sharpe=0.9,
        backtest_slippage_bps_estimate=None,
        breaker_fires_in_window=0,
        now=now,
    )
    base.update(over)
    return StrategyPromotionInputs(**base)


# ───────────────────── R1 — safety disables must persist ─────────────────────


def test_r1_safety_vs_bookkeeping_reason_classification():
    """An automated stand-down persists; registry/replay bookkeeping and
    STRUCTURAL reasons (re-derived at every registration) do not."""
    for safety in (
        "tier3_auto_disable: rolling drawdown",
        "llm_cost_governor: 30d cap",
        "emit_storm",
        "hitl_disable: self_refine",
        "operator",
    ):
        assert is_safety_disable_reason(safety) is True, safety
    for bookkeeping in (
        "live_operator_enable_required",
        "restored_operator_override",
        "live_replay_refused",
        OPTIONS_ROUTING_UNAVAILABLE,
        "requires_shorting: LIVE is long-only",
        None,
        "",
    ):
        assert is_safety_disable_reason(bookkeeping) is False, bookkeeping


@pytest.mark.asyncio
async def test_r1_tier3_auto_disable_is_persisted_so_replay_cannot_rearm():
    audit = _Audit()
    state = _armed_state(audit=audit)
    ok = await record_live_safety_disable(
        state, "A", reason="tier3_auto_disable: rolling drawdown"
    )
    assert ok is True
    entry = state.engine_state_repo.d[LIVE_OVERRIDES_KEY]["A"]
    # the arming record is flipped OFF — the replay's `want` is now False
    assert entry["enabled"] is False
    assert entry["disabled_by"] == "auto"
    assert "tier3_auto_disable" in entry["disable_reason"]
    # the ORIGINAL arming metadata is kept for the audit trail
    assert entry["armed_at"] is not None and entry["override"] is True
    assert "STRATEGY_DISABLED_LIVE" in audit.actions()


@pytest.mark.asyncio
async def test_r1_bookkeeping_disable_never_erases_the_arming_record():
    """The registry disables everything at LIVE boot and the replay may refuse
    a restore — neither is a safety fact, so neither may wipe operator intent
    (otherwise one stale alert stamp would silently un-arm forever)."""
    state = _armed_state()
    for reason in ("live_operator_enable_required", "live_replay_refused"):
        assert await record_live_safety_disable(state, "A", reason=reason) is False
        assert state.engine_state_repo.d[LIVE_OVERRIDES_KEY]["A"]["enabled"] is True


@pytest.mark.asyncio
async def test_r1_unarmed_strategy_is_a_noop():
    state = _armed_state()
    state.engine_state_repo.d[LIVE_OVERRIDES_KEY]["A"]["enabled"] = False
    assert await record_live_safety_disable(state, "A", reason="operator") is False
    assert await record_live_safety_disable(state, "ZZZ", reason="operator") is False


@pytest.mark.asyncio
async def test_r1_orchestrator_sink_fires_on_every_disable_path():
    """The hook lives on `disable()` itself, so a NEW automated disable path
    added later persists without anyone having to remember to call it."""
    state = _armed_state()
    orch = state.orchestrator
    orch.on_disable = make_live_disable_sink(state)
    orch.disable("A", reason="tier3_auto_disable: dd")
    # the sink schedules the persist on the running loop
    for _ in range(4):
        await asyncio.sleep(0)
    assert state.engine_state_repo.d[LIVE_OVERRIDES_KEY]["A"]["enabled"] is False


def test_r1_sink_exception_never_breaks_containment():
    """A persist bug must not stop the in-memory disable — containment first."""
    orch = _orch()

    def _boom(sid, reason):
        raise RuntimeError("engine_state down")

    orch.on_disable = _boom
    assert orch.disable("A", reason="tier3_auto_disable: dd") is True
    assert orch.slots["A"].enabled is False


# ───────────────────── R3 — annualized-vs-annualized ─────────────────────


def test_r3_realized_annualized_uses_daily_series_not_a_cadence_estimate():
    """Parity with `scripts/backtest.py::_annualize_sharpe` over a daily
    series — NOT `per_trade x sqrt(trades_per_year)`, which would inflate a
    lucky month and re-introduce an estimate the module promises not to make."""
    series = [10.0 if d % 2 else -2.0 for d in range(1, 11)]
    rec = PaperRecord(strategy_id="A", n=10)
    rec.pnls = list(series)
    rec.daily_pnl = [(f"2026-08-{d:02d}", series[d - 1]) for d in range(1, 11)]
    expected = (st.mean(series) / st.pstdev(series)) * (252.0 ** 0.5)
    assert rec.realized_sharpe_annualized == pytest.approx(round(expected, 4))


def test_r3_too_few_trading_days_abstains_rather_than_guessing():
    rec = PaperRecord(strategy_id="A", n=4)
    rec.pnls = [5.0, -1.0, 5.0, -1.0]
    rec.daily_pnl = [("2026-08-03", 5.0), ("2026-08-04", -1.0)]
    assert rec.realized_sharpe_annualized is None

    d = PromotionGate(PromotionPolicy()).can_promote(
        _inp(realized_sharpe=0.4, realized_sharpe_annualized=None)
    )
    assert "realized_sharpe_not_annualizable_yet" in d.reasons
    # ...and it never emits the old apples-to-oranges ratio reason
    assert not any("realized_sharpe_below_ratio" in r for r in d.reasons)


def test_r3_ratio_reason_names_both_annualized_numbers():
    d = PromotionGate(PromotionPolicy()).can_promote(
        _inp(realized_sharpe_annualized=0.2, backtest_sharpe=0.9)
    )
    assert d.allowed is False
    hit = [r for r in d.reasons if "realized_sharpe_below_ratio" in r]
    assert hit and "annualized" in hit[0] and "backtest" in hit[0]


# ───────────────────── R4 — the paper record must be recent ─────────────────


def test_r4_year_stale_paper_record_is_refused():
    now = datetime.now(UTC)
    d = PromotionGate(PromotionPolicy()).can_promote(
        _inp(
            now=now,
            paper_start_date=now - timedelta(days=420),
            paper_trades_count=80,
            paper_last_exit=now - timedelta(days=365),  # a YEAR ago
        )
    )
    assert d.allowed is False
    assert any("paper_record_stale" in r for r in d.reasons)


def test_r4_recent_record_passes_and_unknown_last_exit_does_not_block():
    now = datetime.now(UTC)
    gate = PromotionGate(PromotionPolicy())
    assert gate.can_promote(
        _inp(now=now, paper_last_exit=now - timedelta(days=2))
    ).allowed is True
    # unknown last exit -> the criterion abstains (pre-review behaviour)
    assert gate.can_promote(_inp(now=now)).allowed is True


# ───────────────────── R5 — breaker history fails CLOSED ─────────────────────


@pytest.mark.asyncio
async def test_r5_unreadable_breaker_history_fails_closed():
    now = datetime.now(UTC)

    class _Boom:
        async def range(self, **kw):
            raise RuntimeError("db locked")

    assert await count_breaker_fires(None, strategy_id="A", now=now) == BREAKER_FIRES_UNKNOWN
    assert await count_breaker_fires(_Boom(), strategy_id="A", now=now) == BREAKER_FIRES_UNKNOWN

    d = PromotionGate(PromotionPolicy()).can_promote(
        _inp(now=now, breaker_fires_in_window=BREAKER_FIRES_UNKNOWN)
    )
    assert d.allowed is False and "breaker_history_unavailable" in d.reasons


@pytest.mark.asyncio
async def test_r5_readable_clean_history_still_passes():
    """The fix must not make a genuinely clean history unpassable."""
    now = datetime.now(UTC)

    class _Clean:
        async def range(self, **kw):
            return []

    assert await count_breaker_fires(_Clean(), strategy_id="A", now=now) == 0
    assert PromotionGate(PromotionPolicy()).can_promote(
        _inp(now=now, breaker_fires_in_window=0)
    ).allowed is True


# ───── R7 — revoking allow_shorts must stand armed short strategies DOWN ────


@pytest.mark.asyncio
async def test_r7_revoking_allow_shorts_disables_an_armed_short_strategy():
    """Nothing on the LIVE submit path re-checks `allow_shorts` per strategy
    (the orchestrator veto only inspects `proposal.side == "SELL"`) and
    `structural_blockers` is evaluated on demand, so a strategy armed while
    shorting was allowed kept trading real money after the operator revoked
    the posture. The PUT now stands it down through `guarded_disable` (which
    also pauses the ramp and persists the stand-down)."""
    from app.api.risk import LiveLimitsIn, put_live_limits
    from app.modules.risk.live_ceilings import LiveCeilingConfig

    class _ShortStrat(_Strat):
        requires_shorting = True

    orch = StrategyOrchestrator.__new__(StrategyOrchestrator)
    orch.slots = {
        "PAIRS": StrategySlot(strategy=_ShortStrat("PAIRS"), enabled=True),
        "LONGONLY": StrategySlot(strategy=_Strat("LONGONLY"), enabled=True),
    }
    orch.on_disable = None

    cfg = LiveCeilingConfig()
    cfg.allow_shorts = True
    audit = _Audit()
    es = _ES(**{
        LIVE_OVERRIDES_KEY: {
            "PAIRS": {"enabled": True, "override": True, "at": "2026-08-01T00:00:00+00:00"}
        }
    })
    state = SimpleNamespace(
        settings=SimpleNamespace(mode="LIVE"),
        orchestrator=orch,
        engine_state_repo=es,
        audit_logger=audit,
        live_ramp=None,
        live_ceiling_config=cfg,
        intraday_margin=None,
        alpaca=None,
    )
    req = SimpleNamespace(app=SimpleNamespace(state=state))

    out = await put_live_limits(LiveLimitsIn(allow_shorts=False), req)

    assert out["limits"]["allow_shorts"] is False
    assert orch.slots["PAIRS"].enabled is False, "armed short strategy still running"
    assert orch.slots["LONGONLY"].enabled is True, "long-only strategy must be untouched"
    # the stand-down is persisted, so a restart cannot replay it back on
    assert es.d[LIVE_OVERRIDES_KEY]["PAIRS"]["enabled"] is False
    # ...and it is visible to the operator
    assert "STRATEGY_DISABLED_LIVE" in audit.actions()
    changed = [p for a, p in audit.rows if a == "LIVE_LIMITS_CHANGED"]
    assert changed and changed[0]["shorts_revoked_stood_down"] == ["PAIRS"]


@pytest.mark.asyncio
async def test_r7_no_standdown_when_shorts_were_already_off_or_mode_is_not_live():
    """The stand-down fires only on a TRUE->FALSE transition in LIVE — an
    unrelated limits edit must never disable anything."""
    from app.api.risk import LiveLimitsIn, put_live_limits
    from app.modules.risk.live_ceilings import LiveCeilingConfig

    class _ShortStrat(_Strat):
        requires_shorting = True

    for mode, start_allow in (("LIVE", False), ("PAPER", True)):
        orch = StrategyOrchestrator.__new__(StrategyOrchestrator)
        orch.slots = {"PAIRS": StrategySlot(strategy=_ShortStrat("PAIRS"), enabled=True)}
        orch.on_disable = None
        cfg = LiveCeilingConfig()
        cfg.allow_shorts = start_allow
        state = SimpleNamespace(
            settings=SimpleNamespace(mode=mode),
            orchestrator=orch,
            engine_state_repo=_ES(),
            audit_logger=_Audit(),
            live_ramp=None,
            live_ceiling_config=cfg,
            intraday_margin=None,
            alpaca=None,
        )
        req = SimpleNamespace(app=SimpleNamespace(state=state))
        await put_live_limits(LiveLimitsIn(allow_shorts=False, max_trades_per_day=7), req)
        assert orch.slots["PAIRS"].enabled is True, (mode, start_allow)


@pytest.mark.asyncio
async def test_r1_operator_disable_is_attributed_to_the_operator_not_auto():
    """`guarded_disable` persists the stand-down itself, so it suppresses the
    automatic sink for the duration — otherwise both write and an OPERATOR
    action could end up labelled `disabled_by: "auto"` in the audit trail."""
    from app.modules.strategies.live_enable import guarded_disable

    audit = _Audit()
    state = _armed_state(audit=audit)
    state.orchestrator.on_disable = make_live_disable_sink(state)

    assert bool(
        await guarded_disable(state, "A", reason="operator", user="operator")
    ) is True
    for _ in range(4):
        await asyncio.sleep(0)

    entry = state.engine_state_repo.d[LIVE_OVERRIDES_KEY]["A"]
    assert entry["enabled"] is False
    assert entry.get("disabled_by") != "auto"
    assert entry["disable_reason"] == "operator"
    rows = [p for a, p in audit.rows if a == "STRATEGY_DISABLED_LIVE"]
    assert len(rows) == 1, "the sink must not double-audit an operator disable"
    assert rows[0].get("disabled_by") != "auto"
