"""P.99 INC-5 — incidents whose condition cleared resolve themselves.

Both TRADE_CLOSE_FAILED incidents from 2026-09-10 stayed OPEN for days after
the closes went through, and the app had no way to resolve them. The sweep
runs at boot, in the ops loop and after every successful close.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.db.models import TradeModel
from app.db.repos.incident_repo import IncidentRepo
from app.db.repos.trades_repo import TradesRepo
from app.modules.ops.incident_ingest import sweep_self_healed


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def _trade(db, **kw) -> int:
    row = dict(
        symbol="SPY", side="BUY", qty=173, entry_price=500.0,
        entry_time=_now() - timedelta(minutes=5), status="OPEN",
        source="PAPER", max_hold_seconds=3600,
    )
    row.update(kw)
    async with db.session() as s:
        m = TradeModel(**row)
        s.add(m)
        await s.commit()
        await s.refresh(m)
        return int(m.id)


class _Audit:
    def __init__(self) -> None:
        self.actions: list[str] = []

    async def record(self, *, action, user="system", payload=None):
        self.actions.append(action)


def _state(db) -> SimpleNamespace:
    return SimpleNamespace(
        incident_repo=IncidentRepo(db),
        trades_repo=TradesRepo(db),
        audit_logger=_Audit(),
        open_incidents=None,
    )


async def _incident(state, action: str, trade_id: int, symbol: str = "SPY") -> None:
    await state.incident_repo.upsert_occurrence(
        action=action, payload={"trade_id": trade_id, "symbol": symbol}
    )


async def _statuses(state, action: str) -> list[str]:
    return [r.status for r in await state.incident_repo.list_recent() if r.action == action]


@pytest.mark.asyncio
async def test_a_failed_close_resolves_once_its_trade_closed(db):
    state = _state(db)
    tid = await _trade(db, status="CLOSED", reason="MAX_HOLD")
    await _incident(state, "TRADE_CLOSE_FAILED", tid)

    assert await sweep_self_healed(state) == 1
    assert await _statuses(state, "TRADE_CLOSE_FAILED") == ["RESOLVED"]
    assert state.open_incidents == 0
    assert state.audit_logger.actions == ["INCIDENT_AUTO_RESOLVED"]
    row = (await state.incident_repo.list_recent())[0]
    assert row.resolved_by == "auto"
    assert f"trade {tid} is closed" in row.resolution_note


@pytest.mark.asyncio
async def test_a_failed_close_stays_open_while_its_trade_is_open(db):
    state = _state(db)
    tid = await _trade(db)
    await _incident(state, "TRADE_CLOSE_FAILED", tid)

    assert await sweep_self_healed(state) == 0
    assert await _statuses(state, "TRADE_CLOSE_FAILED") == ["OPEN"]


@pytest.mark.asyncio
async def test_a_stuck_sibling_of_the_same_symbol_keeps_it_open(db):
    state = _state(db)
    closed = await _trade(db, status="CLOSED")
    await _trade(db, entry_time=_now() - timedelta(hours=5))  # past its 1 h hold
    await _incident(state, "TRADE_CLOSE_FAILED", closed)

    assert await sweep_self_healed(state) == 0
    assert await _statuses(state, "TRADE_CLOSE_FAILED") == ["OPEN"]


@pytest.mark.asyncio
async def test_a_stuck_trade_from_another_mode_does_not_keep_it_open(db):
    state = _state(db)
    closed = await _trade(db, status="CLOSED", source="PAPER")
    await _trade(db, source="DEMO", entry_time=_now() - timedelta(hours=5))
    await _incident(state, "TRADE_CLOSE_FAILED", closed)

    assert await sweep_self_healed(state) == 1


@pytest.mark.asyncio
async def test_a_readopted_orphan_resolves_when_its_trade_is_no_longer_open(db):
    state = _state(db)
    tid = await _trade(db)
    await _incident(state, "RECONCILED_ORPHAN_READOPTED", tid)

    assert await sweep_self_healed(state) == 0
    await state.trades_repo.update_fields(tid, status="CLOSED")
    assert await sweep_self_healed(state) == 1
    assert await _statuses(state, "RECONCILED_ORPHAN_READOPTED") == ["RESOLVED"]


@pytest.mark.asyncio
async def test_restart_incidents_are_never_resolved_automatically(db):
    state = _state(db)
    await state.incident_repo.upsert_occurrence(
        action="PROCESS_RESTART_UNEXPECTED", payload={"cause": "app_process_died"}
    )
    assert await sweep_self_healed(state) == 0
    assert await _statuses(state, "PROCESS_RESTART_UNEXPECTED") == ["OPEN"]


@pytest.mark.asyncio
async def test_an_incident_without_a_trade_id_is_left_alone(db):
    state = _state(db)
    await state.incident_repo.upsert_occurrence(
        action="TRADE_CLOSE_FAILED", payload={"symbol": "SPY"}
    )
    assert await sweep_self_healed(state) == 0


@pytest.mark.asyncio
async def test_a_second_sweep_resolves_nothing_twice(db):
    state = _state(db)
    tid = await _trade(db, status="CLOSED")
    await _incident(state, "TRADE_CLOSE_FAILED", tid)

    assert await sweep_self_healed(state) == 1
    assert await sweep_self_healed(state) == 0
    assert state.audit_logger.actions == ["INCIDENT_AUTO_RESOLVED"]


@pytest.mark.asyncio
async def test_without_a_ledger_the_sweep_does_nothing():
    assert await sweep_self_healed(SimpleNamespace()) == 0


@pytest.mark.asyncio
async def test_open_by_action_and_auto_resolve_id(db):
    repo = IncidentRepo(db)
    await repo.upsert_occurrence(action="TRADE_CLOSE_FAILED", payload={"trade_id": 1, "symbol": "A"})
    await repo.upsert_occurrence(action="TRADE_CLOSE_FAILED", payload={"trade_id": 2, "symbol": "B"})
    await repo.upsert_occurrence(action="LOCAL_BACKUP_FAILED", payload={})

    rows = await repo.open_by_action("trade_close_failed")
    assert sorted(r.last_payload_json["symbol"] for r in rows) == ["A", "B"]
    assert await repo.auto_resolve_id(rows[0].id, note="n") is True
    assert await repo.auto_resolve_id(rows[0].id, note="n") is False
    assert len(await repo.open_by_action("TRADE_CLOSE_FAILED")) == 1


def test_the_sweep_runs_at_boot_in_the_ops_loop_and_after_a_close():
    from pathlib import Path

    src = Path("app/lifespan.py").read_text(encoding="utf-8")
    assert "await sweep_self_healed(app.state)" in src  # boot
    assert "await _sweep_self_healed(app.state)" in src  # ops loop
    assert "_sweep_on_close(app.state)" in src  # after a close
