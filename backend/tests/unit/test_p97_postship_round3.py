"""P.97 post-ship audit — review round 3 pins (the follow-up review of the
p49.7 fix set: strategy fixes + test correctness).

Confirmed defects fixed here: PAIRS failed OPEN on a failed book read
(hedge stepped, entry re-armed with a fake frame — proposal dropped only
downstream); `last_zx` stale after entry; de-rostered books closed while a
restore was still pending. Plus pins for fixes the tests finder showed had
no pin at all (primary `book_read_failed` skip, VMS design-sleeve sizing,
the `_rewiring` tick gate, the deferred-hold real-mark branch, CALENDAR's
no-burn guards, the dead-band, the retry cadence, the replay's daily
aggregation).
"""
from __future__ import annotations

from collections import deque
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.db.repos.baseline_book_repo import BaselineBookRepo
from app.db.repos.baseline_trade_repo import BaselineTradeRepo
from app.modules.baseline.book_manager import BookManager
from app.modules.baseline.runner import BaselineRunner
from app.modules.market_data.baseline_broker import BaselineBroker
from app.modules.market_data.models import Bar
from app.modules.signals.factors.kalman_hedge import KalmanHedge
from app.modules.strategies.base import BracketSpec, PlatformCtx, SizeHint, TradeProposal
from app.modules.strategies.calendar_seasonality import (
    CalendarEvent,
    CalendarSeasonalityStrategy,
)
from app.modules.strategies.intraday_bar_replay import IntradayReplayMarketData
from app.modules.strategies.orchestrator import ET, StrategyOrchestrator
from app.modules.strategies.pairs_stat_arb import (
    PairsStatArbConfig,
    PairsStatArbStrategy,
    TrackedPair,
)
from app.modules.strategies.sleeve_allocator import SleeveAllocator
from app.modules.strategies.sleeve_realloc import run_sleeve_reallocation


# ─────────────────────────── shared fakes ───────────────────────────


class _RecordingAudit:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def record(self, **kw: Any) -> None:
        self.calls.append(kw)


class _FakeEngineState:
    def __init__(self, data: dict | None = None) -> None:
        self.data: dict[str, Any] = dict(data or {})

    async def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    async def set(self, key: str, value: Any) -> None:
        self.data[key] = value


async def _drain(it):
    return [p async for p in it]


# ═══════════════════ PAIRS: stand aside on a failed read ═══════════════════


class _PairsMD:
    def __init__(self, closes):
        self.closes = dict(closes)

    def last_bar(self, symbol):
        v = self.closes.get(symbol)
        return SimpleNamespace(close=v[0], ts=v[1]) if v is not None else None

    def recent_bars(self, symbol, n):
        return []


def _pairs_ctx(md, *, open_positions=None, book_read_ok=True):
    return SimpleNamespace(
        tenant_id="default", now=datetime(2026, 9, 1, 15, 0, tzinfo=UTC),
        regime="BULL", market_data=md, audit_logger=None,
        open_positions=dict(open_positions or {}), book_read_ok=book_read_ok,
    )


def _pair(win=None) -> TrackedPair:
    kf = KalmanHedge()
    kf.alpha, kf.beta = 0.0, 1.0
    kf.spread_mean, kf.spread_var, kf.n_seen = 0.0, 1.0, 30
    tp = TrackedPair(y_symbol="AAA", x_symbol="BBB", p_value=0.01,
                     hedge_ratio_seed=1.0, kf=kf, scan_spread_var=1.0)
    if win is not None:
        tp.spread_win = deque(win, maxlen=60)
    return tp


def _pairs_strategy():
    s = PairsStatArbStrategy(config=PairsStatArbConfig())
    tp = _pair(win=[1.0, -1.0] * 30)  # pstdev 1.0 → spread 3 ⇒ z = 3
    s._tracked = {("AAA", "BBB"): tp}
    return s, tp


