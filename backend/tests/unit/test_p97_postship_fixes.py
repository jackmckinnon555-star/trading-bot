"""P.97 post-ship audit (p49.7) — pins for the defects the exhaustive
refute-by-default review of the p49.6 diff confirmed.

Every test here FAILED on the p49.6 tree (or pins a behaviour that had no
test at all). Grouped by the seam they protect:

  * sleeve wiring — the shared clamped throttle setter (boot AND
    soft_restart), lock re-apply from the persisted store, the weekly
    reallocation's cuts surviving a rewire, unlock restoring the pre-lock
    sleeve, the allocator not charging the budget for unregistered locks;
  * the reallocation itself — no head-count ratchet, own cuts re-derived
    from design, foreign cuts respected, drawdown scaled to the right
    equity, applied cuts persisted;
  * the baseline engine — warm-before-publish on rewire, emits suspended
    while rewiring/resetting, one-open-per-symbol, failed book read fails
    closed, refresh_params parity, restore follows what the broker rebuilt,
    the un-restored snapshot survives later persists, book equity seeded
    from the DB, the broker's max-hold cap + deferred TIME_MAX_HOLD for
    unmarked restored orders;
  * strategies — PAIRS exits scored only on aligned bars + hedge frozen
    while the BOOK holds the y leg, QUALITY not stamping the month on a
    cold cache, VMS adopting its pending weight on sighting / sizing from
    the design sleeve / persisting the sighted trade id, the yfinance daily
    session stamp, the baseline exclusion of VOL_MANAGED_SPY.
"""
from __future__ import annotations

import asyncio
from collections import deque
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from app.api.settings import _rewire_drawdown_throttle, _rewire_sleeve_locks
from app.api.strategies import SleeveLockIn, lock_sleeve, unlock_sleeve
from app.db.repos.baseline_book_repo import BaselineBookRepo
from app.db.repos.baseline_trade_repo import BaselineTradeRepo
from app.modules.baseline.book_manager import BookManager
from app.modules.baseline.runner import BaselineRunner
from app.modules.market_data.baseline_broker import (
    BaselineBroker,
    _cap_max_hold,
)
from app.modules.market_data.models import BracketRequest
from app.modules.risk.drawdown_throttle import DrawdownThrottle
from app.modules.risk.sizing import MAX_HOLD_CAP_SECONDS
from app.modules.risk.sleeve_write import make_throttle_sleeve_setter
from app.modules.signals.factors.kalman_hedge import KalmanHedge
from app.modules.strategies.base import BracketSpec, SizeHint, TradeProposal
from app.modules.strategies.pairs_stat_arb import (
    PairsStatArbConfig,
    PairsStatArbStrategy,
    TrackedPair,
)
from app.modules.strategies.sleeve_allocator import (
    SleeveAllocator,
    StrategyMetrics,
)
from app.modules.strategies.sleeve_realloc import run_sleeve_reallocation


# ─────────────────────────── shared fakes ───────────────────────────


class _Strat:
    sleeve_pct = 0.08  # class attr = DESIGN sleeve

    def __init__(self, sid: str = "STRAT") -> None:
        self.id = sid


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


def _slots(*sids: str) -> dict[str, SimpleNamespace]:
    return {sid: SimpleNamespace(strategy=_Strat(sid)) for sid in sids}


# ═══════════════════ sleeve wiring: the clamped setter ═══════════════════


@pytest.mark.asyncio
async def test_shared_setter_never_raises_above_an_operator_lock():
    alloc = SleeveAllocator()
    alloc.lock("ORB", 0.03)
    state = SimpleNamespace(orchestrator=SimpleNamespace(slots=_slots("ORB")),
                            sleeve_allocator=alloc)
    setter = make_throttle_sleeve_setter(lambda: state)
    await setter("ORB", 0.08)  # a throttle RECOVERY restoring design
    assert state.orchestrator.slots["ORB"].strategy.sleeve_pct == pytest.approx(0.03)
    await setter("ORB", 0.01)  # the throttle may still cut BELOW the lock
    assert state.orchestrator.slots["ORB"].strategy.sleeve_pct == pytest.approx(0.01)


