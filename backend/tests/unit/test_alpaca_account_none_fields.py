"""P.77.0 — None-tolerant account-field coercion in AlpacaClient.get_account.

July 2026: Alpaca's paper API started returning None for
`daytrading_buying_power` + `pattern_day_trader` on the shared built-in
paper account. The old naive `float(raw.x)` raised TypeError on EVERY
get_account() call, which pinned the orchestrator's equity cache at 0.0
and silently stalled all sizing (one trade in four days). These tests pin
the coercion policy: conservative fallbacks for individual null fields, a
single typed BrokerAccountUnusable when the money fields are ALL None.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.modules.market_data.alpaca_client import (
    AlpacaClient,
    BrokerAccountUnusable,
    _first_float,
)


def _raw_account(**overrides):
    """A raw alpaca-py TradeAccount lookalike (attribute access only)."""
    base = dict(
        equity="92069.43",
        cash="92069.43",
        buying_power="368277.72",
        portfolio_value="92069.43",
        daytrading_buying_power=None,   # the July-2026 real-world shape
        last_equity="92069.43",
        pattern_day_trader=None,        # ditto
        trading_blocked=False,
        transfers_blocked=False,
        account_blocked=False,
        status="ACTIVE",
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def _client_with(raw) -> AlpacaClient:
    """AlpacaClient whose trading client returns `raw` without a network."""
    c = AlpacaClient.__new__(AlpacaClient)  # skip __init__ (no SDK/net)
    c._trading_client = SimpleNamespace(get_account=lambda: raw)
    c._circuit_open_until = 0.0
    c._failures = 0

    async def _fake_read(fn, *, label=""):
        return fn()

    c._read_to_thread = _fake_read  # type: ignore[method-assign]
    c._check_circuit = lambda: None  # type: ignore[method-assign]
    return c


# ── _first_float unit behavior ─────────────────────────────────────────


def test_first_float_picks_first_coercible():
    assert _first_float(None, "5.5", "9") == 5.5
    assert _first_float("92069.43") == 92069.43
    assert _first_float("garbage", None, 3) == 3.0


def test_first_float_all_none_or_bad_is_none():
    assert _first_float(None, None) is None
    assert _first_float("nope", object()) is None
    assert _first_float() is None


def test_first_float_zero_is_a_valid_value():
    # 0.0 must NOT be treated as missing (falsy-trap regression guard).
    assert _first_float("0", "100") == 0.0


# ── get_account coercion ───────────────────────────────────────────────


@pytest.mark.asyncio
async def test_july_2026_shape_no_longer_raises():
    """The exact real-world shape that stalled trading: dtbp + PDT null."""
    acct = await _client_with(_raw_account()).get_account()
    assert acct.equity == 92069.43
    # dtbp falls back to buying_power (conservative — no 4× DT leverage).
    assert acct.daytrading_buying_power == 368277.72
    assert acct.pattern_day_trader is False


@pytest.mark.asyncio
async def test_equity_falls_back_portfolio_value_then_cash():
    acct = await _client_with(
        _raw_account(equity=None, portfolio_value="50000")
    ).get_account()
    assert acct.equity == 50000.0

    acct = await _client_with(
        _raw_account(equity=None, portfolio_value=None, cash="123.45")
    ).get_account()
    assert acct.equity == 123.45
    # portfolio_value falls back to the resolved equity.
    assert acct.portfolio_value == 123.45


@pytest.mark.asyncio
async def test_all_money_fields_none_raises_typed_error():
    raw = _raw_account(
        equity=None,
        portfolio_value=None,
        cash=None,
        buying_power=None,
        last_equity=None,
    )
    with pytest.raises(BrokerAccountUnusable) as ei:
        await _client_with(raw).get_account()
    # The error names the condition (one clear error, not a TypeError flood).
    assert "None" in str(ei.value)


@pytest.mark.asyncio
async def test_secondary_field_fallbacks_are_conservative():
    raw = _raw_account(
        cash=None,             # → 0.0 (assume no free cash)
        buying_power=None,     # → equity (1×, no margin)
        last_equity=None,      # → equity
    )
    acct = await _client_with(raw).get_account()
    assert acct.cash == 0.0
    assert acct.buying_power == acct.equity
    assert acct.last_equity == acct.equity
    # dtbp cascades through the resolved buying_power.
    assert acct.daytrading_buying_power == acct.equity


@pytest.mark.asyncio
async def test_fully_populated_account_is_unchanged():
    raw = _raw_account(
        daytrading_buying_power="368277.72", pattern_day_trader=True
    )
    acct = await _client_with(raw).get_account()
    assert acct.equity == 92069.43
    assert acct.cash == 92069.43
    assert acct.buying_power == 368277.72
    assert acct.daytrading_buying_power == 368277.72
    assert acct.pattern_day_trader is True
    assert acct.trading_blocked is False
