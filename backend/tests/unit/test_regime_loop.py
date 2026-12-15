"""P.98 F — regime detector loop (MEASURE-ONLY) unit tests.

Drives `run_regime_once` / `regime_loop` against a SimpleNamespace state
(no lifespan boot). Verifies: a reading reaches `regime_history.note()`
exactly once with one of the detector's REAL labels; breadth degrades
to None when fewer than 6 sectors are cached; the settings flag gates
the run; a raising vix() never escapes; the cadence helper returns
300 s in RTH and 1800 s off-hours; the VIX module cache holds 15 min;
the lifespan task bumps heartbeat "regime_loop".
"""
from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace
from typing import get_args

import pytest

from app.modules.regime import loop as loop_mod
from app.modules.regime.detector import Regime, RegimeReading
from app.modules.regime.loop import (
    HEARTBEAT_NAME,
    INTERVAL_OFF_HOURS_S,
    INTERVAL_RTH_S,
    SPDR_SECTORS,
    cadence_s,
    ema,
    is_rth,
    regime_loop,
    run_regime_once,
)

REAL_LABELS = set(get_args(Regime))


# ─────────────────────────── fakes ───────────────────────────


class _MD:
    """Fake MarketData exposing only `daily_bars_cached(symbol, n)`.
    Bars are dicts (yfinance shape) unless `as_objects` — then Bar-like
    SimpleNamespaces (Alpaca shape)."""

    def __init__(self, closes: dict[str, list[float]], *, as_objects: bool = False):
        self.closes = closes
        self.as_objects = as_objects
        self.calls: list[tuple[str, int]] = []

    def daily_bars_cached(self, symbol: str, n: int = 2) -> list:
        self.calls.append((symbol, n))
        cs = self.closes.get(symbol) or []
        tail = cs[-n:] if n > 0 else []
        if self.as_objects:
            return [SimpleNamespace(ts=None, close=c) for c in tail]
        return [{"ts": None, "close": c} for c in tail]


class _YF:
    def __init__(self, value=15.0, *, raise_exc: Exception | None = None):
        self.value = value
        self.raise_exc = raise_exc
        self.calls = 0

    async def vix(self):
        self.calls += 1
        if self.raise_exc is not None:
            raise self.raise_exc
        return self.value


class _History:
    def __init__(self):
        self.readings: list[RegimeReading] = []

    async def note(self, reading) -> bool:
        self.readings.append(reading)
        return True


class _Heartbeat:
    def __init__(self):
        self.bumps: list[tuple[str, dict]] = []

    async def bump(self, name, **kw):
        self.bumps.append((name, kw))


def _spy_up() -> list[float]:
    # 50 flat bars seed the EMA at 100, then a 10-bar ramp to 104:
    # last close is well above EMA(50) (> +1.5%).
    return [100.0] * 50 + [100.0 + 0.4 * i for i in range(1, 11)]


def _sectors(n: int, *, ret: float = 0.010, spread: float = 0.0005) -> dict[str, list[float]]:
    """`n` sectors, each with 6 closes giving a 5-day return near `ret`
    (tiny spread -> dispersion far below the 0.012 strong threshold)."""
    out: dict[str, list[float]] = {}
    for i, sym in enumerate(SPDR_SECTORS[:n]):
        r = ret + spread * (i - n / 2)
        out[sym] = [100.0, 100.5, 100.2, 100.8, 100.6, 100.0 * (1.0 + r)]
    return out


def _state(*, md, yf, hist=None, enabled=True, hb=None) -> SimpleNamespace:
    return SimpleNamespace(
        settings=SimpleNamespace(regime_detector_enabled=enabled),
        market_data=md,
        yfinance=yf,
        regime_history=hist if hist is not None else _History(),
        heartbeat_repo=hb,
    )


@pytest.fixture(autouse=True)
def _fresh_vix_cache():
    loop_mod.reset_vix_cache()
    yield
    loop_mod.reset_vix_cache()


# ─────────────────────────── run_regime_once ───────────────────────────


