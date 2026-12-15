"""Option dataclasses + DemoBroker options surface (T1.E)."""
from __future__ import annotations
from datetime import datetime, timezone

import pytest

from app.modules.market_data.demo_broker import DemoBroker
from app.modules.market_data.models import (
    OptionContract,
    OptionLeg,
    OptionQuote,
    OptionSpreadRequest,
    occ_symbol_for,
)


# ─────────────────────────── OCC symbol formatter ───────────────────────────


def test_occ_symbol_format_call():
    s = occ_symbol_for("AAPL", datetime(2026, 6, 19), 200.0, "call")
    # Root padded to 6, YYMMDD, C, strike × 1000 zero-padded to 8.
    assert s == "AAPL  260619C00200000"


def test_occ_symbol_format_put_with_fractional_strike():
    s = occ_symbol_for("SPY", datetime(2026, 12, 18), 442.5, "put")
    assert s == "SPY   261218P00442500"


def test_occ_symbol_uppercases_underlying():
    s = occ_symbol_for("aapl", datetime(2026, 6, 19), 200.0, "call")
    assert s.startswith("AAPL")


# ─────────────────────────── OptionQuote.mid ───────────────────────────


def _quote(bid: float, ask: float, last: float | None = None) -> OptionQuote:
    contract = OptionContract(
        occ_symbol="AAPL  260619C00200000",
        underlying="AAPL",
        expiration=datetime(2026, 6, 19, tzinfo=timezone.utc),
        strike=200.0,
        right="call",
    )
    return OptionQuote(contract=contract, bid=bid, ask=ask, last=last)


def test_mid_average_when_both_sides_present():
    assert _quote(2.00, 2.20).mid == pytest.approx(2.10)


def test_mid_falls_back_to_last_when_both_sides_missing():
    assert _quote(0.0, 0.0, last=1.95).mid == 1.95


def test_mid_uses_ask_when_bid_missing():
    assert _quote(0.0, 1.85).mid == 1.85


# ─────────────────────────── OptionSpreadRequest ───────────────────────────


def test_spread_n_legs_and_n_contracts_min():
    legs = [
        OptionLeg(
            contract=OptionContract(
                occ_symbol="AAPL  260619C00200000",
                underlying="AAPL",
                expiration=datetime(2026, 6, 19, tzinfo=timezone.utc),
                strike=200.0,
                right="call",
            ),
            side="SELL",
            qty=2,
        ),
        OptionLeg(
            contract=OptionContract(
                occ_symbol="AAPL  260619C00210000",
                underlying="AAPL",
                expiration=datetime(2026, 6, 19, tzinfo=timezone.utc),
                strike=210.0,
                right="call",
            ),
            side="BUY",
            qty=2,
        ),
    ]
    req = OptionSpreadRequest(legs=legs, net_credit=1.40, underlying="AAPL")
    assert req.n_legs == 2
    assert req.n_contracts == 2


# ─────────────────────────── DemoBroker options surface ───────────────────────────


@pytest.mark.asyncio
async def test_demo_broker_supports_options():
    db = DemoBroker(starting_equity=50_000)
    assert db.supports_options is True


@pytest.mark.asyncio
async def test_demo_broker_chain_centered_on_last_price(tmp_path):
    db = DemoBroker(cache_root=tmp_path, starting_equity=50_000)
    db._last_price["AAPL"] = 200.0
    contracts = await db.list_option_contracts("AAPL")
    strikes = sorted({c.strike for c in contracts})
    # Synthetic chain spans ±10% in $1 increments → strikes around 180–220.
    assert min(strikes) >= 180.0
    assert max(strikes) <= 221.0
    # Both rights present.
    assert {c.right for c in contracts} == {"call", "put"}


@pytest.mark.asyncio
async def test_demo_broker_chain_filters_by_strike(tmp_path):
    db = DemoBroker(cache_root=tmp_path, starting_equity=50_000)
    db._last_price["AAPL"] = 200.0
    contracts = await db.list_option_contracts(
        "AAPL", strike_min=195.0, strike_max=205.0
    )
    for c in contracts:
        assert 195.0 <= c.strike <= 205.0


