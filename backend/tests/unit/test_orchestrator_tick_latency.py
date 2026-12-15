"""P.60.G — tick-latency observability.

The P.60.G optimization audit found every speculative perf change was
already-done, speculative, or compliance-protected. The one real+safe
deliverable is MEASUREMENT: `_record_tick_latency` records per-tick wall time +
a per-component breakdown into a bounded ring and emits a P50/P99/max rollup
once per window. These tests pin: (1) the rollup fires exactly at the window
boundary with the right shape, (2) the ring is bounded, (3) a timing/log error
can NEVER propagate out and break a trading tick.

Driven as an unbound method with a stub `self`, mirroring the pattern in
test_orchestrator_symbol_guard.py.
"""
from __future__ import annotations

import time
from collections import deque
from types import SimpleNamespace

import app.modules.strategies.orchestrator as orch_mod
from app.modules.strategies.orchestrator import StrategyOrchestrator

_REC = StrategyOrchestrator._record_tick_latency


def _stub(rollup_every: int = 5) -> SimpleNamespace:
    return SimpleNamespace(
        _tick_durations=deque(maxlen=600),
        _tick_count=0,
        _tick_rollup_every=rollup_every,
    )


def _marks() -> dict[str, float]:
    return {
        "account_ms": 1.0,
        "reviews_ms": 0.5,
        "build_ctx_ms": 2.0,
        "strategies_ms": 3.0,
    }


def _capture_log(monkeypatch):
    infos: list[tuple[str, dict]] = []
    debugs: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        orch_mod,
        "log",
        SimpleNamespace(
            info=lambda e, **k: infos.append((e, k)),
            debug=lambda e, **k: debugs.append((e, k)),
            warning=lambda *a, **k: None,
        ),
    )
    return infos, debugs


def test_rollup_fires_only_at_window_boundary(monkeypatch):
    infos, debugs = _capture_log(monkeypatch)
    s = _stub(rollup_every=5)
    for _ in range(4):
        _REC(s, time.perf_counter(), _marks())
    # no rollup before the window closes, but per-tick DEBUG every tick
    assert not [e for e, _ in infos if e == "orch.tick_latency_rollup"]
    assert len([e for e, _ in debugs if e == "orch.tick_timing"]) == 4

    _REC(s, time.perf_counter(), _marks())  # 5th → boundary
    rollups = [k for e, k in infos if e == "orch.tick_latency_rollup"]
    assert len(rollups) == 1
    r = rollups[0]
    assert r["ticks"] == 5
    assert r["budget_ms"] == 5000
    for key in (
        "p50_ms", "p99_ms", "max_ms",
        "account_p50_ms", "reviews_p50_ms",
        "build_ctx_p50_ms", "strategies_p50_ms",
    ):
        assert key in r
    assert s._tick_count == 5
    assert len(s._tick_durations) == 5


def test_ring_is_bounded_at_maxlen():
    s = SimpleNamespace(
        _tick_durations=deque(maxlen=600),
        _tick_count=0,
        _tick_rollup_every=1_000_000,  # never roll up here
    )
    for _ in range(700):
        _REC(s, time.perf_counter(), _marks())
    assert len(s._tick_durations) == 600  # bounded
    assert s._tick_count == 700  # but the counter is exact


def test_timing_error_never_propagates(monkeypatch):
    _capture_log(monkeypatch)
    s = _stub()

    def _boom() -> float:
        raise RuntimeError("clock exploded")

    # Break perf_counter so the recorder body raises — it MUST be swallowed.
    monkeypatch.setattr(orch_mod.time, "perf_counter", _boom)
    # No exception may escape (a telemetry bug can't break a trading tick).
    _REC(s, 0.0, _marks())


def test_empty_window_is_safe(monkeypatch):
    """A boundary hit with an empty ring (defensive) must not raise."""
    _capture_log(monkeypatch)
    s = SimpleNamespace(
        _tick_durations=deque(maxlen=600),
        _tick_count=0,
        _tick_rollup_every=1,
    )
    _REC(s, time.perf_counter(), _marks())  # count→1, 1%1==0 → rollup path
