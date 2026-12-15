"""P.91 Batch 6 — the LIVE readiness REPORT.

The surface exists to answer one question honestly: what is between this
operator and real money? The tests below pin the properties that make the
answer trustworthy rather than merely present:

  * It NEVER reads as ready when it could not evaluate something. A lock
    that raises, a missing lock, a broker that will not answer — each
    degrades a block and leaves `connect_ready`/`orders_ready` False.
  * It NEVER fabricates. A field it cannot read is None with a reason; a
    stale broker profile is labelled `verified_snapshot` with its timestamp,
    not presented as current.
  * One broken strategy row cannot blank the panel.
  * The honesty label travels with the payload (the verdict is a
    paper-consistency gate, not an edge claim).
"""
from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any

import pytest

from app.modules.executor import live_readiness as LR
from app.modules.executor.live_readiness import (
    build_live_readiness,
    invalidate_cache,
)


class _Gate:
    def __init__(self, key, passing, required):
        self.key, self.passing, self.required_for_connect = key, passing, required
        self.label = f"{key} label"
        self.hint = ""

    def as_dict(self):
        return {
            "key": self.key,
            "label": self.label,
            "passing": self.passing,
            "hint": self.hint,
            "required_for_connect": self.required_for_connect,
        }


class _Report:
    def __init__(self, gates):
        self.gates = gates

    @property
    def connect_ready(self):
        return all(g.passing for g in self.gates if g.required_for_connect)

    @property
    def unlocked(self):
        return all(g.passing for g in self.gates)

    @property
    def failed(self):
        return [g.label for g in self.gates if not g.passing]

    # P.96 — the aggregator now reads the post-P.95 members the executor
    # decides on (`orders_ready` / `order_blockers()`), so the fake must
    # carry them, mirroring the real `LiveLockReport` dataclass.
    @property
    def orders_ready(self):
        return self.unlocked and bool(self.gates) and all(
            g.passing for g in self.gates
        )

    def order_blockers(self):
        return [g.label for g in self.gates if not g.passing]


class _Lock:
    def __init__(self, gates=None, *, raises=False):
        self._gates = gates or []
        self.raises = raises

    async def report_cached(self):
        if self.raises:
            raise RuntimeError("lock exploded")
        return _Report(self._gates)


class _Repo:
    def __init__(self, store=None):
        self.store = dict(store or {})

    async def get(self, key):
        return self.store.get(key)

    async def set(self, key, value):
        self.store[key] = value


def _gates(all_pass=True):
    return [
        _Gate("live_trading_enabled", all_pass, True),
        _Gate("key_verified", all_pass, True),
        _Gate("armed_today", False, False),  # order-time gate, never connect
        _Gate("quiz", all_pass, True),
        _Gate("kill_flag", all_pass, True),
        _Gate("account_check", all_pass, True),
    ]


def _state(**kw):
    base = dict(
        settings=SimpleNamespace(mode="PAPER"),
        live_lock=_Lock(_gates()),
        engine_state_repo=_Repo(),
        alpaca=None,
        orchestrator=None,
        live_ceiling_config=None,
        live_ramp=None,
        trades_repo=None,
        executor=None,
    )
    base.update(kw)
    return SimpleNamespace(**base)


@pytest.fixture(autouse=True)
def _clear_cache():
    invalidate_cache()
    yield
    invalidate_cache()


# ───────────────────────────── fail-closed ─────────────────────────────

@pytest.mark.asyncio
async def test_no_lock_is_not_ready():
    out = await build_live_readiness(_state(live_lock=None), use_cache=False)
    assert out["connect_ready"] is False
    assert out["orders_ready"] is False
    assert out["gates_error"] == "no_lock"
    assert out["blockers"]


@pytest.mark.asyncio
async def test_lock_that_raises_is_not_ready():
    out = await build_live_readiness(
        _state(live_lock=_Lock(raises=True)), use_cache=False
    )
    assert out["connect_ready"] is False
    assert out["orders_ready"] is False
    assert out["gates_error"] == "RuntimeError"