@pytest.mark.asyncio
async def test_pairs_enters_on_a_flat_healthy_book_positive_control():
    s, tp = _pairs_strategy()
    md = _PairsMD({"AAA": (103.0, "t1"), "BBB": (100.0, "t1")})
    out = await _drain(s.emit_proposals(_pairs_ctx(md)))
    assert len(out) == 1 and tp.open_position is True
    # Follow-up review — the frozen-frame z is recorded at entry.
    assert tp.last_zx == pytest.approx(tp.open_z_at_entry)
    assert abs(tp.last_zx) >= 2.0


@pytest.mark.asyncio
async def test_pairs_does_not_rearm_while_the_book_holds_the_leg():
    """The real half of the freeze pin: the SAME bar that enters on a flat
    book yields nothing while the book still holds AAA."""
    s, tp = _pairs_strategy()
    n0 = tp.kf.n_seen
    md = _PairsMD({"AAA": (103.0, "t1"), "BBB": (100.0, "t1")})
    out = await _drain(s.emit_proposals(_pairs_ctx(md, open_positions={"AAA": True})))
    assert out == []
    assert tp.open_position is False
    assert tp.kf.n_seen == n0


@pytest.mark.asyncio
async def test_pairs_stands_aside_on_a_failed_book_read_then_scores_the_bar():
    """A failed read is NOT an empty book: no Kalman step, no re-arm, no
    fake frame — and the bar is left unconsumed so it is scored on the
    next healthy tick."""
    s, tp = _pairs_strategy()
    n0 = tp.kf.n_seen
    md = _PairsMD({"AAA": (103.0, "t1"), "BBB": (100.0, "t1")})
    out = await _drain(s.emit_proposals(
        _pairs_ctx(md, open_positions={}, book_read_ok=False)
    ))
    assert out == []
    assert tp.open_position is False
    assert tp.kf.n_seen == n0
    assert tp.last_bar_key is None  # bar not consumed
    # The read recovers: the very same bar now enters.
    out = await _drain(s.emit_proposals(_pairs_ctx(md)))
    assert len(out) == 1 and tp.open_position is True


# ═══════════════════ primary orchestrator: book_read_failed skip ═══════════════════


class _PrimaryFake:
    id = "FAKE_PRIMARY"
    requires: list[str] = []
    sleeve_pct = 0.08
    visual_only = False
    requires_hitl = False
    timeframe = "INTRADAY"
    counts_toward_pnl = True

    async def warmup(self, ctx) -> None:
        return None

    async def emit_proposals(self, ctx):
        if False:  # pragma: no cover
            yield None

    def health(self):
        return {}


@pytest.mark.asyncio
async def test_primary_orchestrator_skips_a_proposal_when_the_book_read_failed():
    executor = MagicMock()
    executor.mode = "PAPER"
    executor.trades = MagicMock()
    executor.trades.list_open = AsyncMock(side_effect=RuntimeError("database is locked"))
    executor.submit = AsyncMock(return_value=None)
    audit = _RecordingAudit()
    md = MagicMock()
    orch = StrategyOrchestrator(
        tenant_id="default", market_data=md, sizer=MagicMock(), executor=executor,
        kill_switch=MagicMock(killed=False), broadcaster=None, audit_logger=audit,
        anthropic=None, finnhub=None, edgar=None, db=None, regime_history=None,
        tick_seconds=5.0, rth_only=False,
    )
    ctx = await orch._build_ctx()
    assert ctx.book_read_ok is False
    assert ctx.open_positions == {}
    strat = _PrimaryFake()
    orch.register(strat)
    slot = orch.slots["FAKE_PRIMARY"]
    proposal = TradeProposal(
        strategy_id="FAKE_PRIMARY", tenant_id="default", symbol="AAPL", side="BUY",
        size_hint=SizeHint.by_equity_pct(0.005),
        bracket=BracketSpec(entry_price=100.0, stop_price=95.0, target_price=110.0,
                            max_hold_seconds=3_600),
        rationale="pin", confidence=0.6,
    )
    await orch._handle_proposal(slot, proposal)
    executor.submit.assert_not_called()
    reasons = [
        (c.get("payload") or {}).get("reason")
        for c in audit.calls if c.get("action") == "STRATEGY_PROPOSAL_SKIPPED"
    ]
    assert "book_read_failed" in reasons


# ═══════════════════ VMS sizes from the DESIGN sleeve ═══════════════════


