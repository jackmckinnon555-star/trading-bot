"""P.98 review 2 — sizing group A: C0, C6, K3, K4.

C0  The notional caps (and the fixed-qty trim) are computed against the price
    the OrderPlan actually CARRIES (``round_price`` / ``round(entry, 2)``). A
    proposal price that rounds UP (bar closes reach the sizer unrounded) used
    to size ``floor(cap / raw)`` shares which the executor then priced at the
    rounded entry — over the cap, rejected outright. A1's contract is that an
    over-cap order is TRIMMED, never rejected.
C6  The cost inputs resolved on the sizing path (WITH the fresh quote) are the
    ones the persisted cost snapshot and the submit audit record; they used to
    re-resolve without the quote, so a wide book was recorded as the cheap
    default the gate never priced.
K3  While ``regime_enforce_gates`` is False (measure-only), the adaptive
    learner's sizing QUERY and its learn-from-close UPDATE both key on the
    enforced regime (UNKNOWN), so observing a regime cannot change order size.
    Attribution (trade row, audit) keeps the observed label.
K4  A max-hold close records ONE ``STRATEGY_MAX_HOLD_CLOSED`` audit row with
    the registered/applied hold pair — only after ``close()`` returned True.

Nothing here tunes a cap, a gate or a threshold: the caps are the executor's
own, the cost gate keeps its ratio, and the learner keeps its band + gate.
"""
from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.db.models import TradeModel
from app.modules.adaptive.learner import AdaptiveLearner
from app.modules.adaptive.weights import AdaptiveWeights
from app.modules.executor.paper import PaperExecutor
from app.modules.market_data.models import Quote
from app.modules.risk.config import (
    MAX_HOLD_CAP_MULTI_DAY_SECONDS,
    MAX_HOLD_CAP_SECONDS,
    hold_truncation,
)
from app.modules.risk.cost_model import CostModel, CostModelInputs
from app.modules.risk.live_ceilings import LiveCeilingConfig
from app.modules.risk.sizing import HistoricalStats, RiskSizer, SizerInputs
from app.modules.risk.smart_sizer import SmartSizer
from app.modules.strategies.base import (
    BracketSpec,
    PlatformCtx,
    SizeHint,
    TradeProposal,
)
from app.modules.strategies.orchestrator import StrategyOrchestrator
from tests.unit._live_lock_fakes import OpenLiveLock

DAY = 86_400


# ───────────────────────────── harness ─────────────────────────────


def _md(*, price: float, quote=None, volumes: list[int] | None = None):
    """Flat closes → realized vol 0 → SmartSizer's vol multiplier is exactly
    1.0, so these tests measure the cap under test, not the vol lever."""
    md = MagicMock()
    md.closes = MagicMock(return_value=[price] * 40)
    md.atr = MagicMock(return_value=price * 0.01)
    ring = MagicMock()
    ring.volumes = MagicMock(return_value=volumes or [10_000] * 400)
    ring.closes = MagicMock(return_value=[price] * 400)
    md.rings = MagicMock()
    md.rings.get = MagicMock(return_value=ring)
    md.quote = MagicMock(return_value=quote)
    return md


def _orch(
    *,
    mode: str = "PAPER",
    md=None,
    sizer=None,
    slots: dict | None = None,
    live_ceiling_config=None,
    sizing_flags: dict | None = None,
    audit_logger=None,
) -> StrategyOrchestrator:
    executor = MagicMock()
    executor.mode = mode
    # Real floats — a MagicMock attribute would coerce to 1.0 via __float__.
    executor._untracked_pending_value = 0.0
    executor._live_pending_value = 0.0
    o = StrategyOrchestrator(
        tenant_id="default",
        market_data=md if md is not None else _md(price=100.0),
        sizer=sizer or SmartSizer(cost_model=CostModel(), base_risk_per_trade_pct=0.01),
        executor=executor,
        kill_switch=MagicMock(killed=False),
        broadcaster=None,
        audit_logger=audit_logger,
        anthropic=None,
        finnhub=None,
        edgar=None,
        db=None,
        regime_history=None,
        tick_seconds=5.0,
        rth_only=False,
        conviction_gate=None,
        live_ceiling_config=live_ceiling_config,
        sizing_flags=sizing_flags,
    )
    if slots:
        o.slots = slots
    return o


def _slot(strategy_id: str, *, timeframe: str = "MULTI_DAY"):
    # No CLASS-level sleeve_pct → the sleeve lever is its 1.0 no-op.
    strategy = SimpleNamespace(
        id=strategy_id, timeframe=timeframe, sleeve_pct=0.10, micro_throttle_mult=1.0
    )
    return SimpleNamespace(strategy=strategy, enabled=True, open_trade_ids=set())


