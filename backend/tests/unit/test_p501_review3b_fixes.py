"""Round-3 review fixes, second batch.

- The kill switch counted a partly filled close order as a confirmed close,
  so a flatten with shares still open reported `complete: true`.
- A flatten that raised or was cancelled published no outcome frame, so the
  "positions are being closed" toast stayed up.
- An operator re-press reported under its own reason, so its outcome never
  replaced the automated kill's toast.
- Tier-4 self-refine checked only the $250 total, not its own $50 cap.
- A correlation cut lived only on the in-memory strategy: a relaunch or mode
  switch undid it, and the weekly run then skipped it as "already cut".
- A correlation run that could not evaluate wrote no audit row.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.modules.executor.kill_switch import KillSwitch
from tests.unit.test_p100_kill_switch_bounded import _Broker, _Repo


def _row(symbol="AAA", qty=10, id=None, **kw):
    return SimpleNamespace(symbol=symbol, qty=qty, id=id, **kw)


class _Bus:
    def __init__(self):
        self.frames = []

    def publish(self, topic, payload):
        self.frames.append((topic, payload))

    def kill_frames(self):
        return [p for t, p in self.frames if t == "HEALTH" and p.get("event") == "KILL_SWITCH"]


def _ks(broker, repo, bus=None, mode="LIVE"):
    ks = KillSwitch(alpaca=broker, trades_repo=repo, mode=mode, broadcaster=bus)  # type: ignore[arg-type]
    ks._verify_delay_s = 0.0
    return ks


class _OrderBroker(_Broker):
    def __init__(self, order, **kw):
        super().__init__(**kw)
        self.order = order

    async def get_order(self, oid, *, nested=False):
        return self.order


# ─────────────────────────── kill switch verify ───────────────────────────


@pytest.mark.asyncio
async def test_a_close_still_partly_filled_is_not_a_confirmed_close():
    broker = _OrderBroker(SimpleNamespace(status="partially_filled", filled_qty=4, qty=10))
    bus = _Bus()
    res = await _ks(broker, _Repo([_row("AAA", qty=10)]), bus).engage(reason="DAILY_LOSS_5PCT")
    assert broker.close_calls == [("AAA", 10)]  # never re-sent
    assert res["unverified"] == 1
    assert bus.kill_frames()[-1]["complete"] is False


@pytest.mark.asyncio
async def test_a_cancelled_partial_close_is_unverified_and_not_resent():
    broker = _OrderBroker(SimpleNamespace(status="canceled", filled_qty=4, qty=10))
    res = await _ks(broker, _Repo([_row("AAA", qty=10)])).engage(reason="DAILY_LOSS_5PCT")
    assert broker.close_calls == [("AAA", 10)]
    assert res["unverified"] == 1
    assert res["partial_fills_unverified"] == 1


@pytest.mark.asyncio
async def test_a_close_filled_in_full_is_confirmed_whatever_the_status_says():
    broker = _OrderBroker(SimpleNamespace(status="partially_filled", filled_qty=10, qty=10))
    bus = _Bus()
    res = await _ks(broker, _Repo([_row("AAA", qty=10)]), bus).engage(reason="DAILY_LOSS_5PCT")
    assert res["unverified"] == 0
    assert bus.kill_frames()[-1]["complete"] is True


@pytest.mark.asyncio
async def test_a_cancelled_close_with_no_fill_is_still_retried_once():
    broker = _OrderBroker(SimpleNamespace(status="canceled", filled_qty=0, qty=10))
    await _ks(broker, _Repo([_row("AAA", qty=10)])).engage(reason="DAILY_LOSS_5PCT")
    assert len(broker.close_calls) >= 2


# ─────────────────────────── kill switch frames ───────────────────────────


@pytest.mark.asyncio
async def test_a_cancelled_flatten_still_publishes_an_outcome():
    broker = _Broker(close_delay_s=5.0)
    bus = _Bus()
    ks = _ks(broker, _Repo([_row("AAA")]), bus)
    task = asyncio.create_task(ks.engage(reason="drawdown_kill: 0.52"))
    for _ in range(50):
        await asyncio.sleep(0.01)
        if broker.close_calls:
            break
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    frames = bus.kill_frames()
    assert len(frames) == 1
    assert frames[0]["interrupted"] is True
    assert frames[0]["complete"] is False
    assert frames[0]["reason"] == "drawdown_kill: 0.52"


@pytest.mark.asyncio
async def test_a_finished_flatten_publishes_exactly_one_outcome():
    bus = _Bus()
    await _ks(_Broker(), _Repo([_row("AAA")]), bus).engage(reason="DAILY_LOSS_5PCT")
    frames = bus.kill_frames()
    assert len(frames) == 1 and "interrupted" not in frames[0]


@pytest.mark.asyncio
async def test_an_operator_re_press_reports_under_the_kills_own_reason():
    broker = _Broker(hang_symbols={"AAA"})
    bus = _Bus()
    ks = _ks(broker, _Repo([_row("AAA"), _row("BBB")]), bus)
    first = await ks.engage(reason="DAILY_LOSS_5PCT")
    assert first["unverified"]
    await ks.engage(reason="operator_kill_via_ui", retry_incomplete=True)
    last = bus.kill_frames()[-1]
    assert last["reason"] == "DAILY_LOSS_5PCT"
    assert last["retry"] is True


# ─────────────────────────── self-refine feature cap ───────────────────────────


@pytest.mark.asyncio
async def test_self_refine_checks_its_own_feature_cap():
    from app.modules.strategies.self_refine_analyzer import SelfRefineAnalyzer

    seen = []

    class _Gov:
        def decide(self, *, daily_spend, feature=None, as_of=None):
            seen.append(feature)
            return SimpleNamespace(action="DISABLE" if feature == "tier_4_critique" else "OK",
                                   cumulative_usd=50.0)

    class _State:
        async def get(self, k):
            return {}

    class _Audit:
        rows = []

        async def record(self, *, action, user, payload):
            self.rows.append(action)

    a = SelfRefineAnalyzer.__new__(SelfRefineAnalyzer)
    a.cost_governor, a.engine_state_repo, a.audit_logger = _Gov(), _State(), _Audit()
    s = await a.run_once()
    assert seen == ["tier_4_critique"]
    assert s.governor_action == "DISABLE"


# ─────────────────────────── correlation cuts ───────────────────────────


class _StratA:
    sleeve_pct = 0.2


class _StratB:
    sleeve_pct = 0.2


class _ES:
    def __init__(self, **d):
        self.store = dict(d)

    async def get(self, k):
        return self.store.get(k)

    async def set(self, k, v):
        self.store[k] = v


class _Audit:
    def __init__(self):
        self.calls = []

    async def record(self, *, action, user="", payload=None):
        self.calls.append((action, payload or {}))


def _corr_rows(n_days=12):
    from datetime import datetime, timedelta

    d0 = datetime(2026, 6, 1, 18, 0)
    pattern = [1.0, -0.5, 2.0, -1.0] * 4
    rows = []
    for i in range(n_days):
        for sid in ("A", "B"):
            rows.append(SimpleNamespace(
                status="CLOSED", pnl=pattern[i], reason="TARGET", source="PAPER",
                signal_tags=[f"strat:{sid}"], exit_time=d0 + timedelta(days=i),
            ))
    return rows


class _TradesRepo:
    def __init__(self, rows):
        self.rows = rows

    async def own_closed_trades_since(self, *, source, since=None):
        return [r for r in self.rows if r.source == source]

    async def list_recent(self, limit=2000):
        return self.rows


def _mgr(rows, *, es, audit, calls):
    from app.modules.strategies.lifecycle_manager import LifecycleManager

    async def setter(sid, sl):
        calls.append((sid, sl))

    orch = SimpleNamespace(
        executor=SimpleNamespace(mode="PAPER"),
        slots={"A": SimpleNamespace(strategy=_StratA()), "B": SimpleNamespace(strategy=_StratB())},
    )
    return LifecycleManager(orchestrator=orch, trades_repo=_TradesRepo(rows),
                            engine_state_repo=es, audit_logger=audit, sleeve_setter=setter)


@pytest.mark.asyncio
async def test_a_cut_undone_by_a_restart_is_reapplied_by_the_weekly_run():
    es = _ES(correlation_cuts_applied=["A"])
    audit, calls = _Audit(), []
    # A is listed as cut but is back at its 0.20 design sleeve.
    cuts = await _mgr(_corr_rows(), es=es, audit=audit, calls=calls)._correlation_aware_cuts(
        sleeves={"A": 0.2, "B": 0.2}, decay_inputs=[])
    assert cuts == []
    assert calls == [("A", pytest.approx(0.1))]
    assert "SLEEVE_CUT_CORRELATION_REAPPLIED" in [a for a, _ in audit.calls]
    assert es.store["correlation_cuts_applied"] == ["A"]


@pytest.mark.asyncio
async def test_a_cut_still_applied_is_left_alone():
    es = _ES(correlation_cuts_applied=["A"])
    audit, calls = _Audit(), []
    mgr = _mgr(_corr_rows(), es=es, audit=audit, calls=calls)
    mgr.orchestrator.slots["A"].strategy.sleeve_pct = 0.1  # the live sleeve is still cut
    await mgr._correlation_aware_cuts(sleeves={"A": 0.1, "B": 0.2}, decay_inputs=[])
    assert calls == []


@pytest.mark.asyncio
async def test_a_run_with_too_few_strategies_is_still_audited():
    audit, calls = _Audit(), []
    rows = [r for r in _corr_rows() if "strat:A" in r.signal_tags]
    await _mgr(rows, es=_ES(), audit=audit, calls=calls)._correlation_aware_cuts(
        sleeves={"A": 0.2, "B": 0.2}, decay_inputs=[])
    evaluated = [p for a, p in audit.calls if a == "LIFECYCLE_CORRELATION_EVALUATED"]
    assert len(evaluated) == 1
    assert evaluated[0]["skipped_reason"] == "fewer_than_two_strategies_with_trades"
    assert evaluated[0]["n_strategies"] == 1


@pytest.mark.asyncio
async def test_a_relaunch_reapplies_a_listed_correlation_cut():
    from app.api.settings import _rewire_sleeve_locks

    es = _ES(correlation_cuts_applied=["A"])
    a, b = _StratA(), _StratB()
    orch = SimpleNamespace(slots={"A": SimpleNamespace(strategy=a), "B": SimpleNamespace(strategy=b)})
    state = SimpleNamespace(_prior_sleeve_locks=None, engine_state_repo=es)
    await _rewire_sleeve_locks(state, None, orch)
    assert a.sleeve_pct == pytest.approx(0.1)
    assert b.sleeve_pct == pytest.approx(0.2)
    # A second rewire does not cut it again.
    await _rewire_sleeve_locks(state, None, orch)
    assert a.sleeve_pct == pytest.approx(0.1)