@pytest.mark.asyncio
async def test_vms_sizes_from_the_design_sleeve_even_when_the_instance_is_cut(monkeypatch):
    from app.modules.strategies import vol_managed_spy as mod
    from app.modules.strategies.vol_managed_spy import (
        VolManagedSpyConfig,
        VolManagedSpyLiveProbe,
    )

    monkeypatch.setattr(mod, "live_target_weight", lambda closes, cfg: (0.5, "ok"))
    probe = VolManagedSpyLiveProbe(config=VolManagedSpyConfig())
    design = float(type(probe).sleeve_pct)
    probe.sleeve_pct = design / 2  # a throttle / probation cut on the INSTANCE
    probe._closes = [300.0 + i * 0.1 for i in range(60)]
    probe._closes_asof = "2026-09-01"

    class _MD:
        def daily_bars_cached(self, sym, n=2):
            return [SimpleNamespace(high=301.0, low=299.0, close=300.0)] * max(n, 20)

    ctx = SimpleNamespace(
        tenant_id="default", now=datetime(2026, 9, 1, 15, 0, tzinfo=UTC),
        equity=100_000.0, open_positions={}, regime=None, market_data=_MD(),
        anthropic=None, finnhub=None, engine_state_repo=_FakeEngineState(),
    )
    out = await _drain(probe.emit_proposals(ctx))
    assert len(out) == 1
    qty = out[0].size_hint.fixed_qty
    price = float(out[0].bracket.entry_price)
    # The orchestrator applies the sleeve/throttle multiplier on the fixed-qty
    # path itself — the strategy must NOT pre-shrink (it did: half of half).
    assert qty == int(0.5 * design * 100_000.0 / price)


# ═══════════════════ validation engine ═══════════════════


class _FakeStrategy:
    sleeve_pct = 0.08
    visual_only = False

    def __init__(self, sid: str = "FAKE_A") -> None:
        self.id = sid
        self.emits = 0

    async def warmup(self, ctx) -> None:
        return None

    async def emit_proposals(self, ctx):
        self.emits += 1
        if False:  # pragma: no cover
            yield None


def _build_runner(db, store, *, strategies=None):
    book_repo = BaselineBookRepo(db)
    trade_repo = BaselineTradeRepo(db)
    broker = BaselineBroker(slippage_bps=0.0)
    book_manager = BookManager(
        book_repo=book_repo, trade_repo=trade_repo, broker=broker,
        starting_equity_per_strategy=10_000.0,
    )
    runner = BaselineRunner(
        broker=broker, book_manager=book_manager, book_repo=book_repo,
        trade_repo=trade_repo, strategies=list(strategies or []),
        engine_state_repo=store, tenant_id="default",
    )
    runner.rth_only = False
    return runner, broker, book_repo, trade_repo


@pytest.mark.asyncio
async def test_tick_suspends_emits_while_rewiring(db):
    runner, *_ = _build_runner(db, _FakeEngineState())
    fake = _FakeStrategy("FAKE_A")
    await runner.rewire_strategies([fake])
    runner._rewiring = True
    await runner.tick()
    assert fake.emits == 0
    runner._rewiring = False
    await runner.tick()
    assert fake.emits == 1


@pytest.mark.asyncio
async def test_retry_restore_runs_on_the_60_tick_cadence(db):
    runner, *_ = _build_runner(db, _FakeEngineState())
    calls = {"n": 0}

    async def _spy():
        calls["n"] += 1

    runner._retry_restore = _spy  # type: ignore[method-assign]
    runner._restore_read_failed = True
    for _ in range(61):
        await runner.tick()
    assert calls["n"] == 2  # tick 1 and tick 61


@pytest.mark.asyncio
async def test_derostered_book_is_left_alone_while_a_restore_is_pending(db):
    store = _FakeEngineState()
    runner, broker, book_repo, _tr = _build_runner(db, store, strategies=[_FakeStrategy("FAKE_A")])
    ghost = await book_repo.open_book(strategy_id="GHOST", starting_equity=10_000.0)
    runner._restore_read_failed = True  # a pending restore
    await runner._warmup_strategies()
    assert (await book_repo.get(ghost)).closed_at is None
    runner._restore_read_failed = False
    await runner._warmup_strategies()
    assert (await book_repo.get(ghost)).closed_at is not None