def _proposal(
    *,
    sid: str = "TEST",
    symbol: str = "ZZZZ",
    entry: float,
    stop: float,
    target: float,
    risk_pct: float = 0.01,
    fixed_qty: int | None = None,
    max_hold: int = 5 * DAY,
    confidence: float = 0.6,
) -> TradeProposal:
    hint = SizeHint.fixed(fixed_qty) if fixed_qty is not None else SizeHint.by_equity_pct(risk_pct)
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
            max_hold_seconds=max_hold,
        ),
        rationale="t",
        confidence=confidence,
    )


def _ctx(
    md,
    *,
    equity: float = 100_000.0,
    open_positions: dict | None = None,
    regime: str | None = None,
    regime_observed: str | None = None,
):
    return PlatformCtx(
        tenant_id="default",
        now=datetime.now(UTC),
        equity=equity,
        open_positions=open_positions or {},
        regime=regime,
        regime_observed=regime_observed,
        market_data=md,
        anthropic=None,
        finnhub=None,
        audit_logger=None,
        equity_history=[],
    )


class RecordingSmartSizer(SmartSizer):
    """SmartSizer is a slots dataclass (methods can't be patched): subclass."""

    def __init__(self, **kw):
        super().__init__(cost_model=CostModel(), **kw)
        object.__setattr__(self, "calls", [])

    def size(self, inp):  # type: ignore[override]
        self.calls.append(inp)  # type: ignore[attr-defined]
        return super().size(inp)


def _paper_executor(*, equity: float, own_open=None) -> PaperExecutor:
    alpaca = MagicMock()
    alpaca.venue = "paper"
    alpaca.get_account = AsyncMock(return_value=SimpleNamespace(equity=equity))
    trades = MagicMock()
    trades.list_open = AsyncMock(return_value=list(own_open or []))
    return PaperExecutor(alpaca=alpaca, trades=trades, slippage=MagicMock(), mode="PAPER")


def _live_executor(*, equity: float, cfg: LiveCeilingConfig) -> PaperExecutor:
    alpaca = MagicMock()
    alpaca.venue = "live"
    alpaca.get_account = AsyncMock(
        return_value=SimpleNamespace(
            equity=equity,
            trading_blocked=False,
            account_blocked=False,
            pattern_day_trader=False,
            daytrade_count=None,
            status="ACTIVE",
        )
    )
    alpaca.list_positions = AsyncMock(return_value=[])
    trades = MagicMock()
    trades.list_open = AsyncMock(return_value=[])
    trades.count_same_day_round_trips = AsyncMock(return_value=0)
    return PaperExecutor(
        alpaca=alpaca,
        trades=trades,
        slippage=MagicMock(),
        mode="LIVE",
        live_lock=OpenLiveLock(),
        live_ceilings=cfg,
    )


# ═══════════════ C0 — caps priced at the plan's own entry ═══════════════


def test_c0_sub_cent_entry_is_trimmed_at_the_rounded_price():
    """$2.645 rounds UP to $2.65 on the plan. floor(10,000 / 2.645) = 3780
    shares is $10,017 at $2.65 — over the cap. The cap must divide by 2.65."""
    plan = RiskSizer(risk_per_trade_pct=0.01).size(
        SizerInputs(
            symbol="ZZZZ",
            side="BUY",
            entry_price=2.645,
            atr14=0.03,
            equity=100_000.0,
            five_day_adv_shares=1e12,
            history=HistoricalStats(),
            stop_price_override=2.50,
            target_price_override=3.00,
            apply_tier_guardrails=False,
            max_position_value=10_000.0,
        )
    )
    assert plan is not None
    assert plan.entry_price == pytest.approx(2.65)
    assert plan.binding_cap == "position_value"
    assert plan.qty == 3773  # floor(10,000 / 2.65)
    assert plan.qty * plan.entry_price <= 10_000.0


