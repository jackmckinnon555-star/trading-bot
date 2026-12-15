"""P.91 review B2-04 — the mode-switch contract, pinned at the unit level.

The integration tests only ever saw the env-flag blocker; these pin the
parts that would regress silently:

  * `_live_blockers` returns the SHARED evaluator's connect blockers (any
    gate, not just the env flag) and fails CLOSED when the evaluator is
    missing or raises; `fresh=True` evaluates via `is_unlocked()`.
  * `_probe_live_account_after_switch` returns a blocker for a
    blocked / non-ACTIVE / zero-equity / unreadable / missing account and
    None for a usable one.
  * `_switch_mode(..., "LIVE")` REVERTS (settings.mode + persisted mode
    restored, a second rebuild for the OLD mode, MODE_SWITCH_FAILED
    audited, HTTP 409) when the post-rebuild probe reports a blocker — and
    when the rebuild itself fails (502).

Drives the module functions with a stub `request.app.state` — no lifespan.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.api import mode as mode_mod


class _Audit:
    def __init__(self):
        self.rows: list[tuple[str, dict]] = []

    async def record(self, *, action, user, payload):
        self.rows.append((action, payload))


class _ES:
    def __init__(self):
        self.d: dict = {}

    async def set(self, k, v):
        self.d[k] = v

    async def get(self, k):
        return self.d.get(k)


def _req(state) -> SimpleNamespace:
    return SimpleNamespace(app=SimpleNamespace(state=state))


# ───────────────────────── _live_blockers ─────────────────────────


@pytest.mark.asyncio
async def test_live_blockers_reflect_any_failing_connect_gate_not_just_env():
    labels = ["Live-trading quiz passed within 30 days", "Live account usable (ACTIVE, not blocked)"]

    class _Report:
        def connect_blockers(self):
            return list(labels)

    calls = {"cached": 0, "fresh": 0}

    class _Lock:
        async def report_cached(self):
            calls["cached"] += 1
            return _Report()

        async def is_unlocked(self):
            calls["fresh"] += 1
            return _Report()

    state = SimpleNamespace(live_lock=_Lock())
    out = await mode_mod._live_blockers(_req(state))
    assert out == labels and calls == {"cached": 1, "fresh": 0}
    out2 = await mode_mod._live_blockers(_req(state), fresh=True)
    assert out2 == labels and calls == {"cached": 1, "fresh": 1}


@pytest.mark.asyncio
async def test_live_blockers_fail_closed_without_evaluator_or_on_error():
    out = await mode_mod._live_blockers(_req(SimpleNamespace(live_lock=None)))
    assert out and "not wired" in out[0]

    class _Boom:
        async def report_cached(self):
            raise RuntimeError("x")

        async def is_unlocked(self):
            raise RuntimeError("x")

    out = await mode_mod._live_blockers(_req(SimpleNamespace(live_lock=_Boom())))
    assert out and "refusing" in out[0]


# ─────────────────── _probe_live_account_after_switch ───────────────────


def _acct(**kw):
    base = dict(status="ACTIVE", trading_blocked=False, account_blocked=False, equity=12_000.0)
    base.update(kw)
    return SimpleNamespace(**base)


class _Alp:
    def __init__(self, acct=None, raise_=None):
        self._acct, self._raise = acct, raise_

    async def get_account(self):
        if self._raise:
            raise self._raise
        return self._acct


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "alp,expect",
    [
        (None, "no LIVE broker client"),
        (_Alp(raise_=RuntimeError("dns")), "probe failed"),
        (_Alp(_acct(trading_blocked=True)), "BLOCKED"),
        (_Alp(_acct(account_blocked=True)), "BLOCKED"),
        (_Alp(_acct(status="ACCOUNT_CLOSED")), "not ACTIVE"),
        (_Alp(_acct(equity=0.0)), "not positive"),
        (_Alp(_acct()), None),
    ],
)
async def test_probe_live_account_after_switch(alp, expect):
    out = await mode_mod._probe_live_account_after_switch(_req(SimpleNamespace(alpaca=alp)))
    if expect is None:
        assert out is None
    else:
        assert out is not None and expect in out


# ───────────────────────── _switch_mode LIVE revert ─────────────────────────


def _wire_settings_module(monkeypatch, *, rebuild_results: list[dict], present=True):
    """Stub `app.api.settings.soft_restart` + `resolve_trading_credentials`
    (both are imported INSIDE `_switch_mode`)."""
    from app.api import settings as settings_mod

    calls: list[str] = []

    async def _soft_restart(request):
        calls.append((request.app.state.settings.mode or "").upper())
        return rebuild_results.pop(0) if rebuild_results else {"ok": True, "rebuilt": True}

    def _resolve(settings, mode):
        return SimpleNamespace(present=present)

    monkeypatch.setattr(settings_mod, "soft_restart", _soft_restart)
    monkeypatch.setattr(settings_mod, "resolve_trading_credentials", _resolve)
    return calls


@pytest.mark.asyncio
async def test_switch_to_live_reverts_when_post_rebuild_probe_blocks(monkeypatch):
    calls = _wire_settings_module(
        monkeypatch,
        rebuild_results=[{"ok": True, "rebuilt": True}, {"ok": True, "rebuilt": True}],
    )
    es, audit = _ES(), _Audit()
    await es.set("mode", "PAPER")
    state = SimpleNamespace(
        settings=SimpleNamespace(mode="PAPER"),
        engine_state_repo=es,
        audit_logger=audit,
        alpaca=_Alp(_acct(trading_blocked=True)),   # the LIVE probe → blocked
        live_lock=None,
    )
    with pytest.raises(HTTPException) as ei:
        await mode_mod._switch_mode(_req(state), "LIVE")
    assert ei.value.status_code == 409
    assert "reverted to PAPER" in str(ei.value.detail)
    # settings + persisted mode restored
    assert state.settings.mode == "PAPER"
    assert es.d["mode"] == "PAPER"
    # rebuild ran for LIVE, then AGAIN for the reverted PAPER
    assert calls == ["LIVE", "PAPER"]
    acts = [a for a, _ in audit.rows]
    assert "MODE_SWITCH_FAILED" in acts and "MODE_SWITCHED" not in acts
    payload = next(p for a, p in audit.rows if a == "MODE_SWITCH_FAILED")
    assert payload["attempted_mode"] == "LIVE" and payload["old_mode"] == "PAPER"
    assert "BLOCKED" in payload["reason"]


@pytest.mark.asyncio
async def test_switch_to_live_reverts_when_rebuild_fails(monkeypatch):
    calls = _wire_settings_module(
        monkeypatch,
        rebuild_results=[{"ok": False, "rebuilt": False, "reason": "no_credentials"},
                         {"ok": True, "rebuilt": True}],
    )
    es, audit = _ES(), _Audit()
    await es.set("mode", "PAPER")
    state = SimpleNamespace(
        settings=SimpleNamespace(mode="PAPER"), engine_state_repo=es,
        audit_logger=audit, alpaca=_Alp(_acct()), live_lock=None,
    )
    with pytest.raises(HTTPException) as ei:
        await mode_mod._switch_mode(_req(state), "LIVE")
    assert ei.value.status_code == 502
    assert state.settings.mode == "PAPER" and es.d["mode"] == "PAPER"
    assert calls == ["LIVE", "PAPER"]


@pytest.mark.asyncio
async def test_switch_to_live_succeeds_when_probe_ok_and_invalidates_lock(monkeypatch):
    calls = _wire_settings_module(monkeypatch, rebuild_results=[{"ok": True, "rebuilt": True}])
    es, audit = _ES(), _Audit()
    inval = {"n": 0}

    class _Lock:
        def invalidate(self):
            inval["n"] += 1

    state = SimpleNamespace(
        settings=SimpleNamespace(mode="PAPER"), engine_state_repo=es,
        audit_logger=audit, alpaca=_Alp(_acct()), live_lock=_Lock(),
    )
    out = await mode_mod._switch_mode(_req(state), "LIVE")
    assert out["ok"] is True and out["new_mode"] == "LIVE"
    assert state.settings.mode == "LIVE" and es.d["mode"] == "LIVE"
    assert calls == ["LIVE"]
    assert inval["n"] == 1, "the executor's cached gate report must be dropped after a LIVE rebuild"
    assert [a for a, _ in audit.rows] == ["MODE_SWITCHED"]


@pytest.mark.asyncio
async def test_switch_to_live_refused_409_without_live_slot_key(monkeypatch):
    calls = _wire_settings_module(monkeypatch, rebuild_results=[], present=False)
    state = SimpleNamespace(
        settings=SimpleNamespace(mode="PAPER"), engine_state_repo=_ES(),
        audit_logger=_Audit(), alpaca=None, live_lock=None,
    )
    with pytest.raises(HTTPException) as ei:
        await mode_mod._switch_mode(_req(state), "LIVE")
    assert ei.value.status_code == 409
    assert "LIVE account" in str(ei.value.detail)
    assert calls == [] and state.settings.mode == "PAPER"
