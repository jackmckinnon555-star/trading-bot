"""P.95 R-004 — VOL_MANAGED_SPY_BT weight-path correctness.

The load-bearing property is NO LOOKAHEAD: the weight that scales session
t's return must be decided from information available at the close of
t-1. A vol-timing strategy that peeks at the very bar it is sizing would
produce a spectacular, entirely fake Sharpe — exactly the failure mode
this research round exists to avoid.
"""
from __future__ import annotations

import statistics

import pytest

from app.modules.strategies.vol_managed_spy import (
    VolManagedSpyConfig,
    VolManagedSpyStrategy,
    daily_simple_returns,
    realized_variance,
    should_resize,
    target_weight,
    weight_path,
)


def _cfg(**kw) -> VolManagedSpyConfig:
    base = {"var_lookback": 3, "target_median_days": 4}
    base.update(kw)
    return VolManagedSpyConfig(**base)


# ───────────────────────── pure math ─────────────────────────


def test_daily_simple_returns_basic():
    assert daily_simple_returns([100.0, 110.0, 99.0]) == pytest.approx(
        [0.10, -0.10]
    )


def test_daily_simple_returns_rejects_non_positive_close():
    """A zero/negative close makes the series unusable — return nothing
    rather than fabricate a return."""
    assert daily_simple_returns([100.0, 0.0, 50.0]) == []
    assert daily_simple_returns([100.0]) == []


def test_realized_variance_needs_a_full_window():
    assert realized_variance([0.01, -0.01], 3) is None


def test_realized_variance_uses_only_the_trailing_window():
    rets = [9.0, 9.0, 0.01, -0.01, 0.02]
    assert realized_variance(rets, 3) == pytest.approx(
        statistics.pvariance([0.01, -0.01, 0.02])
    )


def test_target_weight_caps_at_one_no_leverage():
    """R4 — calm regime wants 4x; the registered spec caps at 1.0."""
    assert target_weight(0.25, 1.0, max_weight=1.0) == 1.0


def test_target_weight_scales_down_in_high_variance():
    assert target_weight(0.04, 0.01, max_weight=1.0) == pytest.approx(0.25)


def test_target_weight_zero_variance_holds_the_cap():
    assert target_weight(0.0, 0.01, max_weight=1.0) == 1.0


@pytest.mark.parametrize(
    "held,target,expected",
    [
        (0.0, 0.5, True),    # first entry always executes
        (0.0, 0.0, False),   # nothing to enter
        (0.50, 0.55, False),  # +10% — inside the band
        (0.50, 0.60, True),   # +20% — exactly at the band
        (0.50, 0.39, True),   # -22% — beyond the band
        (0.50, 0.45, False),  # -10% — inside the band
    ],
)
def test_should_resize_band(held, target, expected):
    assert should_resize(held, target, 0.20) is expected


# ───────────────────────── weight path ─────────────────────────


def test_weight_path_is_empty_before_the_median_window_is_full():
    """R3 — no trading until a full target-median history exists."""
    closes = [100.0 + i for i in range(6)]
    assert weight_path(closes, _cfg(target_median_days=50)) == []


def test_weight_path_holds_between_resizes():
    closes = [100, 101, 99, 102, 98, 103, 97, 104, 96, 105, 95, 106]
    path = weight_path([float(c) for c in closes], _cfg())
    assert path, "expected an armed weight path"
    resized = [wp for wp in path if wp.resized]
    held = [wp for wp in path if not wp.resized]
    assert resized and held, "expected both resize and hold sessions"
    # A hold session carries the weight from the last resize, not its own
    # target.
    for wp in held:
        assert wp.held_weight != pytest.approx(wp.target_weight)


def test_weight_path_no_lookahead():
    """THE test. Altering bars AFTER session t must not change the weight
    applied at session t.

    Both series are identical up to the split; only the tail differs, and
    the tail is made violently different (a crash) so any leak would move
    the weights loudly.
    """
    base = [100.0]
    for i in range(1, 40):
        base.append(base[-1] * (1.0 + (0.01 if i % 2 else -0.008)))
    split = 30
    crashed = base[:split] + [base[split - 1] * (0.7**k) for k in range(1, 11)]

    cfg = _cfg()
    a = {wp.index: wp.held_weight for wp in weight_path(base, cfg)}
    b = {wp.index: wp.held_weight for wp in weight_path(crashed, cfg)}

    shared = [i for i in a if i in b and i < split]
    assert shared, "expected overlapping armed sessions before the split"
    for i in shared:
        assert a[i] == pytest.approx(b[i]), (
            f"weight at session {i} changed when only LATER bars changed — "
            "the weight path is peeking at the future"
        )


def test_weight_path_weight_never_exceeds_the_cap():
    closes = [100.0 * (1.0 + 0.0001 * ((-1) ** i)) ** i for i in range(60)]
    for wp in weight_path(closes, _cfg()):
        assert 0.0 < wp.held_weight <= 1.0


def test_weight_path_index_points_at_the_scaled_session():
    """A WeightPoint's index is the session whose RETURN the weight
    scales, so it must always be >= 1 (there is no return at index 0)."""
    closes = [100, 101, 99, 102, 98, 103, 97, 104, 96, 105]
    for wp in weight_path([float(c) for c in closes], _cfg()):
        assert wp.index >= 1


# ───────────────────────── harness handle ─────────────────────────


def test_handle_identity_is_backtest_only():
    s = VolManagedSpyStrategy()
    assert s.id == "VOL_MANAGED_SPY_BT"
    assert s.id.endswith("_BT"), "must be distinct from every live id"
    assert s.universe == ["SPY"]
    assert not hasattr(s, "emit_proposals")


def test_bt_handle_never_joins_the_live_registry():
    """P.97 (Sep 1 2026) — DELIBERATE UPDATE: the operator explicitly
    chose to adopt R-004 as a live probe (`VolManagedSpyLiveProbe`, id
    VOL_MANAGED_SPY), which the RESEARCH_LOG's adoption rule permits.
    The invariant that MUST survive is id isolation: the `_BT` handle
    (and its id) can never register, so the recorded backtest can never
    join to (or pollute) a live track record."""
    from types import SimpleNamespace

    from app.modules.strategies import registry
    from app.modules.strategies.vol_managed_spy import (
        VolManagedSpyLiveProbe,
    )

    suite = registry._build_suite(
        SimpleNamespace(
            mode="DEMO",
            risk_per_trade_pct=0.5,
            tick_period_seconds=5.0,
            smart_sizer_enabled=False,
        )
    )
    ids = {s.id for s in suite}
    assert "VOL_MANAGED_SPY_BT" not in ids
    assert "VOL_MANAGED_SPY" in ids  # the operator-chosen probe
    # The registered instance is the PROBE class, never the BT handle.
    probe = next(s for s in suite if s.id == "VOL_MANAGED_SPY")
    assert isinstance(probe, VolManagedSpyLiveProbe)
    assert not isinstance(probe, VolManagedSpyStrategy)
