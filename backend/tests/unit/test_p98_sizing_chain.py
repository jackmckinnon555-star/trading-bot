"""P.98 — the sizing chain: notional caps (A1), the strategy's own risk
percentage (A2), the cost gate priced on the sized qty (A3), the per-plan
hold ceiling (C) and the quarter-Kelly ceiling (D).

The finding these pin: the same four strategies over the same window made
money on ~$1.5k notional (validation book) and lost it on ~$26k (real book).
The executor's PAPER ceiling REJECTED the over-cap order outright rather than
trimming it, so `executor_returned_none` became the largest skip bucket while
the sizer kept proposing 4-6x the cap. A1 moves those caps inside the
min-of-caps chain so an over-cap signal is SIZED DOWN instead of thrown away,
and the executor ceiling becomes a backstop that should never fire.

Nothing here tunes an entry parameter, a conviction constant or a gate
threshold: the cost gate keeps its 2.0x ratio, the caps are the ones the
executor already enforced, and every new lever can only SHRINK a position.
"""
from __future__ import annotations

import math
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.modules.risk.config import (
    MAX_HOLD_CAP_MULTI_DAY_SECONDS,
    MAX_HOLD_CAP_SECONDS,
    hold_cap_seconds,
    resolve_hold_cap,
)
from app.modules.risk.cost_model import CostModel, CostModelInputs
from app.modules.risk.sizing import HistoricalStats, RiskSizer, SizerInputs
from app.modules.risk.smart_sizer import SmartSizer, SmartSizerInputs
from app.modules.strategies.base import (
    BracketSpec,
    PlatformCtx,
    SizeHint,
    TradeProposal,
)
from app.modules.strategies.orchestrator import StrategyOrchestrator

# The annualized realized vol whose DAILY value equals SmartSizer's daily vol
# target, making the vol-target multiplier exactly 1.0 — so these tests measure
# the cap under test rather than the vol multiplier.
FLAT_VOL = 0.005 * math.sqrt(252.0)


# ───────────────────────────── harness ─────────────────────────────


def _md(*, closes: list[float] | None = None, volumes: list[int] | None = None):
    md = MagicMock()
    md.closes = MagicMock(return_value=closes or [100.0, 100.5, 99.5, 100.0] * 10)
    md.atr = MagicMock(return_value=1.0)
    ring = MagicMock()
    ring.volumes = MagicMock(return_value=volumes or [10_000] * 400)
    ring.closes = MagicMock(return_value=closes or [100.0] * 400)
    md.rings = MagicMock()
    md.rings.get = MagicMock(return_value=ring)
    # No quote: the cost inputs then resolve from the liquidity reference /
    # the conservative default instead of a fabricated measurement.
    md.quote = MagicMock(return_value=None)
    return md


def _orch(
    *,
    mode: str = "PAPER",
    sizer=None,
    slots: dict | None = None,
    conviction_gate=None,
    live_ceiling_config=None,
    sizing_flags: dict | None = None,
) -> StrategyOrchestrator:
    executor = MagicMock()
    executor.mode = mode
    # Real floats — a MagicMock attribute would coerce to 1.0 via __float__.
    executor._untracked_pending_value = 0.0
    executor._live_pending_value = 0.0
    o = StrategyOrchestrator(
        tenant_id="default",
        market_data=_md(),
        sizer=sizer or SmartSizer(cost_model=CostModel(), base_risk_per_trade_pct=0.01),
        executor=executor,
        kill_switch=MagicMock(killed=False),
        broadcaster=None,
        audit_logger=None,
        anthropic=None,
        finnhub=None,
        edgar=None,
        db=None,
        regime_history=None,
        tick_seconds=5.0,
        rth_only=False,
        conviction_gate=conviction_gate,
        live_ceiling_config=live_ceiling_config,
        sizing_flags=sizing_flags,
    )
    if slots:
        o.slots = slots
    return o


def _slot(strategy_id: str, *, timeframe: str = "INTRADAY", sleeve: float = 0.10):
    # A SimpleNamespace carries no CLASS-level `sleeve_pct`, so
    # `_sleeve_risk_multiplier` reads base=0 and returns its 1.0 no-op — these
    # tests isolate the caps, not the sleeve lever (covered elsewhere).
    strategy = SimpleNamespace(
        id=strategy_id, timeframe=timeframe, sleeve_pct=sleeve, micro_throttle_mult=1.0
    )
    return SimpleNamespace(strategy=strategy, enabled=True, open_trade_ids=set())