# ═══════════════════ broker: deferred hold closes on a REAL mark ═══════════════════


@pytest.mark.asyncio
async def test_deferred_time_max_hold_fires_at_the_real_mark_inside_the_grace():
    broker = BaselineBroker(slippage_bps=0.0)
    fills: list = []

    async def _cb(book_id, fill):
        fills.append(fill)

    broker.on_fill(_cb)
    row = {"book_id": 1, "order_id": "old", "strategy_id": "T", "symbol": "SPY",
           "side": "BUY", "qty": 1, "entry_price": 100.0, "stop_price": None,
           "target_price": None,
           "submitted_at": (datetime.now(UTC) - timedelta(days=10)).isoformat(),
           "max_hold_seconds": 86_400}
    assert broker.restore_open_orders([row]) == {"old"}
    await broker.tick()
    assert fills == []  # unmarked + inside the grace → deferred
    broker.market_data = SimpleNamespace(
        last_bar=lambda symbol, timeframe="5Min": SimpleNamespace(close=120.0)
    )
    await broker.tick()  # a real mark arrives well inside the grace
    assert [(f.reason, f.price) for f in fills] == [("TIME_MAX_HOLD", 120.0)]


# ═══════════════════ CALENDAR: no budget burn on a predictable rejection ═══════════════════


def _cal_md(atr: float = 1.0, close: float = 500.0):
    md = MagicMock()
    md.update_subscriptions = AsyncMock()
    md.atr = MagicMock(return_value=atr)
    last = MagicMock()
    last.close = close
    md.last_bar = MagicMock(return_value=last)
    return md


def _cal_ctx(now_et: datetime, *, open_positions=None, book_read_ok=True) -> PlatformCtx:
    return PlatformCtx(
        tenant_id="default", now=now_et.astimezone(UTC), equity=100_000.0,
        open_positions=dict(open_positions or {}), regime="BULL",
        market_data=_cal_md(), anthropic=None, finnhub=None, audit_logger=None,
        book_read_ok=book_read_ok,
    )


def _cal_event() -> CalendarEvent:
    return CalendarEvent(
        kind="FOMC_DRIFT", symbol="SPY", side="BUY",
        entry_dt_et=datetime(2026, 4, 27, 14, 0, tzinfo=ET),
        exit_dt_et=datetime(2026, 4, 28, 13, 55, tzinfo=ET),
        size_multiplier=1.0, rationale="test",
    )


@pytest.mark.asyncio
async def test_calendar_fires_and_burns_on_a_clean_book_positive_control():
    ev = _cal_event()
    s = CalendarSeasonalityStrategy(events=[ev])
    out = await _drain(s.emit_proposals(_cal_ctx(datetime(2026, 4, 27, 15, 0, tzinfo=ET))))
    assert len(out) == 1
    assert s._event_key(ev) in s._fired_events


@pytest.mark.asyncio
async def test_calendar_does_not_burn_the_event_on_a_predictable_rejection():
    ev = _cal_event()
    now = datetime(2026, 4, 27, 15, 0, tzinfo=ET)
    # Symbol already held → the orchestrator would reject → must NOT burn.
    s = CalendarSeasonalityStrategy(events=[ev])
    out = await _drain(s.emit_proposals(_cal_ctx(now, open_positions={"SPY": True})))
    assert out == []
    assert s._event_key(ev) not in s._fired_events
    # Failed book read → stand aside, nothing burned.
    s2 = CalendarSeasonalityStrategy(events=[ev])
    out2 = await _drain(s2.emit_proposals(_cal_ctx(now, book_read_ok=False)))
    assert out2 == []
    assert s2._event_key(ev) not in s2._fired_events
    # The window is still live: a later clean tick fires exactly once.
    out3 = await _drain(s.emit_proposals(_cal_ctx(now + timedelta(minutes=5))))
    assert len(out3) == 1


# ═══════════════════ reallocator dead-band ═══════════════════


