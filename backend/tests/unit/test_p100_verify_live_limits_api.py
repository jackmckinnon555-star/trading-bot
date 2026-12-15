"""P.100 verification V16 — PUT /api/risk/live-limits can set the per-trade cap.

The field was missing from `LiveLimitsIn`, so the operator's PUT was
silently dropped (200 + persisted, cap unchanged), or 400'd when it was the
only field. Unknown keys are now rejected instead of being ignored.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.api.risk import LiveLimitsIn, _limits_payload, put_live_limits
from app.modules.risk.live_ceilings import LiveCeilingConfig


class _ES:
    def __init__(self):
        self.d = {}

    async def set(self, k, v):
        self.d[k] = v


def _request(cfg, es):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        live_ceiling_config=cfg, engine_state_repo=es, audit_logger=None,
        intraday_margin=None, settings=SimpleNamespace(mode="PAPER"), alpaca=None,
    )))


@pytest.mark.asyncio
async def test_the_per_trade_cap_alone_is_applied_and_persisted():
    cfg, es = LiveCeilingConfig(), _ES()
    out = await put_live_limits(LiveLimitsIn(max_risk_pct_per_trade=0.0025), _request(cfg, es))
    assert cfg.max_risk_pct_per_trade == pytest.approx(0.0025)
    assert es.d["live_limits"]["max_risk_pct_per_trade"] == pytest.approx(0.0025)
    assert out["limits"]["max_risk_pct_per_trade"] == pytest.approx(0.0025)


@pytest.mark.asyncio
async def test_the_per_trade_cap_is_bounded():
    with pytest.raises(HTTPException) as ei:
        await put_live_limits(LiveLimitsIn(max_risk_pct_per_trade=0.2),
                              _request(LiveCeilingConfig(), _ES()))
    assert ei.value.status_code == 400


def test_an_unknown_key_is_rejected_not_dropped():
    with pytest.raises(ValidationError):
        LiveLimitsIn.model_validate({"max_risk_pct_per_trad": 0.002})


def test_the_bounds_payload_names_the_field():
    assert _limits_payload(LiveCeilingConfig(), None)["bounds"]["max_risk_pct_per_trade"] == [0.0, 0.05]