@pytest.mark.parametrize("cap_field", ["max_position_value", "max_additional_notional"])
def test_c0_sized_notional_never_exceeds_the_cap_at_the_plan_price(cap_field):
    """Property sweep over unrounded proposal prices (sub-dollar 4-dp names
    included): the PLAN's notional — the number both executor ceilings price —
    never exceeds the cap it was sized under."""
    rng = random.Random(98)
    sizer = RiskSizer(risk_per_trade_pct=0.01)
    sized = 0
    over: list[tuple[float, float, int, float]] = []
    for _ in range(3000):
        entry = round(rng.uniform(0.25, 400.0), rng.choice([3, 4, 5]))
        cap = round(rng.uniform(2_000.0, 20_000.0), 2)
        plan = sizer.size(
            SizerInputs(
                symbol="X",
                side="BUY",
                entry_price=entry,
                atr14=entry * 0.01,
                equity=100_000.0,
                five_day_adv_shares=1e12,
                history=HistoricalStats(),
                stop_price_override=entry * 0.95,
                target_price_override=entry * 1.10,
                apply_tier_guardrails=False,
                **{cap_field: cap},
            )
        )
        if plan is None:
            continue
        sized += 1
        if plan.qty * plan.entry_price > cap:
            over.append((entry, cap, plan.qty, plan.entry_price))
    assert sized > 2500
    assert over == [], f"{len(over)} plans over cap, e.g. {over[:3]}"


@pytest.mark.asyncio
async def test_c0_paper_position_cap_passes_the_real_paper_ceiling():
    equity = 100_000.0
    md = _md(price=2.645)
    o = _orch(mode="PAPER", md=md, slots={"TEST": _slot("TEST")})
    plan = await o._size_proposal(
        _proposal(entry=2.645, stop=2.50, target=3.00), _ctx(md, equity=equity)
    )
    assert plan is not None
    assert plan.binding_cap == "position_value"
    assert plan.entry_price == pytest.approx(2.65)
    ex = _paper_executor(equity=equity)
    assert await ex._paper_ceilings_block(plan) is None


@pytest.mark.asyncio
async def test_c0_paper_exposure_headroom_passes_the_real_paper_ceiling():
    """$95k of own PAPER book on $100k equity → $5k headroom. At $2.645 the
    raw division sized 1890 shares = $5,008.50 at $2.65 → exposure $100,008."""
    equity = 100_000.0
    own = SimpleNamespace(symbol="MSFT", qty=950, entry_price=100.0, source="PAPER")
    md = _md(price=2.645)
    o = _orch(mode="PAPER", md=md, slots={"TEST": _slot("TEST")})
    plan = await o._size_proposal(
        _proposal(entry=2.645, stop=2.50, target=3.00),
        _ctx(md, equity=equity, open_positions={"MSFT": own}),
    )
    assert plan is not None
    assert plan.binding_cap == "exposure_headroom"
    ex = _paper_executor(equity=equity, own_open=[own])
    assert await ex._paper_ceilings_block(plan) is None


@pytest.mark.asyncio
async def test_c0_fixed_qty_trim_divides_by_the_price_the_plan_stores():
    equity = 100_000.0
    md = _md(price=2.645)
    o = _orch(mode="PAPER", md=md, slots={"TEST": _slot("TEST")})
    plan = await o._size_proposal(
        _proposal(entry=2.645, stop=2.50, target=3.00, fixed_qty=5000),
        _ctx(md, equity=equity),
    )
    assert plan is not None
    assert plan.binding_cap == "fixed_qty:position_value"
    assert plan.entry_price == pytest.approx(2.65)
    # $9,900 (10% of $99k after the P.98 review-3 equity margin) / $2.65;
    # deliberate update from 3773 ($10,000 / $2.65).
    assert plan.qty == 3735
    ex = _paper_executor(equity=equity)
    assert await ex._paper_ceilings_block(plan) is None


@pytest.mark.asyncio
async def test_c0_live_position_cap_passes_the_real_live_ceiling():
    """LIVE, 5% cap = $5,000; $4.735 carries as $4.74. The raw division sized
    1055 shares = $5,000.70 → `position_value($5,001>$5,000=5.0%xEq)`."""
    equity = 100_000.0
    cfg = LiveCeilingConfig(max_qty_per_trade=100_000)
    md = _md(price=4.735)
    o = _orch(mode="LIVE", md=md, slots={"TEST": _slot("TEST")}, live_ceiling_config=cfg)
    plan = await o._size_proposal(
        _proposal(entry=4.735, stop=4.50, target=5.20), _ctx(md, equity=equity)
    )
    assert plan is not None
    assert plan.binding_cap == "position_value"
    assert plan.entry_price == pytest.approx(4.74)
    ex = _live_executor(equity=equity, cfg=cfg)
    assert await ex._live_ceilings_block(plan, intraday=False) is None