async def test_synthetic_inputs_note_called_once_with_real_label():
    closes = {"SPY": _spy_up(), **_sectors(11)}
    hist = _History()
    st = _state(md=_MD(closes), yf=_YF(15.0), hist=hist)

    reading = await run_regime_once(st)

    assert reading is not None
    assert len(hist.readings) == 1
    assert hist.readings[0] is reading
    assert reading.regime in REAL_LABELS
    assert reading.regime != "CRASH"
    # Strong BULL: spy > +1.5% vs EMA50, breadth 100%, dispersion < 0.012.
    assert reading.regime == "BULL"
    assert reading.inputs.vix == 15.0
    assert reading.inputs.spy_pct > 0.015
    assert reading.inputs.breadth_pct == 1.0
    assert reading.inputs.dispersion is not None
    assert reading.inputs.dispersion < 0.012
    assert reading.reason.startswith("strong")


async def test_reading_field_names_match_detector_contract():
    closes = {"SPY": _spy_up(), **_sectors(11)}
    st = _state(md=_MD(closes, as_objects=True), yf=_YF(15.0))
    reading = await run_regime_once(st)
    assert reading is not None
    # Exactly the fields RegimeHistory.note() persists / broadcasts.
    assert set(RegimeReading.__slots__) == {"regime", "score", "inputs", "reason"}
    assert set(type(reading.inputs).__slots__) == {
        "vix", "spy_pct", "breadth_pct", "dispersion"
    }


async def test_missing_breadth_three_sectors_classifies_on_vix_spy():
    closes = {"SPY": _spy_up(), **_sectors(3)}
    hist = _History()
    st = _state(md=_MD(closes), yf=_YF(35.0), hist=hist)

    reading = await run_regime_once(st)

    assert reading is not None
    assert len(hist.readings) == 1
    assert reading.inputs.breadth_pct is None
    assert reading.inputs.dispersion is None
    assert reading.inputs.spy_pct is not None
    # No breadth: VIX alone decides RISK_OFF (spy_pct cannot move the label).
    assert reading.regime == "RISK_OFF"


async def test_missing_breadth_calm_vix_yields_unknown_not_invented_bull():
    closes = {"SPY": _spy_up(), **_sectors(5)}  # 5 < MIN_SECTORS_FOR_BREADTH
    st = _state(md=_MD(closes), yf=_YF(15.0))
    reading = await run_regime_once(st)
    assert reading is not None
    assert reading.inputs.breadth_pct is None
    assert reading.regime == "UNKNOWN"
    assert reading.regime in REAL_LABELS


async def test_sector_with_too_few_bars_is_skipped_not_invented():
    closes = {"SPY": _spy_up(), **_sectors(11)}
    closes["XLRE"] = [100.0, 101.0]          # only 2 bars -> skipped
    closes["XLU"] = []                        # absent -> skipped
    hist = _History()
    st = _state(md=_MD(closes), yf=_YF(15.0), hist=hist)
    reading = await run_regime_once(st)
    assert reading is not None
    # 9 of 11 resolved (>= 6) -> breadth computed over the 9.
    assert reading.inputs.breadth_pct == 1.0
    assert reading.inputs.dispersion is not None


async def test_detector_disabled_returns_none_and_no_note():
    closes = {"SPY": _spy_up(), **_sectors(11)}
    hist = _History()
    yf = _YF(15.0)
    st = _state(md=_MD(closes), yf=yf, hist=hist, enabled=False)

    assert await run_regime_once(st) is None
    assert hist.readings == []
    assert yf.calls == 0  # gated before any I/O


async def test_raising_vix_returns_none_no_exception():
    closes = {"SPY": _spy_up(), **_sectors(11)}
    hist = _History()
    st = _state(md=_MD(closes), yf=_YF(raise_exc=RuntimeError("dns")), hist=hist)

    result = await run_regime_once(st)

    assert result is None
    assert hist.readings == []


async def test_vix_none_skips_cycle_instead_of_flipping_regime():
    closes = {"SPY": _spy_up(), **_sectors(11)}
    hist = _History()
    st = _state(md=_MD(closes), yf=_YF(None), hist=hist)
    assert await run_regime_once(st) is None
    assert hist.readings == []


