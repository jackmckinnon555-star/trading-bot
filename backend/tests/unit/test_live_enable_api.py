"""P.91 Batch 4 — the API surface over `live_enable`:

  * `GET /api/strategies/{id}/promotion-verdict` → {status, verdict}
    with the honest `gate_label` (works in ANY mode; 404 unknown)
  * `POST /api/strategies/{id}/enable` in LIVE → 409 with the structured
    `EnableOutcome.as_dict()` (needs_confirm / needs_override / refused);
    200 + `STRATEGY_ENABLED_LIVE` on a confirmed enable
  * `POST /api/strategies/{id}/disable` in LIVE → guarded_disable
    (ramp paused + `_live` key persisted)
  * pending_review STRATEGY_ENABLE in LIVE → refused + audited
    `STRATEGY_ENABLE_REFUSED_LIVE` (never a back door around the panel)
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.api.strategies import DisableIn, EnableIn, disable_strategy, enable_strategy, promotion_verdict
from app.modules.risk.live_ceilings import LiveCeilingConfig
from app.modules.strategies.live_enable import LIVE_OVERRIDES_KEY
from app.modules.strategies.live_ramp import LiveRampAllocator
from app.modules.strategies.orchestrator import StrategyOrchestrator, StrategySlot


class _ES:
    def __init__(self, **initial):
        self.d: dict = dict(initial)

    async def get(self, key):
        return self.d.get(key)

    async def set(self, key, value):
        self.d[key] = value


class _Audit:
    def __init__(self):
        self.rows: list[tuple[str, dict]] = []

    async def record(self, *, action, user, payload):
        self.rows.append((action, payload))

    def actions(self):
        return [a for a, _ in self.rows]


class _Breaches:
    """P.91 Batch 4 review R5 — readable, empty breaker history."""

    async def range(self, *, tenant_id, window_start, window_end):
        return []


class _Strat:
    requires: list = []
    sleeve_pct = 0.1
    timeframe = "MULTI_DAY"
    requires_options_routing = False
    requires_shorting = False
    tenant_id = "default"

    def __init__(self, sid):
        self.id = sid

    def health(self):
        return {}


def _orch(*sids: str) -> StrategyOrchestrator:
    o = StrategyOrchestrator.__new__(StrategyOrchestrator)
    o.slots = {s: StrategySlot(strategy=_Strat(s), enabled=False) for s in sids}
    o.tenant_id = "default"
    return o


def _req(*, mode="LIVE", orch=None, db=None, es=None, audit=None, tmp_path=None,
         alert_ok=True):
    es = es if es is not None else _ES()
    if alert_ok:
        es.d.setdefault(
            "alert_channel_verified",
            {"channel": "slack", "at": (datetime.now(UTC) - timedelta(days=1)).isoformat()},
        )
    state = SimpleNamespace(
        settings=SimpleNamespace(mode=mode, email_reports_to=""),
        orchestrator=orch, db=db, engine_state_repo=es,
        audit_logger=audit if audit is not None else _Audit(),
        alert_sink=SimpleNamespace(slack_webhook_url="https://hooks.slack/x", email_alerts_to=""),
        live_ramp=LiveRampAllocator(), live_ceiling_config=LiveCeilingConfig(),
        risk_breaches_repo=_Breaches(), strategy_repo=None, promotion_gate=None,
        track_record_writer=SimpleNamespace(backtest_results_dir=tmp_path) if tmp_path else None,
    )
    return SimpleNamespace(app=SimpleNamespace(state=state))


# ───────────────────────── verdict endpoint ─────────────────────────


@pytest.mark.asyncio
async def test_promotion_verdict_endpoint_shape_any_mode(db, tmp_path):
    for mode in ("PAPER", "LIVE"):
        req = _req(mode=mode, orch=_orch("A"), db=db, tmp_path=tmp_path)
        out = await promotion_verdict("A", req)
        assert out["status"] == "ok"
        v = out["verdict"]
        assert v["strategy_id"] == "A" and v["mode"] == mode
        assert v["registered"] is True and v["enabled"] is False
        assert v["gate"]["allowed"] is False
        assert "not an edge claim" in v["gate_label"]
        assert v["can_enable_without_override"] is False


@pytest.mark.asyncio
async def test_promotion_verdict_unknown_is_unregistered_or_404(db, tmp_path):
    """An unknown id with a running orchestrator returns `registered: false`
    (the readiness surface renders capability-blocked strategies too);
    without an orchestrator at all it is a 404."""
    req = _req(orch=_orch("A"), db=db, tmp_path=tmp_path)
    out = await promotion_verdict("ZZZ", req)
    assert out["verdict"]["registered"] is False
    assert out["verdict"]["can_enable_without_override"] is False
    req2 = _req(orch=None, db=db, tmp_path=tmp_path)
    with pytest.raises(HTTPException) as ei:
        await promotion_verdict("ZZZ", req2)
    assert ei.value.status_code == 404


# ───────────────────────── enable in LIVE ─────────────────────────


@pytest.mark.asyncio
async def test_live_enable_409_needs_override_then_200_with_typed(db, tmp_path):
    audit = _Audit()
    req = _req(orch=_orch("A"), db=db, audit=audit, tmp_path=tmp_path)
    # no body → needs_override (gate fails on nulls) → 409 structured
    with pytest.raises(HTTPException) as ei:
        await enable_strategy("A", req, None)
    assert ei.value.status_code == 409
    d = ei.value.detail
    assert d["ok"] is False and d["status"] == "needs_override"
    assert d["reasons"][0] == "needs_override"
    assert d["verdict"]["gate"]["allowed"] is False
    assert req.app.state.orchestrator.slots["A"].enabled is False
    # override w/o typed → still 409
    with pytest.raises(HTTPException) as ei2:
        await enable_strategy("A", req, EnableIn(override=True, typed="wrong"))
    assert ei2.value.status_code == 409
    assert ei2.value.detail["reasons"][0] == "override_typed_mismatch"
    # override + typed → 200, CRITICAL audit, enabled
    out = await enable_strategy("A", req, EnableIn(override=True, typed="A", note="ok"))
    assert out["ok"] is True and out["enabled"] is True and out["override_used"] is True
    assert req.app.state.orchestrator.slots["A"].enabled is True
    assert "LIVE_PROMOTION_OVERRIDE" in audit.actions()
    assert "STRATEGY_ENABLED_LIVE" in audit.actions()
    assert req.app.state.engine_state_repo.d[LIVE_OVERRIDES_KEY]["A"]["enabled"] is True


@pytest.mark.asyncio
async def test_live_enable_unknown_404_and_alert_gate_409(db, tmp_path):
    req = _req(orch=_orch("A"), db=db, tmp_path=tmp_path)
    with pytest.raises(HTTPException) as ei:
        await enable_strategy("ZZZ", req, EnableIn(confirm=True))
    assert ei.value.status_code == 404
    req2 = _req(orch=_orch("A"), db=db, tmp_path=tmp_path, alert_ok=False)
    with pytest.raises(HTTPException) as ei2:
        await enable_strategy("A", req2, EnableIn(override=True, typed="A"))
    assert ei2.value.status_code == 409
    assert ei2.value.detail["status"] == "refused"
    assert ei2.value.detail["reasons"] == ["alert_channel_unverified"]


@pytest.mark.asyncio
async def test_live_disable_goes_through_guarded_disable(db, tmp_path):
    audit = _Audit()
    req = _req(orch=_orch("A"), db=db, audit=audit, tmp_path=tmp_path)
    await enable_strategy("A", req, EnableIn(override=True, typed="A"))
    out = await disable_strategy("A", DisableIn(reason="operator"), req)
    assert out["ok"] is True
    assert req.app.state.orchestrator.slots["A"].enabled is False
    assert req.app.state.live_ramp.states["A"].paused_at is not None
    saved = req.app.state.engine_state_repo.d[LIVE_OVERRIDES_KEY]["A"]
    assert saved["enabled"] is False
    assert "STRATEGY_DISABLED_LIVE" in audit.actions()
    with pytest.raises(HTTPException) as ei:
        await disable_strategy("ZZZ", DisableIn(reason="x"), req)
    assert ei.value.status_code == 404


@pytest.mark.asyncio
async def test_paper_enable_ignores_the_live_body(db, tmp_path):
    """Outside LIVE the body is accepted but the historical one-click path
    runs (no verdict, no audit)."""
    audit = _Audit()
    req = _req(mode="PAPER", orch=_orch("A"), db=db, audit=audit, tmp_path=tmp_path)
    out = await enable_strategy("A", req, EnableIn(confirm=False))
    assert out == {"ok": True, "enabled": True}
    assert req.app.state.orchestrator.slots["A"].enabled is True
    assert "STRATEGY_ENABLED_LIVE" not in audit.actions()


# ───────────────────────── refine back door closed ─────────────────────────


@pytest.mark.asyncio
async def test_refine_strategy_enable_refused_in_live(db, tmp_path):
    from app.api.pending_review import _apply_meta_proposal

    audit = _Audit()
    req = _req(orch=_orch("A"), db=db, audit=audit, tmp_path=tmp_path)
    row = SimpleNamespace(
        id=7, strategy_id="A", decided_reason="looks good",
        extra_json={"proposal_type": "STRATEGY_ENABLE"},
    )
    out = await _apply_meta_proposal(row, req)
    assert out["refused"] is True and out["refused_reason"] == "live_use_readiness_panel"
    assert req.app.state.orchestrator.slots["A"].enabled is False
    assert "STRATEGY_ENABLE_REFUSED_LIVE" in audit.actions()
    assert "STRATEGY_ENABLED_BY_REFINE" not in audit.actions()
    # PAPER: the same proposal enables (unchanged behaviour)
    req2 = _req(mode="PAPER", orch=_orch("A"), db=db, audit=_Audit(), tmp_path=tmp_path)
    out2 = await _apply_meta_proposal(row, req2)
    assert out2.get("refused") is not True
    assert req2.app.state.orchestrator.slots["A"].enabled is True
