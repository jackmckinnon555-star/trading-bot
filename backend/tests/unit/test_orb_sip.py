"""P.98 E — ORB_SIP: ORB_BREAKOUT + the "Stocks in Play" opening-RVOL gate.

VALIDATION-BOOK-ONLY PROBE. These tests pin three things:

  1. the inherited ORB rule is UNCHANGED (every threshold is the parent's
     default) — the probe adds a gate, it does not re-tune a strategy;
  2. the gate does what the citation describes (RVOL >= 1.0 AND the day's
     top-N by RVOL) and fails QUIETLY on thin history rather than scoring a
     symbol on a fabricated RVOL;
  3. it can never reach the real book: registered DISABLED in the primary
     orchestrator with a STRUCTURAL reason, and kept by the baseline runner.

No test here asserts an edge — none exists to assert (the replay harness
returns INSUFFICIENT_HISTORY for INTRADAY strategies on free data).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import AsyncIterator
from zoneinfo import ZoneInfo

import pytest

from app.modules.strategies.base import PlatformCtx, TradeProposal
from app.modules.strategies.orb_breakout import ORBBreakoutConfig
from app.modules.strategies.orb_sip import (
    ORBStocksInPlayConfig,
    ORBStocksInPlayStrategy,
)

ET = ZoneInfo("America/New_York")
WEEKDAY = datetime(2026, 5, 26, tzinfo=ET)  # Tuesday


def _at(day: datetime, hour: int, minute: int) -> datetime:
    return day.replace(hour=hour, minute=minute, second=0, microsecond=0)


@dataclass
class _Bar:
    symbol: str
    ts: datetime
    open: float = 100.0
    high: float = 100.0
    low: float = 100.0
    close: float = 100.0
    volume: int = 1000


def _session_bars(symbol: str, day: datetime, *, volume: int) -> list[_Bar]:
    """One session of 5-min bars, 9:30→9:55 ET, stamped in UTC.

    Two fixture facts matter:

    * `relative_volume._bucket_minute` reads the raw clock fields and the
      strategy passes `ctx.now` (UTC) as the reference, so these bars are
      stamped in UTC exactly as the live rings are. Mixing frames would
      silently bucket today against nothing and read RVOL 0.
    * The parent builds its OPENING RANGE from `today_bars` (P.97 A2), so
      these carry the same 148–152 range the breakout setup assumes. Flat
      bars here would build a degenerate range and block the parent before
      the gate under test ever ran. They stop at 9:55 so the post-OR
      breakout bar reaches the strategy through `last_bar` alone.
    """
    out: list[_Bar] = []
    t = _at(day, 9, 30)
    while t <= _at(day, 9, 55):
        out.append(
            _Bar(
                symbol=symbol, ts=t.astimezone(UTC), volume=volume,
                high=152.0, low=148.0, close=150.0, open=150.0,
            )
        )
        t += timedelta(minutes=5)
    return out


@dataclass
class _StubMD:
    """MarketData stub: the ORB parent's surface plus the two getters the
    RVOL gate probes (`historical_intraday_bars`, `today_bars`)."""

    bars: dict[str, _Bar] = field(default_factory=dict)
    atrs: dict[str, float] = field(default_factory=dict)
    spreads: dict[str, float] = field(default_factory=dict)
    history: dict[str, list[_Bar]] = field(default_factory=dict)
    today: dict[str, list[_Bar]] = field(default_factory=dict)

    def last_bar(self, symbol: str) -> _Bar | None:
        return self.bars.get(symbol)

    def atr(self, symbol: str) -> float | None:
        return self.atrs.get(symbol)

    def daily_bars_cached(self, symbol: str, n: int = 2):
        a = self.atrs.get(symbol)
        if a is None:
            return []
        base = datetime(2020, 1, 1, tzinfo=UTC)
        return [
            SimpleNamespace(
                high=100.0 + a / 2.0, low=100.0 - a / 2.0, close=100.0,
                ts=base + timedelta(days=i),
            )
            for i in range(n)
        ]

    def median_spread_bps(self, symbol: str) -> float | None:
        return self.spreads.get(symbol)

    def historical_intraday_bars(self, symbol: str, days: int = 20):
        return self.history.get(symbol, [])

    def today_bars(self, symbol: str):
        return self.today.get(symbol, [])

    async def update_subscriptions(self, symbols):
        return None


def _ctx(*, now_et: datetime, md: _StubMD, regime: str | None = "UNKNOWN") -> PlatformCtx:
    return PlatformCtx(
        tenant_id="default",
        now=now_et.astimezone(UTC),
        equity=10_000.0,
        open_positions={},
        regime=regime,
        market_data=md,
        anthropic=None,
        finnhub=None,
    )


async def _collect(it: AsyncIterator[TradeProposal]) -> list[TradeProposal]:
    return [p async for p in it]


def _seed_rvol(
    md: _StubMD, symbol: str, *, rvol: float, history_days: int = 6
) -> None:
    """Give `symbol` an opening RVOL of ~`rvol`: `history_days` prior
    sessions at 1,000 per bar, today at `rvol` x that."""
    hist: list[_Bar] = []
    for i in range(history_days, 0, -1):
        hist.extend(_session_bars(symbol, WEEKDAY - timedelta(days=i), volume=1000))
    md.history[symbol] = hist
    md.today[symbol] = _session_bars(symbol, WEEKDAY, volume=int(1000 * rvol))


async def _run_breakout(
    md: _StubMD, s: ORBStocksInPlayStrategy, symbols: list[str]
) -> list[TradeProposal]:
    """Drive one symbol-set through the parent's real two-phase sequence:
    build the opening range inside the window, then a post-OR breakout bar."""
    # `volume` is set well above the RVOL fixture's per-bar volume so the
    # parent's own volume-confirmation gate passes and these tests isolate
    # the added RVOL gate.
    for sym in symbols:
        md.bars[sym] = _Bar(
            symbol=sym, ts=_at(WEEKDAY, 9, 35), high=152.0, low=148.0,
            close=150.0, volume=1_000_000,
        )
    await _collect(s.emit_proposals(_ctx(now_et=_at(WEEKDAY, 9, 45), md=md)))
    for sym in symbols:
        md.bars[sym] = _Bar(
            symbol=sym, ts=_at(WEEKDAY, 10, 5), high=153.0, low=151.5,
            close=152.8, volume=1_000_000,
        )
    return await _collect(
        s.emit_proposals(_ctx(now_et=_at(WEEKDAY, 10, 6), md=md))
    )


# ═════════════════════ the inherited rule is unchanged ═════════════════════


def test_every_inherited_orb_threshold_is_the_parents_default():
    """The probe adds a gate; it does not re-tune ORB_BREAKOUT."""
    parent = ORBBreakoutConfig()
    child = ORBStocksInPlayConfig()
    for f in parent.__dataclass_fields__:
        assert getattr(child, f) == getattr(parent, f), f"{f} was re-tuned"


def test_the_added_gate_is_the_registered_spec():
    cfg = ORBStocksInPlayConfig()
    assert cfg.min_rvol == 1.0
    assert cfg.top_n == 5
    assert cfg.rvol_min_history_days == 5


def test_a_plain_orb_config_is_refused():
    with pytest.raises(TypeError):
        ORBStocksInPlayStrategy(universe=["AAPL"], config=ORBBreakoutConfig())


# ═════════════════════════════ the RVOL gate ═════════════════════════════


@pytest.mark.asyncio
async def test_in_play_symbol_emits_the_inherited_breakout():
    """Control: with RVOL above the floor the parent's breakout still fires,
    so the blocking test below isolates the gate rather than a broken setup."""
    md = _StubMD(atrs={"AAPL": 2.0})
    _seed_rvol(md, "AAPL", rvol=2.0)
    s = ORBStocksInPlayStrategy(universe=["AAPL"])
    proposals = await _run_breakout(md, s, ["AAPL"])
    assert len(proposals) == 1
    assert proposals[0].side == "BUY"
    assert proposals[0].bracket.stop_price == 148.0  # the OR low, unchanged


@pytest.mark.asyncio
async def test_rvol_below_the_floor_blocks_a_breakout_the_parent_would_take():
    md = _StubMD(atrs={"AAPL": 2.0})
    _seed_rvol(md, "AAPL", rvol=0.5)  # not in play
    s = ORBStocksInPlayStrategy(universe=["AAPL"])
    assert await _run_breakout(md, s, ["AAPL"]) == []


@pytest.mark.asyncio
async def test_only_the_top_five_by_rvol_enter():
    """Seven symbols all above the floor, all with a valid breakout → only
    the five most in play trade."""
    rvols = {
        "AAA": 7.0, "BBB": 6.0, "CCC": 5.0, "DDD": 4.0,
        "EEE": 3.0, "FFF": 2.0, "GGG": 1.5,
    }
    md = _StubMD(atrs={s: 2.0 for s in rvols})
    for sym, r in rvols.items():
        _seed_rvol(md, sym, rvol=r)
    s = ORBStocksInPlayStrategy(universe=list(rvols))
    proposals = await _run_breakout(md, s, list(rvols))
    assert {p.symbol for p in proposals} == {"AAA", "BBB", "CCC", "DDD", "EEE"}


@pytest.mark.asyncio
async def test_thin_history_fails_the_gate_quietly():
    """Fewer distinct prior sessions than the baseline needs → no emission,
    no exception, and no RVOL invented for the symbol."""
    md = _StubMD(atrs={"AAPL": 2.0})
    _seed_rvol(md, "AAPL", rvol=5.0, history_days=2)  # < rvol_min_history_days
    s = ORBStocksInPlayStrategy(universe=["AAPL"])
    assert await _run_breakout(md, s, ["AAPL"]) == []
    assert "AAPL" not in s._rvol_today


@pytest.mark.asyncio
async def test_missing_getters_fail_the_gate_rather_than_raising():
    """A MarketData without the RVOL getters (an older facade / a double)
    must not crash the tick."""

    class _Bare(_StubMD):
        historical_intraday_bars = None  # type: ignore[assignment]
        today_bars = None  # type: ignore[assignment]

    md = _Bare(atrs={"AAPL": 2.0})
    s = ORBStocksInPlayStrategy(universe=["AAPL"])
    assert await _run_breakout(md, s, ["AAPL"]) == []


@pytest.mark.asyncio
async def test_the_proposal_records_the_rvol_that_selected_it():
    md = _StubMD(atrs={"AAPL": 2.0})
    _seed_rvol(md, "AAPL", rvol=3.0)
    s = ORBStocksInPlayStrategy(universe=["AAPL"])
    proposals = await _run_breakout(md, s, ["AAPL"])
    assert len(proposals) == 1
    assert proposals[0].extra["opening_rvol"] == pytest.approx(3.0, rel=1e-6)
    assert proposals[0].extra["sip_top_n"] == 5


@pytest.mark.asyncio
async def test_the_pre_lock_phase_still_sees_the_whole_universe():
    """The gate runs only once the opening range can lock; before that the
    parent must keep building ranges for EVERY symbol, or a name that is in
    play at 10:00 would have no range to break out of."""
    md = _StubMD(atrs={"AAPL": 2.0, "MSFT": 2.0})
    s = ORBStocksInPlayStrategy(universe=["AAPL", "MSFT"])
    for sym in ("AAPL", "MSFT"):
        md.bars[sym] = _Bar(
            symbol=sym, ts=_at(WEEKDAY, 9, 35), high=152.0, low=148.0, close=150.0
        )
    await _collect(s.emit_proposals(_ctx(now_et=_at(WEEKDAY, 9, 45), md=md)))
    assert s.universe == ["AAPL", "MSFT"]  # ungated outside the gate phase
    assert set(s._orb) == {"AAPL", "MSFT"}


@pytest.mark.asyncio
async def test_health_reports_the_configured_universe_not_the_gated_view():
    md = _StubMD(atrs={"AAPL": 2.0, "MSFT": 2.0})
    _seed_rvol(md, "AAPL", rvol=3.0)
    _seed_rvol(md, "MSFT", rvol=0.2)
    s = ORBStocksInPlayStrategy(universe=["AAPL", "MSFT"])
    await _run_breakout(md, s, ["AAPL", "MSFT"])
    h = s.health()
    assert h["tracked_symbols"] == 2
    assert h["in_play"] == ["AAPL"]
    assert h["baseline_only"] is True


# ═══════════════════ registration: never the real book ═══════════════════


def test_declares_itself_baseline_only():
    assert ORBStocksInPlayStrategy.baseline_only is True
    assert ORBStocksInPlayStrategy.id == "ORB_SIP"


def test_baseline_only_probe_is_a_structural_disable_reason():
    """So `/enable`, the boot override replay and a self-refine
    STRATEGY_ENABLE all refuse it without an explicit force."""
    from app.modules.strategies.orchestrator import (
        BASELINE_ONLY_PROBE,
        is_structural_disable_reason,
    )

    assert is_structural_disable_reason(BASELINE_ONLY_PROBE)


def test_registered_in_the_suite_for_every_mode():
    from app.modules.strategies.registry import _build_suite

    for mode in ("DEMO", "PAPER", "LIVE"):
        ids = [s.id for s in _build_suite(SimpleNamespace(mode=mode))]
        assert "ORB_SIP" in ids, mode


@pytest.mark.parametrize("mode", ["DEMO", "PAPER"])
def test_kept_by_the_baseline_runner(mode):
    """The INVERSE of the exclusions around it: a strategy registered but
    structurally disabled in the primary must still be booked on the
    validation book — that book is its only evidence path."""
    from app.modules.strategies.registry import (
        _build_suite,
        build_baseline_strategies,
    )

    settings = SimpleNamespace(mode=mode)
    registered = {s.id for s in _build_suite(settings)}
    assert "ORB_SIP" in registered
    kept = {s.id for s in build_baseline_strategies(settings, registered)}
    assert "ORB_SIP" in kept