@pytest.mark.asyncio
async def test_shared_setter_falls_back_to_the_boot_orchestrator():
    boot_orch = SimpleNamespace(slots=_slots("ORB"))
    state = SimpleNamespace(orchestrator=None, sleeve_allocator=None)
    setter = make_throttle_sleeve_setter(lambda: state, fallback_orchestrator=boot_orch)
    await setter("ORB", 0.04)
    assert boot_orch.slots["ORB"].strategy.sleeve_pct == pytest.approx(0.04)


@pytest.mark.asyncio
async def test_soft_restart_throttle_rewire_installs_the_clamped_setter():
    """The p49.6 defect: `_rewire_drawdown_throttle` installed an UNCLAMPED
    setter, so a throttle RECOVERY after any mode switch overwrote the
    operator's lock. FAILS on p49.6."""
    throttle = DrawdownThrottle(equity_repo=None, engine_state_repo=None, mode="PAPER")
    alloc = SleeveAllocator()
    alloc.lock("ORB", 0.03)
    orch = SimpleNamespace(slots=_slots("ORB"))
    state = SimpleNamespace(
        drawdown_throttle=throttle,
        settings=SimpleNamespace(mode="PAPER"),
        sleeve_allocator=alloc,
        orchestrator=orch,
    )
    _rewire_drawdown_throttle(state, orch, object())
    assert throttle.sleeve_setter is not None
    await throttle.sleeve_setter("ORB", 0.15)  # RECOVERY restoring the snapshot
    assert orch.slots["ORB"].strategy.sleeve_pct == pytest.approx(0.03)


# ═══════════════ sleeve wiring: locks + cuts across a rewire ═══════════════


@pytest.mark.asyncio
async def test_rewire_locks_falls_back_to_the_persisted_store():
    """A dashboard-only boot had no allocator to capture `_prior_sleeve_locks`
    from; the rewire must read the AUTHORITATIVE persisted pins. FAILS on p49.6."""
    es = _FakeEngineState({"sleeve_operator_locks": {"PAIRS_STAT_ARB": 0.02}})
    state = SimpleNamespace(_prior_sleeve_locks=None, engine_state_repo=es)
    sleeve = SleeveAllocator()
    orch = SimpleNamespace(slots=_slots("PAIRS_STAT_ARB"))
    await _rewire_sleeve_locks(state, sleeve, orch)
    assert sleeve._operator_locks["PAIRS_STAT_ARB"] == pytest.approx(0.02)
    assert orch.slots["PAIRS_STAT_ARB"].strategy.sleeve_pct == pytest.approx(0.02)


@pytest.mark.asyncio
async def test_rewire_reapplies_persisted_reallocation_cuts_lock_wins():
    es = _FakeEngineState({
        "sleeve_operator_locks": {"A": 0.05},
        "sleeve_realloc_applied": {"targets": {"A": 0.01, "B": 0.03, "C": 0.50}},
    })
    state = SimpleNamespace(_prior_sleeve_locks=None, engine_state_repo=es)
    orch = SimpleNamespace(slots=_slots("A", "B", "C"))
    await _rewire_sleeve_locks(state, SleeveAllocator(), orch)
    # A: the lock (0.05) wins over the realloc cut (0.01).
    assert orch.slots["A"].strategy.sleeve_pct == pytest.approx(0.05)
    # B: the realloc cut is re-applied to the fresh (design) instance.
    assert orch.slots["B"].strategy.sleeve_pct == pytest.approx(0.03)
    # C: a persisted value above design is clamped to design.
    assert orch.slots["C"].strategy.sleeve_pct == pytest.approx(0.08)


# ═══════════════ the reallocation: no ratchet, right scale ═══════════════

_WINNING = [10.0, -2.0] * 20
_LOSING = [-10.0, 2.0] * 20


def _realloc_state(*, pnls, snapshot=None, equity=None, es_data=None):
    sids = list(pnls)
    orch = SimpleNamespace(slots=_slots(*sids))
    if equity is not None:
        orch._cached_equity = equity
    return SimpleNamespace(
        orchestrator=orch,
        sleeve_allocator=SleeveAllocator(),
        conviction_gate=SimpleNamespace(last_pnls=pnls, snapshot=snapshot or {}),
        audit_logger=_RecordingAudit(),
        engine_state_repo=_FakeEngineState(es_data or {}),
    )


