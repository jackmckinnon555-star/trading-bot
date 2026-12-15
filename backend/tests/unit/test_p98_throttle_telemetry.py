"""P.98 B3 — DrawdownThrottle last-evaluation telemetry (visibility only).

`apply()` persists `drawdown_throttle_state` ONLY on tier transitions
(STAY / NO_DATA return early), so a throttle that evaluated every 5 minutes
for months looked frozen at its last transition stamp. `run_once()` now
stamps `engine_state["drawdown_throttle_last_eval"]` on EVERY run — STAY and
NO_DATA included — best-effort (a failing repo never raises out of
run_once). The decision path itself is untouched; these tests pin that too.

/api/health/summary passes the stamp through as
`drawdown_throttle_last_eval` (None before the first evaluation / on any
read failure).
"""
from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from app.api.health import health_summary
from app.modules.risk.drawdown_throttle import DEFAULT_LEVELS, DrawdownThrottle

_EXPECTED_KEYS = {
    "ts", "kind", "current_dd_pct", "peak", "n_rows", "active_level", "mode",
}


def _row(c: float) -> SimpleNamespace:
    return SimpleNamespace(combined_pnl=c)


class _FakeEquityRepo:
    def __init__(self, rows: list[Any]):
        self._rows = list(rows)

    async def list_recent(self, *, limit: int = 100, mode: str | None = None):
        return list(self._rows)


class _FakeStateRepo:
    def __init__(self, store: dict[str, Any] | None = None) -> None:
        self.store: dict[str, Any] = dict(store or {})

    async def get(self, key: str):
        return self.store.get(key)

    async def set(self, key: str, value):
        self.store[key] = value


class _RaisingSetStateRepo(_FakeStateRepo):
    """Reads work, every write blows up (disk full / locked DB)."""

    def __init__(self, store: dict[str, Any] | None = None) -> None:
        super().__init__(store)
        self.set_calls = 0

    async def set(self, key: str, value):
        self.set_calls += 1
        raise RuntimeError("engine_state write failed")


def _throttle(rows: list[Any], state: Any, **kwargs) -> DrawdownThrottle:
    # Same isolation as tests/unit/test_drawdown_throttle.py: legacy PnL
    # math + the P.46.H guards disabled so the tier logic is deterministic.
    base: dict[str, Any] = {
        "equity_repo": _FakeEquityRepo(rows),
        "engine_state_repo": state,
        "starting_equity": 0.0,
        "min_history_rows": 2,
        "min_peak_fraction": 0.0,
        "levels": DEFAULT_LEVELS,
        "mode": "PAPER",
    }
    base.update(kwargs)
    return DrawdownThrottle(**base)


# ─────────────────────────── run_once telemetry ───────────────────────────


@pytest.mark.asyncio
async def test_last_eval_telemetry_persists_on_stay():
    state = _FakeStateRepo()
    rows = [_row(100), _row(99)]  # 1% DD — under tier-1 (5%) → STAY
    t = _throttle(rows, state)

    decision = await t.run_once()

    assert decision.kind == "STAY"
    # apply() is still a no-op for STAY — the transition state is untouched…
    assert "drawdown_throttle_state" not in state.store
    # …but the evaluation stamp is written every run.
    le = state.store["drawdown_throttle_last_eval"]
    assert set(le) == _EXPECTED_KEYS
    assert le["kind"] == "STAY"
    assert le["n_rows"] == 2
    assert le["active_level"] is None
    assert le["mode"] == "PAPER"
    assert le["current_dd_pct"] == pytest.approx(0.01)
    assert le["peak"] == pytest.approx(100.0)
    ts = datetime.fromisoformat(le["ts"])
    assert ts.tzinfo is not None  # UTC-aware ISO stamp


@pytest.mark.asyncio
async def test_last_eval_telemetry_persists_on_no_data():
    state = _FakeStateRepo()
    t = _throttle([], state)  # no equity rows at all → NO_DATA

    decision = await t.run_once()

    assert decision.kind == "NO_DATA"
    assert "drawdown_throttle_state" not in state.store
    le = state.store["drawdown_throttle_last_eval"]
    assert le["kind"] == "NO_DATA"
    assert le["n_rows"] == 0
    assert le["active_level"] is None
    assert le["current_dd_pct"] == 0.0


