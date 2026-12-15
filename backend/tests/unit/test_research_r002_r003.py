"""P.95 — correctness of the R-002 / R-003 research instruments.

Both candidates produced a recorded NO_EDGE verdict on a single
pre-registered run. A recorded verdict is only worth the instrument that
produced it, so the ranking / z-score / selection math each one depends
on is pinned here. These tests validate the MEASURING DEVICE; they do not
re-run, re-parameterise or re-open the verdicts.
"""
from __future__ import annotations

import math
import statistics
from datetime import UTC, datetime

import pytest

from app.modules.strategies.quality_largecap_tilt import (
    downside_deviation,
    rank_by_stability,
    select_buys,
    tercile_size,
)
from app.modules.strategies.sector_pair_relvalue import (
    aligned_weekly_closes,
    implied_zero_target,
    laggard_leg,
    log_ratio_series,
    zscore,
)


# ═════════════════════ R-002 — quality large-cap tilt ═════════════════════


def test_downside_deviation_needs_a_full_lookback():
    """A short name is EXCLUDED from the rank, never ranked on a stub
    window (spec reading R1)."""
    assert downside_deviation([100.0, 101.0, 102.0], lookback=252) is None


def test_downside_deviation_counts_only_negative_returns():
    """RMS of the NEGATIVE returns, with ALL observations in the
    denominator (the standard definition, spec reading R1)."""
    closes = [100.0, 110.0, 99.0, 108.9]  # +10%, -10%, +10%
    dd = downside_deviation(closes, lookback=3)
    assert dd == pytest.approx(math.sqrt((0.10**2) / 3))


def test_downside_deviation_of_a_monotonic_riser_is_zero():
    closes = [100.0 * (1.01**i) for i in range(11)]
    assert downside_deviation(closes, lookback=10) == pytest.approx(0.0)


def test_downside_deviation_rejects_non_positive_price():
    assert downside_deviation([100.0, 0.0, 50.0], lookback=2) is None


@pytest.mark.parametrize(
    "n,expected", [(0, 0), (1, 1), (2, 1), (3, 1), (5, 1), (6, 2), (18, 6)]
)
def test_tercile_size_is_floor_with_a_floor_of_one(n, expected):
    assert tercile_size(n) == expected


def test_rank_by_stability_is_ascending_and_deterministic():
    """Lowest downside deviation first; ties break alphabetically so the
    rank cannot wobble between runs."""
    ranked = rank_by_stability({"MSFT": 0.02, "AAPL": 0.02, "TSLA": 0.05})
    assert ranked == [("AAPL", 0.02), ("MSFT", 0.02), ("TSLA", 0.05)]


def test_select_buys_restricts_to_the_lowest_tercile():
    """Reading R2 — candidates come ONLY from the lowest tercile; the
    strategy buys fewer than top_n rather than reaching down."""
    ranked = [(f"S{i}", i / 100.0) for i in range(9)]  # tercile = 3 names
    buys = select_buys(ranked, held=set(), top_n=3)
    assert [b[0] for b in buys] == ["S0", "S1", "S2"]


def test_select_buys_skips_held_names_without_reaching_deeper():
    ranked = [(f"S{i}", i / 100.0) for i in range(9)]
    buys = select_buys(ranked, held={"S0", "S1"}, top_n=3)
    # Only S2 remains IN the tercile — S3 is second-tercile and must not
    # be pulled in to fill the quota.
    assert [b[0] for b in buys] == ["S2"]


def test_select_buys_returns_nothing_when_the_tercile_is_fully_held():
    ranked = [(f"S{i}", i / 100.0) for i in range(9)]
    assert select_buys(ranked, held={"S0", "S1", "S2"}, top_n=3) == []


# ═════════════════════ R-003 — sector-pair relative value ═════════════════


class _Bar:
    """Minimal daily bar for the weekly aggregator."""

    __slots__ = ("ts", "open", "high", "low", "close", "volume")

    def __init__(self, ts, close):
        self.ts = ts
        self.open = close
        self.high = close
        self.low = close
        self.close = close
        self.volume = 1_000_000


def _daily(closes: list[float], start_day: int = 5):
    """Consecutive weekdays from 2026-01-05 (a Monday)."""
    out = []
    d = start_day
    for c in closes:
        ts = datetime(2026, 1, d, 21, 0, tzinfo=UTC)
        out.append(_Bar(ts, c))
        d += 1
    return out


def test_aligned_weekly_closes_keeps_only_weeks_both_legs_printed():
    a = _daily([10.0, 11.0, 12.0, 13.0, 14.0])          # week 1 (Mon-Fri)
    b = _daily([20.0, 21.0, 22.0])                       # week 1 (Mon-Wed)
    ca, cb = aligned_weekly_closes(a, b)
    assert len(ca) == len(cb) == 1
    assert (ca[0], cb[0]) == (14.0, 22.0)  # each leg's own weekly close


