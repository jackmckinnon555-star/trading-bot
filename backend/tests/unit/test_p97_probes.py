"""P.97 C1/C2 — the two operator-chosen research probes.

QUALITY_LARGECAP_TILT (R-002) + VOL_MANAGED_SPY (R-004) joined the live
suite on Sep 1 2026 by EXPLICIT operator choice; both recorded verdicts
are NO_EDGE and nothing here claims otherwise. These tests pin the
platform adaptations, not the edge:

  * runtime ids are distinct from the `_BT` backtest ids (P.82
    precedent — a backtest can never join a live track record);
  * the quality probe's monthly budget survives a restart (engine-state
    persistence, the TOM F2 precedent);
  * the vol-managed probe's weight math is the `_BT` module's verbatim
    (parity with `weight_path` on a shared series);
  * the resize lifecycle: ≥20% band → wants_close → on_close → fresh
    re-entry sized to the new weight (the platform's one-row-per-symbol
    expression of a resize);
  * held weight + trade id persist across a restart;
  * a foreign SPY hold blocks the probe honestly (no entry, no state).
"""
from __future__ import annotations

import random
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from app.modules.strategies.quality_largecap_tilt import (
    QualityLargeCapTiltLiveProbe,
    QualityLargeCapTiltStrategy,
)
from app.modules.strategies.vol_managed_spy import (
    VolManagedSpyConfig,
    VolManagedSpyLiveProbe,
    VolManagedSpyStrategy,
    live_target_weight,
    weight_path,
)

# Tue Sep 1 2026, 11:00 ET — inside both probes' emit windows.
_NOW = datetime(2026, 9, 1, 15, 0, tzinfo=UTC)


class _FakeEngineState:
    def __init__(self) -> None:
        self.data: dict[str, Any] = {}

    async def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    async def set(self, key: str, value: Any) -> None:
        self.data[key] = value


def _daily_bars(n: int, base: float = 100.0) -> list[SimpleNamespace]:
    rng = random.Random(7)
    out = []
    px = base
    for _ in range(n):
        px = max(5.0, px * (1.0 + rng.gauss(0.0, 0.004)))
        out.append(
            SimpleNamespace(high=px + 1.0, low=px - 1.0, close=px)
        )
    return out


class _QtMD:
    def __init__(self, symbols: list[str]) -> None:
        self._bars = {s: _daily_bars(300, 90.0 + i * 5) for i, s in
                      enumerate(symbols)}

    def daily_bars_cached(self, sym: str, n: int = 2):
        return self._bars.get(sym, [])[-n:]


def _qt_ctx(store: _FakeEngineState, md) -> SimpleNamespace:
    return SimpleNamespace(
        tenant_id="default",
        now=_NOW,
        equity=100_000.0,
        open_positions={},
        regime=None,
        market_data=md,
        anthropic=None,
        finnhub=None,
        engine_state_repo=store,
    )


async def _drain(gen) -> list:
    return [p async for p in gen]


# ═════════════════ ids stay distinct from the backtests ═════════════════


def test_probe_ids_are_distinct_from_the_bt_ids():
    assert QualityLargeCapTiltLiveProbe.id == "QUALITY_LARGECAP_TILT"
    assert QualityLargeCapTiltStrategy.id == "QUALITY_LARGECAP_TILT_BT"
    assert VolManagedSpyLiveProbe.id == "VOL_MANAGED_SPY"
    assert VolManagedSpyStrategy.id == "VOL_MANAGED_SPY_BT"


# ═════════════════ C1 — QUALITY_LARGECAP_TILT probe ═════════════════


@pytest.mark.asyncio
async def test_quality_probe_emits_monthly_and_persists_budget(db=None):
    syms = ["AAA", "BBB", "CCC", "DDD"]
    store = _FakeEngineState()
    md = _QtMD(syms)
    probe = QualityLargeCapTiltLiveProbe(universe=syms)
    ctx = _qt_ctx(store, md)

    props = await _drain(probe.emit_proposals(ctx))
    assert props, "first session of the month should rebalance"
    assert all(p.side == "BUY" for p in props)
    # The month budget persisted under the UNSUFFIXED primary key.
    assert store.data.get(
        "strategy_QUALITY_LARGECAP_TILT_last_rebalance"
    ) == [2026, 9]

    # Same month, same instance → blocked.
    assert await _drain(probe.emit_proposals(ctx)) == []


@pytest.mark.asyncio
async def test_quality_probe_month_budget_survives_restart():
    syms = ["AAA", "BBB", "CCC", "DDD"]
    store = _FakeEngineState()
    md = _QtMD(syms)
    probe1 = QualityLargeCapTiltLiveProbe(universe=syms)
    ctx = _qt_ctx(store, md)
    assert await _drain(probe1.emit_proposals(ctx))

    # "Restart": a fresh instance over the same engine_state.
    probe2 = QualityLargeCapTiltLiveProbe(universe=syms)
    await probe2.warmup(ctx)
    assert probe2._emitted_month == "2026-09"
    assert await _drain(probe2.emit_proposals(ctx)) == [], (
        "a mid-month restart must NOT re-run the monthly rebalance"
    )


