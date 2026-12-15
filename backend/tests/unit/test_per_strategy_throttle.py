"""P.63.D — PerStrategyThrottle (per-strategy rolling-drawdown micro-throttle).

De-risks a single strategy in a rolling drawdown via a dedicated
`micro_throttle_mult` lever (never a kill, never touches sleeve_pct), and
restores when it recovers. The orchestrator sizer multiplies the lever in
alongside the P.61.6 sleeve ratio.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.modules.risk.per_strategy_throttle import (
    PerStrategyThrottle,
    _rolling_drawdown,
)
from app.modules.strategies.orchestrator import _micro_throttle_multiplier


def _slot():
    return SimpleNamespace(strategy=SimpleNamespace(micro_throttle_mult=1.0))


def test_rolling_drawdown_detects_giveback():
    # Strategy ran +$2000 to peak, then gave back $400 → ~20% DD on a $10k
    # notional book (peak account 12000, current 11600). Series is
    # most-recent-first (as the evaluator produces it).
    # Build a curve: +500 x4 (peak +2000), then -200 x2 (current +1600).
    pnls_oldest = [500, 500, 500, 500, -200, -200]
    recent_first = list(reversed(pnls_oldest))
    dd = _rolling_drawdown(recent_first, window=40, notional=10_000.0)
    # peak account 12000, current 11600 → (12000-11600)/12000 = 0.0333
    assert dd == pytest.approx((12_000 - 11_600) / 12_000, abs=1e-3)


@pytest.mark.asyncio
async def test_throttles_at_threshold_and_restores():
    # Construct a series whose cumulative DD clears the 15% PAPER threshold:
    # peak account 12000, then drop to ~9900 → DD ~17.5%.
    pnls_oldest = [2000, -2100]  # peak +2000, current -100
    recent_first = list(reversed(pnls_oldest))
    slots = {"MOMENTUM_V2": _slot()}

    audit: list = []

    class _Aud:
        async def record(self, **kw):
            audit.append(kw)

    t = PerStrategyThrottle(mode="PAPER", audit_logger=_Aud(), window=40)

    acts = await t.evaluate({"MOMENTUM_V2": recent_first}, slots)
    assert acts and acts[0]["action"] == "throttled"
    assert slots["MOMENTUM_V2"].strategy.micro_throttle_mult == 0.75
    assert audit[-1]["action"] == "STRATEGY_MICRO_THROTTLED"

    # Recover: cumulative back near peak → DD < 10% → restore.
    recovered = list(reversed([2000, -2100, 2000]))  # current +1900, peak +2000
    acts2 = await t.evaluate({"MOMENTUM_V2": recovered}, slots)
    assert acts2 and acts2[0]["action"] == "restored"
    assert slots["MOMENTUM_V2"].strategy.micro_throttle_mult == 1.0
    assert audit[-1]["action"] == "STRATEGY_MICRO_RESTORED"


@pytest.mark.asyncio
async def test_no_throttle_when_healthy():
    slots = {"PAIRS_STAT_ARB": _slot()}
    # Steadily up — no drawdown.
    recent_first = list(reversed([100, 100, 100, 100, 100]))
    t = PerStrategyThrottle(mode="PAPER")
    acts = await t.evaluate({"PAIRS_STAT_ARB": recent_first}, slots)
    assert acts == []
    assert slots["PAIRS_STAT_ARB"].strategy.micro_throttle_mult == 1.0


@pytest.mark.asyncio
async def test_demo_threshold_looser_than_paper():
    # A ~17% DD throttles in PAPER but NOT in DEMO (threshold 20%).
    pnls_oldest = [2000, -2100]  # ~17.5% DD
    recent_first = list(reversed(pnls_oldest))

    paper = PerStrategyThrottle(mode="PAPER")
    demo = PerStrategyThrottle(mode="DEMO")

    sp = {"MOMENTUM_V2": _slot()}
    sd = {"MOMENTUM_V2": _slot()}
    assert (await paper.evaluate({"MOMENTUM_V2": recent_first}, sp))[0][
        "action"
    ] == "throttled"
    assert await demo.evaluate({"MOMENTUM_V2": recent_first}, sd) == []


def test_sizer_multiplier_reads_the_lever():
    s = SimpleNamespace(micro_throttle_mult=0.75)
    assert _micro_throttle_multiplier(s) == 0.75
    # Default 1.0 when absent (no-op).
    assert _micro_throttle_multiplier(SimpleNamespace()) == 1.0
    # Clamped to [0,1].
    assert _micro_throttle_multiplier(SimpleNamespace(micro_throttle_mult=2.0)) == 1.0
    assert _micro_throttle_multiplier(SimpleNamespace(micro_throttle_mult=-1)) == 0.0


@pytest.mark.asyncio
async def test_never_touches_sleeve_pct():
    """The micro-throttle must NOT write sleeve_pct (the global throttle owns
    it) — it only sets the dedicated lever."""
    slot = SimpleNamespace(
        strategy=SimpleNamespace(micro_throttle_mult=1.0, sleeve_pct=0.10)
    )
    t = PerStrategyThrottle(mode="PAPER")
    await t.evaluate({"X": list(reversed([2000, -2100]))}, {"X": slot})
    assert slot.strategy.sleeve_pct == 0.10  # untouched
    assert slot.strategy.micro_throttle_mult == 0.75  # the lever moved