@pytest.mark.asyncio
async def test_connect_ready_does_not_imply_orders_ready():
    """The daily arm gate is required for every real-money ORDER but not to
    CONNECT — the payload must keep those two answers distinct."""
    out = await build_live_readiness(_state(), use_cache=False)
    assert out["connect_ready"] is True
    assert out["orders_ready"] is False
    assert len(out["gates"]) == 6


# ───────────────────────────── account block ─────────────────────────────

@pytest.mark.asyncio
async def test_account_falls_back_to_verified_snapshot_and_says_so():
    repo = _Repo({
        "live_key_verified": {
            "at": "2026-08-01T10:00:00+00:00",
            "key_last4": "9911",
            "profile": {"account_last4": "9911", "status": "ACTIVE",
                        "equity": 9_812.44, "account_type": "margin"},
        }
    })
    out = await build_live_readiness(_state(engine_state_repo=repo), use_cache=False)
    assert out["account"]["source"] == "verified_snapshot"
    assert out["account"]["as_of"] == "2026-08-01T10:00:00+00:00"
    assert out["account"]["profile"]["account_last4"] == "9911"


@pytest.mark.asyncio
async def test_account_is_none_not_zero_when_unknown():
    out = await build_live_readiness(_state(), use_cache=False)
    assert out["account"]["profile"] is None
    assert out["account"]["source"] == "none"


@pytest.mark.asyncio
async def test_live_broker_read_failure_degrades_without_fabricating():
    class _Boom:
        venue = "live"

        async def get_account(self):
            raise RuntimeError("network down")

    out = await build_live_readiness(_state(alpaca=_Boom()), use_cache=False)
    assert out["account"]["error"] == "RuntimeError"
    assert out["account"]["profile"] is None


# ───────────────────────────── limits + PDT ─────────────────────────────

class _Cfg:
    max_position_pct = 0.05
    max_daily_risk_pct = 0.01
    pdt_rule_active = True

    def to_dict(self):
        return {"max_position_pct": 0.05, "max_daily_risk_pct": 0.01,
                "max_concurrent_positions": 3, "allow_shorts": False,
                "pdt_rule_active": True}

    def dollars_at(self, equity):
        return {"equity": equity,
                "max_position_value": round(equity * 0.05, 2),
                "max_daily_dollar_risk": round(equity * 0.01, 2)}


@pytest.mark.asyncio
async def test_limits_translate_percentages_into_dollars_at_real_equity():
    repo = _Repo({"live_key_verified": {
        "at": "x", "profile": {"equity": 10_000.0, "account_type": "margin"}}})
    out = await build_live_readiness(
        _state(engine_state_repo=repo, live_ceiling_config=_Cfg()), use_cache=False
    )
    assert out["limits"]["dollars"]["max_position_value"] == pytest.approx(500.0)
    assert out["limits"]["dollars"]["max_daily_dollar_risk"] == pytest.approx(100.0)


@pytest.mark.asyncio
async def test_limits_report_no_dollars_rather_than_guessing_equity():
    out = await build_live_readiness(
        _state(live_ceiling_config=_Cfg()), use_cache=False
    )
    assert out["limits"]["dollars"] is None
    assert out["limits"]["equity"] is None


class _PdtExecutor:
    """P.107 — the authoritative PDT view (`PaperExecutor.pdt_headroom_view`),
    which the panel now DELEGATES to instead of recomputing."""

    def __init__(self, *, pending: int = 0):
        self._pending = pending
        self.seen: list[tuple[Any, float | None]] = []

    async def pdt_headroom_view(self, *, acct, equity):
        self.seen.append((acct, equity))
        if bool(getattr(acct, "pattern_day_trader", False) or False):
            # Mirrors the real view: a flagged sub-$25k account has its
            # closing leg refused outright.
            return {
                "rule_active": True, "applies": True, "count": None,
                "count_source": "broker", "pending": None, "headroom": 0,
                "block_reason": "pdt:flagged_under_25k",
                "max_day_trades": 3, "window": "5 rolling business days",
            }
        count = int(getattr(acct, "daytrade_count", 0) or 0)
        headroom = 3 - count - self._pending
        return {
            "rule_active": True, "applies": True, "count": count,
            "count_source": "broker", "pending": self._pending,
            "headroom": max(0, headroom),
            "block_reason": None if headroom >= 1 else "pdt:no_headroom",
            "max_day_trades": 3, "window": "5 rolling business days",
        }


