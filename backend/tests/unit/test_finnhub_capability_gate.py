"""P.77.B4 — EARNINGS_SHORT_VOL blocked-visible instead of silent dead weight.

Lifespan ALWAYS constructs a FinnhubClient (keyless → ``enabled=False``,
every fetch returns None), so the old object-presence capability check
(``ctx.finnhub is not None``) let EARNINGS_SHORT_VOL register keyless and
sit as a strategy that never trades with no explanation. The capability now
gates on presence AND ``enabled`` (mirroring the ``anthropic`` pattern), so
keyless registration lands in ``report.skipped`` with the plain
"needs Finnhub key — add in Settings" reason — the operator's explicit
choice: blocked-VISIBLE, never hidden. Doubles without an ``enabled``
attribute default to True (presence alone), preserving prior behavior for
every existing test harness.
"""
from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.modules.strategies.base import PlatformCtx


def _ctx(finnhub) -> PlatformCtx:
    return PlatformCtx(
        tenant_id="default",
        now=datetime.now(UTC),
        equity=0.0,
        open_positions={},
        regime=None,
        market_data=None,
        anthropic=None,
        finnhub=finnhub,
        edgar=None,
        event_router=None,
        db=None,
        audit_logger=None,
        engine_state_repo=None,
    )


@pytest.mark.asyncio
async def test_keyless_finnhub_client_fails_the_capability_gate():
    """THE regression target: the real keyless client (lifespan's default)
    must NOT satisfy `requires=["finnhub"]` anymore."""
    from app.modules.market_data.finnhub_client import FinnhubClient

    client = FinnhubClient(api_key=None)
    try:
        assert client.enabled is False
        assert _ctx(client).has("finnhub") is False
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_keyed_finnhub_client_passes_the_capability_gate():
    from app.modules.market_data.finnhub_client import FinnhubClient

    client = FinnhubClient(api_key="test-key")
    try:
        assert _ctx(client).has("finnhub") is True
    finally:
        await client.aclose()


def test_double_without_enabled_defaults_to_presence():
    """Back-compat: test doubles / repos without an `enabled` attribute keep
    the old presence-only semantics (never silently break a harness)."""
    assert _ctx(SimpleNamespace()).has("finnhub") is True
    assert _ctx(None).has("finnhub") is False


def test_earnings_short_vol_declares_finnhub_and_reason_is_plain():
    """EARNINGS_SHORT_VOL's `requires` includes finnhub, and the skip reason
    the registry surfaces for it is the plain-English key hint (this is what
    /api/strategies renders as the blocked chip)."""
    from app.modules.strategies.earnings_short_vol import (
        EarningsShortVolStrategy,
    )
    from app.modules.strategies.registry import blocked_reason_for

    assert "finnhub" in EarningsShortVolStrategy().requires
    assert blocked_reason_for(["finnhub"]) == (
        "needs Finnhub key — add in Settings"
    )


def test_registry_skips_earnings_short_vol_when_finnhub_missing():
    """End-to-end at the registry level: a capability gate reporting the
    missing finnhub cap lands EARNINGS_SHORT_VOL in report.skipped (never in
    slots → never reaches the start-unlocked seed, which takes slot ids)."""
    from app.modules.strategies.registry import register_all_strategies

    class _Orch:
        def __init__(self):
            self.slots = {}
            self.disabled = {}

        def register(self, strategy):
            if "finnhub" in (strategy.requires or []):
                return ["finnhub"]
            self.slots[strategy.id] = SimpleNamespace(
                strategy=strategy, enabled=True
            )

        def disable(self, strategy_id, *, reason=""):
            self.disabled[strategy_id] = reason
            if strategy_id in self.slots:
                self.slots[strategy_id].enabled = False

    orch = _Orch()
    report = register_all_strategies(
        orch, settings=SimpleNamespace(
            mode="PAPER", risk_per_trade_pct=0.5,
            tick_period_seconds=5.0, smart_sizer_enabled=False,
        )
    )
    assert "EARNINGS_SHORT_VOL" not in report.registered
    assert "EARNINGS_SHORT_VOL" not in orch.slots  # never seeded/unlocked
    assert report.skipped["EARNINGS_SHORT_VOL"] == (
        "needs Finnhub key — add in Settings"
    )
