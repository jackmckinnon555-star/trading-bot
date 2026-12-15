"""P.45.AA — DailyLossBreaker DEMO bypass + audit emissions.

Operator-reported bug: a 7-day live-trading lockdown was firing in
DEMO mode (`data/live_trading_kill.flag` written, `is_unlocked()` then
failed indefinitely) with no visibility into WHY. The breaker is a
real-money safety device — in DEMO it must NOT persist a flag, but it
MUST still emit an audit row so the operator can see it tripped.

Coverage:
  - In DEMO: KILL_24H + KILL_7D tiers do NOT call
    `LiveTradingLock.write_kill_flag`; emit
    `DAILY_LOSS_KILL_FLAG_SKIPPED_DEMO` audit row.
  - In PAPER: the flag IS written; emit
    `DAILY_LOSS_KILL_FLAG_WRITTEN` audit row.
"""
from __future__ import annotations

import pytest

from app.modules.risk.daily_loss_breaker import (
    BreakerTier,
    DailyLossBreaker,
    build_daily_loss_breaker,
)


class _FakeKillSwitch:
    def __init__(self) -> None:
        self.engaged: list[str] = []

    async def engage(self, *, reason: str = "") -> None:
        self.engaged.append(reason)


class _FakeOrchestrator:
    def __init__(self) -> None:
        self.paused = 0

    async def pause(self) -> None:
        self.paused += 1


class _FakeBroadcaster:
    def __init__(self) -> None:
        self.published: list[tuple[str, dict]] = []

    def publish(self, topic: str, payload: dict) -> None:
        self.published.append((topic, payload))


class _FakeAuditLogger:
    def __init__(self) -> None:
        self.records: list[dict] = []

    async def record(self, *, action: str, user: str, payload: dict) -> None:
        self.records.append(
            {"action": action, "user": user, "payload": payload}
        )


def _wired_breaker(*, mode: str) -> tuple[
    DailyLossBreaker,
    _FakeKillSwitch,
    _FakeAuditLogger,
]:
    ks = _FakeKillSwitch()
    orch = _FakeOrchestrator()
    audit = _FakeAuditLogger()
    breaker = build_daily_loss_breaker(
        kill_switch=ks,
        orchestrator=orch,
        broadcaster=_FakeBroadcaster(),
        alert_sink=None,
        mode=mode,
        audit_logger=audit,
    )
    return breaker, ks, audit


# ─────────────────────────── DEMO bypass ───────────────────────────


@pytest.mark.asyncio
async def test_demo_kill_7d_does_not_write_flag(monkeypatch, tmp_path):
    """A -10% loss in DEMO must skip the kill_flag write entirely."""
    import app.modules.executor.live_trading_lock as ltl

    flag = tmp_path / "live_trading_kill.flag"
    monkeypatch.setattr(ltl, "KILL_FLAG", flag)
    monkeypatch.setattr(ltl, "DATA_DIR", tmp_path)

    breaker, ks, audit = _wired_breaker(mode="DEMO")
    outcome = await breaker.evaluate(
        starting_equity=100_000.0,
        realized_pnl_today=-10_000.0,
        unrealized_pnl_today=0.0,
    )

    assert outcome.tier == BreakerTier.KILL_7D
    # P.46.G — kill switch is NOT engaged in DEMO anymore (extended
    # bypass; the in-memory kill engagement was added P.46.G after
    # the persistent flag was already DEMO-bypassed in P.45.AA).
    assert ks.engaged == [], "kill switch engaged in DEMO; P.46.G bypass failed"
    # And the persistent flag is NOT written.
    assert not flag.exists(), "kill flag was written in DEMO; bypass failed"
    # The actions list records the bypass.
    assert any(a.endswith("flag_skipped_demo") for a in outcome.actions_taken)
    assert "kill_skipped_demo" in outcome.actions_taken
    # Audit row emitted with the right action.
    skipped = [r for r in audit.records if r["action"] == "DAILY_LOSS_KILL_FLAG_SKIPPED_DEMO"]
    assert skipped, "DAILY_LOSS_KILL_FLAG_SKIPPED_DEMO audit row missing"
    assert skipped[0]["payload"]["tier"] == "KILL_7D"
    assert skipped[0]["payload"]["mode"] == "DEMO"


@pytest.mark.asyncio
async def test_demo_kill_24h_does_not_write_flag(monkeypatch, tmp_path):
    """A -7% loss in DEMO must skip the kill_flag write entirely."""
    import app.modules.executor.live_trading_lock as ltl

    flag = tmp_path / "live_trading_kill.flag"
    monkeypatch.setattr(ltl, "KILL_FLAG", flag)
    monkeypatch.setattr(ltl, "DATA_DIR", tmp_path)

    breaker, ks, audit = _wired_breaker(mode="DEMO")
    outcome = await breaker.evaluate(
        starting_equity=100_000.0,
        realized_pnl_today=-7_500.0,
        unrealized_pnl_today=0.0,
    )

    assert outcome.tier == BreakerTier.KILL_24H
    # P.46.G — kill switch bypass in DEMO.
    assert ks.engaged == []
    assert not flag.exists()
    skipped = [r for r in audit.records if r["action"] == "DAILY_LOSS_KILL_FLAG_SKIPPED_DEMO"]
    assert skipped and skipped[0]["payload"]["tier"] == "KILL_24H"


