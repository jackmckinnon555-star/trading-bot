"""P.101 adversarial review — money-path findings.

  * M1 — the in-process enforcer that re-checks an armed strategy with no
    arming record must not overwrite a stand-down (operator or automated)
    that lands while its gate is being computed, and must not stand down an
    arming that is still being written.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.modules.strategies import live_enable as le
from app.modules.strategies.live_enable import (
    LIVE_OVERRIDES_KEY,
    enforce_live_override_expiry,
    guarded_disable,
)
from tests.unit.test_live_boot_replay import _ES, _orch, _state, _Strat


def _allowing_verdict():
    return SimpleNamespace(gate_allowed=True, gate={"reasons": []})


def _refusing_verdict():
    return SimpleNamespace(gate_allowed=False, gate={"reasons": ["paper_trades<30"]})


@pytest.mark.asyncio
async def test_operator_disable_during_the_gate_check_is_not_overwritten(monkeypatch, tmp_path):
    es = _ES(**{LIVE_OVERRIDES_KEY: {}})
    st = _state(orch=_orch(_Strat("A"), enabled=True), es=es, tmp_path=tmp_path)
    st.settings.mode = "LIVE"

    async def verdict(state, sid, **kw):
        # The operator presses disable while the enforcer awaits the gate.
        await guarded_disable(state, sid, reason="manual", user="operator")
        return _allowing_verdict()

    monkeypatch.setattr(le, "live_verdict", verdict)
    await enforce_live_override_expiry(st)
    assert st.orchestrator.slots["A"].enabled is False
    assert es.d[LIVE_OVERRIDES_KEY]["A"]["enabled"] is False


@pytest.mark.asyncio
async def test_automated_standdown_during_the_gate_check_is_not_re_armed_on_file(monkeypatch, tmp_path):
    es = _ES(**{LIVE_OVERRIDES_KEY: {}})
    st = _state(orch=_orch(_Strat("A"), enabled=True), es=es, tmp_path=tmp_path)
    st.settings.mode = "LIVE"

    async def verdict(state, sid, **kw):
        # A Tier-3 cut: in-memory disable; no record exists so nothing is written.
        state.orchestrator.disable(sid, reason="lifecycle_auto_disable")
        return _allowing_verdict()

    monkeypatch.setattr(le, "live_verdict", verdict)
    await enforce_live_override_expiry(st)
    assert st.orchestrator.slots["A"].enabled is False
    rec = (es.d.get(LIVE_OVERRIDES_KEY) or {}).get("A")
    assert not (isinstance(rec, dict) and rec.get("enabled")), rec


@pytest.mark.asyncio
async def test_an_arming_still_being_written_is_not_stood_down(monkeypatch, tmp_path):
    es = _ES(**{LIVE_OVERRIDES_KEY: {}})
    st = _state(orch=_orch(_Strat("A"), enabled=True), es=es, tmp_path=tmp_path)
    st.settings.mode = "LIVE"

    async def verdict(state, sid, **kw):
        return _refusing_verdict()

    monkeypatch.setattr(le, "live_verdict", verdict)
    le._arming_inflight(es).add("A")
    try:
        out = await enforce_live_override_expiry(st)
    finally:
        le._arming_inflight(es).discard("A")
    assert st.orchestrator.slots["A"].enabled is True
    assert out.get("A") != "stood_down_unrecorded"


@pytest.mark.asyncio
async def test_a_record_written_during_the_gate_check_prevents_the_standdown(monkeypatch, tmp_path):
    es = _ES(**{LIVE_OVERRIDES_KEY: {}})
    st = _state(orch=_orch(_Strat("A"), enabled=True), es=es, tmp_path=tmp_path)
    st.settings.mode = "LIVE"

    async def verdict(state, sid, **kw):
        es.d[LIVE_OVERRIDES_KEY] = {"A": {"enabled": True, "override": True, "at": "x"}}
        return _refusing_verdict()

    monkeypatch.setattr(le, "live_verdict", verdict)
    out = await enforce_live_override_expiry(st)
    assert out.get("A") != "stood_down_unrecorded"
    assert st.orchestrator.slots["A"].enabled is True


@pytest.mark.asyncio
async def test_guarded_enable_marks_the_arming_in_flight_until_the_record_lands(monkeypatch, tmp_path):
    es = _ES(**{LIVE_OVERRIDES_KEY: {}})
    st = _state(orch=_orch(_Strat("A"), enabled=False), es=es, tmp_path=tmp_path)
    st.settings.mode = "LIVE"
    seen: list[bool] = []
    real_persist = le._persist_live_override

    async def spy(state, sid, entry):
        seen.append(sid in le._arming_inflight(es))
        return await real_persist(state, sid, entry)

    async def verdict(state, sid, **kw):
        return SimpleNamespace(registered=True, structural_blockers=[], alert={"ok": True},
                               gate_allowed=True, gate={"reasons": []}, ramp={"week1_pct": 0.25})

    monkeypatch.setattr(le, "live_verdict", verdict)
    monkeypatch.setattr(le, "_persist_live_override", spy)
    await le.guarded_enable(st, "A", confirm=True, user="operator")
    assert seen and seen[0] is True
    assert "A" not in le._arming_inflight(es)


# ───────────────────────── M3 — a LIVE kill keeps another mode's kill ─────────────────────────


@pytest.mark.asyncio
async def test_a_live_kill_written_over_a_paper_kill_keeps_the_paper_kill():
    from app.api.settings import kill_row_applies_to_mode
    from tests.unit.test_p100_verify_kill import _ES as _KES
    from tests.unit.test_p100_verify_kill import _Broker, _ks, _Repo

    es = _KES()
    paper = _ks(_Broker(), _Repo([]), mode="PAPER", es=es)
    await paper.engage(reason="DAILY_LOSS_5PCT")
    # The PAPER kill is carried into LIVE on a mode switch and re-saved there.
    live = _ks(_Broker(), _Repo([]), mode="LIVE", es=es)
    await live._persist_kill_state("DAILY_LOSS_5PCT")
    row = es.d["kill_paused"]
    assert row["mode"] == "LIVE" and row["killed"] is True
    assert kill_row_applies_to_mode(row, "PAPER") is True
    # Lifting LIVE (in LIVE) must leave PAPER's kill in place.
    live._killed = True
    await live.reset()
    row = es.d["kill_paused"]
    assert kill_row_applies_to_mode(row, "LIVE") is False
    assert kill_row_applies_to_mode(row, "PAPER") is True


# ───────────────────────── M5 — true-up for rows the stream already flipped ─────────────────────────


@pytest.mark.asyncio
async def test_an_entered_row_whose_order_later_filled_is_trued_up(db):
    from app.modules.executor.reconciler import Reconciler
    from tests.unit.test_p80_fill_sync import _Alpaca, _open_pending_trade, _parent
    from tests.unit.test_p100_verify_entry_fill_trueup import _Recorder

    trades, tid = await _open_pending_trade(db)
    # The stream delivered one partial (row flipped to ENTERED) and went quiet;
    # the order has since filled completely.
    await trades.update_fields(tid, sm_state="ENTERED")
    alpaca = _Alpaca(orders=[_parent("ord-123", legs=[])], positions=[SimpleNamespace(symbol="AAPL")])
    rec = Reconciler(alpaca=alpaca, trades=trades)
    hook = _Recorder()
    rec.on_entry_fill = hook
    await rec.run_once()
    assert hook.calls == [("ord-123", pytest.approx(333.91), 223, False)]


# ───────────────────────── M2 — the spend prune holds the recorder's lock ─────────────────────────


def test_the_llm_governor_prune_reads_and_writes_under_the_spend_lock():
    import inspect

    from app import lifespan

    src = inspect.getsource(lifespan)
    start = src.index("async def _run_llm_governor")
    body = src[start:src.index("decision = llm_cost_governor.decide(", start)]
    lock_at = body.index("async with _spend_lock:")
    assert lock_at < body.index('engine_state_repo.get("llm_spend_daily")')
    assert lock_at < body.index('engine_state_repo.set("llm_spend_daily"')


# ───────────────────────── M1 follow-ups from the review of the fix ─────────────────────────


@pytest.mark.asyncio
async def test_an_armed_strategy_whose_record_says_disabled_is_still_checked(monkeypatch, tmp_path):
    # Disabled earlier; a later re-arm's record write failed, so the slot is
    # armed while the unchanged record still says disabled.
    es = _ES(**{LIVE_OVERRIDES_KEY: {"A": {"enabled": False, "at": "x"}}})
    st = _state(orch=_orch(_Strat("A"), enabled=True), es=es, tmp_path=tmp_path)
    st.settings.mode = "LIVE"

    async def verdict(state, sid, **kw):
        return _refusing_verdict()

    monkeypatch.setattr(le, "live_verdict", verdict)
    out = await enforce_live_override_expiry(st)
    assert out.get("A") == "stood_down_unrecorded"
    assert st.orchestrator.slots["A"].enabled is False


@pytest.mark.asyncio
async def test_an_arming_that_starts_during_the_record_reread_is_not_stood_down(monkeypatch, tmp_path):
    class _HookES(_ES):
        n = 0

        async def get(self, key):
            if key == LIVE_OVERRIDES_KEY:
                self.n += 1
                if self.n == 2:          # the re-read under the lock
                    le._arming_inflight(self).add("A")
            return self.d.get(key)

    es = _HookES(**{LIVE_OVERRIDES_KEY: {}})
    st = _state(orch=_orch(_Strat("A"), enabled=True), es=es, tmp_path=tmp_path)
    st.settings.mode = "LIVE"

    async def verdict(state, sid, **kw):
        return _refusing_verdict()

    monkeypatch.setattr(le, "live_verdict", verdict)
    try:
        out = await enforce_live_override_expiry(st)
    finally:
        le._arming_inflight(es).discard("A")
    assert out.get("A") != "stood_down_unrecorded"
    assert st.orchestrator.slots["A"].enabled is True