def _proposal(
    *,
    sid: str = "TEST",
    symbol: str = "AAPL",
    entry: float = 100.0,
    risk_pct: float = 0.01,
    max_hold: int = 3600,
    stop: float | None = None,
    target: float | None = None,
    fixed_qty: int | None = None,
) -> TradeProposal:
    hint = (
        SizeHint.fixed(fixed_qty)
        if fixed_qty is not None
        else SizeHint.by_equity_pct(risk_pct)
    )
    return TradeProposal(
        strategy_id=sid,
        tenant_id="default",
        symbol=symbol,
        side="BUY",
        size_hint=hint,
        bracket=BracketSpec(
            entry_price=entry,
            stop_price=stop,
            target_price=target,
            atr_stop_mult=None if stop is not None else 2.0,
            atr_target_mult=None if target is not None else 4.0,
            max_hold_seconds=max_hold,
        ),
        rationale="t",
        confidence=0.6,
    )


def _ctx(md, *, equity: float = 100_000.0, open_positions: dict | None = None):
    return PlatformCtx(
        tenant_id="default",
        now=datetime.now(UTC),
        equity=equity,
        open_positions=open_positions or {},
        regime=None,
        market_data=md,
        anthropic=None,
        finnhub=None,
        audit_logger=None,
        equity_history=[],
    )


def _open_row(symbol: str, qty: int, entry: float, *, source: str = "PAPER"):
    return SimpleNamespace(symbol=symbol, qty=qty, entry_price=entry, source=source)


class RecordingSmartSizer(SmartSizer):
    """`SmartSizer` is a slots dataclass, so its methods cannot be patched;
    a subclass records the inputs the orchestrator actually hands it."""

    def __init__(self, **kw):
        super().__init__(cost_model=CostModel(), **kw)
        object.__setattr__(self, "calls", [])

    def size(self, inp):  # type: ignore[override]
        self.calls.append(inp)  # type: ignore[attr-defined]
        return super().size(inp)


# ═════════════════════════ A1 — notional caps ═════════════════════════


def test_position_value_cap_binds_and_is_labelled():
    """The cap enters the min-of-caps chain and names itself."""
    sizer = RiskSizer(risk_per_trade_pct=0.01)
    plan = sizer.size(
        SizerInputs(
            symbol="AAPL",
            side="BUY",
            entry_price=100.0,
            atr14=1.0,
            equity=100_000.0,
            five_day_adv_shares=10_000_000.0,
            history=HistoricalStats(),
            stop_price_override=98.0,
            target_price_override=104.0,
            apply_tier_guardrails=False,
            max_position_value=1_000.0,  # → 10 shares
        )
    )
    assert plan is not None
    assert plan.qty == 10
    assert plan.binding_cap == "position_value"


def test_exposure_headroom_cap_trims_to_remaining():
    sizer = RiskSizer(risk_per_trade_pct=0.01)
    plan = sizer.size(
        SizerInputs(
            symbol="AAPL",
            side="BUY",
            entry_price=100.0,
            atr14=1.0,
            equity=100_000.0,
            five_day_adv_shares=10_000_000.0,
            history=HistoricalStats(),
            stop_price_override=98.0,
            target_price_override=104.0,
            apply_tier_guardrails=False,
            max_additional_notional=450.0,  # → 4 shares (floored)
        )
    )
    assert plan is not None
    assert plan.qty == 4
    assert plan.binding_cap == "exposure_headroom"


def test_caps_none_leave_chain_unchanged():
    """Backtests and every legacy caller pass no caps → identical plan."""
    base = dict(
        symbol="AAPL",
        side="BUY",
        entry_price=100.0,
        atr14=1.0,
        equity=100_000.0,
        five_day_adv_shares=10_000_000.0,
        history=HistoricalStats(),
        stop_price_override=98.0,
        target_price_override=104.0,
        apply_tier_guardrails=False,
    )
    sizer = RiskSizer(risk_per_trade_pct=0.01)
    without = sizer.size(SizerInputs(**base))
    with_none = sizer.size(
        SizerInputs(**base, max_position_value=None, max_additional_notional=None)
    )
    assert without is not None and with_none is not None
    assert without.qty == with_none.qty
    assert without.binding_cap == with_none.binding_cap == "fixed_fractional"


