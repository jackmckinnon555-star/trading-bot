"""P.100 verification — the kill switch after the second review.

  * V08/V22 — a DEMO/PAPER kill never overwrites an engaged LIVE kill, so
    Start in that mode cannot lift it; lifting LIVE keeps the other mode's.
  * V11 — the switch audits its own incomplete flatten (the throttle path
    had no audit at all).
  * V12 — a re-press writes the kill when the first write failed.
  * V13 — Start while a flatten is running does not lift the kill.
  * K1/V21 — a close already in flight (the executor's, or the switch's own
    before a restart) is never sent again, and the executor learns about the
    switch's closes.
  * K2 — a PENDING_FILL row is settled on broker evidence, never closed
    for shares it never bought.
  * K3 — an order the book cannot see keeps the kill from reporting flat.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.api.settings import kill_row_applies_to_mode
from app.modules.executor.kill_switch import KillSwitch
from app.modules.executor.paper import PaperExecutor
from app.modules.market_data.alpaca_client import BrokerCallTimeout
from tests.unit.test_p100_kill_switch_bounded import _Broker, _Repo


class _ES:
    def __init__(self, **d):
        self.d = dict(d)
        self.fail_set = False

    async def get(self, k):
        return self.d.get(k)

    async def set(self, k, v):
        if self.fail_set:
            raise RuntimeError("database is locked")
        self.d[k] = v


class _Audit:
    def __init__(self):
        self.rows = []

    async def record(self, *, action, user, payload):
        self.rows.append((action, user, payload))


def _row(symbol="AAA", qty=10, id=None, **kw):
    return SimpleNamespace(symbol=symbol, qty=qty, id=id, **kw)


def _ks(broker, repo=None, *, mode="LIVE", es=None, executor=None, audit=None):
    ks = KillSwitch(alpaca=broker, trades_repo=repo, mode=mode, engine_state_repo=es,
                    executor=executor, audit_logger=audit)  # type: ignore[arg-type]
    ks._verify_delay_s = 0.0
    return ks


# ───────────────────────── V08 / V22 ─────────────────────────


@pytest.mark.asyncio
async def test_a_paper_kill_and_start_cannot_lift_a_live_kill():
    es = _ES()
    live = _ks(_Broker(), _Repo([]), mode="LIVE", es=es)
    await live.engage(reason="operator_kill_via_ui")
    paper = _ks(_Broker(), _Repo([]), mode="PAPER", es=es)
    await paper.engage(reason="DAILY_LOSS_5PCT")
    row = es.d["kill_paused"]
    assert row["mode"] == "LIVE" and row["killed"] is True
    assert row["other_modes"]["PAPER"]["killed"] is True
    assert kill_row_applies_to_mode(row, "PAPER") is True
    await paper.reset()
    row = es.d["kill_paused"]
    assert row["mode"] == "LIVE" and row["killed"] is True
    assert "PAPER" not in (row.get("other_modes") or {})
    assert kill_row_applies_to_mode(row, "LIVE") is True
    assert kill_row_applies_to_mode(row, "PAPER") is False


@pytest.mark.asyncio
async def test_lifting_live_keeps_another_modes_kill():
    es = _ES()
    live = _ks(_Broker(), _Repo([]), mode="LIVE", es=es)
    await live.engage(reason="operator_kill_via_ui")
    paper = _ks(_Broker(), _Repo([]), mode="PAPER", es=es)
    await paper.engage(reason="DAILY_LOSS_5PCT")
    await live.reset()
    row = es.d["kill_paused"]
    assert row["killed"] is True and row["mode"] == "PAPER"
    assert row["reason"] == "DAILY_LOSS_5PCT"
    assert kill_row_applies_to_mode(row, "LIVE") is False


# ───────────────────────── V11 ─────────────────────────


@pytest.mark.asyncio
async def test_a_throttle_started_incomplete_flatten_is_audited_by_the_switch():
    audit = _Audit()
    ks = _ks(_Broker(hang_symbols={"AAA"}), _Repo([_row("AAA")]), audit=audit)
    res = await ks.engage(reason="drawdown_kill: 0.123")
    assert res["incomplete_audited"] is True
    assert [(a, u) for a, u, _ in audit.rows] == [("KILL_SWITCH_INCOMPLETE", "throttle")]


@pytest.mark.asyncio
async def test_the_breaker_does_not_double_audit():
    from app.modules.risk.daily_loss_breaker import build_daily_loss_breaker

    audit = _Audit()
    ks = _ks(_Broker(hang_symbols={"AAA"}), _Repo([_row("AAA")]), audit=audit)

    class _Orch:
        async def pause(self):
            return None

    b = build_daily_loss_breaker(kill_switch=ks, orchestrator=_Orch(), audit_logger=audit)
    await b.engage_kill("DAILY_LOSS_5PCT")
    assert [a for a, _, _ in audit.rows].count("KILL_SWITCH_INCOMPLETE") == 1


# ───────────────────────── V12 ─────────────────────────


@pytest.mark.asyncio
async def test_a_re_press_writes_the_kill_the_first_press_could_not():
    es = _ES()
    es.fail_set = True
    ks = _ks(_Broker(), _Repo([]), es=es)
    first = await ks.engage(reason="operator_kill_via_ui")
    assert first["kill_persisted"] is False and "kill_paused" not in es.d
    es.fail_set = False
    second = await ks.engage(reason="operator_kill_via_ui", retry_incomplete=True)
    assert second["kill_persisted"] is True
    assert es.d["kill_paused"]["killed"] is True
    assert es.d["kill_paused"]["reason"] == "operator_kill_via_ui"


# ───────────────────────── V13 ─────────────────────────


@pytest.mark.asyncio
async def test_start_during_a_running_flatten_does_not_lift_the_kill():
    ks = _ks(_Broker(close_delay_s=0.3), _Repo([_row("AAA")]))
    task = asyncio.create_task(ks.engage(reason="TEST"))
    await asyncio.sleep(0.05)
    await ks.reset()
    assert ks.killed is True
    await task
    await ks.reset()
    assert ks.killed is False


# ───────────────────────── K1 / V21 ─────────────────────────


def _executor(es=None):
    trades = MagicMock()
    trades.list_open = AsyncMock(return_value=[])
    trades.get = AsyncMock(return_value=None)
    return PaperExecutor(alpaca=SimpleNamespace(), trades=trades, slippage=MagicMock(),
                         mode="LIVE", engine_state_repo=es)


@pytest.mark.asyncio
async def test_the_switch_tells_the_executor_about_its_closes():
    ex = _executor()
    ks = _ks(_Broker(hang_symbols={"BBB"}), _Repo([_row("AAA", id=1), _row("BBB", id=2)]),
             executor=ex)
    await ks.engage(reason="TEST")
    assert {1, 2} <= set(ex._close_unverified)


@pytest.mark.asyncio
async def test_a_relaunched_switch_does_not_resend_a_close_in_flight():
    ex = _executor()
    ex._close_unverified[5] = datetime.now(UTC) - timedelta(seconds=5)  # restored guard
    broker = _Broker()
    ks = _ks(broker, _Repo([_row("AAA", id=5)]), executor=ex)
    ks.restore_killed_state(True) if hasattr(ks, "restore_killed_state") else None
    res = await ks.engage(reason="operator_kill_via_ui", retry_incomplete=True)
    assert broker.close_calls == []
    assert res["closes_in_flight_not_resent"] == 1
    assert res["unverified"] == 1


# ───────────────────────── K2 ─────────────────────────


class _PendingBroker(_Broker):
    def __init__(self, *, filled_qty=0, status="new", **kw):
        super().__init__(**kw)
        self.entry = SimpleNamespace(id="entry-1", status=status, filled_qty=filled_qty)
        self.reads = 0

    async def get_order(self, oid, *, nested=False):
        if oid == "entry-1":
            self.reads += 1
            return self.entry
        return await super().get_order(oid, nested=nested)

    async def cancel_order(self, oid):
        await super().cancel_order(oid)
        if oid == "entry-1" and float(self.entry.filled_qty or 0) == 0:
            self.entry.status = "canceled"


@pytest.mark.asyncio
async def test_an_unfilled_pending_entry_is_cancelled_never_closed():
    broker = _PendingBroker()
    row = _row("AAPL", 10, id=9, sm_state="PENDING_FILL", alpaca_order_id="entry-1")
    res = await _ks(broker, _Repo([row])).engage(reason="TEST")
    assert broker.close_calls == []
    assert "entry-1" in broker.canceled
    assert res["pending_entries_settled"] == 1
    assert res["unverified"] == 0


@pytest.mark.asyncio
async def test_a_partly_filled_pending_entry_closes_only_what_filled():
    broker = _PendingBroker(filled_qty=4, status="partially_filled")
    row = _row("AAPL", 10, id=9, sm_state="PENDING_FILL", alpaca_order_id="entry-1")
    await _ks(broker, _Repo([row])).engage(reason="TEST")
    assert broker.close_calls == [("AAPL", 4)]


@pytest.mark.asyncio
async def test_an_unreadable_pending_entry_is_unverified_and_not_closed():
    class _B(_PendingBroker):
        async def get_order(self, oid, *, nested=False):
            raise BrokerCallTimeout("read hung")

    broker = _B()
    row = _row("AAPL", 10, id=9, sm_state="PENDING_FILL", alpaca_order_id="entry-1")
    res = await _ks(broker, _Repo([row])).engage(reason="TEST")
    assert broker.close_calls == []
    assert res["pending_entries_unverified"] == 1


# ───────────────────────── K3 ─────────────────────────


@pytest.mark.asyncio
async def test_an_untracked_order_keeps_the_kill_from_reporting_flat():
    ex = _executor()
    ex._note_untracked_order("coid:tra-x", "AAPL", 1500.0)
    res = await _ks(_Broker(), _Repo([]), executor=ex).engage(reason="TEST")
    assert res["untracked_symbols"] == ["AAPL"]
    assert res["unverified"] == 1


# ───────────────────────── V09 / V24 ─────────────────────────


def test_a_live_paper_live_round_trip_keeps_lives_session_marks():
    from app.modules.risk.daily_loss_breaker import (
        session_marks_for_mode,
        session_marks_read,
        session_unrealized_delta,
    )

    day = "2026-09-14"
    rec, live_marks = session_marks_for_mode(None, day=day, mode="LIVE", current={"XYZ": 0.0})
    assert live_marks == {"XYZ": 0.0}
    rec2, paper_marks = session_marks_for_mode(rec, day=day, mode="PAPER", current={"IWM": -50.0})
    assert paper_marks == {"IWM": -50.0}
    rec3, live_again = session_marks_for_mode(rec2, day=day, mode="LIVE", current={"XYZ": -900.0})
    assert rec3 is None and live_again == {"XYZ": 0.0}
    assert session_unrealized_delta({"XYZ": -900.0}, live_again) == pytest.approx(-900.0)
    assert session_marks_read(rec2, day=day, mode="LIVE") == {"XYZ": 0.0}
    assert session_marks_read(rec2, day="2026-09-15", mode="LIVE") == {}


def test_a_legacy_single_mode_record_is_carried_forward():
    from app.modules.risk.daily_loss_breaker import session_marks_for_mode, session_marks_read

    legacy = {"date": "2026-09-14", "mode": "LIVE", "marks": {"XYZ": -10.0}}
    rec, marks = session_marks_for_mode(legacy, day="2026-09-14", mode="LIVE", current={"XYZ": -99.0})
    assert marks == {"XYZ": -10.0}
    assert rec["by_mode"]["LIVE"] == {"XYZ": -10.0}
    assert session_marks_read(legacy, day="2026-09-14", mode="PAPER") == {}