@pytest.mark.asyncio
async def test_c0_live_max_qty_notional_is_priced_at_the_plan_price():
    """Guard against a half fix: LIVE folds max_qty_per_trade into the notional
    cap as `max_qty × entry`. If that product stayed on the RAW entry while the
    sizer divided by the ROUNDED one, a price that rounds DOWN ($1.004 → $1.00)
    would size 1004 shares and trip `qty(1004>1000)` at the executor."""
    equity = 100_000.0
    cfg = LiveCeilingConfig()  # max_qty_per_trade=1000, 5% = $5,000
    md = _md(price=1.004)
    o = _orch(mode="LIVE", md=md, slots={"TEST": _slot("TEST")}, live_ceiling_config=cfg)
    plan = await o._size_proposal(
        _proposal(entry=1.004, stop=0.95, target=1.10), _ctx(md, equity=equity)
    )
    assert plan is not None
    assert plan.qty <= cfg.max_qty_per_trade
    ex = _live_executor(equity=equity, cfg=cfg)
    assert await ex._live_ceilings_block(plan, intraday=False) is None


# ═══════════ C6 — the recorded cost is the cost the gate priced ═══════════


def _wide_quote() -> Quote:
    # A genuinely wide small-cap book: 120 bps.
    return Quote(symbol="ZZZZ", ts=datetime.now(UTC), bid=9.94, ask=10.06)


@pytest.mark.asyncio
async def test_c6_snapshot_and_audit_use_the_quote_resolved_cost_inputs():
    md = _md(price=10.0, quote=_wide_quote())
    sizer = RecordingSmartSizer(base_risk_per_trade_pct=0.01)
    o = _orch(mode="PAPER", md=md, sizer=sizer, slots={"TEST": _slot("TEST")})
    ctx = _ctx(md)
    prop = _proposal(entry=10.0, stop=9.5, target=11.0)
    plan = await o._size_proposal(prop, ctx)
    assert plan is not None

    gate = sizer.calls[-1].cost_inputs
    assert gate.spread_bps_p50_5min == pytest.approx(120.0)
    # Sanity: the quote-less re-resolution really was the cheaper number.
    assert o._resolve_cost_inputs_for("ZZZZ", plan.entry_price, ctx).spread_bps < 120.0

    snap = o._cost_honest_snapshot(prop, plan, ctx)
    expected = CostModel().estimate(
        CostModelInputs(
            symbol="ZZZZ",
            qty=plan.qty,
            entry_price=plan.entry_price,
            side="BUY",
            spread_bps_p50_5min=gate.spread_bps_p50_5min,
            adv_5d_dollars=gate.adv_5d_dollars,
            holding_days_estimate=max(1, int(plan.max_hold_seconds / 60 / 60 / 24)),
            data_plan="BASIC",
            is_short=False,
            is_options=False,
        )
    )
    assert snap["cost_drag_bps"] == pytest.approx(round(expected.expected_total_cost_bps, 4))
    assert snap["expected_costs_dollars"] == pytest.approx(
        round(expected.expected_total_cost_dollars, 4)
    )
    # The regression pin still holds: only real TradeModel columns.
    assert set(snap) <= set(TradeModel.__table__.columns.keys())

    extras = o._submit_audit_extras(prop, plan, ctx)
    assert extras["cost_spread_source"] == "quote"
    assert extras["cost_spread_bps"] == pytest.approx(120.0)
    assert extras["cost_adv_dollars"] == pytest.approx(round(gate.adv_5d_dollars, 2))


@pytest.mark.asyncio
@pytest.mark.parametrize("plan_kind", ["namespace", "magicmock"])
async def test_c6_a_plan_without_resolved_inputs_falls_back_without_fabricating(plan_kind):
    """A plan that carries no resolved inputs (duck-typed test executors,
    an older plan object) re-resolves as before. A MagicMock plan's
    auto-attribute must NOT be trusted as a measurement."""
    md = _md(price=10.0, quote=None)
    o = _orch(mode="PAPER", md=md, slots={"TEST": _slot("TEST")})
    ctx = _ctx(md)
    prop = _proposal(entry=10.0, stop=9.5, target=11.0)
    fields = dict(
        symbol="ZZZZ", side="BUY", qty=100, entry_price=10.0, stop_price=9.5,
        target_price=11.0, max_hold_seconds=5 * DAY, binding_cap="fixed_fractional",
    )
    plan = SimpleNamespace(**fields) if plan_kind == "namespace" else MagicMock(**fields)
    extras = o._submit_audit_extras(prop, plan, ctx)
    ref = o._resolve_cost_inputs_for("ZZZZ", 10.0, ctx)
    assert extras["cost_spread_source"] == ref.spread_source
    assert extras["cost_spread_bps"] == pytest.approx(round(ref.spread_bps, 4))
    snap = o._cost_honest_snapshot(prop, plan, ctx)
    assert isinstance(snap.get("cost_drag_bps"), float)


