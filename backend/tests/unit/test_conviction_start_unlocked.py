"""P.76 — apply_start_unlocked_seed: start every scored strategy UNLOCKED
(holding paper capital), ONCE per strategy, so the conviction evaluator's
demote logic can LOCK the losers without a restart re-unlocking them.
"""
from __future__ import annotations

import pytest

from app.modules.strategies.conviction_gate import (
    ConvictionGate,
    apply_start_unlocked_seed,
)


class _FakeEngineState:
    def __init__(self) -> None:
        self.kv: dict[str, object] = {}

    async def get(self, key):
        return self.kv.get(key)

    async def set(self, key, value):
        self.kv[key] = value


class _FakeAudit:
    def __init__(self) -> None:
        self.records: list[dict] = []

    async def record(self, *, action, user, payload):
        self.records.append({"action": action, "user": user, "payload": payload})


_SCORED = ["MOMENTUM_V2", "PAIRS_STAT_ARB", "IBS_REVERSION"]
# non-scored stubs (heartbeat + smoke) must NEVER be seeded into the proven set.
_SLOTS = _SCORED + ["MOMENTUM_DEMO", "HELLO_WORLD"]


@pytest.mark.asyncio
async def test_seeds_all_scored_once_and_persists():
    gate = ConvictionGate(mode="PAPER", proven=set())
    st = _FakeEngineState()
    audit = _FakeAudit()
    fresh = await apply_start_unlocked_seed(gate, _SLOTS, st, audit)
    assert set(fresh) == set(_SCORED)
    # every scored strategy now holds capital; the stubs are excluded.
    assert gate.proven == set(_SCORED)
    assert "MOMENTUM_DEMO" not in gate.proven
    assert "HELLO_WORLD" not in gate.proven
    # persisted proven set + the one-time seeded-ids marker.
    assert set(st.kv["conviction_proven_ids"]) == set(_SCORED)
    assert set(st.kv["conviction_unlock_seeded_ids"]) == set(_SCORED)
    # audited once, carrying the unlocked ids.
    seeds = [r for r in audit.records if r["action"] == "CONVICTION_UNLOCK_SEEDED"]
    assert len(seeds) == 1
    assert set(seeds[0]["payload"]["unlocked"]) == set(_SCORED)


@pytest.mark.asyncio
async def test_second_call_does_not_re_unlock_a_locked_strategy():
    gate = ConvictionGate(mode="PAPER", proven=set())
    st = _FakeEngineState()
    await apply_start_unlocked_seed(gate, _SLOTS, st, None)
    # the demote loop LOCKS one strategy after the initial seed.
    gate.proven.discard("MOMENTUM_V2")
    # a restart re-applies the seed — but MOMENTUM_V2 is already seeded, so it
    # must NOT be re-unlocked (the lock sticks).
    fresh = await apply_start_unlocked_seed(gate, _SLOTS, st, None)
    assert fresh == []
    assert "MOMENTUM_V2" not in gate.proven


@pytest.mark.asyncio
async def test_new_strategy_added_later_gets_its_one_unlock():
    gate = ConvictionGate(mode="PAPER", proven=set())
    st = _FakeEngineState()
    await apply_start_unlocked_seed(gate, _SCORED, st, None)
    # a future build registers a new scored strategy.
    fresh = await apply_start_unlocked_seed(
        gate, _SCORED + ["FIFTY_TWO_WEEK_HIGH"], st, None
    )
    assert fresh == ["FIFTY_TWO_WEEK_HIGH"]
    assert "FIFTY_TWO_WEEK_HIGH" in gate.proven


@pytest.mark.asyncio
async def test_disabled_toggle_seeds_nothing():
    gate = ConvictionGate(mode="PAPER", proven=set())
    st = _FakeEngineState()
    fresh = await apply_start_unlocked_seed(gate, _SLOTS, st, None, enabled=False)
    assert fresh == []
    assert gate.proven == set()
    assert "conviction_unlock_seeded_ids" not in st.kv


@pytest.mark.asyncio
async def test_none_gate_and_no_repo_are_safe():
    st = _FakeEngineState()
    assert await apply_start_unlocked_seed(None, _SLOTS, st, None) == []
    gate = ConvictionGate(mode="PAPER", proven=set())
    assert await apply_start_unlocked_seed(gate, _SLOTS, None, None) == []
