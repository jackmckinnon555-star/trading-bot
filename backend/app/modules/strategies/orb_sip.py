"""ORB_SIP — ORB_BREAKOUT + a "Stocks in Play" opening-RVOL gate (P.98 E).

VALIDATION-BOOK-ONLY PROBE (operator decision, Sep 2026). This is NOT
an edge claim and carries NO recorded verdict yet.

What it is
──────────
`ORBStocksInPlayStrategy` is `ORBBreakoutStrategy` with its rule left
UNCHANGED — every inherited threshold (range window, ATR band, reward
multiple, breakout strength, volume confirmation, spread cap, cutoff,
sizing) is the ORB_BREAKOUT default, in every mode — plus ONE added
gate, applied per emit once the opening range can lock:

    a symbol enters the inherited ORB logic only if its opening
    relative volume (`compute_rvol`: today's cumulative volume vs the
    ~20-session average cumulative volume at the same time of day)
    is >= 1.0 AND it ranks in the day's top-5 by RVOL across the
    strategy's universe.

Why (the citation, not a result)
────────────────────────────────
Zarattini & Aziz (2024), the "Stocks in Play" paper: selecting the
opening-range-breakout universe by opening relative volume "does almost
all the work" — the breakout rule itself is secondary to trading the
names the market is actually paying attention to that morning. The
parent already cites the same authors' ORB study (SSRN 4729284).
This module tests whether that selection helps HERE, on THIS universe,
with THIS data — nothing more.

Evidence path (honest)
──────────────────────
* No backtest exists: the platform's replay harness (`bar_replay.py`)
  returns INSUFFICIENT_HISTORY for INTRADAY strategies on free data, so
  no Sharpe / DSR / hit-rate can be quoted for this probe.
* The $10k virtual VALIDATION BOOK is therefore its ONLY evidence path.
  `baseline_only = True` makes the registry register it in the primary
  orchestrator DISABLED (`BASELINE_ONLY_PROBE`) so it never touches the
  real paper/live book, while `build_baseline_strategies` KEEPS it so
  the BaselineRunner books it on the validation book like every other
  scored strategy.
* The record it accrues there is judged by the same conviction
  machinery as everything else; the verdict, whatever it says, gets
  recorded verbatim in docs/RESEARCH_LOG.md (pre-registered by P.98 G).

Universe
────────
The 59-name polled set MarketData already holds: the 18-name
`_DEMO_UNIVERSE` core plus the 41-name `SmallCapUniverse.demo_universe()`
(registry `boot_symbols`). No new subscriptions — the small caps are
already REST-polled for SMALL_CAP_RUNNER.

Data access copies SMALL_CAP_RUNNER's pattern (`historical_intraday_bars`
for the RVOL baseline, `today_bars` for today's cumulative volume) —
duck-typed getattr probes that never raise; a symbol whose history is
too thin for a baseline fails the gate QUIETLY (count-only skip) rather
than being scored on a fabricated RVOL.
"""
from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

import structlog

from app.modules.strategies.base import PlatformCtx, TradeProposal
from app.modules.strategies.orb_breakout import (
    ET,
    RTH_OPEN,
    ORBBreakoutConfig,
    ORBBreakoutStrategy,
)
from app.modules.strategies.relative_volume import compute_rvol

log = structlog.get_logger("strategy.orb_sip")


# ───────────────────────── config ─────────────────────────


@dataclass(slots=True)
class ORBStocksInPlayConfig(ORBBreakoutConfig):
    """ORB_BREAKOUT's config, UNCHANGED, plus the one added gate.

    Every inherited field keeps its `ORBBreakoutConfig` default — the
    probe inherits the rule verbatim (pinned by test_orb_sip.py). The
    four fields below are the whole "Stocks in Play" gate; they are the
    registered parameters and are never tuned to results.
    """

    # Opening relative volume floor: today's cumulative volume must be at
    # least the same-time-of-day average (RVOL >= 1.0 — "in play at all").
    min_rvol: float = 1.0

    # Cross-sectional rank cap: only the day's top-N symbols by RVOL
    # across the universe enter the inherited ORB logic.
    top_n: int = 5

    # Lookback (calendar days) requested from `historical_intraday_bars`
    # for the RVOL baseline (~20 sessions; bounded by the ring's depth).
    rvol_history_days: int = 20

    # Minimum DISTINCT prior sessions the baseline needs before an RVOL is
    # computed at all (mirrors `compute_rvol(min_days=)`). Below this the
    # symbol fails the gate quietly instead of being scored on noise.
    rvol_min_history_days: int = 5


# ───────────────────────── strategy ─────────────────────────


