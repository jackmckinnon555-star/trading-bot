"""P.98 review-2 — regime group fixes (C7 + C17, K2).

C7 / C17 — the regime loop's breadth/dispersion inputs are the 11 SPDR
sector ETFs, read from the per-symbol DAILY cache. That cache is filled
only by `backfill_daily_cache(daily_cache_symbols(settings))`, and the
sectors were not in that universe, so breadth/dispersion were None on
every cycle and the detector could only ever emit UNKNOWN or RISK_OFF.
The sectors now ride the backfill universe ONLY: `boot_symbols` (the
websocket / DemoBroker subscription set) and `poll_only_symbols` are
pinned unchanged in every mode.

K2 — turning `regime_detector_enabled` off must reproduce the pre-P.98
state (no label), and a label nobody has measured for a few loop cycles
must stop being reported as current — while a stable label that IS
measured every cycle never goes stale.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.db.models import Base, RegimeHistoryModel
from app.db.session import Database
from app.modules.market_data.aggregator import MarketData
from app.modules.regime import loop as loop_mod
from app.modules.regime.detector import RegimeInputs, RegimeReading
from app.modules.regime.history import RegimeHistory
from app.modules.regime.loop import SPDR_SECTORS, run_regime_once
from app.modules.strategies.momentum_demo import _DEMO_UNIVERSE
from app.modules.strategies.registry import (
    _P60E_DAILY_UNIVERSE,
    boot_symbols,
    build_orchestrator,
    daily_cache_symbols,
    poll_only_symbols,
)

ALL_MODES = ("DEMO", "PAPER", "LIVE", "BACKTEST", "")

# Wednesday 2026-09-09 10:00 ET (RTH -> 300 s cadence) and Saturday
# 2026-09-12 10:00 ET (off-hours -> 1800 s cadence), expressed in UTC.
RTH_T0 = datetime(2026, 9, 9, 14, 0, tzinfo=UTC)
OFF_HOURS_T0 = datetime(2026, 9, 12, 14, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _fresh_vix_cache():
    loop_mod.reset_vix_cache()
    yield
    loop_mod.reset_vix_cache()


def _settings(mode: str, **kw) -> SimpleNamespace:
    return SimpleNamespace(
        mode=mode,
        risk_per_trade_pct=0.5,
        tick_period_seconds=5.0,
        smart_sizer_enabled=False,
        **kw,
    )


class _YF:
    def __init__(self, value) -> None:
        self.value = value
        self.calls = 0

    async def vix(self):
        self.calls += 1
        return self.value


class _RecordingHistory:
    def __init__(self) -> None:
        self.readings: list[RegimeReading] = []

    async def note(self, reading) -> bool:
        self.readings.append(reading)
        return True


_SECTOR_IDX = {sym: i for i, sym in enumerate(SPDR_SECTORS)}


def _vendor_closes(sym: str) -> list[float]:
    """~300 daily closes a real vendor would return for ANY symbol: SPY
    ramps well above its EMA(50); every sector ends ~+1% over 5 days with a
    tiny spread (dispersion far below 0.012); everything else is flat."""
    if sym == "SPY":
        return [100.0] * 290 + [100.0 + 0.4 * i for i in range(1, 11)]
    if sym in _SECTOR_IDX:
        r = 0.010 + 0.0005 * (_SECTOR_IDX[sym] - 5)
        return [100.0] * 295 + [100.5, 100.2, 100.8, 100.6, 100.0 * (1.0 + r)]
    return [100.0] * 300


class _BackfillOnlyMarketData:
    """Carries exactly the state MarketData's REAL `backfill_daily_cache` /
    `daily_bars_cached` touch, over a vendor that has bars for EVERY
    symbol — so what ends up cached is decided by the requested universe
    alone, which in production is `daily_cache_symbols(settings)`."""

    backfill_daily_cache = MarketData.backfill_daily_cache
    daily_bars_cached = MarketData.daily_bars_cached

    def __init__(self) -> None:
        self._daily_cache = None
        self._daily_cache_by_symbol: dict[str, list] = {}
        self.daily_unavailable: set[str] = set()
        self.yfinance = SimpleNamespace(daily=self._no_rescue)

    async def daily(self, symbols, *, lookback_days: int = 30):
        return {
            sym: [SimpleNamespace(symbol=sym, close=c) for c in _vendor_closes(sym)]
            for sym in symbols
        }

    async def _no_rescue(self, symbols, *, lookback_days: int = 30):
        return {}


async def _warm_md(mode: str = "PAPER") -> _BackfillOnlyMarketData:
    md = _BackfillOnlyMarketData()
    await md.backfill_daily_cache(daily_cache_symbols(_settings(mode)), lookback_days=420)
    return md


# ═══════════════════════════════ C7 / C17 ═══════════════════════════════


def _expected_boot_symbols(mode: str) -> list[str]:
    """Independent re-derivation of the boot universe as it stood BEFORE
    the fix: the 18-name core, plus the 41 small caps in DEMO/PAPER/LIVE."""
    syms = set(_DEMO_UNIVERSE)
    if mode in ("DEMO", "PAPER", "LIVE"):
        from app.modules.strategies.small_cap_universe import SmallCapUniverse

        syms |= set(SmallCapUniverse.demo_universe().symbols)
    return sorted(syms)


@pytest.mark.parametrize("mode", ALL_MODES)
def test_c7_spdr_sectors_ride_the_daily_cache_backfill_universe(mode):
    s = _settings(mode)
    cache = daily_cache_symbols(s)
    assert set(SPDR_SECTORS) <= set(cache), mode
    # Exactly boot ∪ P.60.E ∪ the regime sectors — nothing else rides along.
    assert cache == sorted(
        set(boot_symbols(s)) | set(_P60E_DAILY_UNIVERSE) | set(SPDR_SECTORS)
    )


@pytest.mark.parametrize("mode", ALL_MODES)
def test_c7_sectors_are_backfill_only_boot_and_poll_sets_unchanged(mode):
    s = _settings(mode)
    boot = boot_symbols(s)
    # The websocket / DemoBroker subscription set is unchanged.
    assert boot == _expected_boot_symbols(mode), mode
    assert set(SPDR_SECTORS).isdisjoint(boot), mode
    assert set(SPDR_SECTORS).isdisjoint(poll_only_symbols(s)), mode


def test_c7_orb_sip_scan_universe_does_not_pick_up_the_sectors():
    """ORB_SIP's universe IS `boot_symbols` — the sectors must not leak in."""
    from app.modules.strategies.registry import _build_suite

    for mode in ("DEMO", "PAPER", "LIVE"):
        suite = {st.id: st for st in _build_suite(_settings(mode))}
        assert set(SPDR_SECTORS).isdisjoint(suite["ORB_SIP"].universe), mode