# ─────────────────────────── PAPER / LIVE keep writing ───────────────────────────


@pytest.mark.asyncio
async def test_paper_kill_7d_writes_flag_and_audits(monkeypatch, tmp_path):
    """Regression guard: PAPER mode must keep persisting the flag +
    emit DAILY_LOSS_KILL_FLAG_WRITTEN. The DEMO bypass must NOT leak
    to PAPER/LIVE."""
    import app.modules.executor.live_trading_lock as ltl

    flag = tmp_path / "live_trading_kill.flag"
    monkeypatch.setattr(ltl, "KILL_FLAG", flag)
    monkeypatch.setattr(ltl, "DATA_DIR", tmp_path)

    breaker, ks, audit = _wired_breaker(mode="PAPER")
    outcome = await breaker.evaluate(
        starting_equity=100_000.0,
        realized_pnl_today=-10_000.0,
        unrealized_pnl_today=0.0,
    )

    assert outcome.tier == BreakerTier.KILL_7D
    assert ks.engaged == ["DAILY_LOSS_10PCT_7D"]
    assert flag.exists(), "kill flag NOT written in PAPER — regression"
    text = flag.read_text()
    assert "until=" in text
    # New extended format carries tier/reason/loss_pct metadata.
    assert "tier=KILL_7D" in text
    assert "reason=DAILY_LOSS_10PCT_7D" in text
    written = [r for r in audit.records if r["action"] == "DAILY_LOSS_KILL_FLAG_WRITTEN"]
    assert written, "DAILY_LOSS_KILL_FLAG_WRITTEN audit row missing"
    assert written[0]["payload"]["mode"] == "PAPER"
    assert written[0]["payload"]["tier"] == "KILL_7D"


@pytest.mark.asyncio
async def test_paper_kill_24h_writes_flag(monkeypatch, tmp_path):
    import app.modules.executor.live_trading_lock as ltl

    flag = tmp_path / "live_trading_kill.flag"
    monkeypatch.setattr(ltl, "KILL_FLAG", flag)
    monkeypatch.setattr(ltl, "DATA_DIR", tmp_path)

    breaker, ks, _audit = _wired_breaker(mode="PAPER")
    outcome = await breaker.evaluate(
        starting_equity=100_000.0,
        realized_pnl_today=-7_500.0,
        unrealized_pnl_today=0.0,
    )

    assert outcome.tier == BreakerTier.KILL_24H
    assert ks.engaged == ["DAILY_LOSS_7PCT_24H"]
    assert flag.exists()
    assert "tier=KILL_24H" in flag.read_text()


# ─────────────────────────── DEMO breaker still cascades ───────────────────────────


# ─────────────────────────── case-insensitive mode ───────────────────────────


@pytest.mark.asyncio
async def test_lowercase_mode_demo_still_bypasses(monkeypatch, tmp_path):
    """P.46.B.4 — `mode="demo"` (lowercase / mixed case) must still
    trigger the DEMO bypass. The normalize-to-upper happens in
    `DailyLossBreaker.__init__`; this regression-tests the contract."""
    import app.modules.executor.live_trading_lock as ltl

    flag = tmp_path / "live_trading_kill.flag"
    monkeypatch.setattr(ltl, "KILL_FLAG", flag)
    monkeypatch.setattr(ltl, "DATA_DIR", tmp_path)

    breaker, ks, audit = _wired_breaker(mode="demo")
    outcome = await breaker.evaluate(
        starting_equity=100_000.0,
        realized_pnl_today=-10_000.0,
        unrealized_pnl_today=0.0,
    )

    assert outcome.tier == BreakerTier.KILL_7D
    # P.46.G — lowercase "demo" still bypasses both the kill switch
    # AND the persistent flag.
    assert ks.engaged == []
    assert not flag.exists()
    assert any(
        r["action"] == "DAILY_LOSS_KILL_FLAG_SKIPPED_DEMO"
        for r in audit.records
    )


