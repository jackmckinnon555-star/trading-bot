"""P.100 review C11 — the per-trade risk backstop survives persistence and
every edit of the other LIVE limits.

`LiveCeilingConfig.apply()` rebuilt the config without
`max_risk_pct_per_trade` and `from_dict()` never restored it, so the value
always reverted to its default: any PUT of an unrelated limit, and every
boot, silently reset the backstop.
"""
from __future__ import annotations

import pytest

from app.modules.risk.live_ceilings import DAILY_RISK_PCT_MAX, LiveCeilingConfig


def test_apply_keeps_the_per_trade_cap():
    cfg = LiveCeilingConfig().apply({"max_risk_pct_per_trade": 0.005})
    assert cfg.max_risk_pct_per_trade == pytest.approx(0.005)
    # an edit of an UNRELATED limit must not reset it
    cfg2 = cfg.apply({"max_trades_per_day": 5})
    assert cfg2.max_risk_pct_per_trade == pytest.approx(0.005)


def test_the_per_trade_cap_round_trips_through_persistence():
    cfg = LiveCeilingConfig(max_risk_pct_per_trade=0.004)
    restored = LiveCeilingConfig.from_dict(cfg.to_dict())
    assert restored.max_risk_pct_per_trade == pytest.approx(0.004)


def test_an_out_of_bounds_per_trade_cap_is_refused():
    with pytest.raises(ValueError, match="max_risk_pct_per_trade"):
        LiveCeilingConfig().apply({"max_risk_pct_per_trade": 0.0})
    with pytest.raises(ValueError, match="max_risk_pct_per_trade"):
        LiveCeilingConfig().apply({"max_risk_pct_per_trade": DAILY_RISK_PCT_MAX * 2})


def test_a_corrupted_persisted_per_trade_cap_falls_back_to_the_safe_defaults():
    raw = LiveCeilingConfig().to_dict()
    raw["max_risk_pct_per_trade"] = 5.0  # 500% of equity per trade
    restored = LiveCeilingConfig.from_dict(raw)
    assert restored.max_risk_pct_per_trade == pytest.approx(0.01)
    assert restored.validate() == []


def test_a_legacy_row_without_the_field_keeps_the_default():
    raw = LiveCeilingConfig().to_dict()
    raw.pop("max_risk_pct_per_trade")
    restored = LiveCeilingConfig.from_dict({**raw, "max_trades_per_day": 7})
    assert restored.max_trades_per_day == 7
    assert restored.max_risk_pct_per_trade == pytest.approx(0.01)