# ═══════════ K3 — measure-only regime cannot change order size ═══════════


def _trained_learner(*, gm: float = -0.3, n: int = 150) -> AdaptiveLearner:
    """Past the 100-close dormancy gate, every close learned under UNKNOWN
    (the pre-P.98 state): the UNKNOWN bucket tracks global_mean exactly."""
    learner = AdaptiveLearner()
    learner.weights = AdaptiveWeights.from_json(
        {
            "score": {},
            "sector": {},
            "hour": {},
            "regime": {"UNKNOWN": {"n": n, "mean": gm, "lud": float(n)}},
            "tag": {},
            "global_mean": gm,
            "n_trades": n,
        }
    )
    return learner


async def _risk_mult_for(*, regime, regime_observed, enforce: bool) -> float:
    md = _md(price=100.0)
    sizer = RecordingSmartSizer(base_risk_per_trade_pct=0.01)
    o = _orch(mode="PAPER", md=md, sizer=sizer, slots={"TEST": _slot("TEST")})
    o.adaptive_learner = _trained_learner()
    o.regime_enforce_gates = enforce
    plan = await o._size_proposal(
        _proposal(symbol="AAPL", entry=100.0, stop=98.0, target=104.0),
        _ctx(md, regime=regime, regime_observed=regime_observed),
    )
    assert plan is not None
    return float(sizer.calls[-1].risk_mult)


@pytest.mark.asyncio
async def test_k3_observed_regime_does_not_move_the_sizing_multiplier():
    mults = {
        obs: await _risk_mult_for(regime=None, regime_observed=obs, enforce=False)
        for obs in (None, "UNKNOWN", "RISK_OFF", "BULL")
    }
    # The learner IS consulted (a losing book sizes at map(-0.3) = 0.79)…
    assert mults[None] == pytest.approx(0.79)
    # …and no observed label changes that while the gates are measure-only.
    assert len({round(v, 12) for v in mults.values()}) == 1, mults


@pytest.mark.asyncio
async def test_k3_enforced_regime_still_keys_the_learner():
    """Once the operator enforces, ctx.regime carries the label and the
    learner sizes by it (an unseen bucket is the designed 1.0)."""
    enforced = await _risk_mult_for(regime="RISK_OFF", regime_observed="RISK_OFF", enforce=True)
    assert enforced == pytest.approx(1.0)


class _FakeLearner:
    def __init__(self):
        self.closes: list[dict] = []

    def on_trade_close(self, **kw):
        self.closes.append(kw)

    async def persist(self):
        return None


def _closed(regime: str | None, regime_at_entry: str | None = None, pnl: float = -12.0):
    return SimpleNamespace(
        id=1,
        pnl=pnl,
        entry_time=datetime(2026, 9, 10, 14, 5, tzinfo=UTC),
        signal_score=3.0,
        signal_tags=["strat:TEST"],
        regime=regime,
        regime_at_entry=regime_at_entry,
    )


@pytest.mark.asyncio
async def test_k3_close_accrues_to_the_enforced_key_while_measure_only():
    o = _orch(mode="PAPER")
    learner = _FakeLearner()
    o.adaptive_learner = learner
    assert o.regime_enforce_gates is False  # the shipped default
    await o._adaptive_learn_from_close(_closed("RISK_OFF", "RISK_OFF"))
    assert learner.closes[-1]["regime"] == "UNKNOWN"

    o.regime_enforce_gates = True
    await o._adaptive_learn_from_close(_closed("RISK_OFF", "RISK_OFF"))
    assert learner.closes[-1]["regime"] == "RISK_OFF"


@pytest.mark.asyncio
async def test_k3_query_and_accrual_stay_on_the_same_bucket_end_to_end():
    """A real learner: a measure-only close stamped RISK_OFF must not open a
    RISK_OFF bucket, and UNKNOWN keeps tracking global_mean — otherwise the
    query-equals-accrue invariant breaks and size drifts anyway."""
    o = _orch(mode="PAPER")
    learner = _trained_learner()
    o.adaptive_learner = learner
    for pnl in (-5.0, 7.0, -3.0):
        await o._adaptive_learn_from_close(_closed("RISK_OFF", "RISK_OFF", pnl=pnl))
    assert "RISK_OFF" not in learner.weights.regime
    assert learner.weights.regime["UNKNOWN"].mean == pytest.approx(learner.weights.global_mean)


