"""P.100 C5-C9 — sizing correctness before any strategy is armed.

C5. The LIVE ramp was a sizing BASE, not a ceiling. `vol_mult` (clipped to
2.0 in LIVE) could lift week-one's 0.25% to 0.50% of equity on a quiet-tape
name with a wide stop — double the cap the ramp exists to impose. The
SmartSizer docstring stated the opposite of what the code did.

C6. The fixed-quantity branch never applied the ramp percentage at all.

C8. An exception while evaluating the entry gates left the verdict None and
the proposal proceeded — fail-open, on the real-money path.

C9. `drawdown_throttle_state` is a single global key, so a PAPER-engaged
throttle silently no-opped the LIVE tier.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.modules.risk.sizing import HistoricalStats
from app.modules.risk.smart_sizer import SmartSizer, SmartSizerInputs


def _inp(**kw):
    base = dict(
        symbol="SPY",
        side="BUY",
        entry_price=100.0,
        atr14=1.0,
        equity=100_000.0,
        five_day_adv_shares=10_000_000.0,
        realized_vol_20d_pct=0.05,  # quiet tape -> vol_mult wants to UPSIZE
        portfolio_dd_from_peak_pct=0.0,
        correlation_with_book=0.0,
        history=HistoricalStats(),
    )
    base.update(kw)
    return SmartSizerInputs(**base)


# ─────────────── C5 — the ramp is a CEILING, not a starting point ─────────


def test_vol_mult_can_lift_the_base_without_a_ceiling():
    """Pins the behaviour the ceiling exists to stop: at week one's 0.25%
    the quiet-tape multiplier alone reaches 0.50% of equity."""
    s = SmartSizer(vol_mult_clip_hi=2.0)
    est = s.estimate(_inp(base_risk_pct_override=0.0025))
    assert est["vol_mult"] > 1.0
    assert est["effective_risk_per_trade_pct"] > 0.0025


def test_the_ceiling_binds_after_every_multiplier():
    s = SmartSizer(vol_mult_clip_hi=2.0)
    est = s.estimate(
        _inp(base_risk_pct_override=0.0025, risk_pct_ceiling=0.0025)
    )
    assert est["effective_risk_per_trade_pct"] == pytest.approx(0.0025)
    assert est["risk_pct_ceiling"] == pytest.approx(0.0025)


def test_the_ceiling_never_lifts_a_smaller_size():
    """Shrink-only: a de-risked plan stays de-risked."""
    s = SmartSizer(vol_mult_clip_hi=2.0)
    est = s.estimate(
        _inp(
            base_risk_pct_override=0.0025,
            risk_mult=0.25,  # probation / sleeve cut
            risk_pct_ceiling=0.0025,
        )
    )
    assert est["effective_risk_per_trade_pct"] < 0.0025


def test_the_sized_plan_honours_the_ceiling():
    """`estimate()` and `size()` must not disagree — the diagnostic is what
    the operator reads when the decision looks wrong."""
    s = SmartSizer(vol_mult_clip_hi=2.0)
    uncapped = s.size(_inp(base_risk_pct_override=0.0025))
    capped = s.size(_inp(base_risk_pct_override=0.0025, risk_pct_ceiling=0.0025))
    assert uncapped is not None and capped is not None
    assert capped.qty < uncapped.qty


def test_no_ceiling_leaves_paper_sizing_untouched():
    """Deliberately a SEPARATE field from `base_risk_pct_override`, which
    PAPER also uses — PAPER must be byte-identical."""
    s = SmartSizer()
    a = s.size(_inp())
    b = s.size(_inp(risk_pct_ceiling=None))
    assert a is not None and b is not None
    assert a.qty == b.qty


def test_a_zero_ceiling_refuses_to_size():
    s = SmartSizer()
    assert s.size(_inp(risk_pct_ceiling=0.0)) is None


# ───────────── C5 backstop — a per-trade risk cap on the config ───────────


def test_live_ceilings_reject_a_trade_over_the_per_trade_risk_cap():
    from app.modules.risk.live_ceilings import LiveCeilingConfig, check_live_ceilings

    cfg = LiveCeilingConfig(max_risk_pct_per_trade=0.005)
    out = check_live_ceilings(
        config=cfg,
        equity=100_000.0,
        proposed_position_value=1_000.0,
        proposed_qty=10,
        current_open_positions=0,
        cumulative_dollar_risk_today=0.0,
        proposed_dollar_risk=900.0,  # 0.9% of equity
        trades_today=0,
    )
    assert out.allowed is False
    assert any("risk_pct_per_trade" in f for f in out.failed)


def test_the_per_trade_risk_cap_allows_a_compliant_trade():
    from app.modules.risk.live_ceilings import LiveCeilingConfig, check_live_ceilings

    cfg = LiveCeilingConfig(max_risk_pct_per_trade=0.005)
    out = check_live_ceilings(
        config=cfg,
        equity=100_000.0,
        proposed_position_value=1_000.0,
        proposed_qty=10,
        current_open_positions=0,
        cumulative_dollar_risk_today=0.0,
        proposed_dollar_risk=400.0,  # 0.4%
        trades_today=0,
    )
    assert out.allowed is True


def test_the_per_trade_cap_can_never_exceed_the_daily_cap():
    """A per-trade cap above the DAILY budget would be decorative."""
    from app.modules.risk.live_ceilings import LiveCeilingConfig

    cfg = LiveCeilingConfig(
        max_risk_pct_per_trade=0.05, max_daily_risk_pct=0.01
    )
    assert cfg.effective_max_risk_pct_per_trade() == pytest.approx(0.01)


# ─────────────── C6 — the fixed-qty branch respects the ramp ──────────────


def test_fit_under_risk_shrinks_only():
    from app.modules.risk.sizing import fit_under_risk

    # 100 shares, $2 of stop distance = $200 of risk; cap $100 -> 50 shares.
    assert fit_under_risk(100, 2.0, 100.0) == 50
    # A cap above the current risk never lifts the quantity.
    assert fit_under_risk(100, 2.0, 1_000.0) == 100
    # Degenerate inputs leave the quantity alone (never raise, never upsize).
    assert fit_under_risk(100, 0.0, 100.0) == 100
    assert fit_under_risk(100, 2.0, None) == 100


def test_fit_under_risk_can_reach_zero():
    from app.modules.risk.sizing import fit_under_risk

    assert fit_under_risk(10, 5.0, 1.0) == 0


# ──────────────── C8 — an entry-gate error refuses in LIVE ────────────────


def _proposal():
    from app.modules.strategies.base import BracketSpec, SizeHint, TradeProposal

    return TradeProposal(
        strategy_id="X",
        tenant_id="default",
        symbol="SPY",
        side="BUY",
        confidence=0.6,
        bracket=BracketSpec(
            entry_price=100.0, atr_stop_mult=2.0, atr_target_mult=4.0,
            max_hold_seconds=3600,
        ),
        size_hint=SizeHint.by_equity_pct(0.005),
        rationale="t",
    )


class _Orch:
    """Just enough orchestrator to drive the entry-gate block. `ctx` has no
    `open_positions`, so the gate evaluation raises naturally."""

    def __init__(self, mode):
        self.executor = SimpleNamespace(mode=mode)
        self._entry_attempt_at = {}
        self._pending_open_symbols = set()
        self.skips = []
        self.thoughts = []

    async def _audit_skip(self, proposal, *, reason):
        self.skips.append(reason)

    def _think(self, text, **kw):
        self.thoughts.append(text)


async def _run_gate(mode):
    from app.modules.strategies.orchestrator import StrategyOrchestrator

    o = _Orch(mode)
    # No `open_positions` on the ctx -> AttributeError inside the block.
    ctx = SimpleNamespace(market_data=None)
    # P.100 review C30 — keep the verdict: True proceeds, False refuses.
    o.proceed = await StrategyOrchestrator._entry_gate_block(o, _proposal(), ctx)
    return o


@pytest.mark.asyncio
async def test_an_entry_gate_exception_refuses_in_live():
    o = await _run_gate("LIVE")
    assert o.proceed is False
    assert o.skips == ["entry_gate_error:AttributeError"]
    assert any("fails closed" in t for t in o.thoughts)


@pytest.mark.asyncio
async def test_an_entry_gate_exception_stays_permissive_in_paper():
    """Deliberate: PAPER keeps today's behaviour so a gate bug degrades to
    the pre-p50.1 posture rather than silencing the validation arena."""
    o = await _run_gate("PAPER")
    assert o.proceed is True
    assert o.skips == []


@pytest.mark.asyncio
async def test_demo_never_runs_the_entry_gates_at_all():
    o = await _run_gate("DEMO")
    assert o.proceed is True
    assert o.skips == []


# ──────────── C9 — throttle state does not cross the mode boundary ────────


def test_a_paper_throttle_state_does_not_restore_into_live():
    from app.modules.risk.drawdown_throttle import throttle_state_for_mode

    stored = {"mode": "PAPER", "active_level": "DRAWDOWN_THROTTLE_50PCT"}
    assert throttle_state_for_mode(stored, "LIVE") == {}
    assert throttle_state_for_mode(stored, "PAPER") == stored


def test_a_legacy_unstamped_state_is_adopted_once():
    """No migration: an existing key with no `mode` is honoured by whichever
    mode reads it first, then re-written stamped.

    P.100 review S02 (deliberate update) — except by LIVE. LIVE never ran
    before this release, so an unstamped record is PAPER/DEMO's; adopting
    its tier re-created the C9 no-op on real money."""
    from app.modules.risk.drawdown_throttle import throttle_state_for_mode

    stored = {"active_level": "DRAWDOWN_THROTTLE_50PCT"}
    assert throttle_state_for_mode(stored, "PAPER") == stored
    assert throttle_state_for_mode(stored, "DEMO") == stored
    assert throttle_state_for_mode(stored, "LIVE") == {}


def test_a_missing_or_malformed_state_is_empty():
    from app.modules.risk.drawdown_throttle import throttle_state_for_mode

    assert throttle_state_for_mode(None, "LIVE") == {}
    assert throttle_state_for_mode("nonsense", "LIVE") == {}


# ─────────── C7 — worst-case entry pricing, trued up on the fill ──────────


def test_the_gate_still_prices_on_the_plan_entry():
    """Deliberate narrowing of C7: pricing the CEILING on the worst case
    would reject plans the sizer sized under the cap — the P.98 A1 failure
    mode (proposals dropped instead of trimmed). The worst case governs the
    COUNTER, which is then trued up to the real fill."""
    import inspect

    from app.modules.executor.paper import PaperExecutor

    src = inspect.getsource(PaperExecutor._live_ceilings_block)
    assert "proposed_position_value=abs(qty * entry)" in src
    assert "proposed_dollar_risk=abs(qty * (entry - stop))" in src


def test_worst_case_entry_is_above_the_plan_for_a_buy():
    from app.modules.executor.paper import PaperExecutor

    w = PaperExecutor.worst_case_entry("BUY", 100.0)
    assert w > 100.0
    # Bounded by the entry-type guards: the spread cap + the marketable
    # buffer + the minimum offset, never more.
    assert w < 102.0


def test_worst_case_entry_is_below_the_plan_for_a_sell():
    from app.modules.executor.paper import PaperExecutor

    assert PaperExecutor.worst_case_entry("SELL", 100.0) < 100.0


def test_worst_case_entry_is_safe_on_degenerate_input():
    from app.modules.executor.paper import PaperExecutor

    assert PaperExecutor.worst_case_entry("BUY", 0.0) == 0.0
    assert PaperExecutor.worst_case_entry("BUY", None) == 0.0  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_the_daily_risk_total_is_trued_up_to_the_real_fill():
    """The gate counts a worst-case entry; a good fill must give the budget
    back rather than exhausting it on risk that was never taken."""
    from app.modules.executor.paper import PaperExecutor

    ex = PaperExecutor(
        alpaca=SimpleNamespace(),
        trades=SimpleNamespace(),
        slippage=SimpleNamespace(),
        broadcaster=None,
        mode="LIVE",
    )
    # P.100 verification V05 — roll the day FIRST and book against it, so the
    # true-up runs the SAME-DAY subtraction branch rather than the day-roll
    # reset; and keep another same-day booking on the counter so a flipped
    # sign or an `= actual` overwrite would fail this test.
    ex._roll_live_day()
    ex._live_risk_today = 170.0 + 200.0
    ex._live_risk_booked["o1"] = (200.0, 100, 98.0, ex._live_day)  # booked at entry 100
    await ex._true_up_live_risk("o1", 99.0)  # actually filled at 99
    assert ex._live_risk_today == pytest.approx(170.0 + 100.0)
    assert "o1" not in ex._live_risk_booked


@pytest.mark.asyncio
async def test_a_true_up_for_an_unknown_order_is_a_noop():
    from app.modules.executor.paper import PaperExecutor

    ex = PaperExecutor(
        alpaca=SimpleNamespace(),
        trades=SimpleNamespace(),
        slippage=SimpleNamespace(),
        broadcaster=None,
        mode="LIVE",
    )
    ex._live_risk_today = 50.0
    await ex._true_up_live_risk("nope", 10.0)
    assert ex._live_risk_today == 50.0