@pytest.mark.asyncio
async def test_equal_evidence_roster_is_not_cut_by_head_count():
    """The p49.6 ratchet: 12 equal strategies each got 1/12 of the budget
    (0.083) and every design sleeve above that was cut on NO evidence."""
    pnls = {f"S{i}": list(_WINNING) for i in range(12)}
    st = _realloc_state(pnls=pnls)
    res = await run_sleeve_reallocation(st)
    assert res["status"] == "ok"
    for sid in pnls:
        assert st.orchestrator.slots[sid].strategy.sleeve_pct == pytest.approx(0.08)
    assert res["applied"] == []


@pytest.mark.asyncio
async def test_relative_loser_is_cut_and_winner_keeps_design():
    st = _realloc_state(pnls={"W": _WINNING, "L": _LOSING})
    await run_sleeve_reallocation(st)
    assert st.orchestrator.slots["W"].strategy.sleeve_pct == pytest.approx(0.08)
    assert st.orchestrator.slots["L"].strategy.sleeve_pct < 0.08
    saved = st.engine_state_repo.data["sleeve_realloc_applied"]["targets"]
    assert "L" in saved and "W" not in saved


@pytest.mark.asyncio
async def test_own_prior_cut_is_restored_when_evidence_recovers():
    """Our own cut from last week is re-derived from design (the persisted
    applied map identifies it as OURS), so a recovered strategy gets its
    sleeve back — no permanent ratchet."""
    st = _realloc_state(
        pnls={"A": _WINNING, "B": _WINNING},
        es_data={"sleeve_realloc_applied": {"targets": {"A": 0.02}}},
    )
    st.orchestrator.slots["A"].strategy.sleeve_pct = 0.02  # our cut, last pass
    await run_sleeve_reallocation(st)
    assert st.orchestrator.slots["A"].strategy.sleeve_pct == pytest.approx(0.08)


@pytest.mark.asyncio
async def test_equal_evidence_keeps_design_regardless_of_drawdown_scale():
    """Two strategies with IDENTICAL evidence keep their design sleeves —
    the relative-share rule never cuts a roster of equals, whatever the
    drawdown scale. (The follow-up review showed this pin cannot detect
    the account-vs-book scale by itself; the scale pins are
    `test_shadow_book_series_is_book_scaled_for_drawdown` and
    `test_combined_series_scales_each_segment_to_its_own_book` in the
    round-2 suite, which pair a primary-scaled series against a
    book-scaled one.)"""
    # Positive overall (a negative-sum series would be FLOORED for both —
    # a vacuous comparison) with a $2.1k peak-to-trough.
    dipped = [100.0, 20.0] * 10 + [-700.0, -700.0, -700.0] + [100.0, 20.0] * 10
    snapshot = {"A": {"source": "primary"}, "B": {"source": "primary"}}
    st = _realloc_state(pnls={"A": dipped, "B": list(dipped)}, snapshot=snapshot,
                        equity=100_000.0)
    await run_sleeve_reallocation(st)
    # Equal evidence, no DD penalty at the account scale → both at design.
    assert st.orchestrator.slots["A"].strategy.sleeve_pct == pytest.approx(0.08)
    assert st.orchestrator.slots["B"].strategy.sleeve_pct == pytest.approx(0.08)


@pytest.mark.asyncio
async def test_locked_strategy_with_thin_sample_is_still_written_through():
    st = _realloc_state(pnls={"A": _WINNING, "B": _WINNING[:4]})
    st.sleeve_allocator.lock("B", 0.03)
    res = await run_sleeve_reallocation(st)
    assert res["status"] == "ok"
    assert st.orchestrator.slots["B"].strategy.sleeve_pct == pytest.approx(0.03)