@pytest.mark.asyncio
async def test_k3_attribution_keeps_the_observed_label():
    md = _md(price=100.0)
    o = _orch(mode="PAPER", md=md, slots={"TEST": _slot("TEST")})
    o.adaptive_learner = _trained_learner()
    ctx = _ctx(md, regime=None, regime_observed="RISK_OFF")
    prop = _proposal(symbol="AAPL", entry=100.0, stop=98.0, target=104.0)
    plan = await o._size_proposal(prop, ctx)
    assert plan is not None
    assert o._cost_honest_snapshot(prop, plan, ctx)["regime_at_entry"] == "RISK_OFF"
    extras = o._submit_audit_extras(prop, plan, ctx)
    assert extras["regime_observed"] == "RISK_OFF"
    assert extras["regime_enforced"] is None


# ═══════════ K4 — the max-hold close is an audited decision ═══════════

K4_KEYS = {
    "trade_id",
    "symbol",
    "strategy_id",
    "reason",
    "age_seconds",
    "max_hold_seconds_registered",
    "max_hold_seconds_applied",
    "hold_cap_source",
    "hold_truncated",
}


class _Audit:
    def __init__(self, *, raises: bool = False):
        self.rows: list[tuple[str, dict]] = []
        self.raises = raises

    async def record(self, *, action, user, payload):
        if self.raises:
            raise RuntimeError("audit sink down")
        self.rows.append((action, payload))

    def of(self, action: str) -> list[dict]:
        return [p for a, p in self.rows if a == action]


def _strategy(sid: str, *, timeframe: str = "MULTI_DAY", **cfg):
    return SimpleNamespace(
        id=sid, timeframe=timeframe, config=SimpleNamespace(**cfg) if cfg else None
    )


QUALITY = _strategy("QUALITY_LARGECAP_TILT", hold_days=30)
FIFTY_TWO = _strategy("FIFTY_TWO_WEEK_HIGH_XS", hold_days=126)
PAIRS = _strategy("PAIRS_STAT_ARB", max_hold_days=10, min_hold_days=2)
NO_DESIGN = _strategy("MYSTERY_STRAT")


def _row(tid: int, *, sid: str | None, applied: int, age_s: float, extra_tags=()):
    tags = ([f"strat:{sid}"] if sid else []) + list(extra_tags)
    return SimpleNamespace(
        id=tid,
        symbol="MSFT",
        status="OPEN",
        max_hold_seconds=applied,
        entry_time=datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=age_s),
        signal_tags=tags,
    )


def _k4_self(*, strategies=(), close_result=True, audit=None, honor=True, open_rows=(), status_after="CLOSED"):
    closes: list[tuple[int, str]] = []

    async def close(tid, *, reason="MANUAL"):
        closes.append((int(tid), reason))
        return close_result

    async def get(tid):
        return SimpleNamespace(id=tid, status=status_after)

    async def list_open():
        return list(open_rows)

    return SimpleNamespace(
        executor=SimpleNamespace(
            close=close, trades=SimpleNamespace(get=get, list_open=list_open)
        ),
        audit=audit,
        slots={
            s.id: SimpleNamespace(strategy=s, open_trade_ids=set()) for s in strategies
        },
        sizing_flags={"honor_registered_holds_multi_day": honor},
        closes=closes,
    )


@pytest.mark.asyncio
async def test_k4_slot_path_records_one_row_with_the_contract_payload():
    audit = _Audit()
    fake = _k4_self(strategies=[QUALITY], audit=audit)
    slot = fake.slots["QUALITY_LARGECAP_TILT"]
    row = _row(42, sid="QUALITY_LARGECAP_TILT", applied=30 * DAY, age_s=31 * DAY)
    slot.open_trade_ids.add(42)
    await StrategyOrchestrator._enforce_max_hold(fake, slot, row)

    assert fake.closes == [(42, "MAX_HOLD")]
    rows = audit.of("STRATEGY_MAX_HOLD_CLOSED")
    assert len(rows) == 1
    p = rows[0]
    assert set(p) == K4_KEYS
    assert p["trade_id"] == 42
    assert p["symbol"] == "MSFT"
    assert p["strategy_id"] == "QUALITY_LARGECAP_TILT"
    assert p["reason"] == "MAX_HOLD"
    assert isinstance(p["age_seconds"], int) and p["age_seconds"] >= 31 * DAY - 5
    assert p["max_hold_seconds_registered"] == 30 * DAY
    assert p["max_hold_seconds_applied"] == 30 * DAY
    assert p["hold_cap_source"] == "registered"
    assert p["hold_truncated"] is False
    assert 42 not in slot.open_trade_ids


