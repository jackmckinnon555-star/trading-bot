"""P.60.A fix-up — soft_restart must re-point the DrawdownThrottle.

The throttle is built once at boot and its periodic loop captures that
instance; soft_restart rebuilt the breaker but NOT the throttle, so a
runtime mode switch left it on stale levels + orchestrator/kill_switch
refs. After P.60.A made the PAPER ladder (20/35/50) differ from LIVE
(5/8/10), a PAPER->LIVE switch left the loose ladder guarding real
capital. `_rewire_drawdown_throttle` fixes it.
"""
from __future__ import annotations

from types import SimpleNamespace

from app.api.settings import _rewire_drawdown_throttle
from app.modules.risk.drawdown_throttle import (
    DEFAULT_LEVELS,
    DEMO_LEVELS,
    PAPER_LEVELS,
    DrawdownThrottle,
)


def _state(mode: str):
    throttle = DrawdownThrottle(
        equity_repo=None, engine_state_repo=None, mode="DEMO",
    )  # built as DEMO at "boot"
    return SimpleNamespace(
        drawdown_throttle=throttle,
        settings=SimpleNamespace(mode=mode),
        sleeve_allocator=None,
    ), throttle


def test_rewire_paper_to_live_drops_to_strict_ladder():
    """The headline fix: PAPER->LIVE must move the throttle from the loose
    20/35/50 ladder to the real-money 5/8/10."""
    state, throttle = _state("LIVE")
    throttle.levels = PAPER_LEVELS  # simulate having been on PAPER
    new_orch, new_ks = object(), object()
    _rewire_drawdown_throttle(state, new_orch, new_ks)
    assert throttle.mode == "LIVE"
    assert tuple(throttle.levels) == DEFAULT_LEVELS
    assert throttle.levels[2].pct_drawdown == 0.10  # LIVE kill at 10%
    assert throttle.orchestrator is new_orch
    assert throttle.kill_switch is new_ks


def test_rewire_to_paper_uses_paper_ladder():
    state, throttle = _state("PAPER")
    _rewire_drawdown_throttle(state, object(), object())
    assert throttle.mode == "PAPER"
    assert tuple(throttle.levels) == PAPER_LEVELS


def test_rewire_to_demo_uses_demo_ladder():
    state, throttle = _state("DEMO")
    throttle.levels = DEFAULT_LEVELS
    _rewire_drawdown_throttle(state, object(), object())
    assert tuple(throttle.levels) == DEMO_LEVELS


def test_rewire_noop_when_no_throttle():
    state = SimpleNamespace(
        drawdown_throttle=None, settings=SimpleNamespace(mode="LIVE"),
        sleeve_allocator=None,
    )
    # must not raise
    _rewire_drawdown_throttle(state, object(), object())


def test_rewire_rebinds_sleeve_setter_to_current_allocator():
    state, throttle = _state("PAPER")
    calls = []

    class _SA:
        def set_sleeve(self, sid, sleeve):
            calls.append((sid, sleeve))

    state.sleeve_allocator = _SA()
    _rewire_drawdown_throttle(state, object(), object())
    assert throttle.sleeve_setter is not None
