"""Unit tests for the P.27.D RefineDispatcher (per-strategy round-robin)."""
from __future__ import annotations
from types import SimpleNamespace
from typing import Any

import pytest

from app.modules.strategies.refine_dispatcher import (
    RefineDispatcher,
    select_focus,
)


class _FakeStateRepo:
    def __init__(self, store: dict[str, Any] | None = None) -> None:
        self.store: dict[str, Any] = dict(store or {})

    async def get(self, key: str):
        return self.store.get(key)

    async def set(self, key: str, value):
        self.store[key] = value


def test_select_focus_round_robin():
    strategies = ["A", "B", "C"]
    assert select_focus(strategies, index=0) == "A"
    assert select_focus(strategies, index=1) == "B"
    assert select_focus(strategies, index=2) == "C"
    # Wraps modulo len.
    assert select_focus(strategies, index=3) == "A"
    assert select_focus(strategies, index=10) == "B"


def test_select_focus_empty_returns_none():
    assert select_focus([], index=0) is None


@pytest.mark.asyncio
async def test_tick_advances_index_and_persists():
    state = _FakeStateRepo()
    d = RefineDispatcher(engine_state_repo=state)
    out1 = await d.tick(strategies=["A", "B", "C"])
    assert out1.focus_strategy == "A"
    assert out1.index == 0
    out2 = await d.tick(strategies=["A", "B", "C"])
    assert out2.focus_strategy == "B"
    assert out2.index == 1
    out3 = await d.tick(strategies=["A", "B", "C"])
    assert out3.focus_strategy == "C"
    out4 = await d.tick(strategies=["A", "B", "C"])
    assert out4.focus_strategy == "A"  # wrapped


@pytest.mark.asyncio
async def test_tick_with_no_strategies_returns_none():
    d = RefineDispatcher(engine_state_repo=_FakeStateRepo())
    out = await d.tick(strategies=[])
    assert out.focus_strategy is None
    assert out.n_strategies == 0


@pytest.mark.asyncio
async def test_tick_persists_across_instances():
    """Two dispatcher instances against the same state repo continue
    the rotation."""
    state = _FakeStateRepo()
    d1 = RefineDispatcher(engine_state_repo=state)
    out1 = await d1.tick(strategies=["A", "B", "C"])
    assert out1.focus_strategy == "A"

    d2 = RefineDispatcher(engine_state_repo=state)
    out2 = await d2.tick(strategies=["A", "B", "C"])
    assert out2.focus_strategy == "B"


@pytest.mark.asyncio
async def test_tick_pulls_enabled_strategies_from_orchestrator():
    """When `strategies` arg is omitted, dispatcher reads
    orchestrator.slots."""
    state = _FakeStateRepo()
    orch = SimpleNamespace(
        slots={
            "MOMENTUM_V2": SimpleNamespace(enabled=True),
            "MOMENTUM_DEMO": SimpleNamespace(enabled=False),  # excluded
            "CALENDAR_SEASONALITY": SimpleNamespace(enabled=True),
        }
    )
    d = RefineDispatcher(engine_state_repo=state, orchestrator=orch)
    out = await d.tick()
    # Sorted alphabetically — first enabled strategy.
    assert out.focus_strategy == "CALENDAR_SEASONALITY"
    assert out.n_strategies == 2