@pytest.mark.asyncio
async def test_pdt_applies_on_a_sub_25k_margin_account():
    # P.107 (deliberate update) — the panel no longer computes this itself.
    # It used to return `3 - count` while the gate that actually refuses
    # orders computes `3 - count - pending`, so with open same-day rows the
    # panel said "1 left" where the gate allowed NONE.
    repo = _Repo({"live_key_verified": {"at": "x", "profile": {
        "equity": 9_000.0, "account_type": "margin", "daytrade_count": 2}}})
    ex = _PdtExecutor()
    out = await build_live_readiness(
        _state(engine_state_repo=repo, live_ceiling_config=_Cfg(), executor=ex),
        use_cache=False,
    )
    pdt = out["pdt"]
    assert pdt["applies"] is True
    assert pdt["count"] == 2 and pdt["count_source"] == "broker"
    assert pdt["headroom"] == 1
    assert pdt["source"] == "executor"
    # The profile's broker fields are what the executor is asked about.
    acct, equity = ex.seen[0]
    assert getattr(acct, "daytrade_count") == 2 and equity == 9_000.0


@pytest.mark.asyncio
async def test_pdt_headroom_counts_pending_day_trades_like_the_gate_does():
    """THE divergence: two positions opened today that close before the
    bell are day trades the gate already counts and the panel did not."""
    repo = _Repo({"live_key_verified": {"at": "x", "profile": {
        "equity": 9_000.0, "account_type": "margin", "daytrade_count": 1}}})
    out = await build_live_readiness(
        _state(engine_state_repo=repo, live_ceiling_config=_Cfg(),
               executor=_PdtExecutor(pending=2)),
        use_cache=False,
    )
    pdt = out["pdt"]
    assert pdt["pending"] == 2
    assert pdt["headroom"] == 0            # pre-P.107 this said 2
    assert pdt["block_reason"] == "pdt:no_headroom"


@pytest.mark.asyncio
async def test_pdt_headroom_is_unknown_rather_than_optimistic_without_an_engine():
    """No executor (a dashboard-only boot) → the pending term is
    unknowable, so the headroom is too. A locally-computed number here is
    exactly the divergence P.107 removed."""
    repo = _Repo({"live_key_verified": {"at": "x", "profile": {
        "equity": 9_000.0, "account_type": "margin", "daytrade_count": 2}}})
    out = await build_live_readiness(
        _state(engine_state_repo=repo, live_ceiling_config=_Cfg()), use_cache=False
    )
    pdt = out["pdt"]
    assert pdt["applies"] is True
    assert pdt["headroom"] is None
    assert pdt["block_reason"] == "pdt:engine_not_running"


@pytest.mark.asyncio
async def test_a_sub_25k_cash_account_is_not_told_pdt_does_not_bind():
    """The gate has NO cash-account exemption — it checks only
    pdt_rule_active, intraday, equity < 25k and the broker flag. The panel
    exempted cash accounts and told them PDT did not apply while every
    intraday entry was refused."""
    repo = _Repo({"live_key_verified": {"at": "x", "profile": {
        "equity": 9_000.0, "account_type": "cash", "daytrade_count": 0}}})
    out = await build_live_readiness(
        _state(engine_state_repo=repo, live_ceiling_config=_Cfg(),
               executor=_PdtExecutor()),
        use_cache=False,
    )
    assert out["pdt"]["applies"] is True


@pytest.mark.asyncio
async def test_pdt_does_not_apply_above_25k():
    repo = _Repo({"live_key_verified": {"at": "x", "profile": {
        "equity": 40_000.0, "account_type": "margin", "daytrade_count": 0}}})
    out = await build_live_readiness(
        _state(engine_state_repo=repo, live_ceiling_config=_Cfg()), use_cache=False
    )
    assert out["pdt"]["applies"] is False