def test_exhausted_headroom_sizes_to_nothing_rather_than_oversizing():
    sizer = RiskSizer(risk_per_trade_pct=0.01)
    plan = sizer.size(
        SizerInputs(
            symbol="AAPL",
            side="BUY",
            entry_price=100.0,
            atr14=1.0,
            equity=100_000.0,
            five_day_adv_shares=10_000_000.0,
            history=HistoricalStats(),
            stop_price_override=98.0,
            target_price_override=104.0,
            apply_tier_guardrails=False,
            max_additional_notional=0.0,
        )
    )
    assert plan is None


@pytest.mark.asyncio
async def test_dispatch_trims_expensive_tier_to_paper_cap():
    """The audited failure, reproduced: an EXPENSIVE-tier name whose ~1% stop
    yields ~100x notional-to-risk used to propose 4-6x the PAPER ceiling and
    get REJECTED. It is now trimmed to fit."""
    o = _orch(mode="PAPER", slots={"TEST": _slot("TEST")})
    ctx = _ctx(o.md, equity=85_000.0)
    plan = await o._size_proposal(
        _proposal(entry=340.0, stop=336.6, target=350.0, risk_pct=0.01), ctx
    )
    assert plan is not None
    cap = 0.10 * 85_000.0
    assert plan.qty * plan.entry_price <= cap
    assert plan.binding_cap == "position_value"


@pytest.mark.asyncio
async def test_headroom_accounts_for_the_open_own_book():
    """Own PAPER rows consume the exposure ratio; other modes' rows do not."""
    o = _orch(mode="PAPER", slots={"TEST": _slot("TEST")})
    ours = {"MSFT": _open_row("MSFT", 900, 100.0, source="PAPER")}  # $90k of $100k
    theirs = {"MSFT": _open_row("MSFT", 900, 100.0, source="DEMO")}
    max_pos_a, head_a = o._notional_caps(_proposal(), _ctx(o.md, open_positions=ours))
    max_pos_b, head_b = o._notional_caps(_proposal(), _ctx(o.md, open_positions=theirs))
    # P.98 review 3 — both caps are priced on equity less the 1% staleness
    # margin ($100k → $99k): deliberate update.
    assert head_a == pytest.approx(9_000.0)
    assert head_b == pytest.approx(99_000.0)
    assert max_pos_a == max_pos_b == pytest.approx(9_900.0)


@pytest.mark.asyncio
async def test_headroom_counts_same_tick_submits_without_double_counting():
    """The tick-start book read cannot see this tick's own submits. The
    executor's counter (which includes an APPROVED HITL order dispatched
    before the strategies run) and the orchestrator's own counter overlap,
    so the headroom takes the larger — never their sum."""
    o = _orch(mode="PAPER", slots={"TEST": _slot("TEST")})
    # $100k equity → $99k exposure ratio after the 1% staleness margin
    # (P.98 review 3; deliberate update).
    ctx = _ctx(o.md)

    # A HITL order submitted this tick, before any strategy proposal.
    o.executor._live_pending_value = 30_000.0
    _, head = o._notional_caps(_proposal(), ctx)
    assert head == pytest.approx(69_000.0)

    # A strategy submit this tick is already inside the executor's counter.
    o._pending_open_notional = 20_000.0
    _, head = o._notional_caps(_proposal(), ctx)
    assert head == pytest.approx(69_000.0), "summing would double-count"

    # A persist-FAILED order is disjoint from both — counted on top.
    o.executor._untracked_pending_value = 5_000.0
    _, head = o._notional_caps(_proposal(), ctx)
    assert head == pytest.approx(64_000.0)


@pytest.mark.asyncio
async def test_zero_equity_skips_notional_caps():
    """Equity unknown → no invented cap; the executor ceiling still gates."""
    o = _orch(mode="PAPER", slots={"TEST": _slot("TEST")})
    assert o._notional_caps(_proposal(), _ctx(o.md, equity=0.0)) == (None, None)


@pytest.mark.asyncio
async def test_demo_has_no_notional_caps():
    o = _orch(mode="DEMO", slots={"TEST": _slot("TEST")})
    assert o._notional_caps(_proposal(), _ctx(o.md)) == (None, None)


@pytest.mark.asyncio
async def test_flag_off_restores_pre_p98_behaviour():
    o = _orch(
        mode="PAPER",
        slots={"TEST": _slot("TEST")},
        sizing_flags={"notional_caps_enabled": False},
    )
    assert o._notional_caps(_proposal(), _ctx(o.md)) == (None, None)


