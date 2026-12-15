"""P.43.A3 — DailyLossBreaker -> KillSwitch cascade end-to-end.

The daily-loss breaker is the platform's last-line circuit breaker.
Its tiers were unit-tested in isolation, but the *cascade* — a -5%
breach actually engaging the kill switch, and a -7% breach also
writing the lockout flag + broadcasting HEALTH — had no test. If any
link in `evaluate() -> engage_kill -> KillSwitch.engage` is
misconfigured, the safety gate fails silently. This test drives a
real equity breach through `DailyLossBreaker.evaluate()` and asserts
the whole chain fires.
"""
from __future__ import annotations

import pytest

from app.modules.risk.daily_loss_breaker import (
    BreakerTier,
    DailyLossBreaker,
    build_daily_loss_breaker,
)


class _FakeKillSwitch:
    """Captures engage() calls (mirrors the fixture in
    tests/unit/test_drawdown_throttle.py)."""

    def __init__(self) -> None:
        self.engaged: list[str] = []
        self._killed = False

    async def engage(self, *, reason: str = "") -> None:
        self.engaged.append(reason)
        self._killed = True


class _FakeOrchestrator:
    def __init__(self) -> None:
        self.paused = 0

    async def pause(self) -> None:
        self.paused += 1


class _FakeBroadcaster:
    """Captures publish(topic, payload) calls."""

    def __init__(self) -> None:
        self.published: list[tuple[str, dict]] = []

    def publish(self, topic: str, payload: dict) -> None:
        self.published.append((topic, payload))


def _wired_breaker() -> tuple[
    DailyLossBreaker, _FakeKillSwitch, _FakeOrchestrator, _FakeBroadcaster
]:
    """Build a breaker wired exactly as lifespan.py:878-904 wires it:
    engage_kill -> kill_switch.engage + orchestrator.pause."""
    ks = _FakeKillSwitch()
    orch = _FakeOrchestrator()
    bc = _FakeBroadcaster()

    async def _engage_kill(reason: str) -> None:
        await ks.engage(reason=reason)
        await orch.pause()

    async def _pause() -> None:
        await orch.pause()

    breaker = DailyLossBreaker(
        engage_kill=_engage_kill,
        pause=_pause,
        broadcaster=bc,
    )
    return breaker, ks, orch, bc


@pytest.mark.asyncio
async def test_minus_5pct_breach_engages_kill_switch_and_broadcasts():
    """A -5% loss (FLATTEN tier) must engage the kill switch + emit a
    HEALTH/DAILY_LOSS_BREAKER broadcast."""
    breaker, ks, orch, bc = _wired_breaker()

    outcome = await breaker.evaluate(
        starting_equity=100_000.0,
        realized_pnl_today=-5_000.0,   # exactly -5%
        unrealized_pnl_today=0.0,
    )

    assert outcome.tier == BreakerTier.FLATTEN
    # Kill switch engaged via the engage_kill cascade.
    assert ks.engaged == ["DAILY_LOSS_5PCT"]
    assert ks._killed is True
    # Orchestrator paused as part of the cascade.
    assert orch.paused >= 1
    # HEALTH broadcast carrying the breaker event.
    health = [
        p for (topic, p) in bc.published
        if topic == "HEALTH" and p.get("event") == "DAILY_LOSS_BREAKER"
    ]
    assert health, "no HEALTH/DAILY_LOSS_BREAKER broadcast"
    assert health[0]["tier"] == "FLATTEN"


@pytest.mark.asyncio
async def test_minus_7pct_breach_writes_kill_flag(monkeypatch, tmp_path):
    """A -7% loss (KILL_24H tier) must engage the kill switch AND
    write the lockout flag file."""
    import app.modules.executor.live_trading_lock as ltl

    flag_path = tmp_path / "live_trading_kill.flag"
    monkeypatch.setattr(ltl, "KILL_FLAG", flag_path)
    monkeypatch.setattr(ltl, "DATA_DIR", tmp_path)

    breaker, ks, _orch, _bc = _wired_breaker()

    outcome = await breaker.evaluate(
        starting_equity=100_000.0,
        realized_pnl_today=-7_000.0,   # -7%
        unrealized_pnl_today=0.0,
    )

    assert outcome.tier == BreakerTier.KILL_24H
    assert ks.engaged == ["DAILY_LOSS_7PCT_24H"]
    assert flag_path.exists(), "kill flag file not written at -7%"
    assert "until=" in flag_path.read_text()