@pytest.mark.asyncio
async def test_k4_db_sweep_path_attributes_via_the_strat_tag_and_reports_truncation():
    """126-day design under the 35-day multi-day ceiling: the platform chose."""
    audit = _Audit()
    row = _row(7, sid="FIFTY_TWO_WEEK_HIGH_XS", applied=MAX_HOLD_CAP_MULTI_DAY_SECONDS, age_s=36 * DAY)
    fake = _k4_self(strategies=[FIFTY_TWO], audit=audit, open_rows=[row])
    await StrategyOrchestrator._sweep_max_hold_from_db(fake)
    (p,) = audit.of("STRATEGY_MAX_HOLD_CLOSED")
    assert p["strategy_id"] == "FIFTY_TWO_WEEK_HIGH_XS"
    assert p["max_hold_seconds_registered"] == 126 * DAY
    assert p["max_hold_seconds_applied"] == MAX_HOLD_CAP_MULTI_DAY_SECONDS
    assert p["hold_cap_source"] == "platform_cap_multi_day"
    assert p["hold_truncated"] is True


@pytest.mark.asyncio
async def test_k4_flat_cap_truncation_when_the_toggle_is_off():
    audit = _Audit()
    row = _row(8, sid="QUALITY_LARGECAP_TILT", applied=MAX_HOLD_CAP_SECONDS, age_s=8 * DAY)
    fake = _k4_self(strategies=[QUALITY], audit=audit, honor=False, open_rows=[row])
    await StrategyOrchestrator._sweep_max_hold_from_db(fake)
    (p,) = audit.of("STRATEGY_MAX_HOLD_CLOSED")
    assert p["max_hold_seconds_registered"] == 30 * DAY
    assert p["max_hold_seconds_applied"] == MAX_HOLD_CAP_SECONDS
    assert p["hold_cap_source"] == "platform_cap_intraday"
    assert p["hold_truncated"] is True