@pytest.mark.asyncio
async def test_demo_broker_chain_filters_by_contract_type(tmp_path):
    db = DemoBroker(cache_root=tmp_path, starting_equity=50_000)
    db._last_price["AAPL"] = 200.0
    calls = await db.list_option_contracts("AAPL", contract_type="call")
    assert all(c.right == "call" for c in calls)


@pytest.mark.asyncio
async def test_demo_broker_snapshot_returns_quotes(tmp_path):
    db = DemoBroker(cache_root=tmp_path, starting_equity=50_000)
    db._last_price["AAPL"] = 200.0
    snap = await db.get_option_chain_snapshot("AAPL")
    assert snap, "expected non-empty snapshot"
    sample = next(iter(snap.values()))
    assert sample.bid > 0
    assert sample.ask >= sample.bid
    assert sample.iv is not None and 0.20 <= sample.iv <= 0.50
    assert sample.delta is not None


@pytest.mark.asyncio
async def test_demo_broker_snapshot_intrinsic_call_itm(tmp_path):
    """A 180-strike call when spot is 200 must have intrinsic >= 20."""
    db = DemoBroker(cache_root=tmp_path, starting_equity=50_000)
    db._last_price["AAPL"] = 200.0
    snap = await db.get_option_chain_snapshot("AAPL")
    itm_calls = [
        q for q in snap.values()
        if q.contract.right == "call" and q.contract.strike == 180.0
    ]
    assert itm_calls, "expected an ITM call near strike 180"
    q = itm_calls[0]
    assert q.last is not None and q.last >= 20.0


@pytest.mark.asyncio
async def test_demo_broker_submit_spread_returns_filled_legs(tmp_path):
    db = DemoBroker(cache_root=tmp_path, starting_equity=50_000)
    db._last_price["AAPL"] = 200.0
    legs = [
        OptionLeg(
            contract=OptionContract(
                occ_symbol="AAPL  260619C00200000",
                underlying="AAPL",
                expiration=datetime(2026, 6, 19, tzinfo=timezone.utc),
                strike=200.0,
                right="call",
            ),
            side="SELL",
            qty=2,
        ),
        OptionLeg(
            contract=OptionContract(
                occ_symbol="AAPL  260619C00210000",
                underlying="AAPL",
                expiration=datetime(2026, 6, 19, tzinfo=timezone.utc),
                strike=210.0,
                right="call",
            ),
            side="BUY",
            qty=2,
        ),
    ]
    req = OptionSpreadRequest(legs=legs, net_credit=1.40, underlying="AAPL")
    order = await db.submit_option_spread(req)
    assert order.status == "filled"
    assert len(order.legs) == 2
    assert order.qty == 2
    assert order.side == "SELL"  # net credit > 0


@pytest.mark.asyncio
async def test_demo_broker_submit_spread_rejects_empty():
    db = DemoBroker(starting_equity=50_000)
    with pytest.raises(ValueError):
        await db.submit_option_spread(
            OptionSpreadRequest(legs=[], net_credit=0.0, underlying="AAPL")
        )


# ─────────────────────────── PlatformCtx capability check ───────────────────────────


def test_platform_ctx_has_options_chain_when_demo_broker_wired():
    from app.modules.strategies.base import PlatformCtx

    md = type("FakeMD", (), {"alpaca": DemoBroker(starting_equity=50_000)})()
    ctx = PlatformCtx(
        tenant_id="default",
        now=datetime.now(timezone.utc),
        equity=0.0,
        open_positions={},
        regime=None,
        market_data=md,
        anthropic=None,
        finnhub=None,
    )
    assert ctx.has("options_chain") is True


def test_platform_ctx_has_options_chain_false_when_no_market_data():
    from app.modules.strategies.base import PlatformCtx

    ctx = PlatformCtx(
        tenant_id="default",
        now=datetime.now(timezone.utc),
        equity=0.0,
        open_positions={},
        regime=None,
        market_data=None,
        anthropic=None,
        finnhub=None,
    )
    assert ctx.has("options_chain") is False
