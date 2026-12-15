"""P.101 review 20 — a position the broker returns without a price or a P&L
(LOOPS19-2, SD3, and the skeptic's margin-gate correction).

Round 19 stopped one such row from failing the whole positions read (it is
kept with ``pl_known=False``, a 0.0 P&L placeholder, the cost basis as its
market value and the average entry as its price). Three consumers then read
the placeholders as facts:

- the P&L header dropped the own row from the open P&L and reported "no
  open positions" (a fabricated known $0);
- the own-positions view (session brief, stress test) priced it at its
  average entry and showed a P&L that was never measured;
- the LIVE margin gate summed the cost-basis stand-in and PASSED, where
  p50.1 refused (float(None) failed the read) — a real-money gate loosened
  from refuse to estimate.

Also SD3: a row with a known P&L but no price / market value mapped to the
cost basis and the average entry, contradicting its own P&L.

Each test fails on the pre-round-20 code unless labelled control.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.modules.market_data.models import Position
from tests.unit.test_p501_review19_loops import _client, _raw
from tests.unit.test_paper_live_ceilings import _executor, _plan


def _unpriced(symbol="XYZ", qty=10, avg=48.0) -> Position:
    """What _map_position returns for a row with no price, value or P&L."""
    return Position(
        symbol=symbol,
        qty=qty,
        avg_entry_price=avg,
        market_value=qty * avg,
        unrealized_pl=0.0,
        unrealized_plpc=0.0,
        current_price=avg,
        side="BUY",
        pl_known=False,
    )


def _priced(symbol="XYZ", qty=10, avg=48.0, px=50.0) -> Position:
    return Position(
        symbol=symbol,
        qty=qty,
        avg_entry_price=avg,
        market_value=qty * px,
        unrealized_pl=qty * (px - avg),
        unrealized_plpc=(px - avg) / avg,
        current_price=px,
        side="BUY",
    )


class _Repo:
    def __init__(self):
        self.d: dict = {}

    async def get(self, key):
        return self.d.get(key)

    async def set(self, key, value):
        self.d[key] = value


def _row(symbol="XYZ", qty=10, entry=48.0, side="BUY"):
    return SimpleNamespace(
        id=1, symbol=symbol, qty=qty, entry_price=entry, side=side,
        signal_tags=["strat:X"], entry_time=None, source="PAPER",
    )


def _trades(rows):
    t = MagicMock()
    t.list_open = AsyncMock(return_value=list(rows))
    t.realized_pnl_today = AsyncMock(return_value=-12.5)
    t.own_closed_summary_since = AsyncMock(
        return_value={"realized": -12.5, "n_closed": 1}
    )
    return t


def _alpaca(positions):
    a = MagicMock()
    a.venue = "paper"
    a.get_account = AsyncMock(
        return_value=SimpleNamespace(equity=100_000.0, last_equity=100_000.0)
    )
    a.list_positions = AsyncMock(return_value=list(positions))
    return a


def _settings():
    return SimpleNamespace(
        mode="PAPER", demo_starting_equity=50_000.0,
        account_equity_baseline_default=100_000.0,
    )


# ───────────────────────────── the P&L header ─────────────────────────────


@pytest.mark.asyncio
async def test_the_header_reports_an_unpriced_own_position_as_unreadable_not_zero():
    """Round 19: basis 'no_open_positions', own open P&L 0.0, not partial —
    a known $0 for a position whose P&L nobody measured. Now: the open P&L
    is unknown ('unavailable', partial), and 'today' is the closed trades
    only."""
    from app.modules.analytics.account_equity import account_snapshot

    snap = await account_snapshot(
        alpaca=_alpaca([_unpriced()]),
        engine_state_repo=_Repo(),
        settings=_settings(),
        trades_repo=_trades([_row()]),
        credential_origin="builtin",
    )
    assert snap.today_unrealized_basis == "unavailable"
    assert snap.own_unrealized_lifetime is None
    assert snap.own_total_partial is True
    assert snap.own_open_positions == 1
    assert snap.unrealized_open == 0.0
    assert snap.bot_today == -12.5


@pytest.mark.asyncio
async def test_control_a_foreign_unpriced_row_does_not_blind_the_header():
    """control — an unpriced position of ANOTHER install next to our own
    priced one: ours is still valued (strict raises only for own rows)."""
    from app.modules.analytics.account_equity import account_snapshot

    snap = await account_snapshot(
        alpaca=_alpaca([_unpriced("OTHER"), _priced("XYZ")]),
        engine_state_repo=_Repo(),
        settings=_settings(),
        trades_repo=_trades([_row("XYZ")]),
        credential_origin="builtin",
    )
    assert snap.today_unrealized_basis != "unavailable"
    assert snap.own_total_partial is False
    assert snap.own_unrealized_lifetime == pytest.approx(20.0)


# ─────────────────────────── the own-positions view ───────────────────────────


@pytest.mark.asyncio
async def test_own_positions_lists_an_unpriced_broker_position_without_a_price():
    """Round 19: price 50 (the average entry placeholder) and a P&L of
    +20 that was never measured. Now: listed without a price."""
    from app.modules.analytics.own_positions import own_positions_view

    trades = MagicMock()
    trades.list_open = AsyncMock(return_value=[_row(entry=48.0)])
    broker = _alpaca([_unpriced(avg=50.0)])
    view = await own_positions_view(trades_repo=trades, broker=broker, mode="PAPER")
    (p,) = view.positions
    assert p.price is None
    assert p.market_value is None
    assert p.unrealized_pl is None
    assert p.broker_qty == 10.0


# ───────────────────────────── the LIVE margin gate ─────────────────────────────


@pytest.mark.asyncio
async def test_the_live_margin_gate_refuses_an_unpriced_position():
    """Round 19: the cost-basis stand-in was summed and the gate passed.
    p50.1 refused (float(None) failed the read). Now it refuses again, and
    says which symbol."""
    ex = _executor(positions=[_unpriced()])
    failed = await ex._live_ceilings_block(_plan())
    assert failed is not None
    assert failed[0].startswith("positions_read_failed")
    assert "XYZ" in failed[0]


@pytest.mark.asyncio
async def test_the_live_margin_gate_refuses_a_row_with_a_pl_but_no_price():
    """The skeptic's case: a P&L but no price and no market value maps to
    pl_known True. Round 19 valued it at the cost basis and passed; the
    value derived from the P&L is still not a price. Now: refused."""
    [pos] = await _client(
        [_raw("XYZ", qty="10", avg="100", market_value=None, current_price=None,
              unrealized_pl="-200", unrealized_plpc=None)]
    ).list_positions()
    ex = _executor(positions=[pos])
    failed = await ex._live_ceilings_block(_plan())
    assert failed is not None and "XYZ" in failed[0]


@pytest.mark.asyncio
async def test_control_a_priced_position_passes_the_margin_gate():
    """control — the same holding with a broker price does not refuse."""
    [pos] = await _client(
        [_raw("XYZ", qty="10", avg="100", market_value=None, current_price="80",
              unrealized_pl="-200", unrealized_plpc=None)]
    ).list_positions()
    ex = _executor(positions=[pos])
    assert await ex._live_ceilings_block(_plan()) is None


# ───────────────────────────── the mapping (SD3) ─────────────────────────────


@pytest.mark.asyncio
async def test_a_known_pl_gives_the_market_value_and_the_price():
    """Round 19: market value 1000 (the cost) and price 100 (the average
    entry) for a long whose P&L is -200; now 800 and 80. A short at +50:
    -950 and 95 (was -1000 and 100). Neither is marked as priced."""
    long_, short = await _client(
        [
            _raw("AAPL", qty="10", avg="100", market_value=None, current_price=None,
                 unrealized_pl="-200", unrealized_plpc=None),
            _raw("TSLA", qty="-10", avg="100", market_value=None, current_price=None,
                 unrealized_pl="50", unrealized_plpc=None),
        ]
    ).list_positions()
    assert (long_.market_value, long_.current_price) == (800.0, 80.0)
    assert long_.unrealized_plpc == pytest.approx(-0.2)
    assert long_.pl_known is True and long_.price_known is False
    assert (short.market_value, short.current_price) == (-950.0, 95.0)
    assert short.side == "SELL"
    assert short.unrealized_plpc == pytest.approx(0.05)


@pytest.mark.asyncio
async def test_control_a_fully_priced_row_is_price_known():
    """control (new field) — a complete broker row is priced."""
    [p] = await _client([_raw()]).list_positions()
    assert p.price_known is True and p.pl_known is True
    assert (p.market_value, p.current_price) == (1100.0, 110.0)