class _Strat:
    sleeve_pct = 0.08

    def __init__(self, sid: str) -> None:
        self.id = sid


class _BigStrat(_Strat):
    sleeve_pct = 0.30  # design ABOVE the 1/12 equal share


_WINNING = [10.0, -2.0] * 20


def _fake_allocator(fractions: dict[str, float]):
    """An allocator that returns crafted whole-equity fractions so the
    relative-share rule can be pinned exactly."""
    return SimpleNamespace(
        recompute=lambda metrics: {
            sid: SimpleNamespace(sleeve_pct=f, locked=False, reason="evidence")
            for sid, f in fractions.items()
        },
        config=SimpleNamespace(min_trades_per_strategy=30),
        _operator_locks={},
    )


def _state(pnls, allocator=None, strat_cls=_Strat):
    orch = SimpleNamespace(slots={sid: SimpleNamespace(strategy=strat_cls(sid)) for sid in pnls})
    return SimpleNamespace(
        orchestrator=orch,
        sleeve_allocator=allocator or SleeveAllocator(),
        conviction_gate=SimpleNamespace(last_pnls=pnls, snapshot={}),
        audit_logger=_RecordingAudit(),
        engine_state_repo=_FakeEngineState(),
    )


@pytest.mark.asyncio
async def test_head_count_share_does_not_cut_designs_above_the_share():
    """The real head-count pin (follow-up review): with design 0.30 and 12
    equal strategies the p49.6 `min(design, alloc)` cut every one to 1/12."""
    pnls = {f"S{i}": list(_WINNING) for i in range(12)}
    st = _state(pnls, strat_cls=_BigStrat)
    res = await run_sleeve_reallocation(st)
    assert res["status"] == "ok" and res["applied"] == []
    for sid in pnls:
        assert st.orchestrator.slots[sid].strategy.sleeve_pct == pytest.approx(0.30)


@pytest.mark.asyncio
async def test_relative_dead_band_ignores_small_under_performance():
    pnls = {"A": _WINNING, "B": list(_WINNING), "C": list(_WINNING)}
    # C at 0.32 vs the 0.3333 equal share → mult 0.96 → inside the dead-band.
    st = _state(pnls, allocator=_fake_allocator({"A": 0.35, "B": 0.33, "C": 0.32}))
    await run_sleeve_reallocation(st)
    assert st.orchestrator.slots["C"].strategy.sleeve_pct == pytest.approx(0.08)
    # C at 0.28 → mult 0.84 → outside the dead-band → cut proportionally.
    st2 = _state(pnls, allocator=_fake_allocator({"A": 0.38, "B": 0.34, "C": 0.28}))
    await run_sleeve_reallocation(st2)
    assert st2.orchestrator.slots["C"].strategy.sleeve_pct == pytest.approx(round(0.08 * 0.84, 6), abs=1e-6)


# ═══════════════════ replay: daily aggregation ═══════════════════


def test_replay_daily_bars_aggregate_prior_et_sessions_only():
    def bar(ts, o, h, lo, c, v=100.0):
        return Bar(symbol="AAPL", timeframe="5Min", ts=ts, open=o, high=h, low=lo, close=c, volume=v)

    d1 = datetime(2026, 9, 1, 9, 30, tzinfo=ET)
    d2 = datetime(2026, 9, 2, 9, 30, tzinfo=ET)
    bars = [
        bar(d1, 100, 101, 99, 100.5), bar(d1 + timedelta(minutes=5), 100.5, 103, 100, 102),
        bar(d1 + timedelta(minutes=10), 102, 102.5, 98, 99),
        bar(d2, 99, 105, 98.5, 104),  # today's forming session — excluded
    ]
    md = IntradayReplayMarketData({"AAPL": bars})
    md.set_cursor_to(d2)
    out = md.daily_bars_cached("AAPL", 5)
    assert len(out) == 1
    b = out[0]
    assert b.ts.astimezone(ET).date() == d1.date() and b.ts.astimezone(ET).hour == 0
    assert (b.open, b.high, b.low, b.close, b.volume) == (100.0, 103.0, 98.0, 99.0, 300.0)
