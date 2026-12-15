"""EarningsShortVolStrategy unit tests (P.D.2)."""
from __future__ import annotations
from datetime import datetime, time as dtime, timezone
from unittest.mock import AsyncMock, MagicMock
from zoneinfo import ZoneInfo

import pytest

from app.modules.market_data.demo_broker import DemoBroker
from app.modules.strategies.base import PlatformCtx
from app.modules.strategies.earnings_short_vol import (
    EarningsShortVolConfig,
    EarningsShortVolStrategy,
)


ET = ZoneInfo("America/New_York")


def _ctx(
    *,
    broker=None,
    finnhub=None,
    now: datetime | None = None,
    equity: float = 100_000.0,
) -> PlatformCtx:
    md = MagicMock()
    md.alpaca = broker
    return PlatformCtx(
        tenant_id="default",
        now=now or datetime(2026, 4, 28, 14, 0, tzinfo=timezone.utc),
        equity=equity,
        open_positions={},
        regime="BULL",
        market_data=md,
        anthropic=None,
        finnhub=finnhub,
    )


async def _collect(it):
    out = []
    async for x in it:
        out.append(x)
    return out


# ─────────────────────────── capability gating ───────────────────────────


@pytest.mark.asyncio
async def test_skips_when_finnhub_missing():
    s = EarningsShortVolStrategy()
    proposals = await _collect(s.emit_proposals(_ctx(finnhub=None)))
    assert proposals == []


@pytest.mark.asyncio
async def test_skips_when_options_chain_unavailable():
    s = EarningsShortVolStrategy()
    finnhub = MagicMock()
    finnhub.earnings_calendar = AsyncMock(return_value=[])
    no_options_broker = MagicMock(supports_options=False)
    proposals = await _collect(
        s.emit_proposals(_ctx(broker=no_options_broker, finnhub=finnhub))
    )
    assert proposals == []


# ─────────────────────────── earnings calendar parsing ───────────────────────────


@pytest.mark.asyncio
async def test_parses_bmo_earnings_into_9am_et():
    s = EarningsShortVolStrategy()
    raw = {"symbol": "AAPL", "date": "2026-04-30", "hour": "bmo"}
    parsed = s._parse_event_dt(raw)
    assert parsed is not None
    et_time = parsed.astimezone(ET).time()
    assert et_time == dtime(9, 0)


@pytest.mark.asyncio
async def test_parses_amc_earnings_into_4pm_et():
    s = EarningsShortVolStrategy()
    raw = {"symbol": "AAPL", "date": "2026-04-30", "hour": "amc"}
    parsed = s._parse_event_dt(raw)
    assert parsed is not None
    assert parsed.astimezone(ET).time() == dtime(16, 0)


@pytest.mark.asyncio
async def test_parses_unknown_hour_to_midday():
    s = EarningsShortVolStrategy()
    raw = {"symbol": "AAPL", "date": "2026-04-30", "hour": ""}
    parsed = s._parse_event_dt(raw)
    assert parsed.astimezone(ET).time() == dtime(12, 0)


# ─────────────────────────── window filter ───────────────────────────


@pytest.mark.asyncio
async def test_filters_to_pre_earnings_window():
    """The strategy keeps events 4–24h ahead. Events earlier than 4h
    or later than 24h are filtered out."""
    s = EarningsShortVolStrategy()
    finnhub = MagicMock()
    # Reference: now = 2026-04-30 14:00 UTC
    # AMC = 16:00 ET = 20:00 UTC same day (Apr 30) →  6h away (ON_TIME)
    # Apr 29 AMC = Apr 29 20:00 UTC                  → -18h (past — filtered)
    # May  2 AMC = May  2 20:00 UTC                  → 78h (TOO_FAR)
    now = datetime(2026, 4, 30, 14, 0, tzinfo=timezone.utc)
    finnhub.earnings_calendar = AsyncMock(
        return_value=[
            {"symbol": "PAST", "date": "2026-04-29", "hour": "amc"},
            {"symbol": "ON_TIME", "date": "2026-04-30", "hour": "amc"},
            {"symbol": "TOO_FAR", "date": "2026-05-02", "hour": "amc"},
        ]
    )
    events = await s._upcoming_earnings(_ctx(finnhub=finnhub, now=now))
    syms = [e.get("symbol") for e in events]
    assert "ON_TIME" in syms
    assert "PAST" not in syms
    assert "TOO_FAR" not in syms