@pytest.mark.asyncio
async def test_broker_pdt_flag_means_zero_headroom_regardless_of_count():
    """A flagged sub-$25k account has its closing leg refused — reporting
    '1 day trade left' there would be a lie."""
    repo = _Repo({"live_key_verified": {"at": "x", "profile": {
        "equity": 9_000.0, "account_type": "margin",
        "daytrade_count": 0, "pattern_day_trader": True}}})
    out = await build_live_readiness(
        _state(engine_state_repo=repo, live_ceiling_config=_Cfg(),
               executor=_PdtExecutor()),
        use_cache=False
    )
    assert out["pdt"]["headroom"] == 0


# ───────────────────────────── strategies ─────────────────────────────

class _Slot:
    def __init__(self, strategy, enabled=False):
        self.strategy = strategy
        self.enabled = enabled


def _strategy(sid, **kw):
    return SimpleNamespace(
        id=sid, timeframe=kw.get("timeframe", "MULTI_DAY"),
        sleeve_pct=kw.get("sleeve_pct", 0.08),
        requires_shorting=kw.get("requires_shorting", False),
        requires_options_routing=kw.get("requires_options_routing", False),
    )


@pytest.mark.asyncio
async def test_non_scored_strategies_are_excluded():
    orch = SimpleNamespace(slots={
        "MOMENTUM_DEMO": _Slot(_strategy("MOMENTUM_DEMO")),
        "HELLO_WORLD": _Slot(_strategy("HELLO_WORLD")),
        "ORB_BREAKOUT": _Slot(_strategy("ORB_BREAKOUT")),
    })
    out = await build_live_readiness(_state(orchestrator=orch), use_cache=False)
    assert [r["strategy_id"] for r in out["strategies"]] == ["ORB_BREAKOUT"]


@pytest.mark.asyncio
async def test_structural_refusals_are_surfaced_per_row():
    orch = SimpleNamespace(slots={
        "PAIRS_STAT_ARB": _Slot(_strategy("PAIRS_STAT_ARB", requires_shorting=True)),
        "EARNINGS_SHORT_VOL": _Slot(
            _strategy("EARNINGS_SHORT_VOL", requires_options_routing=True)
        ),
    })
    out = await build_live_readiness(_state(orchestrator=orch), use_cache=False)
    by_id = {r["strategy_id"]: r for r in out["strategies"]}
    assert by_id["PAIRS_STAT_ARB"]["requires_shorting"] is True
    assert by_id["EARNINGS_SHORT_VOL"]["requires_options_routing"] is True


@pytest.mark.asyncio
async def test_one_broken_strategy_row_does_not_blank_the_panel(monkeypatch):
    async def _boom(state, sid, **kw):
        if sid == "ORB_BREAKOUT":
            raise RuntimeError("verdict exploded")
        return SimpleNamespace(as_dict=lambda: {"strategy_id": sid, "gate": {}})

    monkeypatch.setattr(
        "app.modules.strategies.live_enable.live_verdict", _boom
    )
    orch = SimpleNamespace(slots={
        "ORB_BREAKOUT": _Slot(_strategy("ORB_BREAKOUT")),
        "RSI2_REVERSION": _Slot(_strategy("RSI2_REVERSION")),
    })
    out = await build_live_readiness(_state(orchestrator=orch), use_cache=False)
    by_id = {r["strategy_id"]: r for r in out["strategies"]}
    assert by_id["ORB_BREAKOUT"]["verdict"]["error"] == "RuntimeError"
    assert "error" not in by_id["RSI2_REVERSION"]["verdict"]


@pytest.mark.asyncio
async def test_enabled_live_count_reflects_slots():
    orch = SimpleNamespace(slots={
        "ORB_BREAKOUT": _Slot(_strategy("ORB_BREAKOUT"), enabled=True),
        "RSI2_REVERSION": _Slot(_strategy("RSI2_REVERSION"), enabled=False),
    })
    out = await build_live_readiness(_state(orchestrator=orch), use_cache=False)
    assert out["enabled_live_count"] == 1


# ───────────────────────────── honesty + caching ─────────────────────────────

@pytest.mark.asyncio
async def test_payload_carries_the_honesty_note():
    out = await build_live_readiness(_state(), use_cache=False)
    note = out["honesty_note"]
    assert "PAPER-CONSISTENCY" in note.upper()
    assert "NOT a claim" in note or "not a claim" in note.lower()
    assert "DSR" in note