@pytest.mark.asyncio
async def test_demo_flatten_does_not_engage_kill(monkeypatch, tmp_path):
    """P.46.G — FLATTEN tier in DEMO must NOT engage the kill switch.
    Previously P.45.AA only bypassed the persistent flag; the in-memory
    kill engagement still fired. P.46.G extends the bypass so the kill
    switch (a real-money safety device) is never engaged in DEMO."""
    import app.modules.executor.live_trading_lock as ltl

    flag = tmp_path / "live_trading_kill.flag"
    monkeypatch.setattr(ltl, "KILL_FLAG", flag)
    monkeypatch.setattr(ltl, "DATA_DIR", tmp_path)

    breaker, ks, audit = _wired_breaker(mode="DEMO")
    outcome = await breaker.evaluate(
        starting_equity=100_000.0,
        realized_pnl_today=-5_000.0,
        unrealized_pnl_today=0.0,
    )
    assert outcome.tier == BreakerTier.FLATTEN
    assert ks.engaged == [], "kill engaged in DEMO at FLATTEN tier"
    assert not flag.exists()
    # The DAILY_LOSS_KILL_SKIPPED_DEMO audit row signals the bypass.
    skipped = [r for r in audit.records if r["action"] == "DAILY_LOSS_KILL_SKIPPED_DEMO"]
    assert skipped, "DAILY_LOSS_KILL_SKIPPED_DEMO audit row missing"
    assert skipped[0]["payload"]["tier"] == "FLATTEN"


@pytest.mark.asyncio
async def test_paper_flatten_still_engages_kill(monkeypatch, tmp_path):
    """REGRESSION GUARD — PAPER mode must still engage the kill at
    FLATTEN. The DEMO bypass is DEMO-only."""
    import app.modules.executor.live_trading_lock as ltl

    flag = tmp_path / "live_trading_kill.flag"
    monkeypatch.setattr(ltl, "KILL_FLAG", flag)
    monkeypatch.setattr(ltl, "DATA_DIR", tmp_path)

    breaker, ks, _audit = _wired_breaker(mode="PAPER")
    outcome = await breaker.evaluate(
        starting_equity=100_000.0,
        realized_pnl_today=-5_000.0,
        unrealized_pnl_today=0.0,
    )
    assert outcome.tier == BreakerTier.FLATTEN
    assert ks.engaged == ["DAILY_LOSS_5PCT"]


# ──────────────────── P.50.E2 — daily tier reset ────────────────────


@pytest.mark.asyncio
async def test_new_et_day_resets_tier_idempotency(monkeypatch, tmp_path):
    """The `tier <= last_tier_fired` idempotency guard is per-DAY: a
    WARN fired Tuesday must not suppress Wednesday's WARN on a
    long-running instance. (KILL lockouts are enforced separately via
    the persistent kill flag's `until=` — the tier reset does not
    bypass them.)"""
    import app.modules.executor.live_trading_lock as ltl

    monkeypatch.setattr(ltl, "KILL_FLAG", tmp_path / "kill.flag")
    monkeypatch.setattr(ltl, "DATA_DIR", tmp_path)

    breaker, _ks, _audit = _wired_breaker(mode="PAPER")

    first = await breaker.evaluate(
        starting_equity=100_000.0,
        realized_pnl_today=-2_500.0,
        unrealized_pnl_today=0.0,
    )
    assert first.tier == BreakerTier.WARN
    assert "warn_logged" in first.actions_taken

    # Same day: idempotency holds, no re-fire.
    again = await breaker.evaluate(
        starting_equity=100_000.0,
        realized_pnl_today=-2_500.0,
        unrealized_pnl_today=0.0,
    )
    assert again.actions_taken == []
    assert again.notes == "already_at_or_past_tier"

    # Simulate the ET day rolling over.
    breaker._session_day = "2020-01-01"
    next_day = await breaker.evaluate(
        starting_equity=100_000.0,
        realized_pnl_today=-2_500.0,
        unrealized_pnl_today=0.0,
    )
    assert next_day.tier == BreakerTier.WARN
    assert "warn_logged" in next_day.actions_taken, (
        "WARN did not re-fire after ET day rollover — stale "
        "last_tier_fired survived the new day"
    )


@pytest.mark.asyncio
async def test_day_rollover_resets_from_pause_to_clean(monkeypatch, tmp_path):
    """A PAUSE-level day followed by a flat next day must read OK."""
    import app.modules.executor.live_trading_lock as ltl

    monkeypatch.setattr(ltl, "KILL_FLAG", tmp_path / "kill.flag")
    monkeypatch.setattr(ltl, "DATA_DIR", tmp_path)

    breaker, _ks, _audit = _wired_breaker(mode="PAPER")
    out = await breaker.evaluate(
        starting_equity=100_000.0,
        realized_pnl_today=-3_500.0,
        unrealized_pnl_today=0.0,
    )
    assert out.tier == BreakerTier.PAUSE
    assert breaker.last_tier_fired == BreakerTier.PAUSE

    breaker._session_day = "2020-01-01"
    flat = await breaker.evaluate(
        starting_equity=100_000.0,
        realized_pnl_today=0.0,
        unrealized_pnl_today=0.0,
    )
    assert flat.tier == BreakerTier.OK
    assert breaker.last_tier_fired == BreakerTier.OK