@pytest.mark.asyncio
async def test_live_uses_the_operator_ceiling_config():
    from app.modules.risk.live_ceilings import LiveCeilingConfig

    cfg = LiveCeilingConfig()  # 5% of equity by default
    o = _orch(mode="LIVE", slots={"TEST": _slot("TEST")}, live_ceiling_config=cfg)
    max_pos, head = o._notional_caps(_proposal(), _ctx(o.md, equity=100_000.0))
    # 5% of $99k (the 1% staleness margin, P.98 review 3; deliberate update).
    assert max_pos == pytest.approx(4_950.0)
    # LIVE exposure stays with the executor's broker-position gate.
    assert head is None


@pytest.mark.asyncio
async def test_live_without_a_wired_config_invents_no_cap():
    o = _orch(mode="LIVE", slots={"TEST": _slot("TEST")}, live_ceiling_config=None)
    assert o._notional_caps(_proposal(), _ctx(o.md)) == (None, None)


@pytest.mark.asyncio
async def test_paper_ceiling_block_is_never_reached_by_a_sized_plan():
    """The agreement proof: a plan sized by the orchestrator passes the REAL
    executor ceiling check untouched. If this ever fails, the sizer and the
    executor have drifted."""
    from app.modules.executor.paper import PaperExecutor

    equity = 85_000.0
    o = _orch(mode="PAPER", slots={"TEST": _slot("TEST")})
    ctx = _ctx(o.md, equity=equity)
    plan = await o._size_proposal(
        _proposal(entry=340.0, stop=336.6, target=350.0, risk_pct=0.01), ctx
    )
    assert plan is not None

    alpaca = MagicMock()
    alpaca.venue = "paper"
    alpaca.get_account = AsyncMock(return_value=SimpleNamespace(equity=equity))
    trades = MagicMock()
    trades.list_open = AsyncMock(return_value=[])
    ex = PaperExecutor(
        alpaca=alpaca, trades=trades, slippage=MagicMock(), mode="PAPER"
    )
    assert await ex._paper_ceilings_block(plan) is None


@pytest.mark.asyncio
async def test_a_capped_plan_survives_a_small_equity_dip_before_submit():
    """P.98 review 3 — the caps are sized on the TICK-START equity cache while
    the executor re-reads the account at submit. Trimmed to the exact cap, an
    order was refused when equity dipped by $10 in between ($85,000 → $84,990:
    25 × $340 = $8,500 > $8,499). The 1% staleness margin absorbs it; the
    executor ceiling itself is unchanged."""
    from app.modules.executor.paper import PaperExecutor

    o = _orch(mode="PAPER", slots={"TEST": _slot("TEST")})
    plan = await o._size_proposal(
        _proposal(entry=340.0, stop=336.6, target=350.0, risk_pct=0.01),
        _ctx(o.md, equity=85_000.0),
    )
    assert plan is not None
    assert plan.binding_cap == "position_value"
    assert plan.qty * plan.entry_price <= 0.10 * 85_000.0 * 0.99

    alpaca = MagicMock()
    alpaca.venue = "paper"
    alpaca.get_account = AsyncMock(return_value=SimpleNamespace(equity=84_990.0))
    trades = MagicMock()
    trades.list_open = AsyncMock(return_value=[])
    ex = PaperExecutor(
        alpaca=alpaca, trades=trades, slippage=MagicMock(), mode="PAPER"
    )
    assert await ex._paper_ceilings_block(plan) is None


@pytest.mark.asyncio
async def test_fixed_qty_path_is_trimmed_not_rejected():
    """EARNINGS_SHORT_VOL-style indivisible quantities are scaled down to the
    cap (and only rejected when nothing fits)."""
    o = _orch(mode="PAPER", slots={"TEST": _slot("TEST")})
    ctx = _ctx(o.md, equity=100_000.0)  # cap $9,900 (10% of $99k after margin)
    plan = await o._size_proposal(
        _proposal(entry=100.0, stop=98.0, target=104.0, fixed_qty=500), ctx
    )
    assert plan is not None
    assert plan.qty == 99  # $9,900 / $100 (P.98 review 3; deliberate update)
    assert plan.binding_cap == "fixed_qty:position_value"


# ═════════════════ A2 — honour the strategy's own risk % ═════════════════


@pytest.mark.asyncio
async def test_strategy_half_pct_is_not_doubled_to_base():
    """A strategy designed at 0.5% used to be sized at the SmartSizer's 1%
    base because the SizeHint was dropped on the production path."""
    sizer = RecordingSmartSizer(base_risk_per_trade_pct=0.01)
    calls = sizer.calls
    o = _orch(mode="PAPER", sizer=sizer, slots={"TEST": _slot("TEST")})
    await o._size_proposal(
        _proposal(risk_pct=0.005, stop=98.0, target=104.0), _ctx(o.md)
    )
    assert calls[-1].base_risk_pct_override == pytest.approx(0.005)