@pytest.mark.asyncio
async def test_available_in_paper_mode_too():
    """A PAPER operator must be able to see what LIVE would require."""
    out = await build_live_readiness(_state(), use_cache=False)
    assert out["mode"] == "PAPER"
    assert out["status"] == "ok"


@pytest.mark.asyncio
async def test_cache_serves_a_repeat_call_and_marks_it():
    st = _state()
    first = await build_live_readiness(st)
    assert first["cached"] is False
    second = await build_live_readiness(st)
    assert second["cached"] is True


@pytest.mark.asyncio
async def test_invalidate_cache_forces_a_fresh_read():
    st = _state()
    await build_live_readiness(st)
    invalidate_cache()
    again = await build_live_readiness(st)
    assert again["cached"] is False


@pytest.mark.asyncio
async def test_cache_does_not_leak_across_a_mode_switch():
    st = _state()
    await build_live_readiness(st)
    st.settings.mode = "LIVE"
    out = await build_live_readiness(st)
    assert out["cached"] is False
    assert out["mode"] == "LIVE"


@pytest.mark.asyncio
async def test_cache_expires(monkeypatch):
    """Advance the module's OWN clock indirection — never the process-global
    `time.monotonic` (P.52.F: that also freezes pytest-timeout's timer thread
    and the asyncio loop)."""
    st = _state()
    await build_live_readiness(st)
    base = time.monotonic()
    monkeypatch.setattr(LR, "_monotonic", lambda: base + LR.CACHE_TTL_S + 1.0)
    out = await build_live_readiness(st)
    assert out["cached"] is False


# ═════════════ P.96 — the payload mirrors the executor's decision ═════════════


class _LockWith:
    def __init__(self, report):
        self._report = report

    async def report_cached(self):
        return self._report


@pytest.mark.asyncio
async def test_payload_orders_ready_mirrors_the_executors_definition():
    """P.96 review — this payload emitted the PRE-P.95 `report.unlocked`
    while the executor decides on `report.orders_ready`; P.95 A5 existed
    precisely to stop those two notions drifting. A report whose gates
    all pass but whose `unlocked` is False (an evaluation error appended
    to `failed` without failing a gate) must read orders_ready=False WITH
    a non-empty blockers list — the both-sources-agree contract, now
    visible at the API layer."""

    class _DriftReport(_Report):
        @property
        def unlocked(self):  # an eval error populated `failed`
            return False

        @property
        def failed(self):
            return ["live_enabled_check_err(OperationalError)"]

        @property
        def orders_ready(self):
            return False  # both-sources-agree: unlocked gates it

        def order_blockers(self):
            return list(self.failed)

    gates = [_Gate("env", True, True), _Gate("key", True, True)]
    out = await build_live_readiness(
        _state(live_lock=_LockWith(_DriftReport(gates))), use_cache=False
    )
    assert out["orders_ready"] is False
    assert out["blockers"], "not-ready must carry blockers"


@pytest.mark.asyncio
async def test_payload_orders_ready_cannot_regress_to_unlocked():
    """P.96 review hardening — the parity pin above ALSO passes on the
    pre-P.96 emission (its fixture has unlocked=False AND failed truthy,
    so `unlocked`/`failed` happen to give the same answers). This fixture
    diverges the OTHER way: the pre-P.95 `unlocked` says GO with an empty
    `failed`, while the executor's own `orders_ready` says NO and
    `order_blockers()` names a gate label that `failed` never carries.
    The old emission would read ready-with-no-blockers here; a regression
    back to `unlocked`/`failed` goes red on this test."""

    class _InverseDriftReport(_Report):
        @property
        def unlocked(self):  # the pre-P.95 notion says GO...
            return True

        @property
        def failed(self):  # ...and carries no blockers
            return []

        @property
        def orders_ready(self):  # the executor's definition says NO
            return False

        def order_blockers(self):
            return ["Armed for today (real-money orders)"]

    gates = [_Gate("env", True, True), _Gate("key", True, True)]
    out = await build_live_readiness(
        _state(live_lock=_LockWith(_InverseDriftReport(gates))),
        use_cache=False,
    )
    assert out["orders_ready"] is False
    assert "Armed for today (real-money orders)" in out["blockers"]