def test_allocator_does_not_charge_the_budget_for_an_unregistered_lock():
    alloc = SleeveAllocator()
    alloc.lock("GHOST", 0.5)  # a typo / capability-skipped id
    metrics = [
        StrategyMetrics("A", 40, 1.0, 2.0, 0.01, 100.0),
        StrategyMetrics("B", 40, 1.0, 2.0, 0.01, 100.0),
    ]
    out = alloc.recompute(metrics)
    assert out["A"].sleeve_pct + out["B"].sleeve_pct == pytest.approx(1.0)


# ═══════════════════════ lock / unlock endpoint ═══════════════════════


def _request(*, slots: dict | None = None):
    state = SimpleNamespace(
        sleeve_allocator=SleeveAllocator(),
        orchestrator=SimpleNamespace(slots=slots or {}),
        audit_logger=_RecordingAudit(),
        engine_state_repo=_FakeEngineState(),
    )
    return SimpleNamespace(app=SimpleNamespace(state=state))


@pytest.mark.asyncio
async def test_lock_records_the_pre_lock_sleeve_once():
    req = _request(slots=_slots("TOM"))
    req.app.state.orchestrator.slots["TOM"].strategy.sleeve_pct = 0.06
    await lock_sleeve("TOM", SleeveLockIn(sleeve_pct=0.02), req)
    await lock_sleeve("TOM", SleeveLockIn(sleeve_pct=0.03), req)
    assert req.app.state.engine_state_repo.data["sleeve_operator_prelock"]["TOM"] == pytest.approx(0.06)
    out = await unlock_sleeve("TOM", req)
    assert out["restored"] is True
    assert req.app.state.orchestrator.slots["TOM"].strategy.sleeve_pct == pytest.approx(0.06)
    assert "TOM" not in req.app.state.engine_state_repo.data["sleeve_operator_prelock"]


# ═══════════════════════ baseline engine (real repos) ═══════════════════════


class _FakeStrategy:
    sleeve_pct = 0.08
    visual_only = False

    def __init__(self, sid: str = "FAKE_A") -> None:
        self.id = sid
        self.warmups: list[Any] = []
        self.refreshes = 0
        self.emits = 0
        self.seen_rewiring: list[bool] = []
        self.seen_strategies_obj: list[Any] = []
        self.runner: BaselineRunner | None = None

    async def warmup(self, ctx) -> None:
        if self.runner is not None:
            self.seen_rewiring.append(self.runner._rewiring)
            self.seen_strategies_obj.append(self.runner.strategies)
        await asyncio.sleep(0)
        self.warmups.append(ctx)

    async def refresh_params(self, ctx) -> None:
        self.refreshes += 1

    async def emit_proposals(self, ctx):
        self.emits += 1
        if False:  # pragma: no cover — async generator marker
            yield None


def _build_runner(db, store: _FakeEngineState, *, strategies=None):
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


def _bracket(sym: str = "SPY", *, max_hold_seconds: int = 86_400) -> BracketRequest:
    return BracketRequest(
        symbol=sym, side="BUY", qty=10, entry_type="market", limit_price=None,
        take_profit_price=150.0, stop_price=80.0, stop_limit_price=None,
        max_hold_seconds=max_hold_seconds,
    )


def _proposal(sid: str, sym: str = "SPY") -> TradeProposal:
    return TradeProposal(
        strategy_id=sid, tenant_id="default", symbol=sym, side="BUY",
        size_hint=SizeHint.fixed(5),
        bracket=BracketSpec(entry_price=100.0, stop_price=95.0,
                            target_price=110.0, max_hold_seconds=3_600),
        rationale="pin", confidence=0.6,
    )


@pytest.mark.asyncio
async def test_rewire_warms_the_incoming_instances_before_publishing(db):
    runner, *_ = _build_runner(db, _FakeEngineState())
    old_list = runner.strategies
    fake = _FakeStrategy("FAKE_A")
    fake.runner = runner
    await runner.rewire_strategies([fake])
    assert runner.strategies == [fake]
    assert runner._rewiring is False
    # During warmup the OLD list was still published and the flag was up.
    assert fake.seen_rewiring == [True]
    assert fake.seen_strategies_obj[0] is old_list