@pytest.mark.asyncio
async def test_strategy_pct_above_base_is_clamped_to_base():
    """Cut-only: a 2% SizeHint cannot lift sizing above the sizer's base."""
    sizer = RecordingSmartSizer(base_risk_per_trade_pct=0.01)
    calls = sizer.calls
    o = _orch(mode="PAPER", sizer=sizer, slots={"TEST": _slot("TEST")})
    await o._size_proposal(
        _proposal(risk_pct=0.02, stop=98.0, target=104.0), _ctx(o.md)
    )
    assert calls[-1].base_risk_pct_override == pytest.approx(0.01)


@pytest.mark.asyncio
async def test_a2_flag_off_leaves_the_base_alone():
    sizer = RecordingSmartSizer(base_risk_per_trade_pct=0.01)
    calls = sizer.calls
    o = _orch(
        mode="PAPER",
        sizer=sizer,
        slots={"TEST": _slot("TEST")},
        sizing_flags={"honor_strategy_risk_pct": False},
    )
    await o._size_proposal(
        _proposal(risk_pct=0.005, stop=98.0, target=104.0), _ctx(o.md)
    )
    assert calls[-1].base_risk_pct_override is None


# ═════════════ A3 — the cost gate prices edge on the sized qty ═════════════


def _cost_inputs(qty: int) -> CostModelInputs:
    return CostModelInputs(
        symbol="AAPL",
        qty=qty,
        entry_price=100.0,
        side="BUY",
        spread_bps_p50_5min=4.0,
        adv_5d_dollars=50_000_000.0,
        holding_days_estimate=1,
        data_plan="BASIC",
    )


@pytest.mark.parametrize("risk_mult", [1.0, 0.5, 0.25])
def test_cost_gate_verdict_is_invariant_to_the_sized_qty(risk_mult):
    """EDGE and COST now describe the SAME order. The gate's verdict must not
    depend on how much a de-risk multiplier shrank the position."""
    sizer = SmartSizer(cost_model=CostModel(), base_risk_per_trade_pct=0.01)
    plan = sizer.size(
        SmartSizerInputs(
            symbol="AAPL",
            side="BUY",
            entry_price=100.0,
            atr14=1.0,
            equity=100_000.0,
            five_day_adv_shares=10_000_000.0,
            history=HistoricalStats(),
            realized_vol_20d_pct=FLAT_VOL,
            stop_price_override=98.0,
            target_price_override=104.0,
            apply_tier_guardrails=False,
            cost_inputs=_cost_inputs(1),
            expected_edge_per_share=0.02,  # thin: must fail the 2.0x ratio
            risk_mult=risk_mult,
        )
    )
    assert plan is None


def test_cost_gate_passes_a_genuinely_profitable_edge_at_every_size():
    sizer = SmartSizer(cost_model=CostModel(), base_risk_per_trade_pct=0.01)
    for risk_mult in (1.0, 0.5, 0.25):
        plan = sizer.size(
            SmartSizerInputs(
                symbol="AAPL",
                side="BUY",
                entry_price=100.0,
                atr14=1.0,
                equity=100_000.0,
                five_day_adv_shares=10_000_000.0,
                history=HistoricalStats(),
                realized_vol_20d_pct=FLAT_VOL,
                stop_price_override=98.0,
                target_price_override=104.0,
                apply_tier_guardrails=False,
                cost_inputs=_cost_inputs(1),
                expected_edge_per_share=1.00,
                risk_mult=risk_mult,
            )
        )
        assert plan is not None, f"rejected at risk_mult={risk_mult}"


def test_legacy_edge_dollars_still_honoured_when_no_per_share_given():
    """Backtests / legacy callers keep the old field's behaviour."""
    sizer = SmartSizer(cost_model=CostModel(), base_risk_per_trade_pct=0.01)
    common = dict(
        symbol="AAPL",
        side="BUY",
        entry_price=100.0,
        atr14=1.0,
        equity=100_000.0,
        five_day_adv_shares=10_000_000.0,
        history=HistoricalStats(),
        realized_vol_20d_pct=FLAT_VOL,
        stop_price_override=98.0,
        target_price_override=104.0,
        apply_tier_guardrails=False,
        cost_inputs=_cost_inputs(1),
    )
    assert sizer.size(SmartSizerInputs(**common, expected_edge_dollars=0.0)) is not None
    assert sizer.size(SmartSizerInputs(**common, expected_edge_dollars=1.0)) is None


