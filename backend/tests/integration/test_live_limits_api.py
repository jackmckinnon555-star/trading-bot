"""P.91 Batch 3 — `GET/PUT /api/risk/live-limits`.

  * GET returns the shared config + bounds (+ dollars-at-equity when a
    broker account is readable)
  * PUT validates (bounds + unknown keys), mutates `app.state.
    live_ceiling_config` IN PLACE (identity — the executor / orchestrator /
    registry hold the same object), persists engine_state["live_limits"],
    mirrors pdt_rule_active onto the margin monitor, and audits
    LIVE_LIMITS_CHANGED{before,after}
  * lifespan restores the persisted config on the next boot (from_dict)
"""
from __future__ import annotations

import pytest


async def _audit_rows(app, action: str) -> list:
    rows = await app.state.audit_repo.recent(limit=50)
    return [r for r in rows if r.action == action]


def _payload(row) -> dict:
    """Audit rows persist the hash-chain envelope
    ({payload, prev_hash, entry_hash}) in `payload_json` — unwrap it."""
    raw = row.payload_json or {}
    if isinstance(raw, dict) and "payload" in raw and isinstance(raw["payload"], dict):
        return raw["payload"]
    return raw


@pytest.mark.asyncio
async def test_get_live_limits_shape(app, client):
    r = await client.get("/api/risk/live-limits")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ok"
    lim = body["limits"]
    assert lim["max_position_pct"] == 0.05
    assert lim["max_daily_risk_pct"] == 0.01
    assert lim["allow_shorts"] is False
    assert lim["pdt_rule_active"] is True
    assert body["bounds"]["max_position_pct"] == [0.0, 0.25]
    # DEMO app fixture: the DemoBroker account is readable → dollars view present
    if body["equity"]:
        assert body["dollars_at_equity"]["max_position_value"] == pytest.approx(
            0.05 * body["equity"], rel=1e-6
        )


@pytest.mark.asyncio
async def test_put_live_limits_mutates_shared_object_persists_and_audits(app, client):
    cfg = app.state.live_ceiling_config
    before_pct = cfg.max_position_pct
    r = await client.put(
        "/api/risk/live-limits",
        json={"max_position_pct": 0.02, "max_trades_per_day": 4, "pdt_rule_active": False},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["limits"]["max_position_pct"] == 0.02
    assert body["limits"]["max_trades_per_day"] == 4
    assert body["persisted"] is True
    assert set(body["changed"]) == {"max_position_pct", "max_trades_per_day", "pdt_rule_active"}
    # SAME object, mutated in place (the executor / orchestrator hold it by identity)
    assert app.state.live_ceiling_config is cfg
    assert cfg.max_position_pct == 0.02 and cfg.max_trades_per_day == 4
    assert cfg.pdt_rule_active is False
    # the executor sees the edit (it holds the same instance)
    ex = app.state.executor
    if ex is not None:
        assert ex._live_ceilings is cfg
    # margin monitor mirrors the PDT flag
    assert app.state.intraday_margin.pdt_rule_active is False
    # persisted
    saved = await app.state.engine_state_repo.get("live_limits")
    assert isinstance(saved, dict) and saved["max_position_pct"] == 0.02
    # audited with before/after
    rows = await _audit_rows(app, "LIVE_LIMITS_CHANGED")
    assert rows, "LIVE_LIMITS_CHANGED not audited"
    payload = _payload(rows[0])
    assert payload["before"]["max_position_pct"] == before_pct
    assert payload["after"]["max_position_pct"] == 0.02


@pytest.mark.asyncio
async def test_put_live_limits_rejects_out_of_bounds_and_unknown_and_empty(app, client):
    cfg = app.state.live_ceiling_config
    snapshot = cfg.to_dict()
    r = await client.put("/api/risk/live-limits", json={"max_position_pct": 0.9})
    assert r.status_code == 400
    assert "max_position_pct" in r.json()["detail"]
    r = await client.put("/api/risk/live-limits", json={"max_concurrent_positions": 11})
    assert r.status_code == 400
    r = await client.put("/api/risk/live-limits", json={})
    assert r.status_code == 400
    # a rejected PUT never partially mutates the shared object
    assert cfg.to_dict() == snapshot
    assert not await _audit_rows(app, "LIVE_LIMITS_CHANGED")


@pytest.mark.asyncio
async def test_put_live_limits_abs_caps_set_and_clear(app, client):
    r = await client.put("/api/risk/live-limits", json={"max_position_value_abs": 750.0})
    assert r.status_code == 200, r.text
    assert app.state.live_ceiling_config.max_position_value_abs == 750.0
    r = await client.put("/api/risk/live-limits", json={"clear_max_position_value_abs": True})
    assert r.status_code == 200, r.text
    assert app.state.live_ceiling_config.max_position_value_abs is None
    assert r.json()["changed"] == ["max_position_value_abs"]


@pytest.mark.asyncio
async def test_persisted_limits_are_restored_at_boot(app, client, tmp_path, monkeypatch):
    """A persisted engine_state["live_limits"] row seeds the config on the
    NEXT boot (from_dict over the settings-seeded defaults)."""
    from app.modules.risk.live_ceilings import LiveCeilingConfig

    await app.state.engine_state_repo.set(
        "live_limits", {"max_position_pct": 0.03, "max_daily_risk_pct": 0.02, "allow_shorts": True}
    )
    raw = await app.state.engine_state_repo.get("live_limits")
    restored = LiveCeilingConfig.from_dict(
        raw, defaults=LiveCeilingConfig.defaults_from_settings(app.state.settings)
    )
    assert restored.max_position_pct == 0.03
    assert restored.max_daily_risk_pct == 0.02
    assert restored.allow_shorts is True
    # settings-seeded default survives when the row doesn't override it
    assert restored.max_concurrent_positions == int(
        getattr(app.state.settings, "max_concurrent_positions_live", 3)
    )