@pytest.mark.parametrize("mode", ("DEMO", "PAPER", "LIVE"))
async def test_c7_production_backfill_universe_resolves_every_sector_and_bull_is_reachable(mode):
    md = _BackfillOnlyMarketData()
    universe = daily_cache_symbols(_settings(mode))
    assert await md.backfill_daily_cache(universe, lookback_days=420) == len(universe)

    assert set(loop_mod._sector_5d_returns(md)) == set(SPDR_SECTORS)

    hist = _RecordingHistory()
    state = SimpleNamespace(
        settings=SimpleNamespace(regime_detector_enabled=True),
        market_data=md,
        yfinance=_YF(15.0),
        regime_history=hist,
    )
    reading = await run_regime_once(state)
    assert reading is not None
    assert hist.readings == [reading]
    assert reading.inputs.breadth_pct == 1.0
    assert reading.inputs.dispersion is not None
    # Unreachable before the fix: breadth None -> UNKNOWN at VIX 15.
    assert reading.regime == "BULL"


def test_c7_loop_docstring_no_longer_promises_a_vix_spy_only_fallback():
    doc = " ".join((loop_mod.__doc__ or "").split())
    assert "the classifier runs on VIX + SPY only" not in doc
    assert "daily_cache_symbols" in doc


# ═══════════════════════════════════ K2 ═══════════════════════════════════


class _Clock:
    def __init__(self, t: datetime) -> None:
        self.t = t

    def __call__(self) -> datetime:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t = self.t + timedelta(seconds=seconds)


@pytest.fixture
async def db(tmp_path):
    d = await Database.connect(f"sqlite+aiosqlite:///{tmp_path}/regime.db")
    async with d.engine.begin() as conn:
        await conn.run_sync(
            lambda c: Base.metadata.create_all(c, tables=[RegimeHistoryModel.__table__])
        )
    yield d
    await d.close()


def _reading(label: str, *, vix: float = 15.0) -> RegimeReading:
    return RegimeReading(
        regime=label,
        score=0.0,
        inputs=RegimeInputs(vix=vix, spy_pct=0.01, breadth_pct=0.6, dispersion=0.005),
        reason="test",
    )