# ═══════════════════ C — the per-plan hold ceiling ═══════════════════


def test_hold_cap_helper():
    assert hold_cap_seconds("MULTI_DAY", honor_multi_day=True) == MAX_HOLD_CAP_MULTI_DAY_SECONDS
    assert hold_cap_seconds("MULTI_DAY", honor_multi_day=False) == MAX_HOLD_CAP_SECONDS
    assert hold_cap_seconds("INTRADAY", honor_multi_day=True) == MAX_HOLD_CAP_SECONDS
    assert hold_cap_seconds("EVENT_DRIVEN", honor_multi_day=True) == MAX_HOLD_CAP_SECONDS
    assert hold_cap_seconds(None, honor_multi_day=True) == MAX_HOLD_CAP_SECONDS


def test_resolve_hold_cap_reports_its_source():
    # QUALITY's 30 calendar days now fit under the 35-day cap.
    r = resolve_hold_cap(30 * 86_400, "MULTI_DAY", honor_multi_day=True)
    assert r.applied_seconds == 30 * 86_400
    assert r.source == "registered" and r.truncated is False
    # CROSS_ASSET's 35-day rotation sits exactly at the cap.
    r = resolve_hold_cap(40 * 86_400, "MULTI_DAY", honor_multi_day=True)
    assert r.applied_seconds == MAX_HOLD_CAP_MULTI_DAY_SECONDS
    assert r.source == "platform_cap_multi_day" and r.truncated is True
    # Toggle off → the flat 7-day cap truncates as before.
    r = resolve_hold_cap(30 * 86_400, "MULTI_DAY", honor_multi_day=False)
    assert r.applied_seconds == MAX_HOLD_CAP_SECONDS
    assert r.source == "platform_cap_intraday" and r.truncated is True
    # No registered hold → the sizer's tier default applies.
    r = resolve_hold_cap(None, "MULTI_DAY", honor_multi_day=True)
    assert r.applied_seconds is None and r.source == "tier_default"


def test_sizer_honours_the_supplied_cap():
    sizer = RiskSizer(risk_per_trade_pct=0.01)
    common = dict(
        symbol="SPY",
        side="BUY",
        entry_price=100.0,
        atr14=1.0,
        equity=100_000.0,
        five_day_adv_shares=10_000_000.0,
        history=HistoricalStats(),
        stop_price_override=98.0,
        target_price_override=104.0,
        apply_tier_guardrails=False,
        max_hold_seconds_override=30 * 86_400,
    )
    capped = sizer.size(SizerInputs(**common))  # no cap arg → legacy 7 days
    assert capped is not None and capped.max_hold_seconds == MAX_HOLD_CAP_SECONDS
    honoured = sizer.size(
        SizerInputs(**common, max_hold_cap_seconds=MAX_HOLD_CAP_MULTI_DAY_SECONDS)
    )
    assert honoured is not None and honoured.max_hold_seconds == 30 * 86_400


@pytest.mark.asyncio
async def test_multi_day_strategy_keeps_its_registered_hold():
    o = _orch(mode="PAPER", slots={"Q": _slot("Q", timeframe="MULTI_DAY")})
    plan = await o._size_proposal(
        _proposal(sid="Q", stop=98.0, target=104.0, max_hold=30 * 86_400), _ctx(o.md)
    )
    assert plan is not None
    assert plan.max_hold_seconds == 30 * 86_400


@pytest.mark.asyncio
async def test_intraday_strategy_still_capped_at_seven_days():
    o = _orch(mode="PAPER", slots={"I": _slot("I", timeframe="INTRADAY")})
    plan = await o._size_proposal(
        _proposal(sid="I", stop=98.0, target=104.0, max_hold=30 * 86_400), _ctx(o.md)
    )
    assert plan is not None
    assert plan.max_hold_seconds == MAX_HOLD_CAP_SECONDS


@pytest.mark.asyncio
async def test_hold_toggle_off_restores_the_flat_cap():
    o = _orch(
        mode="PAPER",
        slots={"Q": _slot("Q", timeframe="MULTI_DAY")},
        sizing_flags={"honor_registered_holds_multi_day": False},
    )
    plan = await o._size_proposal(
        _proposal(sid="Q", stop=98.0, target=104.0, max_hold=30 * 86_400), _ctx(o.md)
    )
    assert plan is not None
    assert plan.max_hold_seconds == MAX_HOLD_CAP_SECONDS


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "honor,expected_days", [(True, 35), (False, 7)]
)
async def test_health_summary_reports_the_hold_ceiling_in_force(honor, expected_days):
    """The operator's "hold: 12d left of 30d" needs a stated platform
    maximum, and it must track the toggle rather than a constant."""
    from app.api.health import health_summary

    request = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                settings=SimpleNamespace(honor_registered_holds_multi_day=honor)
            )
        )
    )
    out = await health_summary(request)  # type: ignore[arg-type]
    assert out["hold_cap_multi_day_days"] == expected_days
    assert out["honor_registered_holds_multi_day"] is honor


