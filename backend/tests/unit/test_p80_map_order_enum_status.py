"""P.80.A — regression pins for the `_map_order` enum-status bug.

alpaca-py returns `OrderStatus` ENUM members on order objects, and
`str(OrderStatus.FILLED)` is `"OrderStatus.FILLED"` (Enum.__str__ includes
the class name), so the old `str(...).lower()` mapping produced
`"orderstatus.filled"` — which NEVER matched the `"filled"` / `"canceled"`
checks downstream. That silently disabled:

- the Reconciler's Direction-1 foreign-order ingestion (its
  `o.status not in {"filled", "closed"}` gate skipped EVERY order →
  `inserted:0` on every tick for the app's whole life), and
- the P.57.F terminal-no-fill guard (`{"canceled","rejected","expired"}`
  could never match), which forced genuinely-filled trades into the P.71
  PENDING_FILL branch that erased their P&L as NEVER_FILLED.

These tests pin `_status_str` / `_map_order` against the REAL alpaca-py
enums so the bug class (P.54's QueryOrderStatus was the same) cannot
recur silently.
"""
from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.modules.market_data.alpaca_client import AlpacaClient

try:  # the real SDK ships in the app venv; guard for stripped test envs
    from alpaca.trading.enums import OrderStatus

    _HAVE_ALPACA = True
except ImportError:  # pragma: no cover
    _HAVE_ALPACA = False


def _raw_order(status, **over):
    base = {
        "id": "ord-1",
        "client_order_id": "bot-abc",
        "symbol": "AAPL",
        "side": "buy",
        "qty": 10,
        "status": status,
        "submitted_at": datetime.now(UTC),
        "filled_at": datetime.now(UTC),
        "filled_avg_price": "123.45",
        "legs": None,
    }
    base.update(over)
    return SimpleNamespace(**base)


# ────────────────────── _status_str unit pins ──────────────────────


@pytest.mark.skipif(not _HAVE_ALPACA, reason="alpaca-py not installed")
def test_real_enum_str_is_not_the_wire_value() -> None:
    """The premise: plain str() on the SDK enum is NOT the wire value."""
    assert str(OrderStatus.FILLED) == "OrderStatus.FILLED"
    assert str(OrderStatus.FILLED).lower() != "filled"


@pytest.mark.skipif(not _HAVE_ALPACA, reason="alpaca-py not installed")
@pytest.mark.parametrize(
    ("member", "expected"),
    [
        ("FILLED", "filled"),
        ("CANCELED", "canceled"),
        ("REJECTED", "rejected"),
        ("EXPIRED", "expired"),
        ("NEW", "new"),
        ("PARTIALLY_FILLED", "partially_filled"),
    ],
)
def test_status_str_maps_real_enums_to_wire_values(member, expected) -> None:
    assert AlpacaClient._status_str(getattr(OrderStatus, member)) == expected


def test_status_str_passes_plain_strings_through() -> None:
    assert AlpacaClient._status_str("filled") == "filled"
    assert AlpacaClient._status_str("Canceled") == "canceled"


def test_status_str_none_and_empty_fall_back_to_default() -> None:
    assert AlpacaClient._status_str(None) == "unknown"
    assert AlpacaClient._status_str("") == "unknown"
    assert AlpacaClient._status_str(None, "new") == "new"


# ────────────────────── _map_order integration pins ──────────────────────


@pytest.mark.skipif(not _HAVE_ALPACA, reason="alpaca-py not installed")
def test_map_order_filled_enum_matches_direction1_gate() -> None:
    """The exact Direction-1 gate: `o.status not in {"filled", "closed"}`."""
    ref = AlpacaClient._map_order(_raw_order(OrderStatus.FILLED))
    assert ref.status == "filled"
    assert ref.status in {"filled", "closed"}  # Direction-1 would ingest


@pytest.mark.skipif(not _HAVE_ALPACA, reason="alpaca-py not installed")
def test_map_order_terminal_enum_matches_p57f_guard() -> None:
    """The P.57.F guard set must match a genuinely-canceled order."""
    ref = AlpacaClient._map_order(_raw_order(OrderStatus.CANCELED))
    assert ref.status in {"canceled", "cancelled", "rejected", "expired"}


@pytest.mark.skipif(not _HAVE_ALPACA, reason="alpaca-py not installed")
def test_map_order_nested_leg_status_also_normalized() -> None:
    leg = _raw_order(OrderStatus.FILLED, id="leg-1")
    parent = _raw_order(OrderStatus.FILLED, legs=[leg])
    ref = AlpacaClient._map_order(parent)
    assert ref.legs and ref.legs[0].status == "filled"