@pytest.mark.asyncio
async def test_k4_a_hold_neither_the_design_nor_a_cap_produced_is_not_blamed_on_the_platform():
    """PAIRS emits a per-signal hold (here 4 d) below its 10-day config
    ceiling. No platform ceiling produces 4 d (they are 7 d and 35 d), so the
    platform did not truncate it: `false`, never a `true` that blames the cap
    (C14). The source is unattributed (None), not "registered".
    (P.98 review round 3: one shared rule with the trade API rows.)"""
    audit = _Audit()
    row = _row(9, sid="PAIRS_STAT_ARB", applied=4 * DAY, age_s=5 * DAY)
    fake = _k4_self(strategies=[PAIRS], audit=audit, open_rows=[row])
    await StrategyOrchestrator._sweep_max_hold_from_db(fake)
    (p,) = audit.of("STRATEGY_MAX_HOLD_CLOSED")
    assert p["max_hold_seconds_registered"] == 10 * DAY
    assert p["max_hold_seconds_applied"] == 4 * DAY
    assert p["hold_truncated"] is False
    assert p["hold_cap_source"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("sid", "strategies", "expect_sid"),
    [
        ("GONE_STRAT", [QUALITY], "GONE_STRAT"),   # attributable, not registered
        ("MYSTERY_STRAT", [NO_DESIGN], "MYSTERY_STRAT"),  # registered, no design
        (None, [QUALITY], None),                   # unattributable row
    ],
)
async def test_k4_unknown_design_is_null_never_a_guess(sid, strategies, expect_sid):
    audit = _Audit()
    row = _row(11, sid=sid, applied=3600, age_s=7200)
    fake = _k4_self(strategies=strategies, audit=audit, open_rows=[row])
    await StrategyOrchestrator._sweep_max_hold_from_db(fake)
    (p,) = audit.of("STRATEGY_MAX_HOLD_CLOSED")
    assert p["strategy_id"] == expect_sid
    assert p["max_hold_seconds_applied"] == 3600
    assert p["max_hold_seconds_registered"] is None
    assert p["hold_cap_source"] is None
    assert p["hold_truncated"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("close_result", [False, None])
async def test_k4_no_row_unless_close_returned_true(close_result):
    """A refused close retries every tick; it must not add a close row per
    retry (nor ever, until the close actually executes)."""
    audit = _Audit()
    row = _row(12, sid="QUALITY_LARGECAP_TILT", applied=30 * DAY, age_s=31 * DAY)
    fake = _k4_self(
        strategies=[QUALITY], audit=audit, close_result=close_result,
        open_rows=[row], status_after="OPEN",
    )
    for _ in range(3):
        await StrategyOrchestrator._sweep_max_hold_from_db(fake)
    assert len(fake.closes) == 3
    assert audit.of("STRATEGY_MAX_HOLD_CLOSED") == []


@pytest.mark.asyncio
async def test_k4_fresh_trade_records_nothing():
    audit = _Audit()
    row = _row(13, sid="QUALITY_LARGECAP_TILT", applied=30 * DAY, age_s=DAY)
    fake = _k4_self(strategies=[QUALITY], audit=audit, open_rows=[row])
    await StrategyOrchestrator._sweep_max_hold_from_db(fake)
    assert fake.closes == []
    assert audit.rows == []


@pytest.mark.asyncio
async def test_k4_audit_failure_never_affects_the_close():
    audit = _Audit(raises=True)
    fake = _k4_self(strategies=[QUALITY], audit=audit)
    slot = fake.slots["QUALITY_LARGECAP_TILT"]
    slot.open_trade_ids.add(14)
    row = _row(14, sid="QUALITY_LARGECAP_TILT", applied=30 * DAY, age_s=31 * DAY)
    await StrategyOrchestrator._enforce_max_hold(fake, slot, row)  # must not raise
    assert fake.closes == [(14, "MAX_HOLD")]
    assert 14 not in slot.open_trade_ids


@pytest.mark.asyncio
async def test_k4_orphan_recovery_close_carries_its_own_reason():
    audit = _Audit()
    row = _row(
        15, sid="QUALITY_LARGECAP_TILT", applied=30 * DAY, age_s=31 * DAY,
        extra_tags=["orphan_readopted"],
    )
    fake = _k4_self(strategies=[QUALITY], audit=audit, open_rows=[row])
    await StrategyOrchestrator._sweep_max_hold_from_db(fake)
    (p,) = audit.of("STRATEGY_MAX_HOLD_CLOSED")
    assert p["reason"] == "ORPHAN_RECOVERED"


@pytest.mark.asyncio
async def test_k4_real_orchestrator_sweep_records_the_row():
    audit = _Audit()
    o = _orch(mode="PAPER", audit_logger=audit, slots={"QUALITY_LARGECAP_TILT": SimpleNamespace(strategy=QUALITY, enabled=True, open_trade_ids=set())})
    row = _row(16, sid="QUALITY_LARGECAP_TILT", applied=30 * DAY, age_s=31 * DAY)
    o.executor.trades.list_open = AsyncMock(return_value=[row])
    o.executor.close = AsyncMock(return_value=True)
    await o._sweep_max_hold_from_db()
    (p,) = audit.of("STRATEGY_MAX_HOLD_CLOSED")
    assert p["max_hold_seconds_registered"] == 30 * DAY
    assert p["hold_truncated"] is False


# ═══════ the shared truncation rule (K4 exit audit + C14 trade rows) ═══════


@pytest.mark.parametrize(
    ("applied", "registered", "timeframe", "honor", "expected"),
    [
        (30 * DAY, 30 * DAY, "MULTI_DAY", True, ("registered", False)),
        (MAX_HOLD_CAP_MULTI_DAY_SECONDS, 126 * DAY, "MULTI_DAY", True,
         ("platform_cap_multi_day", True)),
        (MAX_HOLD_CAP_SECONDS, 30 * DAY, "MULTI_DAY", False,
         ("platform_cap_intraday", True)),
        # A pre-P.98 / pre-toggle-flip row: the OTHER state's ceiling cut it.
        (MAX_HOLD_CAP_SECONDS, 30 * DAY, "MULTI_DAY", True,
         ("platform_cap_intraday", True)),
        (MAX_HOLD_CAP_MULTI_DAY_SECONDS, 126 * DAY, "MULTI_DAY", False,
         ("platform_cap_multi_day", True)),
        # A strategy-chosen shorter hold matches no ceiling: not the platform.
        (4 * DAY, 10 * DAY, "MULTI_DAY", True, (None, False)),
        (4 * DAY, 10 * DAY, "MULTI_DAY", False, (None, False)),
        # The design moved since entry.
        (40 * DAY, 30 * DAY, "MULTI_DAY", True, (None, False)),
        # Unknowns are never guessed.
        (None, 30 * DAY, "MULTI_DAY", True, (None, None)),
        (30 * DAY, None, "MULTI_DAY", True, (None, None)),
        (0, 30 * DAY, "MULTI_DAY", True, (None, None)),
        # INTRADAY: one ceiling in either toggle state.
        (MAX_HOLD_CAP_SECONDS, 30 * DAY, "INTRADAY", True,
         ("platform_cap_intraday", True)),
    ],
)
def test_hold_truncation_rule_table(applied, registered, timeframe, honor, expected):
    assert hold_truncation(applied, registered, timeframe, honor_multi_day=honor) == expected