@pytest.mark.asyncio
async def test_health_reports_the_ENGINE_flag_not_a_stale_settings_read():
    """The operator toggle mutates the orchestrator's own sizing flag. If
    health read `settings` alone it would keep reporting the shipped
    default as if it were in force, and the Settings toggle (which reads
    health back) would snap to the wrong state."""
    from app.api.health import health_summary

    request = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                # settings still says ON (the shipped default)...
                settings=SimpleNamespace(honor_registered_holds_multi_day=True),
                # ...but the engine has been toggled OFF.
                orchestrator=SimpleNamespace(
                    sizing_flags={"honor_registered_holds_multi_day": False}
                ),
            )
        )
    )
    out = await health_summary(request)  # type: ignore[arg-type]
    assert out["honor_registered_holds_multi_day"] is False
    assert out["hold_cap_multi_day_days"] == 7


@pytest.mark.asyncio
async def test_submit_audit_extras_expose_the_hold_resolution():
    o = _orch(mode="PAPER", slots={"Q": _slot("Q", timeframe="MULTI_DAY")})
    ctx = _ctx(o.md)
    prop = _proposal(sid="Q", stop=98.0, target=104.0, max_hold=40 * 86_400)
    plan = await o._size_proposal(prop, ctx)
    extras = o._submit_audit_extras(prop, plan, ctx)
    assert extras["max_hold_seconds_registered"] == 40 * 86_400
    assert extras["max_hold_seconds_applied"] == MAX_HOLD_CAP_MULTI_DAY_SECONDS
    assert extras["hold_cap_source"] == "platform_cap_multi_day"
    assert extras["hold_truncated"] is True
    assert extras["binding_cap"] == plan.binding_cap


# ═════════════════════ D — the quarter-Kelly ceiling ═════════════════════


def _kelly_inputs(history: HistoricalStats) -> SmartSizerInputs:
    return SmartSizerInputs(
        symbol="AAPL",
        side="BUY",
        entry_price=100.0,
        atr14=1.0,
        equity=100_000.0,
        five_day_adv_shares=10_000_000.0,
        history=history,
        realized_vol_20d_pct=FLAT_VOL,
        stop_price_override=98.0,
        target_price_override=104.0,
        apply_tier_guardrails=False,
    )


# A barely-positive 30-trade record: f* = W - (1-W)/R with W = 16/30 and
# R = 0.8918 gives f* ≈ 0.01, so quarter-Kelly risks 0.25% — half the 0.5%
# fixed-fractional budget, and therefore the binding cap.
_THIN_EDGE = HistoricalStats(
    n_trades=30, win_rate=16 / 30, avg_win=0.8918, avg_loss=1.0
)


def test_quarter_kelly_binds_below_fixed_fractional_at_n30():
    sizer = SmartSizer(cost_model=CostModel(), base_risk_per_trade_pct=0.005)
    plan = sizer.size(_kelly_inputs(_THIN_EDGE))
    assert plan is not None
    assert plan.binding_cap == "kelly"
    assert plan.qty == 125  # 0.25% of $100k / $2 per-share risk


def test_kelly_inactive_below_thirty_trades():
    sizer = SmartSizer(cost_model=CostModel(), base_risk_per_trade_pct=0.005)
    thin = HistoricalStats(
        n_trades=29, win_rate=16 / 30, avg_win=0.8918, avg_loss=1.0
    )
    plan = sizer.size(_kelly_inputs(thin))
    assert plan is not None
    assert plan.binding_cap == "fixed_fractional"
    assert plan.qty == 250


def test_kelly_cap_never_upsizes():
    """A strong record cannot lift the position above the other caps."""
    sizer = SmartSizer(cost_model=CostModel(), base_risk_per_trade_pct=0.005)
    strong = HistoricalStats(n_trades=200, win_rate=0.8, avg_win=3.0, avg_loss=1.0)
    plan = sizer.size(_kelly_inputs(strong))
    assert plan is not None
    assert plan.qty == 250  # still the fixed-fractional budget
    assert plan.binding_cap in {"fixed_fractional", "atr_vol"}


