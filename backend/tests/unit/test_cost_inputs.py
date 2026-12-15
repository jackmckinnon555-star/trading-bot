"""P.98 B1 — `risk.cost_inputs.resolve_cost_inputs` ("fix the ruler").

Pins the resolution order for the two market inputs the CostModel needs
(spread_bps, adv_dollars), the source labels, and the P.82 invariant that
ABSENCE of data never makes a symbol cheaper:

  spread  quote (fresh AND two-sided AND spread > 0)
          -> liquidity_ref (listed symbols only)
          -> DEFAULT_SPREAD_BPS
  adv     liquidity_ref (listed) -> ring (>= 5 full days) -> DEFAULT_ADV_DOLLARS

Quote doubles are `SimpleNamespace`s carrying the REAL `Quote` attribute
names (`spread_bps`, `two_sided`, `is_fresh`); one test uses the real
dataclass end-to-end so a rename there breaks here.
"""
from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from app.modules.market_data.models import Quote
from app.modules.risk import liquidity_ref
from app.modules.risk.cost_inputs import (
    BARS_PER_DAY_5MIN,
    DEFAULT_ADV_DOLLARS,
    DEFAULT_SPREAD_BPS,
    MIN_RING_DAYS_FOR_ADV,
    ResolvedCostInputs,
    resolve_cost_inputs,
)
from app.modules.risk.cost_model import (
    LIQUID_ADV_DOLLARS,
    LIQUID_FLOOR_SCALE,
    CostModel,
)

SPY_SPREAD, SPY_ADV = liquidity_ref.LIQUIDITY_REF["SPY"]
UNLISTED = "ZZZZ"


def _quote(spread: float, *, fresh: bool = True, two_sided: bool = True):
    """A `Quote`-shaped double. `is_fresh` is a zero-arg callable like the
    real method; `spread_bps` / `two_sided` are plain attributes like the
    real properties read."""
    return SimpleNamespace(
        spread_bps=spread,
        two_sided=two_sided,
        is_fresh=lambda max_age_s=120.0: fresh,
    )


def _ring(day_volumes: list[float], bars_per_day: int = BARS_PER_DAY_5MIN):
    """Oldest-first per-bar volumes: day k contributes `bars_per_day` bars
    of `day_volumes[k] / bars_per_day` each, so each day SUMS to
    `day_volumes[k]`."""
    out: list[float] = []
    for total in day_volumes:
        out.extend([total / bars_per_day] * bars_per_day)
    return out


# ────────────────────────── constants / shape ──────────────────────────


def test_constants_match_spec_and_stay_conservative() -> None:
    assert pytest.approx(4.0) == DEFAULT_SPREAD_BPS
    assert pytest.approx(50_000_000.0) == DEFAULT_ADV_DOLLARS
    assert MIN_RING_DAYS_FOR_ADV == 5
    assert BARS_PER_DAY_5MIN == 78
    # Pinned equal to the P.82 table's own fallbacks so the two modules
    # can never drift into disagreeing about what "unmeasured" costs.
    assert pytest.approx(liquidity_ref.DEFAULT_SPREAD_BPS) == DEFAULT_SPREAD_BPS
    assert pytest.approx(liquidity_ref.DEFAULT_ADV_DOLLARS) == DEFAULT_ADV_DOLLARS
    # The default ADV sits BELOW the liquid tier: an unmeasured symbol pays
    # the full base+latency floor (scale 1.0), never the 0.6x discount.
    assert DEFAULT_ADV_DOLLARS < LIQUID_ADV_DOLLARS
    assert CostModel._liquidity_floor_scale(DEFAULT_ADV_DOLLARS) == pytest.approx(1.0)


def test_result_is_a_frozen_slots_dataclass() -> None:
    r = resolve_cost_inputs(UNLISTED, entry_price=100.0)
    assert isinstance(r, ResolvedCostInputs)
    with pytest.raises((AttributeError, TypeError)):
        r.spread_bps = 1.0  # type: ignore[misc]
    assert not hasattr(r, "__dict__")  # slots=True


# ────────────────────────── spread resolution ──────────────────────────