@pytest.mark.asyncio
async def test_tick_suspends_emits_while_rewiring_or_resetting(db):
    runner, *_ = _build_runner(db, _FakeEngineState())
    fake = _FakeStrategy("FAKE_A")
    await runner.rewire_strategies([fake])
    runner._resetting = True
    await runner.tick()
    assert fake.emits == 0
    runner._resetting = False
    await runner.tick()
    assert fake.emits == 1


@pytest.mark.asyncio
async def test_emit_refreshes_params_before_proposals(db):
    runner, *_ = _build_runner(db, _FakeEngineState())
    fake = _FakeStrategy("FAKE_A")
    await runner.rewire_strategies([fake])
    book_id = runner.book_manager.book_id_for("FAKE_A")
    n0 = fake.refreshes  # the warm-up already refreshed once
    await runner._emit_for_strategy(fake, book_id)
    # Exactly one MORE refresh, on the emit path itself (follow-up review:
    # `>= 1` was satisfied by the warm-up alone).
    assert fake.refreshes == n0 + 1 and fake.emits == 1


@pytest.mark.asyncio
async def test_submit_refuses_a_symbol_the_book_already_holds(db):
    runner, broker, *_ = _build_runner(db, _FakeEngineState())
    fake = _FakeStrategy("FAKE_A")
    await runner.rewire_strategies([fake])
    book_id = runner.book_manager.book_id_for("FAKE_A")
    broker._books[book_id].last_price["SPY"] = 100.0
    await broker.submit_bracket(book_id=book_id, req=_bracket("SPY"), strategy_id="FAKE_A")
    n_before = len(broker._books[book_id].orders)
    ctx = runner._build_ctx("FAKE_A", book_id=book_id)
    assert "SPY" in ctx.open_positions and ctx.book_read_ok is True
    await runner._submit(fake, _proposal("FAKE_A", "SPY"), ctx, book_id)
    assert len(broker._books[book_id].orders) == n_before  # no stacked order


@pytest.mark.asyncio
async def test_failed_book_read_is_flagged_and_fails_closed(db, monkeypatch):
    runner, broker, *_ = _build_runner(db, _FakeEngineState())
    fake = _FakeStrategy("FAKE_A")
    await runner.rewire_strategies([fake])
    book_id = runner.book_manager.book_id_for("FAKE_A")

    def _boom(_bid):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(broker, "open_symbols", _boom)
    ctx = runner._build_ctx("FAKE_A", book_id=book_id)
    assert ctx.book_read_ok is False
    n_before = len(broker._books[book_id].orders)
    await runner._submit(fake, _proposal("FAKE_A", "QQQ"), ctx, book_id)
    assert len(broker._books[book_id].orders) == n_before


@pytest.mark.asyncio
async def test_restore_maps_only_what_the_broker_rebuilt(db):
    store = _FakeEngineState()
    runner, broker, book_repo, trade_repo = _build_runner(db, store)
    book_id = await book_repo.open_book(strategy_id="TOM", starting_equity=10_000.0)
    now = datetime.now(UTC).replace(tzinfo=None)
    good_tid = await trade_repo.insert({
        "tenant_id": "default", "book_id": book_id, "strategy_id": "TOM",
        "symbol": "SPY", "side": "BUY", "entry_time": now, "entry_price": 100.0,
        "qty": 10, "status": "OPEN",
    })
    bad_tid = await trade_repo.insert({
        "tenant_id": "default", "book_id": book_id, "strategy_id": "TOM",
        "symbol": "QQQ", "side": "BUY", "entry_time": now, "entry_price": 100.0,
        "qty": 10, "status": "OPEN",
    })
    row = {
        "book_id": book_id, "order_id": "o-good", "strategy_id": "TOM",
        "symbol": "SPY", "side": "BUY", "qty": 10, "entry_price": 100.0,
        "stop_price": 90.0, "target_price": 120.0,
        "submitted_at": datetime.now(UTC).isoformat(), "max_hold_seconds": 86_400,
    }
    bad = dict(row, order_id="o-bad", symbol="QQQ", submitted_at="not-a-date")
    saved = {
        "orders": [row, bad],
        "order_to_trade": {"o-good": good_tid, "o-bad": bad_tid},
        "order_to_book": {"o-good": book_id, "o-bad": book_id},
    }
    restored, n = await runner._restore_from_snapshot(saved)
    assert n == 1
    assert restored == {good_tid}
    assert "o-good" in runner._order_to_trade_id
    assert "o-bad" not in runner._order_to_trade_id


