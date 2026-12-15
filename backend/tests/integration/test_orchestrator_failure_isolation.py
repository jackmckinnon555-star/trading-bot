"""P.B acceptance — strategy failure isolation.

This is the canary test for the multi-strategy framework. The orchestrator
MUST:
  1. Run two strategies concurrently.
  2. Survive a crash in one strategy without taking down the other.
  3. Surface the crash via per-strategy `error_count` + `last_error`.
  4. Continue ticking.
"""
from __future__ import annotations

import pytest

from app.modules.strategies.hello_world import HelloWorldStrategy
from app.modules.strategies.orchestrator import StrategyOrchestrator


class _CountingStrategy:
    """Inline strategy double that emits nothing but counts ticks."""
    id = "COUNTING"
    sleeve_pct = 0.0
    timeframe = "INTRADAY"
    requires: list[str] = []

    def __init__(self) -> None:
        self.tick_count = 0
        self.warmup_called = False

    async def warmup(self, ctx):
        self.warmup_called = True

    async def emit_proposals(self, ctx):
        self.tick_count += 1
        if False:
            yield  # never emits

    async def on_fill(self, fill, ctx): pass
    async def on_close(self, trade, ctx): pass
    def health(self):
        return {"id": self.id, "tick_count": self.tick_count}


def _build_orchestrator(monkeypatch, *, force_rth: bool = True):
    """Build an orchestrator with a dummy executor + mocked RTH check."""
    orch = StrategyOrchestrator(
        tenant_id="default",
        market_data=None,
        sizer=None,
        executor=None,
        kill_switch=None,
        broadcaster=None,
        audit_logger=None,
        anthropic=None,
        finnhub=None,
        edgar=None,
        db=None,
        regime_history=None,
        tick_seconds=0.05,    # fast tick for tests
        rth_only=False,        # bypass weekday/RTH gating
    )
    if force_rth:
        # Defensive: even with rth_only=False, ensure _is_rth always True
        # so the test isn't sensitive to clock state.
        monkeypatch.setattr(
            StrategyOrchestrator, "_is_rth", staticmethod(lambda: True)
        )
    return orch


@pytest.mark.asyncio
async def test_two_strategies_run_concurrently(monkeypatch):
    """Both strategies see ticks; both warmups are called."""
    import asyncio

    orch = _build_orchestrator(monkeypatch)

    # Pre-build context bypass — `register()` validates capabilities by
    # building a PlatformCtx, which calls .has() on strategies' requires.
    # HelloWorld + Counting both have `requires=[]` so they pass.
    a = HelloWorldStrategy()
    b = _CountingStrategy()
    orch.register(a)
    orch.register(b)

    await orch.start()
    # Let several ticks fire.
    await asyncio.sleep(0.25)
    await orch.stop()

    assert a.tick_count >= 2, f"hello_world saw only {a.tick_count} ticks"
    assert b.tick_count >= 2, f"counting saw only {b.tick_count} ticks"


@pytest.mark.asyncio
async def test_strategy_crash_does_not_kill_orchestrator(monkeypatch):
    """When one strategy raises in emit_proposals, the orchestrator records
    the error on its slot and KEEPS RUNNING the other strategies."""
    import asyncio

    orch = _build_orchestrator(monkeypatch)

    crasher = HelloWorldStrategy(crash_on_tick=2)
    survivor = _CountingStrategy()
    orch.register(crasher)
    orch.register(survivor)

    await orch.start()
    await asyncio.sleep(0.4)  # several ticks — enough for crasher to fire ≥1×
    await orch.stop()

    crasher_slot = orch.slots[crasher.id]
    survivor_slot = orch.slots[survivor.id]

    # Crasher's error count should reflect at least one captured failure.
    assert crasher_slot.error_count >= 1, (
        f"expected error_count >= 1, got {crasher_slot.error_count}"
    )
    assert crasher_slot.last_error is not None
    assert "crash_on_tick" in crasher_slot.last_error

    # Survivor should still be ticking unaffected.
    assert survivor_slot.error_count == 0, (
        f"survivor leaked errors: {survivor_slot.last_error}"
    )
    assert survivor.tick_count >= 2, (
        f"survivor died too early: tick_count={survivor.tick_count}"
    )


@pytest.mark.asyncio
async def test_warmup_failure_is_isolated(monkeypatch):
    """A strategy that crashes during warmup should not block the others
    from starting."""
    import asyncio

    orch = _build_orchestrator(monkeypatch)
    bad = HelloWorldStrategy(crash_on_warmup=True)
    good = _CountingStrategy()
    orch.register(bad)
    orch.register(good)

    await orch.start()
    await asyncio.sleep(0.2)
    await orch.stop()

    bad_slot = orch.slots[bad.id]
    good_slot = orch.slots[good.id]

    assert bad_slot.error_count >= 1
    assert "warmup" in (bad_slot.last_error or "").lower()
    assert good_slot.error_count == 0
    assert good.tick_count >= 1


@pytest.mark.asyncio
async def test_disable_skips_strategy(monkeypatch):
    """A disabled strategy receives zero ticks, others continue."""
    import asyncio

    orch = _build_orchestrator(monkeypatch)
    a = _CountingStrategy()
    a.id = "DISABLED_ONE"
    b = _CountingStrategy()
    b.id = "ENABLED_ONE"
    orch.register(a)
    orch.register(b)
    orch.disable(a.id, reason="test")

    await orch.start()
    await asyncio.sleep(0.2)
    await orch.stop()

    assert a.tick_count == 0
    assert b.tick_count >= 1


@pytest.mark.asyncio
async def test_register_skips_strategy_missing_caps(monkeypatch):
    """A strategy whose `requires` list isn't satisfied should NOT be added."""
    orch = _build_orchestrator(monkeypatch)

    class NeedsAlpaca(_CountingStrategy):
        requires = ["alpaca"]

    s = NeedsAlpaca()
    orch.register(s)
    assert s.id not in orch.slots, "should have been skipped (no alpaca client)"
