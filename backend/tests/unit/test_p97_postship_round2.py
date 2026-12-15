"""P.97 post-ship audit — review round 2 pins.

An adversarial refute-by-default review of the p49.7 FIX SET itself
confirmed a second layer of defects (most in the fixes' own edge cases).
Every test here fails on the round-1 tree:

  * the reallocator's own-cut restore never worked IN-PROCESS (unrounded
    slot vs 6-dp persisted target), a respected foreign cut was laundered
    into "ours", an own cut did not survive a lock, and the drawdown scale
    branch for the shadow book was unreachable;
  * unlock during an active throttle tier let RECOVERY re-install the
    lock value; a pre-build lock had no way back to design;
  * a failed engine_state READ at boot let the first fill wipe the only
    snapshot; the retry never orphan-cancelled; boot seed-pause used the
    config equity; reset kept the stash; the one-per-symbol guard trusted
    a per-pass snapshot; de-rostered books lived forever;
  * a restored sibling on the same symbol got a fabricated STOP/TARGET at
    the other order's seed; the hold cap was skipped on restore.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from app.api.strategies import SleeveLockIn, lock_sleeve, unlock_sleeve
from app.db.repos.baseline_book_repo import BaselineBookRepo
from app.db.repos.baseline_trade_repo import BaselineTradeRepo
from app.modules.baseline.book_manager import BookManager
from app.modules.baseline.runner import BaselineRunner
from app.modules.market_data.baseline_broker import BaselineBroker
from app.modules.market_data.models import BracketRequest
from app.modules.risk.sizing import MAX_HOLD_CAP_SECONDS
from app.modules.strategies.base import BracketSpec, SizeHint, TradeProposal
from app.modules.strategies.sleeve_allocator import SleeveAllocator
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


class _FlakyEngineState(_FakeEngineState):
    """Raises on the first N reads of the open-orders key (a 'database is
    locked' at boot), then behaves."""

    def __init__(self, data: dict | None = None, *, fail_reads: int = 1) -> None:
        super().__init__(data)
        self.fail_reads = fail_reads

    async def get(self, key: str, default: Any = None) -> Any:
        if key == "baseline_open_orders" and self.fail_reads > 0:
            self.fail_reads -= 1
            raise RuntimeError("database is locked")
        return await super().get(key, default)


def _slots(*sids: str) -> dict[str, SimpleNamespace]:
    return {sid: SimpleNamespace(strategy=_Strat(sid)) for sid in sids}


_STRONG = [12.0, -2.0] * 20
_WINNING = [10.0, -2.0] * 20
_MID = [8.0, -2.0] * 20
_WEAK = [6.0, -2.0] * 20
_LOSING = [-10.0, 2.0] * 20


def _realloc_state(*, pnls, snapshot=None, equity=None, es=None):
    sids = list(pnls)
    orch = SimpleNamespace(slots=_slots(*sids))
    if equity is not None:
        orch._cached_equity = equity
    return SimpleNamespace(
        orchestrator=orch,
        sleeve_allocator=SleeveAllocator(),
        conviction_gate=SimpleNamespace(last_pnls=pnls, snapshot=snapshot or {}),
        audit_logger=_RecordingAudit(),
        engine_state_repo=es if es is not None else _FakeEngineState(),
    )


def _request(*, slots: dict | None = None):
    state = SimpleNamespace(
        sleeve_allocator=SleeveAllocator(),
        orchestrator=SimpleNamespace(slots=slots or {}),
        audit_logger=_RecordingAudit(),
        engine_state_repo=_FakeEngineState(),
    )
    return SimpleNamespace(app=SimpleNamespace(state=state))


# ═══════════════════ reallocator: ownership + scale ═══════════════════


@pytest.mark.asyncio
async def test_own_cut_is_restored_in_process_with_generic_evidence():
    """Round 1 wrote an UNROUNDED target to the slot and persisted
    round(target, 6); the 1e-9 ownership test never matched, so the loop's
    own cuts read as foreign and were never re-derived until a restart."""
    es = _FakeEngineState()
    pnls = {"A": _STRONG, "B": _WINNING, "C": _MID, "D": _LOSING, "E": _WEAK}
    st = _realloc_state(pnls=pnls, es=es)
    await run_sleeve_reallocation(st)
    d = st.orchestrator.slots["D"].strategy
    assert d.sleeve_pct < 0.08
    targets = es.data["sleeve_realloc_applied"]["targets"]
    assert "D" in targets
    # What the slot holds IS what was persisted — byte-identical.
    for sid, v in targets.items():
        assert st.orchestrator.slots[sid].strategy.sleeve_pct == v
    # D's evidence recovers to the roster top — SAME process, no restart.
    st.conviction_gate.last_pnls = dict(pnls, D=list(_STRONG))
    await run_sleeve_reallocation(st)
    assert d.sleeve_pct == pytest.approx(0.08)


@pytest.mark.asyncio
async def test_respected_foreign_cut_is_never_claimed_or_raised():
    es = _FakeEngineState()
    st = _realloc_state(pnls={"A": _WINNING, "B": _WINNING}, es=es)
    st.orchestrator.slots["B"].strategy.sleeve_pct = 0.04  # a lifecycle cut
    await run_sleeve_reallocation(st)
    assert st.orchestrator.slots["B"].strategy.sleeve_pct == pytest.approx(0.04)
    assert "B" not in es.data["sleeve_realloc_applied"]["targets"]
    await run_sleeve_reallocation(st)  # the pass that used to launder it
    assert st.orchestrator.slots["B"].strategy.sleeve_pct == pytest.approx(0.04)


@pytest.mark.asyncio
async def test_own_cut_survives_a_lock_and_is_re_derived_after_unlock():
    es = _FakeEngineState()
    pnls = {"A": _WINNING, "D": _LOSING}
    st = _realloc_state(pnls=pnls, es=es)
    await run_sleeve_reallocation(st)
    d = st.orchestrator.slots["D"].strategy
    cut = d.sleeve_pct
    assert cut < 0.08
    # Operator locks D; a weekly pass runs while locked.
    st.sleeve_allocator.lock("D", 0.02)
    d.sleeve_pct = 0.02
    await run_sleeve_reallocation(st)
    assert es.data["sleeve_realloc_applied"]["targets"]["D"] == cut
    # Unlock restores the pre-lock value (= the loop's own cut) …
    st.sleeve_allocator.unlock("D")
    d.sleeve_pct = cut
    # … and the loop still recognises it as its own when evidence recovers.
    st.conviction_gate.last_pnls = dict(pnls, D=list(_WINNING))
    await run_sleeve_reallocation(st)
    assert d.sleeve_pct == pytest.approx(0.08)


@pytest.mark.asyncio
async def test_shadow_book_series_is_book_scaled_for_drawdown():
    """The conviction gate never stamps source 'baseline' (only
    'primary'/'combined'), so the round-1 book-scale branch was dead and a
    30% shadow-book drawdown read as 3% of the account."""
    # Positive overall (so nothing is floored) with a $2.1k peak-to-trough.
    dipped = [100.0, 20.0] * 10 + [-700.0] * 3 + [100.0, 20.0] * 10
    snapshot = {
        "A": {"source": "combined", "n_primary": 0},
        "B": {"source": "primary"},
    }
    st = _realloc_state(pnls={"A": dipped, "B": list(dipped)}, snapshot=snapshot,
                        equity=100_000.0)
    await run_sleeve_reallocation(st)
    # A: 21% of the $10k book → the allocator's max-DD penalty → cut.
    assert st.orchestrator.slots["A"].strategy.sleeve_pct < 0.08
    # B: the same dollars are 2.1% of the account → design.
    assert st.orchestrator.slots["B"].strategy.sleeve_pct == pytest.approx(0.08)


@pytest.mark.asyncio
async def test_combined_series_scales_each_segment_to_its_own_book():
    # most-recent-first: the dip is the PRIMARY segment (n_primary=3).
    series = [-700.0] * 3 + [100.0, 20.0] * 20
    snap_split = {"A": {"source": "combined", "n_primary": 3},
                  "B": {"source": "combined", "n_primary": 0}}
    st = _realloc_state(pnls={"A": series, "B": list(series)}, snapshot=snap_split,
                        equity=100_000.0)
    await run_sleeve_reallocation(st)
    # A: the dip is real-account money → 2.1% → no penalty → design.
    assert st.orchestrator.slots["A"].strategy.sleeve_pct == pytest.approx(0.08)
    # B: the same dollars with no split info → book-scaled 21% → penalised.
    assert st.orchestrator.slots["B"].strategy.sleeve_pct < 0.08


# ═══════════════════ unlock: throttle + pre-build locks ═══════════════════


@pytest.mark.asyncio
async def test_unlock_during_throttle_rewrites_the_recovery_snapshot():
    req = _request(slots=_slots("TOM"))
    tom = req.app.state.orchestrator.slots["TOM"].strategy
    await lock_sleeve("TOM", SleeveLockIn(sleeve_pct=0.02), req)  # prelock 0.08
    es = req.app.state.engine_state_repo
    es.data["drawdown_throttle_state"] = {
        "active_level": "DRAWDOWN_THROTTLE_50PCT",
        "pre_throttle_sleeves": {"TOM": 0.02},  # ENGAGE captured the LOCK
    }
    out = await unlock_sleeve("TOM", req)
    assert tom.sleeve_pct == pytest.approx(0.02)  # left to the throttle
    assert out["snapshot_rewritten"] is True
    assert es.data["drawdown_throttle_state"]["pre_throttle_sleeves"]["TOM"] == pytest.approx(0.08)
    assert "TOM" not in (es.data.get("sleeve_operator_prelock") or {})


@pytest.mark.asyncio
async def test_unlock_during_throttle_keeps_the_prelock_when_no_snapshot_entry():
    req = _request(slots=_slots("TOM"))
    tom = req.app.state.orchestrator.slots["TOM"].strategy
    await lock_sleeve("TOM", SleeveLockIn(sleeve_pct=0.02), req)
    es = req.app.state.engine_state_repo
    es.data["drawdown_throttle_state"] = {"active_level": "DRAWDOWN_THROTTLE_50PCT"}
    out = await unlock_sleeve("TOM", req)
    assert out["snapshot_rewritten"] is False
    assert es.data["sleeve_operator_prelock"]["TOM"] == pytest.approx(0.08)
    # After recovery, unlocking again restores the kept pre-lock value.
    es.data["drawdown_throttle_state"] = {"active_level": None}
    out2 = await unlock_sleeve("TOM", req)
    assert out2["restored"] is True
    assert tom.sleeve_pct == pytest.approx(0.08)


@pytest.mark.asyncio
async def test_unlock_of_a_prebuild_lock_restores_design_or_the_reallocators_cut():
    # p49.6-era lock: in the allocator + the slot, but NO pre-lock record.
    req = _request(slots=_slots("TOM"))
    tom = req.app.state.orchestrator.slots["TOM"].strategy
    req.app.state.sleeve_allocator.lock("TOM", 0.02)
    tom.sleeve_pct = 0.02
    out = await unlock_sleeve("TOM", req)
    assert out["restored"] is True and out["prelock_synthesized"] == "design"
    assert tom.sleeve_pct == pytest.approx(0.08)

    req2 = _request(slots=_slots("TOM"))
    tom2 = req2.app.state.orchestrator.slots["TOM"].strategy
    req2.app.state.engine_state_repo.data["sleeve_realloc_applied"] = {
        "targets": {"TOM": 0.05},
    }
    req2.app.state.sleeve_allocator.lock("TOM", 0.02)
    tom2.sleeve_pct = 0.02
    out2 = await unlock_sleeve("TOM", req2)
    assert out2["prelock_synthesized"] == "reallocator_cut"
    assert tom2.sleeve_pct == pytest.approx(0.05)


# ═══════════════════ validation engine (real repos) ═══════════════════


class _FakeStrategy:
    sleeve_pct = 0.08
    visual_only = False

    def __init__(self, sid: str = "FAKE_A") -> None:
        self.id = sid

    async def warmup(self, ctx) -> None:
        return None

    async def emit_proposals(self, ctx):
        if False:  # pragma: no cover — async generator marker
            yield None


def _build_runner(db, store, *, strategies=None, starting_equity: float = 10_000.0):
    book_repo = BaselineBookRepo(db)
    trade_repo = BaselineTradeRepo(db)
    broker = BaselineBroker(slippage_bps=0.0)
    book_manager = BookManager(
        book_repo=book_repo, trade_repo=trade_repo, broker=broker,
        starting_equity_per_strategy=starting_equity,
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
async def test_failed_snapshot_read_at_boot_is_retried_not_clobbered(db):
    """Round 1 stashed the snapshot only when the RESTORE raised; a failed
    READ stashed nothing, so the first fill overwrote the only copy and the
    prior multi-day hold stayed OPEN forever."""
    store = _FakeEngineState()
    runner, broker, book_repo, trade_repo = _build_runner(db, store)
    await runner.rewire_strategies([_FakeStrategy("TOM")])
    book_id = runner.book_manager.book_id_for("TOM")
    broker._books[book_id].last_price["SPY"] = 100.0
    ref = await broker.submit_bracket(
        book_id=book_id, req=_bracket("SPY", max_hold_seconds=7 * 86_400),
        strategy_id="TOM",
    )
    tid = runner._order_to_trade_id[ref.id]
    snapshot = store.data["baseline_open_orders"]
    # An OPEN row nothing can reconstruct (persist failed in the old process).
    orphan_tid = await trade_repo.insert({
        "tenant_id": "default", "book_id": book_id, "strategy_id": "TOM",
        "symbol": "QQQ", "side": "BUY",
        "entry_time": (datetime.now(UTC) - timedelta(days=2)).replace(tzinfo=None),
        "entry_price": 100.0, "qty": 10, "status": "OPEN",
    })

    flaky = _FlakyEngineState({"baseline_open_orders": snapshot}, fail_reads=1)
    runner2, broker2, book_repo2, trade_repo2 = _build_runner(
        db, flaky, strategies=[_FakeStrategy("TOM")],
    )
    await runner2.warmup()
    assert runner2._restore_read_failed is True
    assert broker2.list_open_orders(book_id) == []
    # The book must NOT have been closed as "de-rostered" while the restore
    # was pending (follow-up review).
    assert (await book_repo2.get(book_id)).closed_at is None
    # A persist while the read is unresolved must NOT touch the snapshot.
    await runner2._persist_open_state()
    assert flaky.data["baseline_open_orders"]["orders"], "snapshot clobbered"
    # The retry re-reads, restores, and finishes the orphan-cancel.
    await runner2._retry_restore()
    assert runner2._restore_read_failed is False
    assert broker2.list_open_orders(book_id)
    assert (await trade_repo2.get(tid)).status == "OPEN"
    assert (await trade_repo2.get(orphan_tid)).status == "CANCELED"
    assert (await book_repo2.get(book_id)).closed_at is None


@pytest.mark.asyncio
async def test_seed_pause_uses_the_rows_own_starting_equity(db):
    store = _FakeEngineState()
    runner, broker, book_repo, trade_repo = _build_runner(db, store)
    await runner.rewire_strategies([_FakeStrategy("LOW_VOL")])
    book_id = runner.book_manager.book_id_for("LOW_VOL")
    await book_repo.update_equity(book_id, 9_500.0)  # 5% down on a $10k row
    # Operator raised the config to $25k without a reset.
    runner2, *_ = _build_runner(db, store, starting_equity=25_000.0)
    runner2.book_manager.starting_equity = 25_000.0
    runner2.drawdown_pause_pct = 0.25
    await runner2.rewire_strategies([_FakeStrategy("LOW_VOL")])
    assert book_id not in runner2._paused_books  # was paused at 62% "drawdown"


@pytest.mark.asyncio
async def test_reset_clears_the_restore_stash(db):
    store = _FakeEngineState()
    runner, *_ = _build_runner(db, store)
    runner._unrestored_snapshot = {"orders": [{"order_id": "stale"}]}
    runner._restore_read_failed = True
    await runner.on_books_reset()
    assert runner._unrestored_snapshot is None
    assert runner._restore_read_failed is False


@pytest.mark.asyncio
async def test_submit_checks_the_broker_live_not_only_the_ctx_snapshot(db):
    store = _FakeEngineState()
    runner, broker, *_ = _build_runner(db, store)
    fake = _FakeStrategy("FAKE_A")
    await runner.rewire_strategies([fake])
    book_id = runner.book_manager.book_id_for("FAKE_A")
    ctx = runner._build_ctx("FAKE_A", book_id=book_id)  # snapshot: nothing open
    assert "SPY" not in ctx.open_positions
    broker._books[book_id].last_price["SPY"] = 100.0
    await broker.submit_bracket(book_id=book_id, req=_bracket("SPY"), strategy_id="FAKE_A")
    n_before = len(broker._books[book_id].orders)
    await runner._submit(fake, _proposal("FAKE_A", "SPY"), ctx, book_id)
    assert len(broker._books[book_id].orders) == n_before


@pytest.mark.asyncio
async def test_derostered_book_is_closed_at_boot(db):
    store = _FakeEngineState()
    runner, broker, book_repo, _tr = _build_runner(
        db, store, strategies=[_FakeStrategy("FAKE_A")],
    )
    ghost = await book_repo.open_book(strategy_id="GHOST", starting_equity=10_000.0)
    await runner.warmup()
    assert (await book_repo.get(ghost)).closed_at is not None
    fa = runner.book_manager.book_id_for("FAKE_A")
    assert (await book_repo.get(fa)).closed_at is None


# ═══════════════════ broker ═══════════════════


def _row(order_id: str, *, entry: float, stop: float, target: float, sym: str = "AAA",
         max_hold: int | None = None) -> dict:
    return {
        "book_id": 1, "order_id": order_id, "strategy_id": "T", "symbol": sym,
        "side": "BUY", "qty": 1, "entry_price": entry, "stop_price": stop,
        "target_price": target, "submitted_at": datetime.now(UTC).isoformat(),
        "max_hold_seconds": max_hold,
    }


@pytest.mark.asyncio
async def test_restored_sibling_on_the_same_symbol_gets_no_fabricated_close():
    broker = BaselineBroker(slippage_bps=0.0)
    fills: list = []

    async def _cb(book_id, fill):
        fills.append(fill)

    broker.on_fill(_cb)
    rows = [
        _row("o1", entry=100.0, stop=97.0, target=106.0),
        _row("o2", entry=110.0, stop=107.0, target=116.0),
    ]
    assert broker.restore_open_orders(rows) == {"o1", "o2"}
    await broker.tick()  # no real mark yet — the shared seed is o1's entry
    assert fills == [], "o2 was stopped at o1's entry seed (fabricated)"
    # A real mark arrives: o2's stop is genuinely crossed, o1's is not.
    broker.market_data = SimpleNamespace(
        last_bar=lambda symbol, timeframe="5Min": SimpleNamespace(close=105.0)
    )
    await broker.tick()
    assert [(f.order_id, f.reason) for f in fills] == [("o2", "STOP")]
    assert fills[0].price == pytest.approx(105.0)


def test_restore_applies_the_platform_hold_cap():
    broker = BaselineBroker(slippage_bps=0.0)
    assert broker.restore_open_orders([_row("o", entry=100.0, stop=90.0, target=120.0,
                                             max_hold=30 * 86_400)]) == {"o"}
    assert broker._books[1].orders["o"].max_hold_seconds == MAX_HOLD_CAP_SECONDS
