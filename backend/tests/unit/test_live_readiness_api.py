"""P.91 Batch 6 — `GET /api/live-readiness` (the endpoint, not the evaluator).

The aggregator's own semantics are pinned in
`test_p91_live_readiness_report.py`; what matters here is the CONTRACT the
Go LIVE panel depends on:

  * it answers in EVERY mode (a PAPER operator must be able to see the whole
    LIVE path before switching),
  * a broken evaluator surfaces as a 503 — never as a cheerful "ready" —
    because the panel renders "nothing is armed while this is unknown"
    off that failure,
  * the payload always carries the honesty label for the per-strategy
    verdict, and
  * every write endpoint invalidates BOTH the lock's cached report and the
    readiness cache, so the operator sees the effect of what they just did
    rather than the state before it.

The handlers are called directly with a SimpleNamespace `app.state` — the
same harness shape `test_thoughts_endpoint.py` uses — so these stay fast.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.api import live_readiness as api
from app.modules.executor.live_trading_lock import Gate, LiveLockReport
from app.modules.executor.live_readiness import invalidate_cache


# Use the REAL Gate / LiveLockReport dataclasses so this test can never
# drift from the shape the aggregator actually consumes.
def _gate(key, passing=True, required=True):
    return Gate(
        key=key,
        label=key.replace("_", " "),
        passing=passing,
        hint="",
        required_for_connect=required,
    )


class _Lock:
    """Records invalidation so the write endpoints can be checked."""

    def __init__(self, gates=None, raises=False):
        self._gates = gates or []
        self._raises = raises
        self.invalidated = 0

    async def is_unlocked(self):
        if self._raises:
            raise RuntimeError("lock exploded")
        return LiveLockReport(
            unlocked=all(g.passing for g in self._gates),
            failed=[g.label for g in self._gates if not g.passing],
            details={},
            gates=list(self._gates),
        )

    async def report_cached(self):
        # The readiness aggregator reads through the lock's 30s cache.
        return await self.is_unlocked()

    def invalidate(self):
        self.invalidated += 1


class _Repo:
    def __init__(self, data=None):
        self.data = dict(data or {})

    async def get(self, key):
        return self.data.get(key)

    async def set(self, key, value):
        self.data[key] = value


def _gates(all_pass=True):
    return [
        _gate("env", all_pass),
        _gate("key", all_pass),
        _gate("unlock_flag", False, required=False),
        _gate("quiz", all_pass),
        _gate("kill_flag", all_pass),
        _gate("account", all_pass),
    ]


def _request(**kw):
    base = dict(
        settings=SimpleNamespace(mode="PAPER"),
        live_lock=_Lock(_gates()),
        engine_state_repo=_Repo(),
        alpaca=None,
        orchestrator=None,
        live_ceiling_config=None,
        live_ramp=None,
        trades_repo=None,
        audit_logger=None,
    )
    base.update(kw)
    state = SimpleNamespace(**base)
    return SimpleNamespace(app=SimpleNamespace(state=state))


@pytest.fixture(autouse=True)
def _clear_cache():
    invalidate_cache()
    yield
    invalidate_cache()


# ────────────────────────────── the report ──────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["DEMO", "PAPER", "LIVE"])
async def test_report_answers_in_every_mode(mode):
    """The panel is deliberately visible before the operator switches — a
    DEMO/PAPER operator has to be able to see what LIVE will demand."""
    req = _request(settings=SimpleNamespace(mode=mode))
    out = await api.live_readiness_report(req)
    assert out["status"] == "ok"
    assert out["mode"] == mode
    # the two answers are separate: connect-ready is not orders-ready
    assert "connect_ready" in out and "orders_ready" in out


@pytest.mark.asyncio
async def test_report_carries_the_honesty_label():
    out = await api.live_readiness_report(_request())
    note = out["honesty_note"]
    assert "PAPER-CONSISTENCY" in note.upper()
    assert "NOT" in note.upper() and "edge" in note.lower()
    assert "DSR" in note


@pytest.mark.asyncio
async def test_no_live_key_is_not_ready_and_names_the_blocker():
    """No verified LIVE key → the key gate fails → cannot connect, and the
    blocker is named rather than left as a bare false."""
    gates = _gates()
    for g in gates:
        if g.key == "key":
            g.passing = False
    req = _request(live_lock=_Lock(gates))
    out = await api.live_readiness_report(req)
    assert out["connect_ready"] is False
    assert out["orders_ready"] is False
    assert any("key" in b.lower() for b in out["blockers"])


@pytest.mark.asyncio
async def test_unverified_key_leaves_the_account_unknown_not_zero():
    """A key saved but never verified means no profile — the panel must get
    `None`, not a fabricated zero-equity account."""
    out = await api.live_readiness_report(_request())
    assert out["account"]["profile"] is None
    assert out["account"]["source"] == "none"


@pytest.mark.asyncio
async def test_a_broken_evaluator_is_a_503_never_a_ready_payload(monkeypatch):
    async def _boom(_state, **_kw):
        raise RuntimeError("aggregator exploded")

    monkeypatch.setattr(
        "app.modules.executor.live_readiness.build_live_readiness", _boom
    )
    with pytest.raises(HTTPException) as exc:
        await api.live_readiness_report(_request())
    assert exc.value.status_code == 503
    assert exc.value.detail["error"] == "readiness_unavailable"


# ───────────────────────── cache invalidation ─────────────────────────


@pytest.mark.asyncio
async def test_arm_today_invalidates_both_caches(tmp_path, monkeypatch):
    """Arming has to be visible on the very next poll — a stale readiness
    report that still says "not armed" is how an operator double-arms or
    concludes the button is broken."""
    from app.modules.executor import live_trading_lock as ltl

    monkeypatch.setattr(ltl, "UNLOCK_FLAG", tmp_path / "unlocked.flag")
    lock = _Lock(_gates())
    req = _request(live_lock=lock)

    # warm the readiness cache first
    first = await api.live_readiness_report(req)
    assert first["cached"] is False
    assert (await api.live_readiness_report(req))["cached"] is True

    out = await api.arm_today(req)
    assert out["ok"] is True
    assert lock.invalidated >= 1
    # the readiness cache was dropped too — the next read is fresh
    assert (await api.live_readiness_report(req))["cached"] is False