# ─────────────────────────── full happy path ───────────────────────────


@pytest.mark.asyncio
async def test_full_pipeline_produces_credit_spread_proposal(tmp_path):
    """End-to-end: earnings calendar → demo chain → spread legs → proposal."""
    db = DemoBroker(cache_root=tmp_path, starting_equity=100_000)
    db._last_price["AAPL"] = 200.0

    finnhub = MagicMock()
    finnhub.earnings_calendar = AsyncMock(
        return_value=[{"symbol": "AAPL", "date": "2026-04-30", "hour": "amc"}]
    )

    # P.28.A.2 — relax the new placeholder gates for the synthetic
    # DemoBroker chain (which produces credit/width ~0.146 + raw IV
    # below the production 60% rank floor).
    s = EarningsShortVolStrategy(
        config=EarningsShortVolConfig(
            credit_to_width_ratio_min=0.10,
            iv_rank_floor=0.0,
        )
    )
    # AMC on 2026-04-30 = 20:00 UTC; "now" 14:00 UTC same day → 6h ahead
    # (within the 4-24h window).
    ctx = _ctx(
        broker=db,
        finnhub=finnhub,
        now=datetime(2026, 4, 30, 14, 0, tzinfo=timezone.utc),
        equity=100_000,
    )

    proposals = await _collect(s.emit_proposals(ctx))
    assert len(proposals) == 1
    p = proposals[0]
    assert p.symbol == "AAPL"
    assert p.side == "SELL"
    assert p.extra["options"] is True
    assert p.extra["spread_kind"] == "call_credit"
    assert len(p.extra["legs"]) == 2
    assert p.extra["legs"][0]["side"] == "SELL"
    assert p.extra["legs"][1]["side"] == "BUY"
    assert p.extra["close_by_et"] == "14:00"


@pytest.mark.asyncio
async def test_dedupes_repeated_earnings_events(tmp_path):
    """Same event on consecutive ticks → only one proposal."""
    db = DemoBroker(cache_root=tmp_path, starting_equity=100_000)
    db._last_price["AAPL"] = 200.0

    finnhub = MagicMock()
    finnhub.earnings_calendar = AsyncMock(
        return_value=[{"symbol": "AAPL", "date": "2026-04-30", "hour": "amc"}]
    )

    s = EarningsShortVolStrategy(
        config=EarningsShortVolConfig(
            credit_to_width_ratio_min=0.10,
            iv_rank_floor=0.0,
        )
    )
    ctx = _ctx(
        broker=db,
        finnhub=finnhub,
        now=datetime(2026, 4, 30, 14, 0, tzinfo=timezone.utc),
        equity=100_000,
    )
    first = await _collect(s.emit_proposals(ctx))
    second = await _collect(s.emit_proposals(ctx))
    assert len(first) == 1
    assert second == []


# ─────────────────────────── HITL flag ───────────────────────────


def test_strategy_declares_requires_hitl():
    s = EarningsShortVolStrategy()
    assert s.requires_hitl is True
    assert s.hitl_window_seconds > 0


# ─────────────────────────── thin chain → no proposal ───────────────────────────


@pytest.mark.asyncio
async def test_no_proposal_when_chain_too_sparse(tmp_path):
    """Override list_option_contracts to return < 4 calls → strategy
    refuses to build a spread."""
    db = DemoBroker(cache_root=tmp_path, starting_equity=100_000)
    db._last_price["AAPL"] = 200.0
    db.list_option_contracts = AsyncMock(return_value=[])  # type: ignore[assignment]
    db.get_option_chain_snapshot = AsyncMock(return_value={})  # type: ignore[assignment]

    finnhub = MagicMock()
    finnhub.earnings_calendar = AsyncMock(
        return_value=[{"symbol": "AAPL", "date": "2026-04-30", "hour": "amc"}]
    )

    s = EarningsShortVolStrategy()
    ctx = _ctx(
        broker=db,
        finnhub=finnhub,
        now=datetime(2026, 4, 30, 14, 0, tzinfo=timezone.utc),
        equity=100_000,
    )
    assert await _collect(s.emit_proposals(ctx)) == []


# ─────────────────────────── health ───────────────────────────


def test_health_includes_fired_count():
    s = EarningsShortVolStrategy()
    h = s.health()
    assert "fired_count" in h
    assert h["requires_hitl"] is True