async def test_spy_too_short_for_ema50_returns_none():
    closes = {"SPY": [100.0] * 30, **_sectors(11)}
    hist = _History()
    st = _state(md=_MD(closes), yf=_YF(15.0), hist=hist)
    assert await run_regime_once(st) is None
    assert hist.readings == []


async def test_raising_market_data_returns_none_no_exception():
    class _Boom:
        def daily_bars_cached(self, symbol, n=2):
            raise RuntimeError("cache exploded")

    hist = _History()
    st = _state(md=_Boom(), yf=_YF(15.0), hist=hist)
    assert await run_regime_once(st) is None
    assert hist.readings == []


async def test_missing_history_or_market_data_returns_none():
    st = SimpleNamespace(
        settings=SimpleNamespace(regime_detector_enabled=True),
        yfinance=_YF(15.0),
    )
    assert await run_regime_once(st) is None


async def test_vix_module_cache_holds_15_minutes(monkeypatch):
    closes = {"SPY": _spy_up(), **_sectors(11)}
    yf = _YF(15.0)
    st = _state(md=_MD(closes), yf=yf)

    t = [1000.0]
    monkeypatch.setattr(loop_mod.time, "monotonic", lambda: t[0])

    await run_regime_once(st)
    await run_regime_once(st)
    assert yf.calls == 1  # second call inside the TTL served from cache

    t[0] += loop_mod.VIX_CACHE_TTL_S + 1
    await run_regime_once(st)
    assert yf.calls == 2


async def test_state_read_fresh_each_call_soft_restart_safe():
    closes = {"SPY": _spy_up(), **_sectors(11)}
    hist_a, hist_b = _History(), _History()
    st = _state(md=_MD(closes), yf=_YF(15.0), hist=hist_a)
    await run_regime_once(st)
    # soft_restart swaps the objects on state; the next call must see them.
    st.regime_history = hist_b
    st.market_data = _MD({"SPY": _spy_up(), **_sectors(11)})
    await run_regime_once(st)
    assert len(hist_a.readings) == 1
    assert len(hist_b.readings) == 1


async def test_never_emits_crash_across_input_grid():
    for vix in (12.0, 25.0, 40.0):
        for spy_key in ("up", "down", "flat"):
            for n_sec in (3, 11):
                if spy_key == "up":
                    spy = _spy_up()
                elif spy_key == "down":
                    spy = [100.0] * 50 + [100.0 - 0.4 * i for i in range(1, 11)]
                else:
                    spy = [100.0] * 60
                ret = 0.01 if spy_key == "up" else (-0.01 if spy_key == "down" else 0.0)
                closes = {"SPY": spy, **_sectors(n_sec, ret=ret, spread=0.02)}
                loop_mod.reset_vix_cache()
                reading = await run_regime_once(_state(md=_MD(closes), yf=_YF(vix)))
                assert reading is not None
                assert reading.regime in REAL_LABELS
                assert reading.regime != "CRASH"


# ─────────────────────────── helpers ───────────────────────────


def test_ema_constant_series_and_min_length():
    assert ema([100.0] * 50, 50) == pytest.approx(100.0)
    assert ema([100.0] * 49, 50) is None
    assert ema([], 50) is None
    # A ramp ends above the seeded EMA.
    e = ema(_spy_up(), 50)
    assert e is not None
    assert 100.0 < e < 104.0


def test_spdr_sector_universe_is_the_eleven():
    assert SPDR_SECTORS == (
        "XLB", "XLC", "XLE", "XLF", "XLI", "XLK", "XLP", "XLRE", "XLU", "XLV", "XLY",
    )
    assert len(set(SPDR_SECTORS)) == 11


# ─────────────────────────── cadence ───────────────────────────


