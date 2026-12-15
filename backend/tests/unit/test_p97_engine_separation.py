"""P.97 A4 — the baseline runner gets its OWN strategy instances, and
persisted per-strategy state keys are namespaced per engine.

Before P.97, lifespan built `baseline_strategies` from the PRIMARY
orchestrator's own slot objects, so both engines ticked the SAME
instances. The baseline's tick reached `emit_proposals` earlier and
burned the shared one-shot state — `_emitted_month` (TURN_OF_MONTH
stamped [2026, 8] with zero real rows), `_fired_events` (CALENDAR),
and the persisted `strategy_<id>_last_rebalance` key — while PAIRS'
Kalman was stepped at double the intended rate.

These tests pin:
  * `build_baseline_strategies` returns FRESH instances (no object
    shared with a primary suite), stamped `engine_scope="baseline"`,
    filtered to the registered ids, minus HELLO_WORLD / visual_only.
  * A baseline instance's persisted monthly budget lands under the
    `_baseline`-suffixed key and does NOT consume the primary's.
  * The primary keeps the historical unsuffixed key (live state
    migrates untouched across the upgrade).
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from app.modules.strategies.registry import (
    _build_suite,
    build_baseline_strategies,
)


def _settings(mode: str = "DEMO") -> SimpleNamespace:
    return SimpleNamespace(
        mode=mode,
        risk_per_trade_pct=0.5,
        tick_period_seconds=5.0,
        smart_sizer_enabled=False,
    )


class _FakeEngineState:
    def __init__(self) -> None:
        self.data: dict[str, Any] = {}

    async def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    async def set(self, key: str, value: Any) -> None:
        self.data[key] = value


def _ctx(store: _FakeEngineState) -> SimpleNamespace:
    return SimpleNamespace(engine_state_repo=store)


# ── build_baseline_strategies ──


def test_baseline_suite_is_fresh_instances_not_the_primary_objects():
    settings = _settings("DEMO")
    primary = {s.id: s for s in _build_suite(settings)}
    baseline = build_baseline_strategies(settings, list(primary.keys()))

    assert baseline, "baseline suite must not be empty for a full roster"
    primary_object_ids = {id(s) for s in primary.values()}
    for s in baseline:
        assert id(s) not in primary_object_ids, (
            f"{s.id} is the SAME object in both engines — the P.97 A4 "
            "shared-instance bug"
        )


def test_baseline_suite_is_scoped_and_filtered():
    settings = _settings("DEMO")
    primary = {s.id: s for s in _build_suite(settings)}
    baseline = build_baseline_strategies(settings, list(primary.keys()))

    ids = {s.id for s in baseline}
    assert "HELLO_WORLD" not in ids
    for s in baseline:
        assert s.engine_scope == "baseline"
        assert not getattr(s, "visual_only", False), (
            f"{s.id} is visual_only and must not shadow-trade"
        )
    # Filtered to what the primary registered: an id the orchestrator
    # never registered (capability-blocked) stays out.
    subset = build_baseline_strategies(settings, ["ORB_BREAKOUT"])
    assert {s.id for s in subset} == {"ORB_BREAKOUT"}


def test_primary_suite_instances_keep_the_default_scope():
    settings = _settings("DEMO")
    for s in _build_suite(settings):
        assert getattr(s, "engine_scope", "") == "", (
            f"{s.id} primary instance must keep the unsuffixed scope"
        )


# ── per-engine state-key namespacing (the TOM month-burn fix) ──


@pytest.mark.asyncio
async def test_baseline_rebalance_does_not_burn_primary_monthly_budget():
    """The exact TURN_OF_MONTH failure: the baseline engine stamps its
    month → the primary's budget must remain unspent."""
    from app.modules.strategies.turn_of_month import TurnOfMonthStrategy

    store = _FakeEngineState()
    primary = TurnOfMonthStrategy()
    baseline = TurnOfMonthStrategy()
    baseline.engine_scope = "baseline"

    await baseline._persist_last_rebalance(_ctx(store), (2026, 8))

    assert (
        "strategy_TURN_OF_MONTH_last_rebalance_baseline" in store.data
    )
    assert "strategy_TURN_OF_MONTH_last_rebalance" not in store.data
    # The primary loads NOTHING — its month budget is intact.
    assert await primary._load_last_rebalance(_ctx(store)) is None
    # The baseline instance reads its own stamp back.
    assert await baseline._load_last_rebalance(_ctx(store)) == (2026, 8)


@pytest.mark.asyncio
async def test_primary_keeps_the_historical_unsuffixed_key():
    """Live installs carry pre-P.97 unsuffixed keys — the primary engine
    must keep reading/writing them so state migrates untouched."""
    from app.modules.strategies.turn_of_month import TurnOfMonthStrategy

    store = _FakeEngineState()
    # A pre-upgrade row written by the old build:
    store.data["strategy_TURN_OF_MONTH_last_rebalance"] = [2026, 7]

    primary = TurnOfMonthStrategy()
    assert await primary._load_last_rebalance(_ctx(store)) == (2026, 7)

    await primary._persist_last_rebalance(_ctx(store), (2026, 9))
    assert store.data["strategy_TURN_OF_MONTH_last_rebalance"] == [2026, 9]
    assert (
        "strategy_TURN_OF_MONTH_last_rebalance_baseline" not in store.data
    )


@pytest.mark.asyncio
async def test_calendar_fired_events_key_is_scope_aware():
    """CALENDAR's persisted fired-event set (P.97 A3) uses the same
    namespacing — a baseline fire cannot suppress a primary fire."""
    from app.modules.strategies.calendar_seasonality import (
        CalendarSeasonalityStrategy,
    )

    primary = CalendarSeasonalityStrategy()
    baseline = CalendarSeasonalityStrategy()
    baseline.engine_scope = "baseline"

    assert primary._FIRED_KEY == "strategy_CALENDAR_SEASONALITY_fired_events"
    assert baseline._FIRED_KEY == (
        "strategy_CALENDAR_SEASONALITY_fired_events_baseline"
    )
