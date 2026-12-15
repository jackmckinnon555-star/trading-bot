"""P.92 Part C — self-repair tickets: the guarded "reads its own autopsy".

Deterministic diagnosis, drafted once per fingerprint, never applied. The
LLM path is operator-triggered elsewhere; everything here must be fully
useful with NO Anthropic key.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.modules.ops import repair_tickets as rt


class _KV:
    def __init__(self):
        self.data = {}

    async def get(self, key):
        return self.data.get(key)

    async def set(self, key, value):
        self.data[key] = value


class _Repo:
    def __init__(self, rows):
        self.rows = rows

    async def open_recurring(self, *, min_count, window_days):
        return [r for r in self.rows if r.count >= min_count]


class _Audit:
    def __init__(self):
        self.rows = []

    async def record(self, *, action, user, payload):
        self.rows.append((action, payload))


def _incident(action="TRADE_CLOSE_FAILED", count=3, fp=None, payload=None):
    now = datetime.now(UTC).replace(tzinfo=None)
    return SimpleNamespace(
        fingerprint=fp or f"{action}:symbol=AAPL",
        action=action,
        count=count,
        first_seen=now - timedelta(days=4),
        last_seen=now,
        last_payload_json=payload or {"symbol": "AAPL", "reason": "40310000"},
    )


def _state(rows, kv=None):
    return SimpleNamespace(
        incident_repo=_Repo(rows),
        engine_state_repo=kv or _KV(),
        audit_logger=_Audit(),
    )


def test_module_map_names_the_implicated_module():
    assert "reconciler" in rt.module_for("RECONCILER_DEGRADED")
    assert "kill_switch" in rt.module_for("KILL_SWITCH_ENGAGED_API")
    assert "daily_loss_breaker" in rt.module_for("DAILY_LOSS_KILL_FLAG_WRITTEN")
    # WIRING_GAP carries its own seam name through the payload key
    m = rt.module_for("WIRING_GAP_CRITICAL", {"key": "executor_live_lock"})
    assert "executor_live_lock" in m
    assert "unmapped" in rt.module_for("NEVER_SEEN_ACTION")


def test_diagnosis_is_deterministic_and_carries_the_payload_reason():
    # One incident, diagnosed twice. Building two incidents stamped each with
    # its own datetime.now() made this fail whenever the microseconds differed
    # (the diagnosis quotes last_seen) — a timing flake, not a determinism bug.
    incident = _incident()
    d1 = rt.build_diagnosis(incident)
    d2 = rt.build_diagnosis(incident)
    assert d1 == d2
    assert "TRADE_CLOSE_FAILED" in d1
    assert "recurred 3x" in d1
    assert "40310000" in d1  # the payload's own reason surfaces


@pytest.mark.asyncio
async def test_ticket_drafted_for_a_recurring_incident():
    state = _state([_incident(count=3)])
    created = await rt.generate_repair_tickets(state)
    assert created == 1
    tickets = await rt.list_tickets(state)
    assert len(tickets) == 1
    t = tickets[0]
    assert t["status"] == "OPEN"
    assert t["llm_draft"] is None  # keyless: deterministic only
    assert "paper.py" in t["module"]
    actions = [a for a, _ in state.audit_logger.rows]
    assert "REPAIR_TICKET_DRAFTED" in actions


@pytest.mark.asyncio
async def test_one_ticket_per_fingerprint_ever():
    state = _state([_incident(count=3)])
    assert await rt.generate_repair_tickets(state) == 1
    assert await rt.generate_repair_tickets(state) == 0  # dedupe
    assert len(await rt.list_tickets(state)) == 1


@pytest.mark.asyncio
async def test_below_threshold_drafts_nothing():
    state = _state([_incident(count=2)])  # default min_count = 3
    assert await rt.generate_repair_tickets(state) == 0


@pytest.mark.asyncio
async def test_dismiss_round_trip():
    state = _state([_incident(count=3)])
    await rt.generate_repair_tickets(state)
    fp = (await rt.list_tickets(state))[0]["fingerprint"]
    assert await rt.dismiss_ticket(state, fp, note="known issue") is True
    t = (await rt.list_tickets(state))[0]
    assert t["status"] == "DISMISSED"
    assert t["dismiss_note"] == "known issue"
    assert await rt.dismiss_ticket(state, "nope", note=None) is False


@pytest.mark.asyncio
async def test_generator_survives_a_broken_store():
    class _Boom:
        async def get(self, key):
            raise RuntimeError("db down")

        async def set(self, key, value):
            raise RuntimeError("db down")

    state = _state([_incident(count=3)], kv=_Boom())
    # must not raise — the ops loop survives its own tooling
    assert await rt.generate_repair_tickets(state) == 0