@pytest.mark.asyncio
async def test_unrestored_snapshot_survives_a_later_persist(db):
    store = _FakeEngineState()
    runner, broker, book_repo, *_ = _build_runner(db, store)
    stale = {
        "orders": [{"book_id": 99, "order_id": "o-stale", "strategy_id": "X",
                    "symbol": "IWM", "side": "BUY", "qty": 1, "entry_price": 1.0,
                    "stop_price": None, "target_price": None,
                    "submitted_at": datetime.now(UTC).isoformat(),
                    "max_hold_seconds": None}],
        "order_to_trade": {"o-stale": 7}, "order_to_book": {"o-stale": 99},
    }
    runner._unrestored_snapshot = stale
    await runner._persist_open_state()
    saved = store.data["baseline_open_orders"]
    assert any(o["order_id"] == "o-stale" for o in saved["orders"])
    assert saved["order_to_trade"]["o-stale"] == 7


@pytest.mark.asyncio
async def test_book_equity_is_seeded_from_the_db_on_warm(db):
    store = _FakeEngineState()
    runner, broker, book_repo, *_ = _build_runner(db, store)
    fake = _FakeStrategy("LOW_VOL")
    await runner.rewire_strategies([fake])
    book_id = runner.book_manager.book_id_for("LOW_VOL")
    await book_repo.update_equity(book_id, 7_200.0)
    # A "restart": a fresh runner over the same db.
    runner2, *_ = _build_runner(db, store)
    await runner2.rewire_strategies([_FakeStrategy("LOW_VOL")])
    assert runner2._cached_equity(book_id) == pytest.approx(7_200.0)


# ═══════════════════════ baseline broker ═══════════════════════


def test_max_hold_cap_matches_the_platform_cap():
    assert _cap_max_hold(30 * 86_400) == MAX_HOLD_CAP_SECONDS
    assert _cap_max_hold(3_600) == 3_600
    assert _cap_max_hold(None) is None


@pytest.mark.asyncio
async def test_submit_bracket_applies_the_platform_hold_cap():
    broker = BaselineBroker(slippage_bps=0.0)
    broker.register_book(book_id=1, strategy_id="Q")
    broker._books[1].last_price["AAPL"] = 100.0
    ref = await broker.submit_bracket(
        book_id=1, req=_bracket("AAPL", max_hold_seconds=30 * 86_400), strategy_id="Q",
    )
    assert broker._books[1].orders[ref.id].max_hold_seconds == MAX_HOLD_CAP_SECONDS


def test_restore_returns_the_rebuilt_ids_only():
    broker = BaselineBroker(slippage_bps=0.0)
    good = {"book_id": 1, "order_id": "a", "strategy_id": "T", "symbol": "SPY",
            "side": "BUY", "qty": 1, "entry_price": 100.0, "stop_price": None,
            "target_price": None, "submitted_at": datetime.now(UTC).isoformat(),
            "max_hold_seconds": None}
    bad = dict(good, order_id="b", submitted_at="garbage")
    assert broker.restore_open_orders([good, bad]) == {"a"}


@pytest.mark.asyncio
async def test_time_max_hold_is_deferred_until_a_real_mark_or_the_grace():
    """A restored over-held order with NO real price yet used to close at
    its entry seed on the first tick — a fabricated ~0 P&L. FAILS on p49.6."""
    broker = BaselineBroker(slippage_bps=0.0)  # market_data=None → no marks
    fills: list = []

    async def _cb(book_id, fill):
        fills.append((book_id, fill))

    broker.on_fill(_cb)
    row = {"book_id": 1, "order_id": "old", "strategy_id": "T", "symbol": "SPY",
           "side": "BUY", "qty": 1, "entry_price": 100.0, "stop_price": None,
           "target_price": None,
           "submitted_at": (datetime.now(UTC) - timedelta(days=10)).isoformat(),
           "max_hold_seconds": 86_400}
    assert broker.restore_open_orders([row]) == {"old"}
    await broker.tick()
    assert fills == []  # deferred: unmarked + inside the grace
    broker._started_at = datetime.now(UTC) - timedelta(minutes=16)
    await broker.tick()
    assert len(fills) == 1 and fills[0][1].reason == "TIME_MAX_HOLD"


