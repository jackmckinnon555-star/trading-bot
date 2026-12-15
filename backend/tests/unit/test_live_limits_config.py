"""P.91 Batch 3 — `LiveCeilingConfig` is EQUITY-RELATIVE + operator-editable.

Pins: pct→$ derivation (min with the optional absolute caps), the bounds
`validate()` enforces, tolerant `from_dict` (unknown keys ignored, malformed
values fall back, an OUT-OF-BOUNDS persisted row is rejected wholesale so a
corrupted engine_state can never loosen a real-money cap), strict `apply`
(unknown key / out-of-bounds → ValueError, never a partial mutation), the
settings-seeded defaults, and `check_live_ceilings(equity=…)`.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.modules.risk.live_ceilings import (
    CONCURRENT_MAX,
    LiveCeilingConfig,
    check_live_ceilings,
)


def test_defaults_are_the_p91_posture():
    cfg = LiveCeilingConfig()
    assert cfg.max_position_pct == 0.05
    assert cfg.max_daily_risk_pct == 0.01
    assert cfg.max_concurrent_positions == 3
    assert cfg.max_trades_per_day == 10
    assert cfg.max_qty_per_trade == 1_000
    assert cfg.max_position_value_abs is None
    assert cfg.max_daily_dollar_risk_abs is None
    assert cfg.allow_shorts is False      # LIVE is long-only
    assert cfg.pdt_rule_active is True    # sub-$25k margin → PDT headroom
    assert cfg.validate() == []


def test_dollar_caps_derive_from_equity_and_min_with_abs():
    cfg = LiveCeilingConfig()
    assert cfg.max_position_value(100_000.0) == pytest.approx(5_000.0)
    assert cfg.max_position_value(10_000.0) == pytest.approx(500.0)
    assert cfg.max_daily_dollar_risk(20_000.0) == pytest.approx(200.0)
    # absolute cap binds as the MIN
    cfg2 = LiveCeilingConfig(max_position_value_abs=800.0, max_daily_dollar_risk_abs=50.0)
    assert cfg2.max_position_value(100_000.0) == pytest.approx(800.0)   # 5% = 5,000 → 800 wins
    assert cfg2.max_position_value(1_000.0) == pytest.approx(50.0)      # 5% = 50 → pct wins
    assert cfg2.max_daily_dollar_risk(100_000.0) == pytest.approx(50.0)
    d = cfg2.dollars_at(100_000.0)
    # P.100 C5 — `dollars_at` also reports the per-ORDER risk cap (never
    # above the daily one, so here it equals the daily $50).
    assert d == {
        "equity": 100_000.0,
        "max_position_value": 800.0,
        "max_daily_dollar_risk": 50.0,
        "max_dollar_risk_per_trade": 50.0,
    }
    # zero / negative equity → $0 caps (fails every dollar check by construction)
    assert cfg.max_position_value(0.0) == 0.0
    assert cfg.max_position_value(-5.0) == 0.0


@pytest.mark.parametrize(
    "field,value",
    [
        ("max_position_pct", 0.0),
        ("max_position_pct", 0.26),
        ("max_daily_risk_pct", 0.0),
        ("max_daily_risk_pct", 0.051),
        ("max_concurrent_positions", 0),
        ("max_concurrent_positions", CONCURRENT_MAX + 1),
        ("max_trades_per_day", 0),
        ("max_trades_per_day", 51),
        ("max_qty_per_trade", 0),
        ("max_position_value_abs", 0.0),
        ("max_daily_dollar_risk_abs", -1.0),
    ],
)
def test_validate_rejects_out_of_bounds(field, value):
    cfg = LiveCeilingConfig(**{field: value})
    errs = cfg.validate()
    assert errs and any(field in e for e in errs)


def test_from_dict_is_tolerant_and_rejects_out_of_bounds_wholesale():
    base = LiveCeilingConfig()
    # None / empty → a COPY of the defaults (never the same object)
    r = LiveCeilingConfig.from_dict(None, defaults=base)
    assert r == base and r is not base
    assert LiveCeilingConfig.from_dict({}) == LiveCeilingConfig()
    # unknown keys ignored, valid values applied, malformed values ignored
    r = LiveCeilingConfig.from_dict({
        "max_position_pct": 0.10, "max_trades_per_day": "7", "bogus": 1,
        "max_qty_per_trade": "not-a-number", "allow_shorts": "yes",  # non-bool ignored
        "max_position_value_abs": None,
    })
    assert r.max_position_pct == 0.10
    assert r.max_trades_per_day == 7
    assert r.max_qty_per_trade == 1_000          # malformed → default kept
    assert r.allow_shorts is False               # non-bool → default kept
    # an out-of-bounds persisted config is NOT trusted → defaults win entirely
    r = LiveCeilingConfig.from_dict({"max_position_pct": 0.90, "max_trades_per_day": 5})
    assert r == LiveCeilingConfig()
    # settings-seeded defaults propagate through
    seeded = LiveCeilingConfig(max_concurrent_positions=5)
    r = LiveCeilingConfig.from_dict({"max_position_pct": 0.02}, defaults=seeded)
    assert r.max_concurrent_positions == 5 and r.max_position_pct == 0.02


def test_apply_validates_and_never_mutates_the_original():
    cfg = LiveCeilingConfig()
    new = cfg.apply({"max_position_pct": 0.02, "max_daily_dollar_risk_abs": 75.0})
    assert new.max_position_pct == 0.02 and new.max_daily_dollar_risk_abs == 75.0
    assert cfg.max_position_pct == 0.05          # original untouched
    with pytest.raises(ValueError, match="unknown live-limit field"):
        cfg.apply({"max_positon_pct": 0.02})    # typo → refused, not dropped
    with pytest.raises(ValueError, match="max_position_pct"):
        cfg.apply({"max_position_pct": 0.5})
    with pytest.raises(ValueError, match="invalid live-limit value"):
        cfg.apply({"max_trades_per_day": "ten"})
    # clearing an absolute cap
    cleared = new.apply({"max_daily_dollar_risk_abs": None})
    assert cleared.max_daily_dollar_risk_abs is None
    # round-trip
    assert LiveCeilingConfig.from_dict(new.to_dict()) == new


def test_defaults_from_settings_seed_concurrent_and_pdt():
    s = SimpleNamespace(max_concurrent_positions_live=2, pdt_rule_active=False)
    cfg = LiveCeilingConfig.defaults_from_settings(s)
    assert cfg.max_concurrent_positions == 2 and cfg.pdt_rule_active is False
    # out-of-bounds / missing settings → class defaults
    s2 = SimpleNamespace(max_concurrent_positions_live=99)
    cfg2 = LiveCeilingConfig.defaults_from_settings(s2)
    assert cfg2.max_concurrent_positions == 3 and cfg2.pdt_rule_active is True


def test_check_live_ceilings_uses_equity_relative_caps():
    cfg = LiveCeilingConfig()

    def run(equity, **kw):
        args = dict(
            proposed_position_value=1_000.0, proposed_qty=100,
            current_open_positions=0, cumulative_dollar_risk_today=0.0,
            proposed_dollar_risk=50.0, trades_today=0,
        )
        args.update(kw)
        return check_live_ceilings(config=cfg, equity=equity, **args)

    assert run(100_000.0).allowed
    r = run(10_000.0)   # $1,000 > 5% × $10k = $500
    assert not r.allowed and any("position_value" in f for f in r.failed)
    assert any("5.0%xEq" in f for f in r.failed)   # the cap names its basis
    r = run(100_000.0, cumulative_dollar_risk_today=990.0)  # 990+50 > 1% × 100k
    assert not r.allowed and any("daily_dollar_risk" in f for f in r.failed)
    r = run(100_000.0, current_open_positions=3)
    assert not r.allowed and any("concurrent" in f for f in r.failed)
    r = run(100_000.0, proposed_qty=1_001)
    assert not r.allowed and any("qty(" in f for f in r.failed)
    r = run(100_000.0, trades_today=10)
    assert not r.allowed and any("trades_today" in f for f in r.failed)
    # equity 0 → every dollar cap is $0 → position + risk both fail
    r = run(0.0)
    assert not r.allowed and len([f for f in r.failed if "position_value" in f or "daily_dollar_risk" in f]) == 2
