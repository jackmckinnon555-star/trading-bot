"""Round-4 review fixes.

- The executor's close guard skipped a canceled/expired close without looking
  at its fills, so a close that sold part of a position and then ended read
  as "no close at the broker" and the next close re-sent the full row qty.
- The kill switch's last resort cancelled every open order on the symbol,
  including this flatten's own close for another row.
- A kill restored at boot or on a mode switch lost its reason, so a re-press
  reported under the operator's reason and never replaced the kill's toast.
- A spend record that read but wasn't a dict was never rewritten, while every
  cap read it as zero spend.
- A correlation cut was re-applied at design * 0.5, not the level it set, and
  only when its strategy was the losing side of a pair still over threshold.
"""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.modules.market_data.alpaca_client import BrokerCallTimeout
from tests.unit.test_p100_kill_switch_bounded import _Broker, _Repo
from tests.unit.test_p100_review_broker_outcome import _close_executor, _CloseBroker

# ─────────────────────────── close guard ───────────────────────────


@pytest.mark.parametrize("status", ["canceled", "expired", "cancelled", "done_for_day"])
@pytest.mark.asyncio
async def test_a_close_that_sold_part_of_the_position_then_ended_is_not_resent(status):
    broker = _CloseBroker(
        first_error=BrokerCallTimeout("x"),
        orders=[SimpleNamespace(id="c-1", symbol="SPY", side="SELL", qty=10, status=status,
                                filled_qty=3, filled_avg_price=500.5)],
    )
    ex, _ = _close_executor(broker)
    await ex.close(7)
    ex._close_unverified[7] = datetime.now(UTC) - timedelta(seconds=ex.CLOSE_UNVERIFIED_HOLDOFF_S + 5)
    assert await ex.close(7) is False
    assert broker.close_calls == 1
    assert 7 in ex._close_unverified


@pytest.mark.asyncio
async def test_a_close_that_ended_with_no_fill_still_allows_one_resend():
    broker = _CloseBroker(
        first_error=BrokerCallTimeout("x"),
        orders=[SimpleNamespace(id="c-1", symbol="SPY", side="SELL", qty=10, status="expired",
                                filled_qty="0", filled_avg_price=None)],
    )
    ex, _ = _close_executor(broker)
    await ex.close(7)
    ex._close_unverified[7] = datetime.now(UTC) - timedelta(seconds=ex.CLOSE_UNVERIFIED_HOLDOFF_S + 5)
    await ex.close(7)
    assert broker.close_calls == 2


# ─────────────────────────── kill switch ───────────────────────────


def _row(symbol="AAA", qty=10, id=None):
    return SimpleNamespace(symbol=symbol, qty=qty, id=id)


class _SharedSymbolBroker(_Broker):
    """Row A's close goes out; row B's close on the same symbol is refused
    once, which sends the switch to its free-every-order last resort."""

    def __init__(self):
        super().__init__()
        self.open_orders = []
        self._refused = False

    async def close_position(self, symbol, qty=None):
        if qty == 5 and not self._refused:
            self._refused = True
            raise RuntimeError("insufficient qty available")
        ref = await super().close_position(symbol, qty=qty)
        self.open_orders.append(SimpleNamespace(id=ref.id, symbol=symbol))
        return ref

    async def list_orders(self, *, status="all", limit=100):
        return list(self.open_orders) + [SimpleNamespace(id="manual-leg", symbol="XYZ")]


@pytest.mark.asyncio
async def test_the_last_resort_never_cancels_this_flattens_own_close():
    from app.modules.executor.kill_switch import KillSwitch

    broker = _SharedSymbolBroker()
    ks = KillSwitch(alpaca=broker, trades_repo=_Repo([_row("XYZ", 10, 1), _row("XYZ", 5, 2)]),  # type: ignore[arg-type]
                    mode="PAPER")
    ks._verify_delay_s = 0.0
    await ks.engage(reason="DAILY_LOSS_5PCT")
    assert "close-1" not in broker.canceled
    assert "manual-leg" in broker.canceled