# ═══════════════════════ PAIRS ═══════════════════════


def _pair() -> TrackedPair:
    kf = KalmanHedge()
    kf.alpha, kf.beta = 0.0, 1.0
    kf.spread_mean, kf.spread_var, kf.n_seen = 0.0, 1.0, 30
    return TrackedPair(y_symbol="AAA", x_symbol="BBB", p_value=0.01,
                       hedge_ratio_seed=1.0, kf=kf, scan_spread_var=1.0)


def _pairs_ctx(md, *, open_positions=None, book_read_ok=True):
    return SimpleNamespace(
        tenant_id="default", now=datetime(2026, 9, 1, 15, 0, tzinfo=UTC),
        regime="BULL", market_data=md, audit_logger=None,
        open_positions=dict(open_positions or {}), book_read_ok=book_read_ok,
    )


class _PairsMD:
    def __init__(self, closes):
        self.closes = dict(closes)

    def last_bar(self, symbol):
        v = self.closes.get(symbol)
        return SimpleNamespace(close=v[0], ts=v[1]) if v is not None else None

    def recent_bars(self, symbol, n):
        return []


def test_check_exit_ignores_misaligned_legs_and_records_the_frozen_z():
    s = PairsStatArbStrategy(config=PairsStatArbConfig())
    tp = _pair()
    tp.open_position, tp.open_direction = True, "SHORT_Y"
    tp.open_z_at_entry, tp.entry_mean, tp.entry_sigma = 2.5, 0.0, 1.0
    tp.opened_at = datetime(2026, 9, 1, 14, 0, tzinfo=UTC)
    ctx = _pairs_ctx(_PairsMD({}))
    s._check_exit(tp, ctx, 100.0, 100.0, aligned=False)
    assert tp.open_position is True  # mixed-timestamp spread never scores
    s._check_exit(tp, ctx, 100.0, 100.0, aligned=True)
    assert tp.open_position is False  # spread 0 → z_x 0 ≤ exit_z → reverted
    assert tp.last_zx == pytest.approx(0.0)


@pytest.mark.asyncio
async def test_hedge_stays_frozen_while_the_book_holds_the_y_leg():
    """The strategy's own flag is FLAT, but the BOOK still holds AAA (the
    bracket owns that exit): the Kalman must not step and no entry may
    re-arm. FAILS on p49.6."""
    s = PairsStatArbStrategy(config=PairsStatArbConfig())
    tp = _pair()
    tp.spread_win = deque([0.1, -0.1] * 30, maxlen=60)
    s._tracked = {("AAA", "BBB"): tp}
    n_seen = tp.kf.n_seen
    for t in ("t1", "t2", "t3"):
        md = _PairsMD({"AAA": (109.0, t), "BBB": (100.0, t)})  # z ≫ entry
        out = [p async for p in s.emit_proposals(_pairs_ctx(md, open_positions={"AAA": True}))]
        assert out == []
    assert tp.kf.n_seen == n_seen
    assert tp.open_position is False


# ═══════════════════════ probes ═══════════════════════


@pytest.mark.asyncio
async def test_quality_does_not_stamp_the_month_on_a_cold_cache():
    from app.modules.strategies.quality_largecap_tilt import (
        QualityLargeCapTiltLiveProbe,
    )

    class _ColdMD:
        def daily_bars_cached(self, sym, n=2):
            return []

    store = _FakeEngineState()
    probe = QualityLargeCapTiltLiveProbe(universe=["AAA", "BBB"])
    ctx = SimpleNamespace(
        tenant_id="default", now=datetime(2026, 9, 1, 15, 0, tzinfo=UTC),
        equity=100_000.0, open_positions={}, regime=None, market_data=_ColdMD(),
        anthropic=None, finnhub=None, engine_state_repo=store,
    )
    out = [p async for p in probe.emit_proposals(ctx)]
    assert out == []
    assert probe._emitted_month is None
    assert not any("last_rebalance" in k for k in store.data)