@pytest.mark.asyncio
async def test_quality_probe_baseline_scope_does_not_burn_primary_budget():
    syms = ["AAA", "BBB", "CCC", "DDD"]
    store = _FakeEngineState()
    md = _QtMD(syms)
    baseline = QualityLargeCapTiltLiveProbe(universe=syms)
    baseline.engine_scope = "baseline"
    ctx = _qt_ctx(store, md)
    assert await _drain(baseline.emit_proposals(ctx))
    assert (
        "strategy_QUALITY_LARGECAP_TILT_last_rebalance_baseline"
        in store.data
    )
    assert (
        "strategy_QUALITY_LARGECAP_TILT_last_rebalance" not in store.data
    )

    primary = QualityLargeCapTiltLiveProbe(universe=syms)
    await primary.warmup(ctx)
    assert primary._emitted_month is None


# ═════════════════ C2 — VOL_MANAGED_SPY weight-math parity ═════════════════


def _random_walk_closes(n: int, seed: int = 3) -> list[float]:
    rng = random.Random(seed)
    px = 300.0
    out = [px]
    for _ in range(n - 1):
        px = max(10.0, px * (1.0 + rng.gauss(0.0002, 0.01)))
        out.append(px)
    return out


def test_live_target_weight_matches_the_bt_weight_path():
    """The live adapter must compute EXACTLY the `_BT` target weight —
    same series, same config, point-in-time."""
    cfg = VolManagedSpyConfig(target_median_days=50)  # small for speed
    closes = _random_walk_closes(400)
    path = weight_path(closes, cfg)
    assert path, "fixture must arm the strategy"
    for p in path[:: max(1, len(path) // 25)]:
        # The weight governing session p.index was decided from closes
        # ending at p.index - 1, i.e. closes[:p.index].
        w, why = live_target_weight(closes[: p.index], cfg)
        assert why == "ok"
        assert w == pytest.approx(p.target_weight, abs=1e-12), p.index


def test_live_target_weight_refuses_short_history():
    cfg = VolManagedSpyConfig(target_median_days=50)
    w, why = live_target_weight(_random_walk_closes(60), cfg)
    assert w is None
    assert "variance observations" in why


# ═════════════════ C2 — resize lifecycle + persistence ═════════════════


class _VmsMD:
    """Fake facade: deep yfinance history + cached daily bars for ATR."""

    def __init__(self, closes: list[float]) -> None:
        self._closes = closes
        self.yfinance = self

    async def daily(self, symbols, *, lookback_days=30):
        rows = [
            {
                "ts": datetime(2020, 1, 1, tzinfo=UTC),  # past date — kept
                "close": c,
                "open": c, "high": c + 1, "low": c - 1, "volume": 1000,
            }
            for c in self._closes
        ]
        return {s: list(rows) for s in symbols}

    def daily_bars_cached(self, sym: str, n: int = 2):
        return _daily_bars(max(n, 20), 300.0)[-n:]


def _vms_probe(store: _FakeEngineState, *, target_w: float):
    """Probe with the fetch pre-seeded + the weight pinned via a tiny
    median window and a monkeypatched weight fn is avoided — instead we
    bypass arming by pre-setting the closes and stubbing
    `live_target_weight` at the instance level via config injection is
    not possible, so tests monkeypatch the module function."""
    probe = VolManagedSpyLiveProbe(config=VolManagedSpyConfig())
    probe._closes = _random_walk_closes(50)
    probe._closes_asof = "2026-09-01"
    return probe


def _vms_ctx(store: _FakeEngineState, *, open_positions=None):
    return SimpleNamespace(
        tenant_id="default",
        now=_NOW,
        equity=100_000.0,
        open_positions=dict(open_positions or {}),
        regime=None,
        market_data=_VmsMD(_random_walk_closes(60)),
        anthropic=None,
        finnhub=None,
        engine_state_repo=store,
    )


@pytest.mark.asyncio
async def test_vms_flat_enters_at_target_weight(monkeypatch):
    from app.modules.strategies import vol_managed_spy as mod

    monkeypatch.setattr(
        mod, "live_target_weight", lambda closes, cfg: (0.5, "ok")
    )
    store = _FakeEngineState()
    probe = _vms_probe(store, target_w=0.5)
    ctx = _vms_ctx(store)

    props = await _drain(probe.emit_proposals(ctx))
    assert len(props) == 1
    p = props[0]
    assert p.symbol == "SPY" and p.side == "BUY"
    # weight × sleeve × equity = 0.5 × 0.06 × 100k = $3,000 of SPY,
    # expressed as FIXED shares (the one sizer path that honors the
    # caller's exposure exactly; multipliers shrink-only).
    close = probe._closes[-1]
    assert p.size_hint.fixed_qty == int(3_000.0 / close)
    assert p.size_hint.fixed_qty >= 1
    # Catastrophe stop present + below entry (risk-reducing deviation).
    assert p.bracket.stop_price < p.bracket.entry_price
    assert p.bracket.max_hold_seconds == 7 * 86_400
    # Pending weight adopts only on the FILL.
    assert probe._pending_weight == 0.5
    assert probe._held_weight == 0.0
    await probe.on_fill(
        SimpleNamespace(leg="entry", side="BUY"), ctx
    )
    assert probe._held_weight == 0.5
    # Persisted for restart safety.
    assert store.data["strategy_VOL_MANAGED_SPY_vms_state"][
        "held_weight"
    ] == 0.5


@pytest.mark.asyncio
async def test_vms_resize_band_gates_and_wants_close_fires(monkeypatch):
    from app.modules.strategies import vol_managed_spy as mod

    store = _FakeEngineState()
    probe = _vms_probe(store, target_w=0.5)
    probe._held_weight = 0.5
    probe._own_trade_id = 42
    ctx = _vms_ctx(store, open_positions={"SPY": object()})
    trade = SimpleNamespace(id=42, symbol="SPY")

    # Inside the band (0.5 → 0.55 = 10% relative): no resize.
    monkeypatch.setattr(
        mod, "live_target_weight", lambda closes, cfg: (0.55, "ok")
    )
    assert await _drain(probe.emit_proposals(ctx)) == []
    assert probe._resize_pending is False
    assert await probe.wants_close(trade, ctx) is None

    # Outside the band (0.5 → 0.8 = 60% relative): resize requested.
    monkeypatch.setattr(
        mod, "live_target_weight", lambda closes, cfg: (0.8, "ok")
    )
    probe._last_resize_check = None  # new day
    assert await _drain(probe.emit_proposals(ctx)) == []
    assert probe._resize_pending is True
    assert await probe.wants_close(trade, ctx) == "VMS_RESIZE"

    # The close resets the position; the next cycle re-enters at 0.8.
    await probe.on_close(trade, ctx)
    assert probe._held_weight == 0.0
    assert probe._resize_pending is False
    ctx2 = _vms_ctx(store)  # SPY no longer open
    props = await _drain(probe.emit_proposals(ctx2))
    assert len(props) == 1
    close = probe._closes[-1]
    assert props[0].size_hint.fixed_qty == int(0.8 * 0.06 * 100_000.0 / close)


@pytest.mark.asyncio
async def test_vms_state_survives_restart(monkeypatch):
    store = _FakeEngineState()
    probe1 = _vms_probe(store, target_w=0.5)
    probe1._held_weight = 0.62
    probe1._own_trade_id = 7
    await probe1._persist_state(_vms_ctx(store))

    probe2 = VolManagedSpyLiveProbe()
    await probe2.warmup(_vms_ctx(store))
    assert probe2._held_weight == pytest.approx(0.62)
    assert probe2._own_trade_id == 7


@pytest.mark.asyncio
async def test_vms_foreign_spy_hold_blocks_honestly(monkeypatch):
    from app.modules.strategies import vol_managed_spy as mod

    monkeypatch.setattr(
        mod, "live_target_weight", lambda closes, cfg: (0.5, "ok")
    )
    store = _FakeEngineState()
    probe = _vms_probe(store, target_w=0.5)
    # SPY open but NOT ours (e.g. RSI2 holds it).
    ctx = _vms_ctx(store, open_positions={"SPY": object()})

    assert await _drain(probe.emit_proposals(ctx)) == []
    assert probe._pending_weight is None
    assert probe._held_weight == 0.0


@pytest.mark.asyncio
async def test_vms_reconciles_when_row_closed_out_from_under_us(monkeypatch):
    """Stop-out / max-hold recycle while we thought we held: the emit
    path resets and re-enters at the fresh target."""
    from app.modules.strategies import vol_managed_spy as mod

    monkeypatch.setattr(
        mod, "live_target_weight", lambda closes, cfg: (0.4, "ok")
    )
    store = _FakeEngineState()
    probe = _vms_probe(store, target_w=0.4)
    probe._held_weight = 0.9
    probe._own_trade_id = 99
    ctx = _vms_ctx(store)  # SPY NOT in open_positions

    props = await _drain(probe.emit_proposals(ctx))
    assert probe._own_trade_id is None
    assert len(props) == 1
    close = probe._closes[-1]
    assert props[0].size_hint.fixed_qty == int(0.4 * 0.06 * 100_000.0 / close)