def test_resolve_prefers_measured_quote_then_ref_then_default() -> None:
    # 1. A fresh, two-sided quote with a positive spread wins — even for a
    #    listed symbol, and regardless of whether it is above or below the
    #    table (measured beats tabulated).
    r = resolve_cost_inputs("SPY", entry_price=500.0, quote=_quote(2.5))
    assert (r.spread_bps, r.spread_source) == (pytest.approx(2.5), "quote")
    r = resolve_cost_inputs("SPY", entry_price=500.0, quote=_quote(0.7))
    assert (r.spread_bps, r.spread_source) == (pytest.approx(0.7), "quote")

    # 2. A stale quote is discarded; a listed symbol answers from the table.
    r = resolve_cost_inputs("SPY", entry_price=500.0, quote=_quote(2.5, fresh=False))
    assert (r.spread_bps, r.spread_source) == (pytest.approx(SPY_SPREAD), "liquidity_ref")
    # ...so is a one-sided book (its `spread_bps` is garbage: mid is half).
    r = resolve_cost_inputs("spy", entry_price=500.0, quote=_quote(2.5, two_sided=False))
    assert (r.spread_bps, r.spread_source) == (pytest.approx(SPY_SPREAD), "liquidity_ref")
    # No quote at all -> table.
    r = resolve_cost_inputs("SPY", entry_price=500.0)
    assert (r.spread_bps, r.spread_source) == (pytest.approx(SPY_SPREAD), "liquidity_ref")

    # 3. Unlisted + no usable quote -> the conservative default, labelled.
    r = resolve_cost_inputs(UNLISTED, entry_price=100.0)
    assert (r.spread_bps, r.spread_source) == (pytest.approx(4.0), "default")
    r = resolve_cost_inputs(UNLISTED, entry_price=100.0, quote=_quote(2.5, fresh=False))
    assert (r.spread_bps, r.spread_source) == (pytest.approx(4.0), "default")
    r = resolve_cost_inputs(UNLISTED, entry_price=100.0, quote=_quote(2.5, two_sided=False))
    assert (r.spread_bps, r.spread_source) == (pytest.approx(4.0), "default")


def test_nan_zero_negative_or_inf_quote_spread_ignored() -> None:
    for bad in (math.nan, 0.0, -1.0, math.inf, None, "wide"):
        q = _quote(bad)  # type: ignore[arg-type]
        r = resolve_cost_inputs("SPY", entry_price=500.0, quote=q)
        assert (r.spread_bps, r.spread_source) == (
            pytest.approx(SPY_SPREAD),
            "liquidity_ref",
        ), bad
        r = resolve_cost_inputs(UNLISTED, entry_price=100.0, quote=q)
        assert (r.spread_bps, r.spread_source) == (pytest.approx(4.0), "default"), bad


def test_missing_is_fresh_counts_as_fresh_and_plain_bool_is_honoured() -> None:
    # The caller just fetched it: a double without `is_fresh` is fresh.
    q = SimpleNamespace(spread_bps=3.0, two_sided=True)
    r = resolve_cost_inputs(UNLISTED, entry_price=100.0, quote=q)
    assert (r.spread_bps, r.spread_source) == (pytest.approx(3.0), "quote")
    # A plain-attribute `is_fresh=False` (not a method) still gates.
    q = SimpleNamespace(spread_bps=3.0, two_sided=True, is_fresh=False)
    r = resolve_cost_inputs(UNLISTED, entry_price=100.0, quote=q)
    assert (r.spread_bps, r.spread_source) == (pytest.approx(4.0), "default")


def test_raising_quote_object_falls_through() -> None:
    class _Boom:
        two_sided = True

        @property
        def spread_bps(self) -> float:
            raise RuntimeError("provider exploded")

        def is_fresh(self, max_age_s: float = 120.0) -> bool:
            return True

    class _BoomFresh:
        two_sided = True
        spread_bps = 2.0

        def is_fresh(self, max_age_s: float = 120.0) -> bool:
            raise ValueError("clock skew")

    for q in (_Boom(), _BoomFresh(), object()):
        r = resolve_cost_inputs("SPY", entry_price=500.0, quote=q)
        assert (r.spread_bps, r.spread_source) == (
            pytest.approx(SPY_SPREAD),
            "liquidity_ref",
        ), type(q).__name__
        r = resolve_cost_inputs(UNLISTED, entry_price=100.0, quote=q)
        assert (r.spread_bps, r.spread_source) == (pytest.approx(4.0), "default"), type(q).__name__