@pytest.mark.asyncio
async def test_last_eval_reports_the_still_active_tier_on_stay():
    """A STAY while a tier is engaged must name that tier — the whole point
    is telling the operator the throttle is alive AND what it's holding."""
    prior = {
        "active_level": "DRAWDOWN_THROTTLE_50PCT",
        "engaged_at": "2026-06-30T00:00:00+00:00",
        "pre_throttle_sleeves": {"A": 0.20},
        "consecutive_recovery_evals": 0,
        "current_dd_pct": 0.06,
        "peak_combined_pnl": 100.0,
    }
    state = _FakeStateRepo({"drawdown_throttle_state": prior})
    rows = [_row(100), _row(94)]  # 6% DD — same tier → STAY
    t = _throttle(rows, state)

    decision = await t.run_once()

    assert decision.kind == "STAY"
    # Transition state is byte-for-byte what it was (no decision change).
    assert state.store["drawdown_throttle_state"] == prior
    le = state.store["drawdown_throttle_last_eval"]
    assert le["active_level"] == "DRAWDOWN_THROTTLE_50PCT"
    assert le["current_dd_pct"] == pytest.approx(0.06)


@pytest.mark.asyncio
async def test_last_eval_written_alongside_transition_state():
    """On a real transition both keys land; the stamp mirrors the decision."""
    state = _FakeStateRepo()
    rows = [_row(100), _row(95)]  # 5% DD → ENGAGE tier-1
    t = _throttle(rows, state, mode="DEMO")

    decision = await t.run_once()

    assert decision.kind == "ENGAGE_LEVEL_N"
    assert state.store["drawdown_throttle_state"]["active_level"] == (
        "DRAWDOWN_THROTTLE_50PCT"
    )
    le = state.store["drawdown_throttle_last_eval"]
    assert le["kind"] == "ENGAGE_LEVEL_N"
    assert le["active_level"] == "DRAWDOWN_THROTTLE_50PCT"
    assert le["mode"] == "DEMO"


@pytest.mark.asyncio
async def test_raising_state_repo_does_not_raise_out_of_run_once():
    state = _RaisingSetStateRepo()
    rows = [_row(100), _row(99)]  # STAY
    t = _throttle(rows, state)

    decision = await t.run_once()  # must not raise

    assert decision.kind == "STAY"
    assert state.set_calls == 1  # the stamp was attempted, once
    assert state.store == {}


@pytest.mark.asyncio
async def test_no_engine_state_repo_is_a_silent_no_op():
    t = _throttle([_row(100), _row(99)], None)
    decision = await t.run_once()
    assert decision.kind == "STAY"


# ─────────────────────────── health pass-through ───────────────────────────


def _request(state) -> SimpleNamespace:
    return SimpleNamespace(app=SimpleNamespace(state=state))


def _engine_state_repo(values: dict):
    async def _get(key):
        return values.get(key)

    return SimpleNamespace(get=AsyncMock(side_effect=_get))


def _state(**overrides):
    base: dict[str, Any] = {
        "audit_cache_ready": True,
        "audit_errors_1h_cached": 0,
        "audit_warnings_1h_cached": 0,
        "last_trade_entry_ts_cached": None,
        "engine": SimpleNamespace(
            running=True, paused=False, kill=SimpleNamespace(killed=False)
        ),
        "engine_state_repo": _engine_state_repo(
            {"breaker_tier": {"tier": "OK"}}
        ),
    }
    base.update(overrides)
    return SimpleNamespace(**base)


@pytest.mark.asyncio
async def test_health_summary_passes_last_eval_through_verbatim():
    stamp = {
        "ts": "2026-09-09T14:05:00+00:00",
        "kind": "STAY",
        "current_dd_pct": 0.012,
        "peak": 10_420.5,
        "n_rows": 1440,
        "active_level": None,
        "mode": "PAPER",
    }
    state = _state(
        engine_state_repo=_engine_state_repo(
            {"breaker_tier": {"tier": "OK"}, "drawdown_throttle_last_eval": stamp}
        )
    )
    body = await health_summary(_request(state))
    assert body["drawdown_throttle_last_eval"] == stamp


@pytest.mark.asyncio
async def test_health_summary_last_eval_none_when_absent():
    body = await health_summary(_request(_state()))
    assert "drawdown_throttle_last_eval" in body
    assert body["drawdown_throttle_last_eval"] is None


@pytest.mark.asyncio
async def test_health_summary_last_eval_none_when_repo_read_fails():
    state = _state(
        engine_state_repo=SimpleNamespace(
            get=AsyncMock(side_effect=RuntimeError("db locked"))
        )
    )
    body = await health_summary(_request(state))  # must not raise
    assert body["drawdown_throttle_last_eval"] is None


@pytest.mark.asyncio
async def test_health_summary_last_eval_none_when_not_a_dict():
    state = _state(
        engine_state_repo=_engine_state_repo(
            {"breaker_tier": {"tier": "OK"}, "drawdown_throttle_last_eval": "junk"}
        )
    )
    body = await health_summary(_request(state))
    assert body["drawdown_throttle_last_eval"] is None