@pytest.mark.asyncio
async def test_breaker_is_idempotent_does_not_refire_lower_tier():
    """Once FLATTEN has fired, a subsequent -3% reading must NOT
    re-fire a lower tier (idempotency guard)."""
    breaker, ks, _orch, _bc = _wired_breaker()

    await breaker.evaluate(
        starting_equity=100_000.0,
        realized_pnl_today=-5_000.0,
        unrealized_pnl_today=0.0,
    )
    assert len(ks.engaged) == 1

    # A later, milder reading — must be a no-op (already past tier).
    outcome = await breaker.evaluate(
        starting_equity=100_000.0,
        realized_pnl_today=-3_000.0,
        unrealized_pnl_today=0.0,
    )
    assert outcome.notes == "already_at_or_past_tier"
    assert len(ks.engaged) == 1  # not re-engaged


@pytest.mark.asyncio
async def test_reset_for_new_session_clears_fired_tier():
    """reset_for_new_session() must return the breaker to OK so a new
    session (or post-mode-switch rebuild) re-arms every tier."""
    breaker, _ks, _orch, _bc = _wired_breaker()

    await breaker.evaluate(
        starting_equity=100_000.0,
        realized_pnl_today=-5_000.0,
        unrealized_pnl_today=0.0,
    )
    assert breaker.last_tier_fired == BreakerTier.FLATTEN

    breaker.reset_for_new_session()
    assert breaker.last_tier_fired == BreakerTier.OK


# ─────────────────── P.43.A2 — shared breaker factory ───────────────────


@pytest.mark.asyncio
async def test_build_daily_loss_breaker_factory_wires_the_cascade():
    """`build_daily_loss_breaker` (used by BOTH lifespan startup and
    the soft_restart broker-rewire path) must produce a breaker whose
    engage_kill cascade hits the kill switch + orchestrator. This is
    the regression guard for the bug where soft_restart nulled the
    breaker and never rebuilt it."""
    ks = _FakeKillSwitch()
    orch = _FakeOrchestrator()
    bc = _FakeBroadcaster()

    breaker = build_daily_loss_breaker(
        kill_switch=ks,
        orchestrator=orch,
        broadcaster=bc,
        alert_sink=None,
    )
    assert isinstance(breaker, DailyLossBreaker)
    assert breaker.last_tier_fired == BreakerTier.OK

    # Drive a -5% breach — the factory-built breaker must cascade.
    await breaker.evaluate(
        starting_equity=100_000.0,
        realized_pnl_today=-5_000.0,
        unrealized_pnl_today=0.0,
    )
    assert ks.engaged == ["DAILY_LOSS_5PCT"]
    assert orch.paused >= 1


@pytest.mark.asyncio
async def test_factory_breaker_fans_out_to_alert_sink():
    """When an alert_sink is supplied, a kill-tier breach also calls
    `alert_sink.kill_switch_engaged`."""
    ks = _FakeKillSwitch()
    orch = _FakeOrchestrator()

    class _FakeAlertSink:
        def __init__(self) -> None:
            self.kill_alerts: list[str] = []

        async def kill_switch_engaged(self, *, reason: str, manual: bool) -> None:
            self.kill_alerts.append(reason)

        async def as_breaker_notifier(self, severity: str, message: str) -> None:
            pass

    sink = _FakeAlertSink()
    breaker = build_daily_loss_breaker(
        kill_switch=ks,
        orchestrator=orch,
        broadcaster=_FakeBroadcaster(),
        alert_sink=sink,
    )
    await breaker.evaluate(
        starting_equity=100_000.0,
        realized_pnl_today=-5_000.0,
        unrealized_pnl_today=0.0,
    )
    assert sink.kill_alerts == ["DAILY_LOSS_5PCT"]
