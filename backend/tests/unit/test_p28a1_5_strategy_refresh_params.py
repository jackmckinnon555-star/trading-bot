"""P.28.A1.5 — Strategy.refresh_params hot-reload tests.

Without this hook, even the wired TUNABLE_PARAMS only take effect
on orchestrator restart — fictionalizing the "live tuning" claim.
"""
from __future__ import annotations
from dataclasses import dataclass

import pytest

from app.modules.strategies.base import PlatformCtx, StrategyBase


@dataclass
class _MockConfig:
    min_score: float = 1.5
    max_spread_bps: float = 8.0
    atr_stop_mult: float = 2.0


class _FakeEngineState:
    def __init__(self, initial=None):
        self.store: dict = dict(initial or {})

    async def get(self, key: str):
        return self.store.get(key)

    async def set(self, key: str, value):
        self.store[key] = value


class _FakeAudit:
    def __init__(self):
        self.calls: list[dict] = []

    async def record(self, *, action, user="", payload=None):
        self.calls.append({"action": action, "user": user, "payload": payload or {}})


def _ctx(es, audit=None) -> PlatformCtx:
    from datetime import datetime, timezone

    return PlatformCtx(
        tenant_id="default",
        now=datetime.now(timezone.utc),
        equity=50000.0,
        open_positions={},
        regime="BULL",
        market_data=None,
        anthropic=None,
        finnhub=None,
        audit_logger=audit,
        engine_state_repo=es,
    )


class _MockStrategy(StrategyBase):
    """Minimal strategy that opts into hot-reload via the helper."""

    id = "MOCK"
    sleeve_pct = 0.20

    def __init__(self):
        super().__init__()
        self._config = _MockConfig()

    async def refresh_params(self, ctx):
        # Use the StrategyBase helper to read engine_state and apply.
        return await self._apply_tuned_overrides_if_changed(
            ctx, config=self._config
        )


@pytest.mark.asyncio
async def test_refresh_params_picks_up_overrides(monkeypatch):
    monkeypatch.setenv("TRA_TUNED_PARAMS_REFRESH_S", "0")  # disable TTL
    es = _FakeEngineState()
    audit = _FakeAudit()
    s = _MockStrategy()
    # Seed an override in engine_state
    es.store["strategy_MOCK_tuned_params"] = {
        "max_spread_bps": 6.5,
        "atr_stop_mult": 1.8,
    }

    applied = await s.refresh_params(_ctx(es, audit))

    assert sorted(applied) == ["atr_stop_mult", "max_spread_bps"]
    assert s._config.max_spread_bps == pytest.approx(6.5)
    assert s._config.atr_stop_mult == pytest.approx(1.8)
    # Untouched field unchanged
    assert s._config.min_score == pytest.approx(1.5)


@pytest.mark.asyncio
async def test_refresh_params_emits_audit_row(monkeypatch):
    monkeypatch.setenv("TRA_TUNED_PARAMS_REFRESH_S", "0")
    es = _FakeEngineState(
        initial={"strategy_MOCK_tuned_params": {"max_spread_bps": 7.0}}
    )
    audit = _FakeAudit()
    s = _MockStrategy()

    await s.refresh_params(_ctx(es, audit))

    audit_actions = [c["action"] for c in audit.calls]
    assert "STRATEGY_TUNED_PARAMS_APPLIED" in audit_actions
    payload = audit.calls[0]["payload"]
    assert payload["strategy_id"] == "MOCK"
    assert "max_spread_bps" in payload["applied"]


@pytest.mark.asyncio
async def test_refresh_params_idempotent_no_audit_when_unchanged(monkeypatch):
    monkeypatch.setenv("TRA_TUNED_PARAMS_REFRESH_S", "0")
    es = _FakeEngineState(
        initial={"strategy_MOCK_tuned_params": {"max_spread_bps": 7.0}}
    )
    audit = _FakeAudit()
    s = _MockStrategy()

    await s.refresh_params(_ctx(es, audit))
    audit.calls.clear()
    # Second call with same overrides → nothing changes
    applied = await s.refresh_params(_ctx(es, audit))
    assert applied == []
    assert audit.calls == []


@pytest.mark.asyncio
async def test_refresh_params_skips_prior_backup_keys(monkeypatch):
    monkeypatch.setenv("TRA_TUNED_PARAMS_REFRESH_S", "0")
    es = _FakeEngineState(
        initial={
            "strategy_MOCK_tuned_params": {
                "max_spread_bps": 7.0,
                "max_spread_bps_prior": 8.0,  # backup key — should be ignored
            }
        }
    )
    s = _MockStrategy()
    audit = _FakeAudit()
    applied = await s.refresh_params(_ctx(es, audit))
    # Only max_spread_bps applied; the _prior key skipped
    assert applied == ["max_spread_bps"]
    assert s._config.max_spread_bps == pytest.approx(7.0)


@pytest.mark.asyncio
async def test_refresh_params_ttl_avoids_repeated_engine_state_reads(monkeypatch):
    """With TTL > 0, second immediate call returns empty without
    re-reading engine_state."""
    monkeypatch.setenv("TRA_TUNED_PARAMS_REFRESH_S", "60")
    es = _FakeEngineState(
        initial={"strategy_MOCK_tuned_params": {"max_spread_bps": 7.0}}
    )
    s = _MockStrategy()
    audit = _FakeAudit()
    # First call applies.
    applied1 = await s.refresh_params(_ctx(es, audit))
    assert "max_spread_bps" in applied1
    # Mutate engine_state — should be ignored within TTL window.
    es.store["strategy_MOCK_tuned_params"] = {"max_spread_bps": 5.0}
    applied2 = await s.refresh_params(_ctx(es, audit))
    # TTL bypass — read short-circuits, returns empty.
    assert applied2 == []
    # Config still at the first-applied value, not the new mutation.
    assert s._config.max_spread_bps == pytest.approx(7.0)


@pytest.mark.asyncio
async def test_refresh_params_handles_missing_engine_state(monkeypatch):
    """When ctx.engine_state_repo is None, returns empty cleanly."""
    monkeypatch.setenv("TRA_TUNED_PARAMS_REFRESH_S", "0")
    s = _MockStrategy()
    from datetime import datetime, timezone
    ctx = PlatformCtx(
        tenant_id="default",
        now=datetime.now(timezone.utc),
        equity=50000.0,
        open_positions={},
        regime="BULL",
        market_data=None,
        anthropic=None,
        finnhub=None,
        engine_state_repo=None,  # explicitly missing
    )
    applied = await s.refresh_params(ctx)
    assert applied == []