async def _seed_open_row(db, label: str, started_at: datetime) -> None:
    async with db.session() as s:
        s.add(RegimeHistoryModel(started_at=started_at, regime=label, vix=35.0))
        await s.commit()


async def _rows(db) -> list[tuple]:
    async with db.session() as s:
        r = await s.execute(
            select(RegimeHistoryModel.regime, RegimeHistoryModel.ended_at).order_by(
                RegimeHistoryModel.id
            )
        )
        return [tuple(x) for x in r.all()]


async def _ctx_regimes(history, *, enforce: bool) -> tuple:
    """(ctx.regime, ctx.regime_observed) from the REAL orchestrator."""
    orch = build_orchestrator(
        settings=_settings("PAPER", regime_enforce_gates=enforce),
        market_data=None,
        sizer=None,
        executor=None,
        kill_switch=None,
    )
    orch.regime_history = history
    ctx = await orch._build_ctx()
    return ctx.regime, ctx.regime_observed


async def test_k2_boot_with_detector_disabled_restores_nothing(db):
    # A FRESH open RISK_OFF row (1 min old): only the flag can hide it.
    clock = _Clock(RTH_T0)
    await _seed_open_row(db, "RISK_OFF", RTH_T0 - timedelta(minutes=1))

    hist = RegimeHistory(db, clock=clock)
    assert await hist.restore(detector_enabled=False) is None
    assert hist.current is None
    for enforce in (False, True):
        assert await _ctx_regimes(hist, enforce=enforce) == (None, None)
    assert await _rows(db) == [("RISK_OFF", None)]  # never rewritten

    # Control (non-vacuous): the SAME row with the detector ON is current.
    hist_on = RegimeHistory(db, clock=clock)
    assert await hist_on.restore(detector_enabled=True) == "RISK_OFF"
    assert hist_on.current == "RISK_OFF"
    assert await _ctx_regimes(hist_on, enforce=True) == ("RISK_OFF", "RISK_OFF")
    assert await _ctx_regimes(hist_on, enforce=False) == (None, "RISK_OFF")


def test_k2_lifespan_boot_restore_is_gated_on_the_detector_flag():
    src = (
        Path(loop_mod.__file__).resolve().parents[2].joinpath("lifespan.py")
        .read_text(encoding="utf-8")
    )
    assert "await regime_history.restore()" not in src  # no unconditional restore
    start = src.index("regime_history = RegimeHistory(db=db, broadcaster=broadcaster)")
    block = src[start : start + 800]
    assert "await regime_history.restore(" in block
    assert "detector_enabled=" in block
    assert "regime_detector_enabled" in block


async def test_k2_disabled_loop_cycle_stops_reporting_the_label_without_db_writes(db):
    clock = _Clock(RTH_T0)
    hist = RegimeHistory(db, clock=clock)
    assert await hist.note(_reading("RISK_OFF", vix=35.0)) is True
    assert hist.current == "RISK_OFF"

    yf = _YF(12.0)
    state = SimpleNamespace(
        settings=SimpleNamespace(regime_detector_enabled=False),
        market_data=await _warm_md(),
        yfinance=yf,
        regime_history=hist,
    )
    for _ in range(3):
        assert await run_regime_once(state) is None
        assert hist.current is None
        assert await _ctx_regimes(hist, enforce=True) == (None, None)
    assert yf.calls == 0  # still gated before any I/O
    assert await _rows(db) == [("RISK_OFF", None)]  # open row untouched


async def test_k2_label_without_a_fresh_reading_for_three_rth_cycles_is_not_current(db):
    clock = _Clock(RTH_T0)
    hist = RegimeHistory(db, clock=clock)
    await hist.note(_reading("RISK_OFF", vix=35.0))

    clock.advance(3 * loop_mod.INTERVAL_RTH_S - 1)
    assert hist.current == "RISK_OFF"
    clock.advance(2)
    assert hist.current is None
    assert await _ctx_regimes(hist, enforce=True) == (None, None)
    assert await _rows(db) == [("RISK_OFF", None)]  # the DB is not rewritten

    # A fresh reading of the SAME label is a measurement, not a transition.
    assert await hist.note(_reading("RISK_OFF", vix=35.0)) is False
    assert hist.current == "RISK_OFF"
    assert await _rows(db) == [("RISK_OFF", None)]