@pytest.mark.asyncio
async def test_vms_adopts_the_pending_weight_when_its_row_is_sighted(monkeypatch):
    """On the operator's shared paper account the fill stream is dead, so
    `on_fill` never adopts the pending weight; the band check then ran
    against held=0 and closed the entry a tick after submit — every day.
    FAILS on p49.6."""
    from app.modules.strategies import vol_managed_spy as mod
    from app.modules.strategies.vol_managed_spy import (
        VolManagedSpyConfig,
        VolManagedSpyLiveProbe,
    )

    monkeypatch.setattr(mod, "live_target_weight", lambda closes, cfg: (0.5, "ok"))
    probe = VolManagedSpyLiveProbe(config=VolManagedSpyConfig())
    probe._closes = [300.0 + i * 0.1 for i in range(60)]
    probe._closes_asof = "2026-09-01"
    probe._own_trade_id = 42
    probe._pending_weight = 0.5
    probe._held_weight = 0.0
    store = _FakeEngineState()

    class _MD:
        def daily_bars_cached(self, sym, n=2):
            return [SimpleNamespace(high=301.0, low=299.0, close=300.0)] * max(n, 20)

    ctx = SimpleNamespace(
        tenant_id="default", now=datetime(2026, 9, 1, 15, 0, tzinfo=UTC),
        equity=100_000.0, open_positions={"SPY": object()}, regime=None,
        market_data=_MD(), anthropic=None, finnhub=None, engine_state_repo=store,
    )
    out = [p async for p in probe.emit_proposals(ctx)]
    assert out == []
    assert probe._held_weight == pytest.approx(0.5)
    assert probe._pending_weight is None
    assert probe._resize_pending is False
    assert await probe.wants_close(SimpleNamespace(symbol="SPY", id=42), ctx) is None


@pytest.mark.asyncio
async def test_vms_persists_the_sighted_trade_id():
    from app.modules.strategies.vol_managed_spy import (
        VolManagedSpyConfig,
        VolManagedSpyLiveProbe,
    )

    probe = VolManagedSpyLiveProbe(config=VolManagedSpyConfig())
    store = _FakeEngineState()
    ctx = SimpleNamespace(engine_state_repo=store)
    await probe.on_intraday_tick(SimpleNamespace(symbol="SPY", id=42), ctx)
    assert probe._own_trade_id == 42
    assert any("vms_state" in k for k in store.data), "sighted id must persist"


def test_vms_is_excluded_from_the_baseline_and_flags_itself():
    from app.modules.strategies import registry
    from app.modules.strategies.vol_managed_spy import VolManagedSpyLiveProbe

    assert VolManagedSpyLiveProbe.baseline_excluded is True

    class _FakeVMS:
        id = "VOL_MANAGED_SPY"
        baseline_excluded = True

    class _FakeQ:
        id = "QUALITY_LARGECAP_TILT"

    orig = registry._build_suite
    registry._build_suite = lambda settings: [_FakeVMS(), _FakeQ()]
    try:
        out = registry.build_baseline_strategies(None, ["VOL_MANAGED_SPY", "QUALITY_LARGECAP_TILT"])
    finally:
        registry._build_suite = orig
    assert [s.id for s in out] == ["QUALITY_LARGECAP_TILT"]
    assert out[0].engine_scope == "baseline"


# ═══════════════════════ yfinance daily session stamp ═══════════════════════


def test_daily_session_ts_stamps_et_midnight_not_utc_midnight():
    pd = pytest.importorskip("pandas")
    from zoneinfo import ZoneInfo

    from app.modules.market_data.yfinance_client import _daily_session_ts

    et = ZoneInfo("America/New_York")
    naive = pd.Timestamp("2026-09-02")  # yfinance daily index shape
    out = _daily_session_ts(naive)
    assert out.tzinfo is not None
    assert out.astimezone(et).date().isoformat() == "2026-09-02"  # session date
    assert out.astimezone(et).hour == 0
    aware = pd.Timestamp("2026-09-02 04:00", tz="UTC")
    assert _daily_session_ts(aware) == aware.to_pydatetime()
