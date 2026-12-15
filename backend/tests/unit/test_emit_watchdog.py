"""P.41.E E9 — EmitWatchdog unit tests.

Verifies the rolling-window emit-rate guardrail correctly:
  * allows traffic under the cap
  * fires disable_callback + audit_callback exactly once on breach
  * stays in cool-off after breach (refuses subsequent emits)
  * supports per-strategy cap overrides
  * isolates strategies from each other's rates
"""
from __future__ import annotations

import pytest

from app.modules.strategies.emit_watchdog import EmitWatchdog


class _FakeClock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


@pytest.mark.asyncio
async def test_allows_under_cap():
    clock = _FakeClock()
    wd = EmitWatchdog(
        window_seconds=60.0,
        default_cap=10,
        clock=clock,
    )
    for _ in range(10):
        assert await wd.allow("MOMENTUM_V2") is True


@pytest.mark.asyncio
async def test_breach_fires_disable_and_audit_once():
    clock = _FakeClock()
    disabled: list[tuple[str, str]] = []
    audited: list[tuple[str, str, dict]] = []

    def disable_cb(sid: str, reason: str) -> None:
        disabled.append((sid, reason))

    async def audit_cb(action: str, user: str, payload: dict) -> None:
        audited.append((action, user, payload))

    wd = EmitWatchdog(
        window_seconds=60.0,
        default_cap=5,
        cool_off_seconds=3600.0,
        disable_callback=disable_cb,
        audit_callback=audit_cb,
        clock=clock,
    )
    # First 5 allowed
    for _ in range(5):
        assert await wd.allow("MOMENTUM_V2") is True
    # 6th breaches → disabled
    assert await wd.allow("MOMENTUM_V2") is False
    assert len(disabled) == 1
    assert disabled[0][0] == "MOMENTUM_V2"
    assert "emit_storm:" in disabled[0][1]
    assert len(audited) == 1
    action, user, payload = audited[0]
    assert action == "STRATEGY_EMIT_STORM_AUTO_DISABLE"
    assert user == "system"
    assert payload["strategy_id"] == "MOMENTUM_V2"
    assert payload["rate_per_window"] == 6


@pytest.mark.asyncio
async def test_cool_off_silences_subsequent_emits():
    clock = _FakeClock()
    disabled: list[tuple[str, str]] = []

    wd = EmitWatchdog(
        window_seconds=60.0,
        default_cap=2,
        cool_off_seconds=600.0,
        disable_callback=lambda sid, r: disabled.append((sid, r)),
        clock=clock,
    )
    assert await wd.allow("X") is True
    assert await wd.allow("X") is True
    assert await wd.allow("X") is False  # breach fires
    assert len(disabled) == 1
    # During cool-off (clock advanced 100s), still refused, but no new disable
    clock.advance(100.0)
    assert await wd.allow("X") is False
    assert len(disabled) == 1  # disable_callback NOT re-fired
    # After cool-off elapses, next emit is allowed again
    clock.advance(600.0)
    assert await wd.allow("X") is True


@pytest.mark.asyncio
async def test_per_strategy_cap_overrides_default():
    clock = _FakeClock()
    wd = EmitWatchdog(
        window_seconds=60.0,
        default_cap=100,
        per_strategy_cap={"FAST_STRAT": 3},
        clock=clock,
    )
    assert await wd.allow("FAST_STRAT") is True
    assert await wd.allow("FAST_STRAT") is True
    assert await wd.allow("FAST_STRAT") is True
    assert await wd.allow("FAST_STRAT") is False  # 4 > cap=3
    # Other strategies use default cap (100), so 4 emits trivially fine
    for _ in range(10):
        assert await wd.allow("OTHER") is True


@pytest.mark.asyncio
async def test_window_slides_so_old_emits_age_out():
    clock = _FakeClock()
    wd = EmitWatchdog(
        window_seconds=10.0,
        default_cap=3,
        clock=clock,
    )
    # 3 emits at t=0
    for _ in range(3):
        assert await wd.allow("X") is True
    # Advance past window — the original emits drop out
    clock.advance(11.0)
    # Next 3 emits should still pass since window was reset
    for _ in range(3):
        assert await wd.allow("X") is True
    # 4th breaches the (newly) full window
    assert await wd.allow("X") is False


@pytest.mark.asyncio
async def test_strategies_are_independent():
    clock = _FakeClock()
    wd = EmitWatchdog(window_seconds=60.0, default_cap=2, clock=clock)
    assert await wd.allow("A") is True
    assert await wd.allow("A") is True
    assert await wd.allow("A") is False  # A breaches
    # B unaffected
    assert await wd.allow("B") is True
    assert await wd.allow("B") is True


@pytest.mark.asyncio
async def test_manual_clear_resets_state():
    clock = _FakeClock()
    wd = EmitWatchdog(window_seconds=60.0, default_cap=2, clock=clock)
    assert await wd.allow("X") is True
    assert await wd.allow("X") is True
    assert await wd.allow("X") is False  # breach
    wd.manual_clear("X")
    # After manual_clear, fresh window
    assert await wd.allow("X") is True