def test_a_restored_kill_keeps_its_reason():
    from app.modules.executor.kill_switch import KillSwitch

    ks = KillSwitch(alpaca=_Broker(), mode="PAPER")  # type: ignore[arg-type]
    ks.restore_killed_state(True, reason="DAILY_LOSS_5PCT")
    assert ks.killed and ks._kill_reason == "DAILY_LOSS_5PCT"


@pytest.mark.asyncio
async def test_a_mode_switch_restores_the_kill_with_its_reason():
    from app.api.settings import _restore_kill_state
    from app.modules.executor.kill_switch import KillSwitch

    class _ES:
        async def get(self, k):
            return {"killed": True, "mode": "PAPER", "reason": "drawdown_kill: 0.52"} if k == "kill_paused" else None

    ks = KillSwitch(alpaca=_Broker(), mode="PAPER")  # type: ignore[arg-type]
    state = SimpleNamespace(settings=SimpleNamespace(mode="PAPER"), engine_state_repo=_ES())
    await _restore_kill_state(state, ks, None, prior_killed=False, prior_reason=None)
    assert ks.killed and ks._kill_reason == "drawdown_kill: 0.52"


def test_the_reason_is_read_for_this_modes_kill_on_a_live_row():
    from app.api.settings import kill_row_reason_for_mode

    row = {"killed": True, "mode": "LIVE", "reason": "DAILY_LOSS_7PCT_24H",
           "other_modes": {"PAPER": {"killed": True, "reason": "drawdown_kill: 0.3"}}}
    assert kill_row_reason_for_mode(row, "LIVE") == "DAILY_LOSS_7PCT_24H"
    assert kill_row_reason_for_mode(row, "PAPER") == "drawdown_kill: 0.3"
    assert kill_row_reason_for_mode(row, "DEMO") is None


# ─────────────────────────── spend record ───────────────────────────


class _State:
    def __init__(self, value):
        self.d = {"llm_spend_daily": value}

    async def get(self, key):
        return self.d.get(key)

    async def set(self, key, value):
        self.d[key] = value


@pytest.mark.asyncio
async def test_a_spend_record_that_is_not_a_dict_is_kept_aside_and_counting_resumes():
    from app.modules.strategies.llm_cost_governor import record_daily_spend

    state = _State(["corrupt"])
    assert await record_daily_spend(state, feature="why_pnl", usd=0.01, today=date(2026, 9, 14))
    assert state.d["llm_spend_daily_corrupt"] == ["corrupt"]
    assert state.d["llm_spend_daily"] == {"2026-09-14": {"why_pnl": 0.01}}


# ─────────────────────────── correlation cut levels ───────────────────────────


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


class _TradesRepo:
    def __init__(self, rows):
        self.rows = rows

    async def own_closed_trades_since(self, *, source, since=None):
        return [r for r in self.rows if r.source == source]

    async def list_recent(self, limit=2000):
        return self.rows


def _rows(pattern_a, pattern_b, n_days=12):
    d0 = datetime(2026, 6, 1, 18, 0)
    rows = []
    for i in range(n_days):
        for sid, pat in (("A", pattern_a), ("B", pattern_b)):
            rows.append(SimpleNamespace(
                status="CLOSED", pnl=pat[i % len(pat)], reason="TARGET", source="PAPER",
                signal_tags=[f"strat:{sid}"], exit_time=d0 + timedelta(days=i),
            ))
    return rows


