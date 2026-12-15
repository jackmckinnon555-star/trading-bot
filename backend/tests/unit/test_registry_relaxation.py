"""P.55.A2 — mode-aware entry-threshold relaxation (DEMO/PAPER only).

The operator's goal is comparison data: every strategy should trade
often enough in DEMO/PAPER to rank them. RELAXED_PARAMS (single source
of truth in learning_bounds.py) loosens entry gates in DEMO/PAPER via
registry._build_suite constructor overrides; LIVE always uses the
in-code dataclass defaults. The lockstep test pins the P.50 invariant
in its new form: ParamSpec.default == the LIVE constructor default.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.modules.strategies.learning_bounds import (
    RELAXED_PARAMS,
    TUNABLE_PARAMS,
)
from app.modules.strategies.registry import _build_suite


def _settings(mode: str) -> SimpleNamespace:
    return SimpleNamespace(mode=mode, risk_per_trade_pct=0.01)


def _suite_by_id(mode: str) -> dict:
    return {s.id: s for s in _build_suite(_settings(mode))}


def _param(strategy, name: str) -> float:
    """Read a tunable off the strategy: config dataclass first, then
    the instance itself (MOMENTUM_BASELINE keeps min_score on self)."""
    cfg = getattr(strategy, "config", None)
    if cfg is not None and hasattr(cfg, name):
        return float(getattr(cfg, name))
    return float(getattr(strategy, name))


@pytest.mark.parametrize("mode", ["DEMO", "PAPER"])
def test_relaxed_values_applied_in_demo_and_paper(mode):
    suite = _suite_by_id(mode)
    for (sid, name), relaxed in RELAXED_PARAMS.items():
        assert _param(suite[sid], name) == pytest.approx(relaxed), (
            f"{sid}.{name} not relaxed in {mode}"
        )


def test_live_keeps_strict_defaults():
    suite = _suite_by_id("LIVE")
    strict = {
        # P.84 — MOMENTUM_V2 retired from the live suite.
        ("CALENDAR_SEASONALITY", "min_score"): 0.8,
        ("SMALL_CAP_RUNNER", "min_rvol"): 4.0,  # P.60.D — tightened
        ("SMALL_CAP_RUNNER", "min_gap_pct"): 0.05,
        ("EARNINGS_SHORT_VOL", "iv_rank_floor"): 60.0,
        ("EARNINGS_SHORT_VOL", "credit_to_width_ratio_min"): 0.20,
        ("EARNINGS_SHORT_VOL", "cooldown_per_name_days"): 90.0,
        ("PAIRS_STAT_ARB", "zscore_entry"): 2.0,
    }
    for (sid, name), expected in strict.items():
        assert _param(suite[sid], name) == pytest.approx(expected), (
            f"{sid}.{name} drifted from the LIVE default"
        )


def test_relaxed_table_matches_strict_test_table():
    """Every relaxed param is asserted strict in LIVE above — keep the
    two tables in lockstep so a new entry can't skip the LIVE pin."""
    assert set(RELAXED_PARAMS.keys()) == {
        ("CALENDAR_SEASONALITY", "min_score"),
        ("SMALL_CAP_RUNNER", "min_rvol"),
        ("SMALL_CAP_RUNNER", "min_gap_pct"),
        ("EARNINGS_SHORT_VOL", "iv_rank_floor"),
        ("EARNINGS_SHORT_VOL", "credit_to_width_ratio_min"),
        ("EARNINGS_SHORT_VOL", "cooldown_per_name_days"),
        ("PAIRS_STAT_ARB", "zscore_entry"),
    }


def test_paramspec_default_equals_live_constructor_default():
    """P.50 lockstep invariant, P.55 form: for every relaxed param that
    is ALSO Tier-2 tunable, the ParamSpec default (band centre + the
    walk-forward revert target) must equal the LIVE constructor value
    — never the relaxed one."""
    suite = _suite_by_id("LIVE")
    by_key = {(p.strategy_id, p.name): p for p in TUNABLE_PARAMS}
    checked = 0
    for key in RELAXED_PARAMS:
        spec = by_key.get(key)
        if spec is None:
            continue  # not Tier-2 tunable — nothing to keep in lockstep
        sid, name = key
        assert spec.default == pytest.approx(_param(suite[sid], name)), (
            f"ParamSpec default for {sid}.{name} != LIVE constructor value"
        )
        checked += 1
    # P.84 — floor lowered 6 → 5 with MOMENTUM_V2's retirement (its
    # min_score left both tables); the lockstep equality above still
    # covers every remaining tunable relaxed param.
    assert checked >= 5


def test_relaxed_values_inside_absolute_bounds():
    by_key = {(p.strategy_id, p.name): p for p in TUNABLE_PARAMS}
    for key, relaxed in RELAXED_PARAMS.items():
        spec = by_key.get(key)
        if spec is None:
            continue
        assert spec.min_value <= relaxed <= spec.max_value, (
            f"{key} relaxed value {relaxed} outside [{spec.min_value}, "
            f"{spec.max_value}]"
        )