async def test_k2_off_hours_window_follows_the_1800s_cadence(db):
    clock = _Clock(OFF_HOURS_T0)
    hist = RegimeHistory(db, clock=clock)
    await hist.note(_reading("BEAR"))

    clock.advance(3 * loop_mod.INTERVAL_RTH_S + 1)  # an RTH window would be over
    assert hist.current == "BEAR"
    clock.advance(3 * loop_mod.INTERVAL_OFF_HOURS_S - (3 * loop_mod.INTERVAL_RTH_S + 1) - 1)
    assert hist.current == "BEAR"
    clock.advance(2)
    assert hist.current is None


async def test_k2_stable_label_measured_every_cycle_never_goes_stale(db):
    clock = _Clock(RTH_T0)
    hist = RegimeHistory(db, clock=clock)
    state = SimpleNamespace(
        settings=SimpleNamespace(regime_detector_enabled=True),
        market_data=await _warm_md(),
        yfinance=_YF(15.0),
        regime_history=hist,
    )
    # 40 RTH cycles = 200 minutes, far past the 15-minute window.
    for i in range(40):
        loop_mod.reset_vix_cache()
        reading = await run_regime_once(state)
        assert reading is not None and reading.regime == "BULL", i
        assert hist.current == "BULL", i
        clock.advance(loop_mod.INTERVAL_RTH_S)
        assert hist.current == "BULL", i  # still current just before the next reading
    assert await _rows(db) == [("BULL", None)]  # one transition row, never rewritten
    assert hist.last_reading_at == clock.t - timedelta(seconds=loop_mod.INTERVAL_RTH_S)


async def test_k2_vix_outage_holds_the_label_briefly_then_reports_none_never_a_flip(db):
    clock = _Clock(RTH_T0)
    hist = RegimeHistory(db, clock=clock)
    state = SimpleNamespace(
        settings=SimpleNamespace(regime_detector_enabled=True),
        market_data=await _warm_md(),
        yfinance=_YF(35.0),
        regime_history=hist,
    )
    reading = await run_regime_once(state)
    assert reading is not None and reading.regime == "RISK_OFF"

    state.yfinance = _YF(None)  # outage: every later cycle is skipped
    for _ in range(2):
        clock.advance(loop_mod.INTERVAL_RTH_S)
        loop_mod.reset_vix_cache()
        assert await run_regime_once(state) is None
        assert hist.current == "RISK_OFF"
    clock.advance(loop_mod.INTERVAL_RTH_S + 1)
    loop_mod.reset_vix_cache()
    assert await run_regime_once(state) is None
    assert hist.current is None  # unmeasured -> None, never an invented BULL
    assert await _rows(db) == [("RISK_OFF", None)]


async def test_k2_old_restored_row_is_the_transition_anchor_but_not_current(db):
    clock = _Clock(RTH_T0)
    await _seed_open_row(db, "RISK_OFF", RTH_T0 - timedelta(days=3))
    hist = RegimeHistory(db, clock=clock)

    assert await hist.restore(detector_enabled=True) == "RISK_OFF"
    assert hist.current is None  # last known measurement was 3 days ago
    assert await _ctx_regimes(hist, enforce=True) == (None, None)

    # The first reading of the same label continues the row (no transition).
    assert await hist.note(_reading("RISK_OFF", vix=35.0)) is False
    assert hist.current == "RISK_OFF"
    assert await _rows(db) == [("RISK_OFF", None)]

    # A different label closes it and opens a new row, exactly as before.
    clock.advance(60)
    assert await hist.note(_reading("BULL")) is True
    rows = await _rows(db)
    assert [r[0] for r in rows] == ["RISK_OFF", "BULL"]
    assert rows[0][1] is not None and rows[1][1] is None
    assert hist.current == "BULL"


async def test_k2_recently_measured_restored_row_is_current_until_its_window_ends(db):
    clock = _Clock(RTH_T0)
    await _seed_open_row(db, "BULL", RTH_T0 - timedelta(minutes=5))
    hist = RegimeHistory(db, clock=clock)

    assert await hist.restore() == "BULL"
    assert hist.current == "BULL"
    clock.advance(10 * 60 + 1)  # 15 min + 1 s after its only known measurement
    assert hist.current is None


async def test_k2_contradicting_reading_that_fails_to_persist_stops_the_old_label(db):
    clock = _Clock(RTH_T0)
    hist = RegimeHistory(db, clock=clock)
    await hist.note(_reading("RISK_OFF", vix=35.0))
    assert hist.current == "RISK_OFF"

    class _DownDB:
        def session(self):
            raise RuntimeError("db down")

    hist.db = _DownDB()
    with pytest.raises(RuntimeError):
        await hist.note(_reading("BULL"))
    # The market was just measured as NOT RISK_OFF: stop reporting it.
    assert hist.current is None