def _mgr(rows, *, es, calls, audit=None):
    from app.modules.strategies.lifecycle_manager import LifecycleManager

    a, b = _StratA(), _StratB()
    orch = SimpleNamespace(
        executor=SimpleNamespace(mode="PAPER"),
        slots={"A": SimpleNamespace(strategy=a), "B": SimpleNamespace(strategy=b)},
    )

    async def setter(sid, sl):
        calls.append((sid, sl))
        orch.slots[sid].strategy.sleeve_pct = sl

    return LifecycleManager(orchestrator=orch, trades_repo=_TradesRepo(rows),
                            engine_state_repo=es, audit_logger=audit or _Audit(),
                            sleeve_setter=setter), a, b


@pytest.mark.asyncio
async def test_a_new_cut_records_the_level_it_set():
    es, calls = _ES(), []
    together = [1.0, -0.5, 2.0, -1.0]
    mgr, a, _b = _mgr(_rows(together, together), es=es, calls=calls)
    a.sleeve_pct = 0.06  # e.g. an operator lock below design
    await mgr._correlation_aware_cuts(sleeves={"A": 0.06, "B": 0.2}, decay_inputs=[])
    cut_sid = calls[0][0]
    # P.101 review 5 (deliberate update) - a level is now stored with the design
    # sleeve it was cut from and the lock it sat on.
    assert es.store["correlation_cut_levels"][cut_sid]["level"] == pytest.approx(calls[0][1])


@pytest.mark.asyncio
async def test_a_relaunch_restores_the_level_the_cut_set_not_half_of_design():
    from app.api.settings import _rewire_sleeve_locks

    es = _ES(correlation_cuts_applied=["A"], correlation_cut_levels={"A": 0.03})
    a, b = _StratA(), _StratB()
    orch = SimpleNamespace(slots={"A": SimpleNamespace(strategy=a), "B": SimpleNamespace(strategy=b)})
    await _rewire_sleeve_locks(SimpleNamespace(_prior_sleeve_locks=None, engine_state_repo=es), None, orch)
    assert a.sleeve_pct == pytest.approx(0.03)


@pytest.mark.asyncio
async def test_a_listed_cut_is_restored_even_without_an_over_threshold_pair():
    # A and B no longer move together, but neither has a pair under threshold
    # with enough days to lift the cut? Here they DO overlap and are
    # uncorrelated, so the cut is lifted; use a no-overlap case instead.
    es, calls = _ES(correlation_cuts_applied=["A"], correlation_cut_levels={"A": 0.05}), []
    d0 = datetime(2026, 6, 1, 18, 0)
    rows = [SimpleNamespace(status="CLOSED", pnl=1.0 if i % 2 else -1.0, reason="TARGET", source="PAPER",
                            signal_tags=["strat:A"], exit_time=d0 + timedelta(days=i)) for i in range(12)]
    rows += [SimpleNamespace(status="CLOSED", pnl=1.0 if i % 2 else -1.0, reason="TARGET", source="PAPER",
                             signal_tags=["strat:B"], exit_time=d0 + timedelta(days=40 + i)) for i in range(12)]
    mgr, a, _b = _mgr(rows, es=es, calls=calls)
    await mgr._correlation_aware_cuts(sleeves={"A": 0.2, "B": 0.2}, decay_inputs=[])
    assert calls == [("A", pytest.approx(0.05))]
    assert es.store["correlation_cuts_applied"] == ["A"]
    assert es.store["correlation_cut_levels"] == {"A": 0.05}


@pytest.mark.asyncio
async def test_a_reapply_reads_the_live_sleeve_not_the_runs_snapshot():
    es, calls = _ES(correlation_cuts_applied=["A"], correlation_cut_levels={"A": 0.05}), []
    together = [1.0, -0.5, 2.0, -1.0]
    mgr, a, _b = _mgr(_rows(together, together), es=es, calls=calls)
    a.sleeve_pct = 0.025  # a throttle cut landed after the run took its snapshot
    await mgr._correlation_aware_cuts(sleeves={"A": 0.2, "B": 0.2}, decay_inputs=[])
    assert calls == []
    assert a.sleeve_pct == pytest.approx(0.025)