def test_real_quote_dataclass_end_to_end() -> None:
    """Uses the real `market_data.models.Quote` so the attribute names the
    resolver relies on (`spread_bps`, `two_sided`, `is_fresh`) are pinned
    against the real class, not just the doubles."""
    now = datetime.now(UTC)
    # bid 99.99 / ask 100.01 -> mid 100 -> spread 2.0 bps.
    fresh = Quote(symbol=UNLISTED, ts=now, bid=99.99, ask=100.01)
    r = resolve_cost_inputs(UNLISTED, entry_price=100.0, quote=fresh)
    assert (r.spread_bps, r.spread_source) == (pytest.approx(2.0), "quote")

    # Same book an hour old -> `is_fresh()` False -> default.
    stale = Quote(symbol=UNLISTED, ts=now - timedelta(hours=1), bid=99.99, ask=100.01)
    r = resolve_cost_inputs(UNLISTED, entry_price=100.0, quote=stale)
    assert (r.spread_bps, r.spread_source) == (pytest.approx(4.0), "default")

    # One-sided book: `spread_bps` computes to ~20,000 bps off a halved
    # mid — the two-sided gate must reject it BEFORE the > 0 check.
    one_sided = Quote(symbol="SPY", ts=now, bid=0.0, ask=100.01)
    assert one_sided.spread_bps > 0
    r = resolve_cost_inputs("SPY", entry_price=500.0, quote=one_sided)
    assert (r.spread_bps, r.spread_source) == (pytest.approx(SPY_SPREAD), "liquidity_ref")

    # Locked market (bid == ask): spread 0 -> not a measurement.
    locked = Quote(symbol=UNLISTED, ts=now, bid=100.0, ask=100.0)
    r = resolve_cost_inputs(UNLISTED, entry_price=100.0, quote=locked)
    assert (r.spread_bps, r.spread_source) == (pytest.approx(4.0), "default")


# ────────────────────────── ADV resolution ──────────────────────────


def test_thin_ring_falls_back_to_conservative_adv() -> None:
    # A ring one bar short of 5 full days is NOT a measurement.
    short = _ring([100_000.0] * MIN_RING_DAYS_FOR_ADV)[1:]
    assert len(short) == MIN_RING_DAYS_FOR_ADV * BARS_PER_DAY_5MIN - 1
    r = resolve_cost_inputs(UNLISTED, entry_price=100.0, ring_volumes=short)
    assert (r.adv_dollars, r.adv_source) == (pytest.approx(DEFAULT_ADV_DOLLARS), "default")
    # Empty / None rings likewise.
    for empty in (None, []):
        r = resolve_cost_inputs(UNLISTED, entry_price=100.0, ring_volumes=empty)
        assert (r.adv_dollars, r.adv_source) == (pytest.approx(DEFAULT_ADV_DOLLARS), "default")

    # Exactly 5 full days -> measured from the ring:
    #   day sums 100k..500k -> mean 300k shares x $100 = $30M.
    full = _ring([100_000.0, 200_000.0, 300_000.0, 400_000.0, 500_000.0])
    r = resolve_cost_inputs(UNLISTED, entry_price=100.0, ring_volumes=full)
    assert (r.adv_dollars, r.adv_source) == (pytest.approx(30_000_000.0), "ring")

    # A longer ring uses only the LAST 5 days (the huge older day is ignored).
    longer = _ring([9e9, 100_000.0, 200_000.0, 300_000.0, 400_000.0, 500_000.0])
    r = resolve_cost_inputs(UNLISTED, entry_price=100.0, ring_volumes=longer)
    assert (r.adv_dollars, r.adv_source) == (pytest.approx(30_000_000.0), "ring")

    # A listed symbol answers from the table even with a long ring.
    r = resolve_cost_inputs("SPY", entry_price=500.0, ring_volumes=longer)
    assert (r.adv_dollars, r.adv_source) == (pytest.approx(SPY_ADV), "liquidity_ref")
    r = resolve_cost_inputs("spy", entry_price=500.0)
    assert (r.adv_dollars, r.adv_source) == (pytest.approx(SPY_ADV), "liquidity_ref")


