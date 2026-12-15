"""P.55 — `parse_occ_symbol` (inverse of `occ_symbol_for`).

`AlpacaClient.get_option_chain_snapshot` used to stub every contract
as `strike=0.0, right="call"` — the EARNINGS_SHORT_VOL leg-picker
(which sorts/filters by strike + right) could never find a viable
spread on the real broker. The OCC symbol itself encodes everything:
`ROOT YYMMDD [C|P] strike×1000(8)`. The parser must accept both the
canonical padded-root form ("AAPL  260619C00200000") and the compact
form Alpaca actually returns ("AAPL260619C00200000").
"""
from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.modules.market_data.models import occ_symbol_for, parse_occ_symbol


@pytest.mark.parametrize(
    ("underlying", "exp", "strike", "right"),
    [
        ("AAPL", datetime(2026, 6, 19, tzinfo=UTC), 200.0, "call"),
        ("GOOGL", datetime(2026, 12, 18, tzinfo=UTC), 177.5, "put"),
        ("F", datetime(2027, 1, 15, tzinfo=UTC), 12.0, "call"),
        ("SPXW", datetime(2026, 6, 30, tzinfo=UTC), 5450.0, "put"),
        # Fractional strike (×1000 keeps 3 decimals).
        ("NVAX", datetime(2026, 7, 17, tzinfo=UTC), 7.125, "call"),
    ],
)
def test_round_trip_with_occ_symbol_for(underlying, exp, strike, right):
    sym = occ_symbol_for(underlying, exp, strike, right)
    p_under, p_exp, p_right, p_strike = parse_occ_symbol(sym)
    assert p_under == underlying
    assert p_exp.date() == exp.date()
    assert p_right == right
    assert p_strike == pytest.approx(strike)


def test_parses_compact_unpadded_form():
    # Alpaca's chain dict keys carry NO root padding.
    under, exp, right, strike = parse_occ_symbol("AAPL260619C00200000")
    assert under == "AAPL"
    assert exp.date() == datetime(2026, 6, 19, tzinfo=UTC).date()
    assert right == "call"
    assert strike == pytest.approx(200.0)


def test_parses_put_and_decimal_strike():
    under, exp, right, strike = parse_occ_symbol("TSLA  261218P00177500")
    assert under == "TSLA"
    assert right == "put"
    assert strike == pytest.approx(177.5)


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "AAPL",
        "AAPL260619X00200000",  # bad right char
        "AAPL2606C00200000",    # short date
        "AAPL260619C002000",    # short strike
        "260619C00200000",      # no root
    ],
)
def test_malformed_symbols_raise(bad):
    with pytest.raises(ValueError):
        parse_occ_symbol(bad)