def test_aligned_weekly_closes_drops_a_week_missing_from_one_leg():
    a = _daily([10.0] * 10)            # two weeks
    b = _daily([20.0] * 5)             # one week
    ca, cb = aligned_weekly_closes(a, b)
    assert len(ca) == len(cb) == 1


def test_log_ratio_series_matches_ln_of_the_ratio():
    out = log_ratio_series([10.0, 20.0], [5.0, 5.0])
    assert out == pytest.approx([math.log(2.0), math.log(4.0)])


def test_log_ratio_series_aborts_on_a_non_positive_price():
    assert log_ratio_series([10.0, 0.0], [5.0, 5.0]) == []


def test_zscore_uses_the_sample_stdev_of_the_trailing_window():
    series = [99.0, 1.0, 2.0, 3.0, 4.0]  # window of 4 ignores the leading 99
    z, mean = zscore(series, 4)
    w = [1.0, 2.0, 3.0, 4.0]
    assert mean == pytest.approx(statistics.fmean(w))
    assert z == pytest.approx((4.0 - statistics.fmean(w)) / statistics.stdev(w))


def test_zscore_none_on_short_or_degenerate_window():
    assert zscore([1.0, 2.0], 4) is None
    assert zscore([5.0, 5.0, 5.0, 5.0], 4) is None  # zero dispersion


@pytest.mark.parametrize(
    "z,expected",
    [(-2.5, "A"), (-2.0, "A"), (-1.9, None), (0.0, None),
     (1.9, None), (2.0, "B"), (2.5, "B")],
)
def test_laggard_leg_band_is_inclusive_at_the_threshold(z, expected):
    assert laggard_leg(z, 2.0) == expected


def test_implied_zero_target_puts_z_back_at_zero():
    """Buying leg A: the target price is the one where ln(A/B) equals the
    window mean, with B frozen at its entry close."""
    price_a, price_b, mean = 90.0, 100.0, math.log(1.05)
    tgt = implied_zero_target(leg="A", price_a=price_a, price_b=price_b, mean=mean)
    assert tgt is not None
    assert math.log(tgt / price_b) == pytest.approx(mean)
    assert tgt > price_a, "a laggard's zero-target must be ABOVE its price"


def test_implied_zero_target_for_leg_b():
    price_a, price_b, mean = 100.0, 90.0, math.log(1.05)
    tgt = implied_zero_target(leg="B", price_a=price_a, price_b=price_b, mean=mean)
    assert tgt is not None
    assert math.log(price_a / tgt) == pytest.approx(mean)


def test_implied_zero_target_rejects_bad_inputs():
    assert implied_zero_target(leg="A", price_a=0.0, price_b=10.0, mean=0.0) is None
    assert implied_zero_target(leg="Z", price_a=1.0, price_b=1.0, mean=0.0) is None


# ═════════════════════ backtest isolation of the live roster ═══════════════════
# P.97 (Sep 1 2026) — DELIBERATE UPDATE: the operator explicitly chose to
# adopt R-002 (QUALITY_LARGECAP_TILT) as a live probe, which the
# RESEARCH_LOG's own adoption rule permits ("a non-clearing candidate may
# join as an UNLOCKED probe only by explicit operator choice"). The
# invariant that MUST survive is id isolation: the `_BT` backtest id can
# never appear in the live suite, so a recorded backtest can never join
# to (or pollute) a live track record. R-001/R-003 remain unadopted.


@pytest.mark.parametrize(
    "needle", ["SectorPairRelValue", "WeeklyIndexReversion"]
)
def test_unadopted_research_candidates_are_not_registered_live(needle):
    from app.modules.strategies import registry

    flat = " ".join(str(c) for c in registry._build_suite.__code__.co_consts)
    assert needle not in flat, f"{needle} must stay backtest-only"


def test_quality_probe_registers_with_the_live_id_never_the_bt_id():
    from types import SimpleNamespace

    from app.modules.strategies import registry

    suite_ids = {
        s.id
        for s in registry._build_suite(
            SimpleNamespace(
                mode="DEMO",
                risk_per_trade_pct=0.5,
                tick_period_seconds=5.0,
                smart_sizer_enabled=False,
            )
        )
    }
    # The operator-chosen probe IS registered…
    assert "QUALITY_LARGECAP_TILT" in suite_ids
    # …and the backtest id can never join a live track record.
    assert "QUALITY_LARGECAP_TILT_BT" not in suite_ids
