"""P.51 — GET /api/thoughts handler tests.

The handler merges the orchestrator's registered slots (enabled flag,
never-thought strategies surface with thought: null) with the trace's
latest per-strategy summaries, plus a newest-first filtered stream.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.api.thoughts import thoughts
from app.modules.strategies.thought_trace import ENGINE_VAR, ThoughtTrace


def _request(state) -> SimpleNamespace:
    return SimpleNamespace(app=SimpleNamespace(state=state))


def _state(trace, slots=None) -> SimpleNamespace:
    orch = SimpleNamespace(slots=slots or {}) if slots is not None else None
    return SimpleNamespace(thought_trace=trace, orchestrator=orch)


def _slot(enabled: bool = True) -> SimpleNamespace:
    return SimpleNamespace(enabled=enabled)


@pytest.mark.asyncio
async def test_empty_trace_returns_registered_strategies_with_null_thought():
    tr = ThoughtTrace(maxlen=100)
    body = await thoughts(
        _request(_state(tr, slots={"MOMENTUM_V2": _slot(), "ORB": _slot(False)}))
    )
    assert body["status"] == "ok"
    assert body["stream"] == []
    assert body["max_seq"] == 0
    by_id = {s["strategy_id"]: s for s in body["strategies"]}
    assert by_id["MOMENTUM_V2"]["thought"] is None
    assert by_id["MOMENTUM_V2"]["enabled"] is True
    assert by_id["ORB"]["enabled"] is False


@pytest.mark.asyncio
async def test_summary_powers_strategy_line_and_engine_excluded():
    tr = ThoughtTrace(maxlen=100)
    tr.record("MOMENTUM_V2", "summary", "scanned 18 · no entry")
    tr.record("ENGINE", "info", "outside RTH — sleeping")
    body = await thoughts(_request(_state(tr, slots={"MOMENTUM_V2": _slot()})))
    by_id = {s["strategy_id"]: s for s in body["strategies"]}
    assert by_id["MOMENTUM_V2"]["thought"]["text"] == "scanned 18 · no entry"
    assert by_id["MOMENTUM_V2"]["stale_s"] is not None
    assert by_id["MOMENTUM_V2"]["stale_s"] < 10
    # ENGINE is a pseudo-strategy: stream-only, never a strategy line.
    assert "ENGINE" not in by_id
    assert any(t["strategy_id"] == "ENGINE" for t in body["stream"])


@pytest.mark.asyncio
async def test_stream_newest_first_with_filters():
    tr = ThoughtTrace(maxlen=100)
    tr.record("A", "skip", "AAPL spread 12bps > 10 cap", symbol="AAPL")
    tr.record("B", "gate", "regime BEAR not in whitelist")
    tr.record("A", "emit", "submitted AAPL BUY", symbol="AAPL")
    body = await thoughts(_request(_state(tr)), strategy="A")
    assert [t["text"] for t in body["stream"]] == [
        "submitted AAPL BUY",
        "AAPL spread 12bps > 10 cap",
    ]
    body = await thoughts(_request(_state(tr)), kind="gate")
    assert [t["strategy_id"] for t in body["stream"]] == ["B"]


@pytest.mark.asyncio
async def test_engine_filter_and_baseline_tag():
    tr = ThoughtTrace(maxlen=100)
    tr.record("S", "skip", "primary-side", symbol="X")
    token = ENGINE_VAR.set("baseline")
    try:
        tr.record("S", "skip", "baseline-side", symbol="X")
    finally:
        ENGINE_VAR.reset(token)
    body = await thoughts(_request(_state(tr)), engine="primary")
    assert [t["text"] for t in body["stream"]] == ["primary-side"]
    body = await thoughts(_request(_state(tr)), engine="baseline")
    assert [t["text"] for t in body["stream"]] == ["baseline-side"]


@pytest.mark.asyncio
async def test_limit_clamped():
    tr = ThoughtTrace(maxlen=2000)
    for i in range(1200):
        tr.record("S", "info", f"t{i}")
    body = await thoughts(_request(_state(tr)), limit=999999)
    assert len(body["stream"]) == 1000  # clamp ceiling
    body = await thoughts(_request(_state(tr)), limit=-5)
    assert len(body["stream"]) == 1  # clamp floor


@pytest.mark.asyncio
async def test_since_seq_incremental():
    tr = ThoughtTrace(maxlen=100)
    tr.record("S", "info", "old")
    cut = tr.max_seq
    tr.record("S", "info", "new")
    body = await thoughts(_request(_state(tr)), since_seq=cut)
    assert [t["text"] for t in body["stream"]] == ["new"]
    assert body["max_seq"] == cut + 1


@pytest.mark.asyncio
async def test_no_orchestrator_still_serves_summaries():
    tr = ThoughtTrace(maxlen=100)
    tr.record("LONER", "summary", "blocked: no broker")
    state = SimpleNamespace(thought_trace=tr)  # no orchestrator attr
    body = await thoughts(_request(state))
    by_id = {s["strategy_id"]: s for s in body["strategies"]}
    assert by_id["LONER"]["thought"]["text"] == "blocked: no broker"
    assert by_id["LONER"]["enabled"] is True  # default when unknown


@pytest.mark.asyncio
async def test_blocked_strategies_surface_with_reason():
    """P.55 — capability-skipped strategies appear with their
    blocked_reason (they never enter orchestrator.slots, so they were
    invisible before); registered strategies carry None."""
    tr = ThoughtTrace(maxlen=100)
    state = SimpleNamespace(
        thought_trace=tr,
        orchestrator=SimpleNamespace(slots={"MOMENTUM_V2": _slot()}),
        registration_report=SimpleNamespace(
            skipped={"LLM_EVENT": "needs Anthropic key — add in Settings"},
            disabled={},
        ),
    )
    body = await thoughts(_request(state))
    by_id = {s["strategy_id"]: s for s in body["strategies"]}
    assert (
        by_id["LLM_EVENT"]["blocked_reason"]
        == "needs Anthropic key — add in Settings"
    )
    assert by_id["LLM_EVENT"]["enabled"] is False
    assert by_id["LLM_EVENT"]["thought"] is None
    assert by_id["MOMENTUM_V2"]["blocked_reason"] is None


@pytest.mark.asyncio
async def test_promotion_disabled_strategy_carries_gate_reason():
    tr = ThoughtTrace(maxlen=100)
    state = SimpleNamespace(
        thought_trace=tr,
        orchestrator=SimpleNamespace(
            slots={"MOMENTUM_V2": _slot(enabled=False)}
        ),
        registration_report=SimpleNamespace(
            skipped={},
            disabled={"MOMENTUM_V2": ["no_backtest_sharpe"]},
        ),
    )
    body = await thoughts(_request(state))
    by_id = {s["strategy_id"]: s for s in body["strategies"]}
    assert by_id["MOMENTUM_V2"]["blocked_reason"] == (
        "awaiting promotion gate: no_backtest_sharpe"
    )


@pytest.mark.asyncio
async def test_invalid_kind_returns_400():
    from fastapi import HTTPException

    tr = ThoughtTrace(maxlen=100)
    with pytest.raises(HTTPException) as exc:
        await thoughts(_request(_state(tr)), kind="bogus")
    assert exc.value.status_code == 400
    assert "bogus" in exc.value.detail


@pytest.mark.asyncio
async def test_invalid_engine_returns_400():
    from fastapi import HTTPException

    tr = ThoughtTrace(maxlen=100)
    with pytest.raises(HTTPException) as exc:
        await thoughts(_request(_state(tr)), engine="quantum")
    assert exc.value.status_code == 400
    assert "quantum" in exc.value.detail