def test_cadence_300_in_rth_and_1800_off_hours(monkeypatch):
    et = loop_mod.ET
    wed_rth = datetime(2026, 9, 9, 10, 0, tzinfo=et)      # Wednesday 10:00 ET
    wed_open = datetime(2026, 9, 9, 9, 30, tzinfo=et)
    wed_close = datetime(2026, 9, 9, 16, 0, tzinfo=et)
    wed_evening = datetime(2026, 9, 9, 20, 0, tzinfo=et)
    wed_premarket = datetime(2026, 9, 9, 9, 29, tzinfo=et)
    sat = datetime(2026, 9, 12, 10, 0, tzinfo=et)

    assert cadence_s(wed_rth) == INTERVAL_RTH_S == 300
    assert cadence_s(wed_open) == 300
    assert cadence_s(wed_close) == 300
    assert cadence_s(wed_evening) == INTERVAL_OFF_HOURS_S == 1800
    assert cadence_s(wed_premarket) == 1800
    assert cadence_s(sat) == 1800
    assert is_rth(wed_rth)
    assert not is_rth(sat)

    # Zero-arg form reads the module clock — patch it.
    monkeypatch.setattr(loop_mod, "_now_et", lambda: wed_rth)
    assert cadence_s() == 300
    monkeypatch.setattr(loop_mod, "_now_et", lambda: wed_evening)
    assert cadence_s() == 1800


# ─────────────────────────── lifespan task ───────────────────────────


async def test_regime_loop_runs_once_bumps_heartbeat_and_cancels(monkeypatch):
    closes = {"SPY": _spy_up(), **_sectors(11)}
    hist = _History()
    hb = _Heartbeat()
    st = _state(md=_MD(closes), yf=_YF(15.0), hist=hist, hb=hb)
    app = SimpleNamespace(state=st)

    monkeypatch.setattr(loop_mod, "BOOT_SETTLE_S", 0)
    monkeypatch.setattr(loop_mod, "cadence_s", lambda now_et=None: 3600)
    # P.103 — the loop also sleeps no further than the RTH open; unpinned,
    # this failed every weekday between 08:30 and 09:30 ET.
    monkeypatch.setattr(loop_mod, "seconds_until_rth_open", lambda now_et=None: None)

    task = asyncio.create_task(regime_loop(app), name="regime_loop")
    for _ in range(50):
        await asyncio.sleep(0.01)
        if hb.bumps:
            break
    task.cancel()
    # Mirrors _drawdown_throttle_loop: a cancel during the sleep returns
    # cleanly instead of re-raising (lifespan awaits it under suppress).
    await task
    assert task.done()
    assert not task.cancelled()

    assert len(hist.readings) == 1
    assert hb.bumps
    assert hb.bumps[0][0] == HEARTBEAT_NAME == "regime_loop"
    # Bumped with the interval about to be slept, error cleared.
    assert hb.bumps[0][1] == {"expected_interval_s": 3600, "last_error": None}


async def test_regime_loop_disabled_still_heartbeats_without_readings(monkeypatch):
    closes = {"SPY": _spy_up(), **_sectors(11)}
    hist = _History()
    hb = _Heartbeat()
    st = _state(md=_MD(closes), yf=_YF(15.0), hist=hist, hb=hb, enabled=False)
    app = SimpleNamespace(state=st)

    monkeypatch.setattr(loop_mod, "BOOT_SETTLE_S", 0)
    monkeypatch.setattr(loop_mod, "cadence_s", lambda now_et=None: 3600)

    task = asyncio.create_task(regime_loop(app))
    for _ in range(50):
        await asyncio.sleep(0.01)
        if hb.bumps:
            break
    task.cancel()
    await task
    assert task.done()
    assert not task.cancelled()

    assert hist.readings == []
    assert hb.bumps
    assert hb.bumps[0][0] == "regime_loop"


def test_lifespan_schedules_and_cancels_regime_task():
    """Source-level wiring check (no lifespan boot): the task is created
    next to the drawdown throttle task and cancelled in the shutdown
    block, mirroring `drawdown_task` exactly."""
    from pathlib import Path

    src = Path(loop_mod.__file__).resolve().parents[2].joinpath("lifespan.py").read_text(
        encoding="utf-8"
    )
    assert 'from app.modules.regime.loop import regime_loop as _regime_loop' in src
    assert '_regime_loop(app), name="regime_loop"' in src
    assert "if regime_task is not None:" in src
    assert "regime_task.cancel()" in src
    # Created after the throttle task, cancelled right after it too.
    assert src.index('name="drawdown_throttle"') < src.index('name="regime_loop"')
    assert src.index("drawdown_task.cancel()") < src.index("regime_task.cancel()")