def test_ring_adv_prices_shares_at_last_day_mean_close_when_closes_given() -> None:
    vols = _ring([300_000.0] * MIN_RING_DAYS_FOR_ADV)  # mean 300k shares/day
    n = len(vols)
    # Last day's closes average 60.0; earlier days are priced absurdly high
    # to prove only the LAST day's closes are used.
    closes = [1_000.0] * (n - BARS_PER_DAY_5MIN) + [50.0, 70.0] * (BARS_PER_DAY_5MIN // 2)
    assert len(closes) == n
    r = resolve_cost_inputs(UNLISTED, entry_price=100.0, ring_volumes=vols, ring_closes=closes)
    assert (r.adv_dollars, r.adv_source) == (pytest.approx(300_000.0 * 60.0), "ring")
    # Without closes the entry price prices the shares.
    r = resolve_cost_inputs(UNLISTED, entry_price=100.0, ring_volumes=vols)
    assert (r.adv_dollars, r.adv_source) == (pytest.approx(300_000.0 * 100.0), "ring")


def test_custom_bars_per_day_sets_the_ring_window() -> None:
    bpd = 10
    vols = _ring([1_000.0, 2_000.0, 3_000.0, 4_000.0, 5_000.0], bars_per_day=bpd)
    assert len(vols) == MIN_RING_DAYS_FOR_ADV * bpd
    r = resolve_cost_inputs(UNLISTED, entry_price=10.0, ring_volumes=vols, bars_per_day=bpd)
    assert (r.adv_dollars, r.adv_source) == (pytest.approx(3_000.0 * 10.0), "ring")
    # The same ring is too thin at the real 78-bar day.
    r = resolve_cost_inputs(UNLISTED, entry_price=10.0, ring_volumes=vols)
    assert (r.adv_dollars, r.adv_source) == (pytest.approx(DEFAULT_ADV_DOLLARS), "default")


def test_corrupt_ring_or_unpriceable_entry_is_not_a_measurement() -> None:
    good = _ring([300_000.0] * MIN_RING_DAYS_FOR_ADV)
    # nan / negative volume inside the window -> default, not a partial sum.
    for bad in (math.nan, -1.0, math.inf):
        vols = list(good)
        vols[-1] = bad
        r = resolve_cost_inputs(UNLISTED, entry_price=100.0, ring_volumes=vols)
        assert (r.adv_dollars, r.adv_source) == (pytest.approx(DEFAULT_ADV_DOLLARS), "default"), bad
    # All-zero volume is a real (if useless) measurement of 0 -> not > 0 -> default.
    r = resolve_cost_inputs(UNLISTED, entry_price=100.0, ring_volumes=[0.0] * len(good))
    assert (r.adv_dollars, r.adv_source) == (pytest.approx(DEFAULT_ADV_DOLLARS), "default")
    # Unpriceable entry with no closes -> default.
    for px in (0.0, -5.0, math.nan, None, "n/a"):
        r = resolve_cost_inputs(UNLISTED, entry_price=px, ring_volumes=good)  # type: ignore[arg-type]
        assert (r.adv_dollars, r.adv_source) == (pytest.approx(DEFAULT_ADV_DOLLARS), "default"), px
    # bars_per_day <= 0 would make `seq[-0:]` the WHOLE ring: guarded.
    for bpd in (0, -78):
        r = resolve_cost_inputs(UNLISTED, entry_price=100.0, ring_volumes=good, bars_per_day=bpd)
        assert (r.adv_dollars, r.adv_source) == (pytest.approx(DEFAULT_ADV_DOLLARS), "default"), bpd


# ────────────────────────── never raises / P.82 invariant ──────────────────────────


def test_never_raises_on_garbage_inputs() -> None:
    r = resolve_cost_inputs(
        None,  # type: ignore[arg-type]
        entry_price="abc",  # type: ignore[arg-type]
        quote=object(),
        ring_volumes=object(),  # type: ignore[arg-type]
        ring_closes=object(),  # type: ignore[arg-type]
        bars_per_day="not-an-int",  # type: ignore[arg-type]
    )
    assert r == ResolvedCostInputs(
        spread_bps=DEFAULT_SPREAD_BPS,
        spread_source="default",
        adv_dollars=DEFAULT_ADV_DOLLARS,
        adv_source="default",
    )


def test_absence_never_makes_a_name_cheaper_than_the_old_fake_adv() -> None:
    """The pre-P.98 orchestrator faked ADV as 1,000,000 shares x entry for
    any ring shorter than 5 days, so an unknown $100 name looked like
    $100M ADV and earned the 0.6x liquid-tier floor. The resolver must
    hand such a name the FULL floor."""
    old_fake_adv = max(1.0, 1_000_000.0 * 100.0)
    assert CostModel._liquidity_floor_scale(old_fake_adv) == pytest.approx(LIQUID_FLOOR_SCALE)

    r = resolve_cost_inputs(UNLISTED, entry_price=100.0, ring_volumes=[5_000.0] * 50)
    assert r.adv_source == "default"
    assert r.adv_dollars < old_fake_adv
    assert CostModel._liquidity_floor_scale(r.adv_dollars) == pytest.approx(1.0)