class ORBStocksInPlayStrategy(ORBBreakoutStrategy):
    """ORB_BREAKOUT + the opening-RVOL "Stocks in Play" gate. See the
    module docstring: validation-book-only probe, no edge claim."""

    id = "ORB_SIP"
    # P.98 E — VALIDATION-BOOK-ONLY. The registry registers this strategy
    # in the primary orchestrator DISABLED (reason BASELINE_ONLY_PROBE) in
    # every mode and `build_baseline_strategies` keeps it, so its ONLY
    # evidence path is the $10k virtual book. Defined here (not on
    # StrategyBase) — `getattr(s, "baseline_only", False)` elsewhere.
    baseline_only: bool = True
    # sleeve_pct / timeframe / requires / hitl: inherited from ORB_BREAKOUT.

    def __init__(
        self,
        *,
        universe: list[str] | None = None,
        config: ORBStocksInPlayConfig | None = None,
    ) -> None:
        if config is not None and not isinstance(config, ORBStocksInPlayConfig):
            raise TypeError(
                "ORB_SIP needs an ORBStocksInPlayConfig (ORB_BREAKOUT's "
                "config plus the RVOL gate fields)"
            )
        # Private state the `universe` property reads — set BEFORE the
        # parent's __init__ assigns `self.universe` (routed to the setter).
        self._all_symbols: list[str] = []
        self._in_play: list[str] | None = None
        self._last_in_play: list[str] = []
        self._rvol_today: dict[str, float] = {}
        self._staged_thoughts: Any = None
        # RVOL baseline cache, keyed per symbol → (trading date, bars).
        # SMALL_CAP_RUNNER's cache never expires; this one is refreshed
        # on the first tick of each session so a multi-day process does
        # not keep scoring today against a baseline frozen at boot.
        self._rvol_history_cache: dict[str, tuple[date, list[Any]]] = {}
        super().__init__(
            universe=universe, config=config or ORBStocksInPlayConfig()
        )

    # ─────────────────────── universe (gated view) ───────────────────────

    @property
    def universe(self) -> list[str]:
        """The symbol list the inherited ORB body iterates. Outside a
        gated tick this is the full configured universe; inside one it
        is the in-play subset selected by `_select_in_play`."""
        return self._in_play if self._in_play is not None else self._all_symbols

    @universe.setter
    def universe(self, symbols: list[str] | None) -> None:
        self._all_symbols = list(symbols or [])

    # ─────────────────────── P.51 thought-trace hand-off ───────────────────────

    def begin_tick_thoughts(self) -> Any:
        """The inherited `emit_proposals` opens its own TickThoughts; the
        gate below runs BEFORE that body and must count into the SAME
        object so each tick records exactly ONE summary. `emit_proposals`
        stages the tick's TickThoughts here and the parent's call consumes
        it — synchronously, on the parent generator's first step, with no
        await in between, so no other tick can observe the staged value."""
        staged = self._staged_thoughts
        if staged is not None:
            self._staged_thoughts = None
            return staged
        return super().begin_tick_thoughts()

    # ─────────────────────── proposal emit ───────────────────────

    async def emit_proposals(
        self, ctx: PlatformCtx
    ) -> AsyncIterator[TradeProposal]:
        t = self.begin_tick_thoughts()
        self._in_play = None
        # Stage before the gate runs so a gate failure still closes the
        # summary (the `finally` finishes whatever the parent never took).
        self._staged_thoughts = t
        try:
            if self._in_gate_phase(ctx):
                self._in_play = self._select_in_play(ctx, t)
                if not self._in_play:
                    # Nothing in play: the inherited body would misreport
                    # "universe empty"; end the tick on the gate's counts.
                    return
            async for proposal in super().emit_proposals(ctx):
                try:
                    rvol = self._rvol_today.get(proposal.symbol)
                    if rvol is not None:
                        proposal.extra["opening_rvol"] = rvol
                        proposal.extra["sip_top_n"] = int(self.config.top_n)
                except Exception:  # noqa: BLE001 — annotation only
                    pass
                yield proposal
        finally:
            self._in_play = None
            if self._staged_thoughts is t:
                # The inherited body never started (empty in-play set or
                # a gate exception) — the summary is ours to finish.
                self._staged_thoughts = None
                self.end_tick_thoughts(t)

    # ─────────────────────── the added gate ───────────────────────

    def _in_gate_phase(self, ctx: PlatformCtx) -> bool:
        """True only when the inherited body would actually evaluate
        symbols (its Phase 3: range lockable, before the entry cutoff,
        weekday, regime allowed, universe configured). Mirrors the
        parent's whole-strategy blocks so the gate never streams skips
        into a tick the parent blocks anyway, and so the pre-lock range
        building (Phase 2) keeps seeing the FULL universe."""
        cfg = self.config
        if not self._all_symbols:
            return False
        if ctx.regime is not None and ctx.regime not in cfg.regime_whitelist:
            return False
        try:
            now_et = ctx.now.astimezone(ET)
        except Exception:  # noqa: BLE001 — a bad clock is the parent's block
            return False
        if now_et.weekday() >= 5:
            return False
        today = now_et.date()
        or_end = datetime.combine(today, RTH_OPEN, tzinfo=ET) + timedelta(
            minutes=cfg.range_minutes
        )
        emit_until = datetime.combine(today, cfg.emit_until_et, tzinfo=ET)
        return or_end <= ctx.now < emit_until

    def _select_in_play(self, ctx: PlatformCtx, t: Any) -> list[str]:
        """Score every symbol's opening RVOL; return the day's top-N with
        RVOL >= min_rvol (RVOL desc, symbol asc on ties — deterministic).
        Every symbol is counted exactly once across the two engines of
        the tick: the ones this gate rejects are scanned + skipped HERE,
        the in-play survivors are scanned by the inherited body."""
        cfg = self.config
        today = ctx.now.astimezone(ET).date()
        ranked: list[tuple[float, str]] = []
        self._rvol_today = {}
        for sym in self._all_symbols:
            history = self._get_rvol_history(sym, ctx, today)
            if self._distinct_days(history) < int(cfg.rvol_min_history_days):
                # Too thin for a same-time-of-day baseline — fail QUIETLY
                # (count-only; 40+ symbols × every tick would flood the
                # stream with a data-depth fact, not a decision).
                t.scanned()
                t.skip_quiet(sym, "rvol_history")
                continue
            today_bars = self._get_today_bars(sym, ctx)
            try:
                rvol = float(
                    compute_rvol(
                        today_bars,
                        history,
                        now=ctx.now,
                        min_days=int(cfg.rvol_min_history_days),
                    )
                )
            except Exception:  # noqa: BLE001 — never let telemetry math raise
                rvol = 0.0
            self._rvol_today[sym] = rvol
            if rvol < cfg.min_rvol:
                t.scanned()
                t.skip(
                    sym,
                    "rvol",
                    f"{sym} opening RVOL {rvol:.2f}× < {cfg.min_rvol:.1f}× "
                    "— not in play",
                )
                continue
            ranked.append((rvol, sym))

        ranked.sort(key=lambda rs: (-rs[0], rs[1]))
        top_n = max(0, int(cfg.top_n))
        in_play = [sym for _, sym in ranked[:top_n]]
        for rvol, sym in ranked[top_n:]:
            t.scanned()
            t.skip(
                sym,
                "rvol_rank",
                f"{sym} opening RVOL {rvol:.2f}× outside today's top-{top_n} "
                "— not in play",
            )
        if ranked:
            best_rvol, best_sym = ranked[0]
            t.best("rvol", f"{best_rvol:.1f}× ({best_sym})")
        for rank, (rvol, sym) in enumerate(ranked[:top_n], start=1):
            t.candidate(
                sym,
                f"{sym} in play — opening RVOL {rvol:.2f}× "
                f"(#{rank} of top-{top_n})",
            )
        self._last_in_play = list(in_play)
        return in_play

    # ─────────────────────── data access (SMALL_CAP_RUNNER pattern) ───────────────────────

    @staticmethod
    def _distinct_days(bars: list[Any]) -> int:
        days: set[Any] = set()
        for b in bars:
            try:
                days.add(b.ts.date())
            except Exception:  # noqa: BLE001 — malformed bar → not a session
                continue
        return len(days)

    def _get_rvol_history(
        self, symbol: str, ctx: PlatformCtx, today: date
    ) -> list[Any]:
        """Prior-session 5-min bars for the RVOL baseline (cached per
        symbol per trading date). Never raises; [] when unavailable."""
        cached = self._rvol_history_cache.get(symbol)
        if cached is not None and cached[0] == today:
            return cached[1]
        md = ctx.market_data
        getter = getattr(md, "historical_intraday_bars", None)
        if getter is None:
            return []
        try:
            bars = getter(symbol, days=int(self.config.rvol_history_days))
        except Exception:  # noqa: BLE001 — best-effort probe
            return []
        bars_list = list(bars or [])
        # P.55 — never cache an EMPTY result: right after boot the rings
        # hold no prior-day bars yet; caching [] would keep the gate shut
        # for the session even after history accumulates.
        if bars_list:
            self._rvol_history_cache[symbol] = (today, bars_list)
        return bars_list

    def _get_today_bars(self, symbol: str, ctx: PlatformCtx) -> list[Any]:
        """Today's 5-min bars so far (`today_bars`, else a wide
        `recent_bars` tail). Never raises; [] when unavailable."""
        md = ctx.market_data
        getter = getattr(md, "today_bars", None)
        if getter is not None:
            try:
                return list(getter(symbol) or [])
            except Exception:  # noqa: BLE001
                pass
        getter2 = getattr(md, "recent_bars", None)
        if getter2 is not None:
            try:
                return list(getter2(symbol, n=78) or [])  # ~6.5h × 12 bars/h
            except Exception:  # noqa: BLE001
                return []
        return []

    # ─────────────────────── observability ───────────────────────

    def health(self) -> dict[str, object]:
        h = super().health()
        # The parent counts `len(self.universe)`, which is the in-play
        # subset if health is read mid-tick — report the configured set.
        h["tracked_symbols"] = len(self._all_symbols)
        h["in_play"] = list(self._last_in_play)
        h["baseline_only"] = True
        return h


__all__ = ["ORBStocksInPlayConfig", "ORBStocksInPlayStrategy"]
