"""P.97 B2 — the scheduled sleeve-reallocation pass.

`SleeveAllocator.recompute()` had zero callers since the pivot plan;
`run_sleeve_reallocation` is the weekly loop body that finally calls it
and APPLIES the result to `slot.strategy.sleeve_pct` (the field the
sizer reads). Operator-authorized Sep 1 2026 (explicit reversal of the
P.84 flat-allocation choice).

Pins:
  * a negative-Sharpe strategy with a full sample gets its sleeve CUT;
  * the applied sleeve NEVER exceeds the class-default (design) sleeve
    — the loop can only cut relative to design, matching the sizer's
    [0,1] relative-to-base clamp;
  * operator locks win over performance;
  * a strategy below min_trades_per_strategy is SKIPPED (sleeve
    untouched — thin evidence is not punished);
  * an ACTIVE DrawdownThrottle tier makes the whole pass a no-op;
  * an exception mid-pass leaves every sleeve untouched (fail-safe);
  * the applied changes land in one SLEEVE_REALLOCATED audit row.
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from app.modules.strategies.sleeve_realloc import run_sleeve_reallocation


class _StratA:
    sleeve_pct = 0.08

    def __init__(self) -> None:
        self.id = "STRAT_A"


class _StratB:
    sleeve_pct = 0.08

    def __init__(self) -> None:
        self.id = "STRAT_B"


class _RecordingAudit:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def record(self, **kw: Any) -> None:
        self.calls.append(kw)


class _FakeEngineState:
    def __init__(self, data: dict | None = None) -> None:
        self.data = dict(data or {})

    async def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    async def set(self, key: str, value: Any) -> None:
        self.data[key] = value


def _state(*, pnls: dict[str, list[float]], throttle_state: dict | None = None):
    from app.modules.strategies.sleeve_allocator import SleeveAllocator

    slots = {
        "STRAT_A": SimpleNamespace(strategy=_StratA()),
        "STRAT_B": SimpleNamespace(strategy=_StratB()),
    }
    return SimpleNamespace(
        orchestrator=SimpleNamespace(slots=slots),
        sleeve_allocator=SleeveAllocator(),
        conviction_gate=SimpleNamespace(last_pnls=pnls),
        audit_logger=_RecordingAudit(),
        engine_state_repo=_FakeEngineState(
            {"drawdown_throttle_state": throttle_state}
            if throttle_state is not None
            else {}
        ),
    )


# 40 trades each — above the allocator's min_trades_per_strategy=30.
_WINNING = [10.0, -2.0] * 20      # positive expectancy, positive Sharpe
_LOSING = [-10.0, 2.0] * 20       # negative expectancy, negative Sharpe


@pytest.mark.asyncio
async def test_negative_sharpe_strategy_gets_cut_winner_keeps_design():
    st = _state(pnls={"STRAT_A": _WINNING, "STRAT_B": _LOSING})

    res = await run_sleeve_reallocation(st)

    assert res["status"] == "ok"
    a = st.orchestrator.slots["STRAT_A"].strategy
    b = st.orchestrator.slots["STRAT_B"].strategy
    # Winner: allocation >= design → clamped AT design (never above).
    assert a.sleeve_pct == pytest.approx(0.08)
    # Loser: at the allocator floor, far below the roster's equal share →
    # a real cut (post-ship audit: proportional to relative evidence, not
    # the allocator's whole-equity fraction).
    assert b.sleeve_pct < 0.08
    assert b.sleeve_pct < 0.05


@pytest.mark.asyncio
async def test_applied_sleeve_never_exceeds_design():
    # Only one eligible strategy → it gets ~the whole budget (≫ design).
    st = _state(pnls={"STRAT_A": _WINNING, "STRAT_B": _WINNING[:4]})

    await run_sleeve_reallocation(st)

    a = st.orchestrator.slots["STRAT_A"].strategy
    assert a.sleeve_pct <= 0.08 + 1e-12


@pytest.mark.asyncio
async def test_operator_lock_wins_over_performance():
    st = _state(pnls={"STRAT_A": _WINNING, "STRAT_B": _WINNING})
    st.sleeve_allocator.lock("STRAT_A", 0.02)

    res = await run_sleeve_reallocation(st)

    assert res["status"] == "ok"
    a = st.orchestrator.slots["STRAT_A"].strategy
    assert a.sleeve_pct == pytest.approx(0.02)
    locked_rows = [
        c for c in res["applied"] if c["strategy_id"] == "STRAT_A"
    ]
    assert locked_rows and locked_rows[0]["operator_locked"] is True


@pytest.mark.asyncio
async def test_thin_sample_strategy_is_skipped_untouched():
    st = _state(pnls={"STRAT_A": _WINNING, "STRAT_B": _LOSING[:10]})
    # B was previously cut by something else — must stay exactly put.
    st.orchestrator.slots["STRAT_B"].strategy.sleeve_pct = 0.06

    res = await run_sleeve_reallocation(st)

    b = st.orchestrator.slots["STRAT_B"].strategy
    assert b.sleeve_pct == pytest.approx(0.06)
    assert any(
        s["strategy_id"] == "STRAT_B" and "insufficient_history" in s["reason"]
        for s in res["skipped"]
    )


@pytest.mark.asyncio
async def test_active_drawdown_throttle_makes_the_pass_a_noop():
    st = _state(
        pnls={"STRAT_A": _WINNING, "STRAT_B": _LOSING},
        throttle_state={"active_level": "DRAWDOWN_THROTTLE_50PCT"},
    )
    # The throttle cut A; the realloc must NOT restore it mid-drawdown.
    st.orchestrator.slots["STRAT_A"].strategy.sleeve_pct = 0.04

    res = await run_sleeve_reallocation(st)

    assert res["status"] == "skipped"
    assert "drawdown_throttle_active" in res["reason"]
    assert st.orchestrator.slots["STRAT_A"].strategy.sleeve_pct == 0.04
    assert st.audit_logger.calls == []


@pytest.mark.asyncio
async def test_no_evidence_yet_skips_without_touching_sleeves():
    st = _state(pnls={})
    res = await run_sleeve_reallocation(st)
    assert res == {"status": "skipped", "reason": "no_evidence_yet"}
    assert st.orchestrator.slots["STRAT_A"].strategy.sleeve_pct == 0.08


@pytest.mark.asyncio
async def test_exception_before_apply_leaves_sleeves_untouched():
    st = _state(pnls={"STRAT_A": _WINNING, "STRAT_B": _LOSING})

    def _boom(*a: Any, **k: Any):
        raise RuntimeError("allocator exploded")

    st.sleeve_allocator.recompute = _boom  # type: ignore[assignment]

    with pytest.raises(RuntimeError):
        await run_sleeve_reallocation(st)

    assert st.orchestrator.slots["STRAT_A"].strategy.sleeve_pct == 0.08
    assert st.orchestrator.slots["STRAT_B"].strategy.sleeve_pct == 0.08


@pytest.mark.asyncio
async def test_audit_row_carries_before_after():
    st = _state(pnls={"STRAT_A": _WINNING, "STRAT_B": _LOSING})

    await run_sleeve_reallocation(st)

    calls = st.audit_logger.calls
    assert [c["action"] for c in calls] == ["SLEEVE_REALLOCATED"]
    payload = calls[0]["payload"]
    cut = [
        c for c in payload["applied"] if c["strategy_id"] == "STRAT_B"
    ]
    assert cut and cut[0]["before_pct"] == pytest.approx(0.08)
    assert cut[0]["after_pct"] < 0.08
    assert cut[0]["design_pct"] == pytest.approx(0.08)
    assert payload["min_trades_per_strategy"] == 30


@pytest.mark.asyncio
async def test_realloc_never_raises_a_previously_cut_sleeve():
    """P.97 review [29] — the weekly loop is cut-only: it must NOT raise a
    sleeve above its current instance value (which a DrawdownThrottle or
    LifecycleManager may have deliberately cut below design), even for a
    winner whose allocation would be high."""
    st = _state(pnls={"STRAT_A": _WINNING, "STRAT_B": _WINNING})
    # Something ELSE (throttle / lifecycle) already cut A well below its
    # 0.08 design — not this loop (no persisted own-cut for A).
    st.orchestrator.slots["STRAT_A"].strategy.sleeve_pct = 0.02

    res = await run_sleeve_reallocation(st)

    assert res["status"] == "ok"
    a = st.orchestrator.slots["STRAT_A"].strategy
    # A winner, but the loop must not RAISE a cut it did not make.
    assert a.sleeve_pct <= 0.02 + 1e-12


@pytest.mark.asyncio
async def test_operator_lock_is_still_honored_even_when_cut_below():
    """The one exception to cut-only: an operator lock's recorded value IS
    the intended sleeve, so a locked strategy is set to the lock (clamped
    to design) — letting the operator restore capital the loop otherwise
    would not."""
    st = _state(pnls={"STRAT_A": _WINNING, "STRAT_B": _WINNING})
    st.orchestrator.slots["STRAT_A"].strategy.sleeve_pct = 0.02
    st.sleeve_allocator.lock("STRAT_A", 0.06)  # operator wants 0.06

    await run_sleeve_reallocation(st)

    assert st.orchestrator.slots["STRAT_A"].strategy.sleeve_pct == pytest.approx(0.06)