def test_kelly_disabled_flag_restores_the_empty_history():
    sizer = SmartSizer(
        cost_model=CostModel(), base_risk_per_trade_pct=0.005, kelly_cap_enabled=False
    )
    plan = sizer.size(_kelly_inputs(_THIN_EDGE))
    assert plan is not None
    assert plan.binding_cap == "fixed_fractional"


def test_historical_stats_are_built_from_the_conviction_record():
    gate = SimpleNamespace(
        last_pnls={"Q": [2.0] * 18 + [-1.0] * 12},
        snapshot={"Q": {"n_primary": 30}},
    )
    o = _orch(mode="PAPER", conviction_gate=gate, slots={"Q": _slot("Q")})
    h = o._historical_stats_for("Q")
    assert h.n_trades == 30
    assert h.win_rate == pytest.approx(0.6)
    assert h.avg_win == pytest.approx(2.0)
    assert h.avg_loss == pytest.approx(1.0)


def test_historical_stats_empty_without_a_gate_or_record():
    o = _orch(mode="PAPER")
    assert o._historical_stats_for("Q").n_trades == 0
    gate = SimpleNamespace(last_pnls={}, snapshot={})
    assert _orch(mode="PAPER", conviction_gate=gate)._historical_stats_for("Q").n_trades == 0


def test_deep_report_hold_columns_come_from_the_real_registry():
    """The report and the dashboard must resolve a strategy's designed vs
    applied hold through the SAME helper, or they will disagree in front of
    the operator. An unknown strategy yields None — never the cap."""
    from app.modules.reports.deep_sections import _hold_design_columns

    quality = _hold_design_columns("QUALITY_LARGECAP_TILT")
    assert quality["registered_hold_days"] == pytest.approx(30.0)
    assert quality["applied_hold_cap_days"] == pytest.approx(30.0)
    assert quality["hold_truncated"] is False

    unknown = _hold_design_columns("NO_SUCH_STRATEGY")
    assert unknown == {
        "registered_hold_days": None,
        "applied_hold_cap_days": None,
        "hold_truncated": None,
    }


@pytest.mark.asyncio
async def test_cost_honest_snapshot_returns_only_real_columns():
    """REGRESSION PIN. The caller splats this dict into
    `trades_repo.update_fields`, inside a try/except that logs and moves on.
    One key that is not a TradeModel column therefore does not fail loudly —
    it silently drops the ENTIRE cost-honest writeback (expected edge,
    expected costs, cost_drag_bps, regime_at_entry) for every trade. Source
    labels and other observability belong on the submit AUDIT payload."""
    from app.db.models import TradeModel

    o = _orch(mode="PAPER", slots={"TEST": _slot("TEST")})
    ctx = _ctx(o.md)
    prop = _proposal(stop=98.0, target=104.0)
    plan = await o._size_proposal(prop, ctx)
    assert plan is not None
    snapshot = o._cost_honest_snapshot(prop, plan, ctx)
    assert snapshot, "the snapshot should not be empty for a sized plan"
    columns = set(TradeModel.__table__.columns.keys())
    assert set(snapshot) <= columns, (
        f"not TradeModel columns: {sorted(set(snapshot) - columns)}"
    )


@pytest.mark.asyncio
async def test_cost_input_sources_ride_the_submit_audit():
    """…and the labels that say whether the cost model was MEASURED or
    defaulted are surfaced there instead."""
    o = _orch(mode="PAPER", slots={"TEST": _slot("TEST")})
    ctx = _ctx(o.md)
    prop = _proposal(stop=98.0, target=104.0)
    plan = await o._size_proposal(prop, ctx)
    extras = o._submit_audit_extras(prop, plan, ctx)
    assert extras["cost_spread_source"] in {"quote", "liquidity_ref", "default"}
    assert extras["cost_adv_source"] in {"liquidity_ref", "ring", "default"}
    assert extras["cost_spread_bps"] > 0
    assert extras["cost_adv_dollars"] > 0


def test_historical_stats_flag_off_yields_no_record():
    gate = SimpleNamespace(
        last_pnls={"Q": [2.0] * 18 + [-1.0] * 12},
        snapshot={"Q": {"n_primary": 30}},
    )
    o = _orch(
        mode="PAPER", conviction_gate=gate, sizing_flags={"kelly_cap_enabled": False}
    )
    assert o._historical_stats_for("Q").n_trades == 0
