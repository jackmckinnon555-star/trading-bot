"""SMALL_CAP_RUNNER — momentum-continuation strategy for small-caps (P.47).

Catches the 2nd/3rd hour of "runner" patterns on sub-$2B stocks:
unusual relative volume + price gap from prior close + range
expansion + technical 5-min breakout confirmation. Honest about
what it CAN'T do (pre-market spikes — needs paid data) and what it
CAN do (the 10:00-14:00 ET continuation leg of a runner).

This strategy COMPLEMENTS the existing stack:
  * MOMENTUM_V2 — large caps only, skips first 15 min (P.50), daily timeframe
  * ORB_BREAKOUT — large caps, opening-range only
  * EARNINGS_SHORT_VOL — sells volatility (opposite of runners)
  * PAIRS_STAT_ARB — mean-reversion (opposite of runners)
  * LLM_EVENT — catalyst-driven (complementary; P.47 also extends it)

The 10 gates filter out the false-positive failure modes that have
historically broken pure momentum-on-small-caps:

  1. Universe member         — sub-$2B, ≥$500k ADV, NASDAQ/NYSE
  2. Relative volume (RVOL)  — ≥ 3× the 20-day avg at same TOD
  3. Gap from prior close    — current ≥ prior_close × 1.05 (already up ≥5%)
  4. Range expansion         — today's TR ≥ 1.5× ATR(14)
  5. 5-min breakout confirm  — current bar close > prior bar high
  6. Spread filter           — median 5-min spread ≤ 50 bps
                                (looser than MOMENTUM_V2's 8 bps —
                                 small-caps are wider)
  7. Late-day cutoff         — no new entries past 14:00 ET
                                (runners fade into close)
  8. One per day per symbol  — no re-entries after position opens
  9. Regime filter           — skip BEAR (runners are bull-regime)
 10. Anti-parabolic          — skip if today's intraday move > 50%
                                (the move already happened; bad R/R)

Bracket:
  Entry  = current 5-min bar close
  Stop   = min(today's VWAP, prior 5-min bar low) × 0.99
  Target = entry + 2 × (entry - stop)        (2R minimum)
  Max hold = 4 hours

Honest expectations:
  Hit rate ~35-45% (lower than income strategies, higher than
                    naive momentum chasing)
  Win/loss target  2.5-3.5R (wins must be large to overcome the
                              modest hit rate)
  Slippage         1-3% per round-trip on small-caps (vs 0.05% SPY)
"""
from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import date, datetime
from datetime import time as dtime
from typing import Any
from zoneinfo import ZoneInfo

import structlog

from app.modules.strategies.base import (
    BracketSpec,
    PlatformCtx,
    SizeHint,
    StrategyBase,
    TradeProposal,
)
from app.modules.strategies.relative_volume import compute_rvol
from app.modules.strategies.small_cap_universe import (
    SmallCapUniverse,
)

log = structlog.get_logger("strategy.small_cap_runner")

ET = ZoneInfo("America/New_York")


# ───────────────────────── config ─────────────────────────


@dataclass(slots=True)
class SmallCapRunnerConfig:
    """All knobs operator-tunable via TUNABLE_PARAMS (P.28.A1.5)."""

    # Late-cutoff for new entries — small-cap runners fade into the
    # close, so don't enter in the final 2 hours.
    emit_until_et: dtime = dtime(14, 0)

    # Relative volume threshold. P.60.D — 3× → 4× (LIVE default). The live
    # 30% WR / −$7.4 EV said the entry was too loose; a higher RVOL bar
    # demands stronger unusual-attention conviction (fewer, higher-quality
    # entries). DEMO/PAPER stay relaxed (RELAXED_PARAMS min_rvol=2.0) to
    # keep generating comparison data; the tightening is a LIVE-readiness
    # change (SMALL_CAP is PromotionGate-gated out of LIVE until it proves out).
    min_rvol: float = 4.0

    # Gap-from-prior-close threshold. 5% is the operator-research
    # floor — below that, the "runner" is just normal volatility.
    min_gap_pct: float = 0.05

    # Range-expansion threshold (today's TR / ATR(14)).
    # P.60.D — 1.5 → 2.0 (all modes): demand a clearer range expansion so
    # ordinary-volatility days don't masquerade as runners.
    min_range_atr_mult: float = 2.0

    # Spread cap — looser than MOMENTUM_V2 (8 bps) because small-caps
    # have wider quotes, but still excludes the worst illiquid names.
    # P.60.D — 50 → 25 (all modes): the widest-quote names were where the
    # slippage ate the edge; 25 bps still admits liquid small-caps.
    max_spread_bps: float = 25.0

    # Anti-parabolic gate — if today's move is already > 50%, the
    # move has happened and entering now has bad R/R.
    max_intraday_move_pct: float = 0.50

    # Reward multiple: target = entry + R × (entry - stop). 2.0 keeps
    # winners ≥ 2× the typical stop (essential for the 35-45% hit
    # rate to be net-positive after costs).
    reward_multiple: float = 2.0

    # Stop offset below the chosen anchor (VWAP or prior low).
    # 1% gives wiggle room for normal noise without giving away too
    # much risk.
    stop_offset_pct: float = 0.01

    # Per-trade risk budget (fraction of equity at stop). Half the
    # default for MOMENTUM_V2 (1%) because small-caps are higher
    # vol; SmartSizer downsizes further via vol-targeting.
    base_risk_per_trade_pct: float = 0.005

    # Max hold (4 hours — strategy is intraday only).
    max_hold_seconds: int = 60 * 60 * 4

    # Regime gate. Runners are a bull-regime phenomenon; in BEAR
    # they fade hard.
    regime_whitelist: tuple[str, ...] = ("BULL", "UNKNOWN")


# ───────────────────────── per-symbol state ─────────────────────────


@dataclass(slots=True)
class SymbolDayState:
    """Per-symbol state cleared at each new trading day."""
    symbol: str
    trading_date: date
    emitted: bool = False
    prior_close: float | None = None
    intraday_high: float = float("-inf")
    intraday_low: float = float("inf")
    cumulative_volume: float = 0.0
    cumulative_vol_x_price: float = 0.0  # for VWAP calc


# ───────────────────────── strategy ─────────────────────────


class SmallCapRunnerStrategy(StrategyBase):
    id = "SMALL_CAP_RUNNER"
    sleeve_pct = 0.05  # small allocation — volatile + lower hit rate
    timeframe = "INTRADAY"
    requires = ["alpaca"]
    requires_hitl: bool = False
    hitl_window_seconds: int = 900

    def __init__(
        self,
        *,
        universe: SmallCapUniverse | None = None,
        config: SmallCapRunnerConfig | None = None,
    ) -> None:
        super().__init__()
        self.config = config or SmallCapRunnerConfig()
        # Universe defaults to the bundled DEMO list when no fixture
        # is loaded; in PAPER/LIVE the operator passes a wider load.
        self.universe = universe or SmallCapUniverse.demo_universe()
        self._state: dict[str, SymbolDayState] = {}
        # Cache for the 20-day RVOL baseline per symbol.
        self._rvol_history_cache: dict[str, list[Any]] = {}
        # Per-symbol entry tag → simplifies the one-per-day check
        # against orchestrator-tracked open positions across boots.
        self._symbol_set: frozenset[str] = frozenset(self.universe.symbols)

    # ─────────────────────── lifecycle ───────────────────────

    async def warmup(self, ctx: PlatformCtx) -> None:
        if not self.universe.symbols:
            log.warning("small_cap_runner.warmup_empty_universe")
            return
        try:
            await ctx.market_data.update_subscriptions(self.universe.symbols)
        except Exception as e:
            log.warning("small_cap_runner.warmup_subscribe_err", err=str(e))

    # ─────────────────────── proposal emit ───────────────────────

    async def emit_proposals(
        self, ctx: PlatformCtx
    ) -> AsyncIterator[TradeProposal]:
        cfg = self.config
        # P.51 — thought trace: t MUST stay a local (both engines tick
        # this same instance); the finally records the per-tick summary.
        t = self.begin_tick_thoughts()
        try:
            if not self.universe.symbols:
                t.block("universe empty — no small-cap symbols loaded")
                return

            # Gate 9 — regime. Skip BEAR.
            if ctx.regime is not None and ctx.regime not in cfg.regime_whitelist:
                t.block(
                    f"regime {ctx.regime} not in {sorted(cfg.regime_whitelist)}"
                )
                return

            now_et = ctx.now.astimezone(ET)
            if now_et.weekday() >= 5:
                t.block("weekend — no RTH session today")
                return  # Sat / Sun.

            # Gate 7 — late-day cutoff.
            emit_until = datetime.combine(
                now_et.date(), cfg.emit_until_et, tzinfo=ET
            )
            if ctx.now >= emit_until:
                t.block(
                    f"past entry cutoff {cfg.emit_until_et.strftime('%H:%M')} "
                    "ET — runners fade into the close"
                )
                return

            today = now_et.date()
            best_rvol: float | None = None
            for entry in self.universe.entries:
                sym = entry.symbol
                state = self._get_or_create_state(sym, today)
                t.scanned()

                # Gate 8 — one per day per symbol.
                if state.emitted:
                    t.skip(
                        sym,
                        "one_per_day",
                        f"{sym} already traded this session (one entry "
                        "per day)",
                    )
                    continue

                # Update bar bookkeeping (intraday HL, VWAP source).
                bar = ctx.market_data.last_bar(sym)
                if bar is None:
                    t.skip(sym, "no_bar", f"{sym} no bar data available")
                    continue
                try:
                    bar_close = float(bar.close)
                    bar_high = float(bar.high)
                    bar_low = float(bar.low)
                    bar_vol = float(getattr(bar, "volume", 0.0) or 0.0)
                except (TypeError, ValueError):
                    t.skip(
                        sym, "bad_bar", f"{sym} bar has unparseable values"
                    )
                    continue
                state.intraday_high = max(state.intraday_high, bar_high)
                state.intraday_low = min(state.intraday_low, bar_low)
                state.cumulative_volume += max(0.0, bar_vol)
                state.cumulative_vol_x_price += (
                    max(0.0, bar_vol) * (bar_high + bar_low + bar_close) / 3.0
                )

                # Need a prior_close to compute gap. Get it lazily.
                if state.prior_close is None:
                    state.prior_close = self._fetch_prior_close(sym, ctx)
                if state.prior_close is None or state.prior_close <= 0:
                    t.skip(
                        sym,
                        "prior_close",
                        f"{sym} prior close unavailable — cannot compute gap",
                    )
                    continue

                # Gate 3 — gap from prior close.
                gap_pct = (bar_close - state.prior_close) / state.prior_close
                if gap_pct < cfg.min_gap_pct:
                    t.skip(
                        sym,
                        "gap",
                        f"{sym} gap {gap_pct * 100:+.1f}% < "
                        f"{cfg.min_gap_pct * 100:.0f}% min",
                    )
                    continue

                # Gate 10 — anti-parabolic.
                intraday_move_pct = (
                    state.intraday_high - state.prior_close
                ) / state.prior_close
                if intraday_move_pct > cfg.max_intraday_move_pct:
                    t.skip(
                        sym,
                        "parabolic",
                        f"{sym} {intraday_move_pct * 100:+.0f}% intraday > "
                        f"{cfg.max_intraday_move_pct * 100:.0f}% cap — move "
                        "already happened",
                    )
                    continue

                # Gate 4 — range expansion.
                atr = self._safe_atr(sym, ctx)
                if atr is None or atr <= 0:
                    t.skip(sym, "atr", f"{sym} no usable ATR yet")
                    continue
                today_true_range = state.intraday_high - state.intraday_low
                range_atr_mult = today_true_range / atr if atr > 0 else 0.0
                if range_atr_mult < cfg.min_range_atr_mult:
                    t.skip(
                        sym,
                        "range",
                        f"{sym} range {range_atr_mult:.1f}×ATR < "
                        f"{cfg.min_range_atr_mult:.1f}× expansion min",
                    )
                    continue

                # Gate 5 — 5-min breakout confirmation.
                # We need TWO consecutive bars to compare. The "current"
                # bar close must exceed the PRIOR bar's high. We track
                # prior bar high in the state machine: when this bar
                # arrives, prior_bar_high is stored from last tick.
                prior_high = self._get_prior_bar_high(sym, ctx, bar_high)
                if prior_high is None or bar_close <= prior_high:
                    t.skip(
                        sym,
                        "breakout",
                        f"{sym} no prior 5-min bar to confirm breakout"
                        if prior_high is None
                        else (
                            f"{sym} close {bar_close:.2f} not above prior "
                            f"bar high {prior_high:.2f} — unconfirmed"
                        ),
                    )
                    continue

                # Gate 2 — RVOL. Pull cached history + compute.
                history = self._get_rvol_history(sym, ctx)
                if not history:
                    t.skip(
                        sym,
                        "rvol_history",
                        f"{sym} no RVOL baseline history available",
                    )
                    continue
                today_bars = self._get_today_bars(sym, ctx)
                rvol = compute_rvol(today_bars, history, now=ctx.now)
                if best_rvol is None or rvol > best_rvol:
                    best_rvol = rvol
                    t.best("rvol", f"{rvol:.1f}× (need {cfg.min_rvol:.1f}×+)")
                if rvol < cfg.min_rvol:
                    t.skip(
                        sym,
                        "rvol",
                        f"{sym} RVOL {rvol:.1f}× < {cfg.min_rvol:.1f}× min",
                    )
                    continue

                # Gate 6 — spread filter.
                spread_bps = self._median_spread_bps(sym, ctx)
                if spread_bps is not None and spread_bps > cfg.max_spread_bps:
                    t.skip(
                        sym,
                        "spread",
                        f"{sym} spread {spread_bps:.1f}bps > "
                        f"{cfg.max_spread_bps:.0f} cap",
                    )
                    continue

                # All gates passed. Compute bracket.
                vwap = (
                    state.cumulative_vol_x_price / state.cumulative_volume
                    if state.cumulative_volume > 0
                    else bar_close
                )
                stop_anchor = min(vwap, bar_low)
                stop_price = stop_anchor * (1.0 - cfg.stop_offset_pct)
                if stop_price >= bar_close:
                    # Safety: stop must be below entry for BUY.
                    t.skip(
                        sym,
                        "stop",
                        f"{sym} stop {stop_price:.2f} >= entry "
                        f"{bar_close:.2f} — degenerate bracket",
                    )
                    continue
                risk_per_share = bar_close - stop_price
                target_price = bar_close + cfg.reward_multiple * risk_per_share

                # Confidence scales with RVOL strength. RVOL 3 → 0.55,
                # RVOL 10+ → 0.75 (clipped).
                confidence = min(
                    0.75, 0.55 + 0.02 * (rvol - 3.0)
                )

                state.emitted = True
                self.last_emit_at = ctx.now
                self.n_emitted += 1

                rationale = (
                    f"RVOL {rvol:.1f}× · gap {gap_pct * 100:+.1f}% · "
                    f"range {range_atr_mult:.1f}× ATR · "
                    f"close ${bar_close:.2f} > prior-bar-high "
                    f"${prior_high:.2f} · stop ${stop_price:.2f} · "
                    f"target ${target_price:.2f} · conf {confidence:.2f}"
                )

                t.emit(
                    sym,
                    f"{sym} BUY — RVOL {rvol:.1f}×, gap {gap_pct * 100:+.1f}%, "
                    f"breakout confirmed above {prior_high:.2f}",
                )

                yield TradeProposal(
                    strategy_id=self.id,
                    tenant_id=ctx.tenant_id,
                    symbol=sym,
                    side="BUY",
                    size_hint=SizeHint.by_equity_pct(cfg.base_risk_per_trade_pct),
                    bracket=BracketSpec(
                        entry_price=bar_close,
                        stop_price=stop_price,
                        target_price=target_price,
                        max_hold_seconds=cfg.max_hold_seconds,
                        stop_limit_offset_bps=80.0,
                    ),
                    rationale=rationale,
                    confidence=confidence,
                    proposed_at=ctx.now,
                    extra={
                        "rvol": rvol,
                        "gap_pct": gap_pct,
                        "range_atr_mult": range_atr_mult,
                        "intraday_move_pct": intraday_move_pct,
                        "vwap": vwap,
                        "atr": atr,
                        "prior_close": state.prior_close,
                        "regime_at_entry": ctx.regime,
                        "spread_bps": spread_bps,
                        "sector": entry.sector,
                        "runner_tags": list(entry.runner_tags),
                    },
                )
        finally:
            self.end_tick_thoughts(t)

    # ─────────────────────── helpers ───────────────────────

    def _get_or_create_state(
        self, symbol: str, today: date
    ) -> SymbolDayState:
        state = self._state.get(symbol)
        if state is None or state.trading_date != today:
            state = SymbolDayState(symbol=symbol, trading_date=today)
            self._state[symbol] = state
        return state

    def _fetch_prior_close(
        self, symbol: str, ctx: PlatformCtx
    ) -> float | None:
        """Pull yesterday's close from market_data. Returns None on
        failure (the strategy treats None as "skip this symbol")."""
        md = ctx.market_data
        getter = getattr(md, "prior_close", None)
        if getter is not None:
            try:
                v = getter(symbol)
                if v is not None:
                    return float(v)
            except Exception:
                return None
        # Fallback: use a daily-bars accessor if present.
        daily_getter = getattr(md, "daily_bars_cached", None)
        if daily_getter is not None:
            try:
                bars = daily_getter(symbol, n=2)
                if bars and len(bars) >= 2:
                    return float(bars[-2].close)
            except Exception:
                return None
        return None

    def _get_prior_bar_high(
        self, symbol: str, ctx: PlatformCtx, this_bar_high: float
    ) -> float | None:
        """Return the previous 5-min bar's HIGH (i.e., NOT including the
        current bar that's being evaluated). The strategy uses this for
        the breakout-confirmation gate."""
        md = ctx.market_data
        getter = getattr(md, "recent_bars", None)
        if getter is None:
            return None
        try:
            bars = getter(symbol, n=2)
        except Exception:
            return None
        if not bars or len(bars) < 2:
            return None
        try:
            return float(bars[-2].high)
        except (TypeError, ValueError):
            return None

    def _get_rvol_history(
        self, symbol: str, ctx: PlatformCtx
    ) -> list[Any]:
        """Pull 20 days of 5-min bars from market_data (cached)."""
        if symbol in self._rvol_history_cache:
            return self._rvol_history_cache[symbol]
        md = ctx.market_data
        getter = getattr(md, "historical_intraday_bars", None)
        if getter is None:
            return []
        try:
            bars = getter(symbol, days=20)
        except Exception:
            return []
        bars_list = list(bars or [])
        # P.55 — never cache an EMPTY result: right after boot the
        # rings hold no prior-day bars yet; permanently caching []
        # kept the RVOL gate blocked even after history accumulated.
        if bars_list:
            self._rvol_history_cache[symbol] = bars_list
        return bars_list

    def _get_today_bars(
        self, symbol: str, ctx: PlatformCtx
    ) -> list[Any]:
        """Pull today's 5-min bars so far."""
        md = ctx.market_data
        getter = getattr(md, "today_bars", None)
        if getter is not None:
            try:
                return list(getter(symbol))
            except Exception:
                pass
        # Fallback to recent_bars(n=large)
        getter2 = getattr(md, "recent_bars", None)
        if getter2 is not None:
            try:
                return list(getter2(symbol, n=78))  # ~6.5h × 12 bars/h
            except Exception:
                return []
        return []

    def _safe_atr(self, symbol: str, ctx: PlatformCtx) -> float | None:
        md = ctx.market_data
        getter = getattr(md, "atr", None)
        if getter is None:
            return None
        try:
            v = getter(symbol)
            return float(v) if v is not None else None
        except Exception:
            return None

    def _median_spread_bps(
        self, symbol: str, ctx: PlatformCtx
    ) -> float | None:
        md = ctx.market_data
        getter = getattr(md, "median_spread_bps", None)
        if getter is None:
            return None
        try:
            return float(getter(symbol))
        except Exception:
            return None

    # ─────────────────────── observability ───────────────────────

    def health(self) -> dict[str, object]:
        return {
            "id": self.id,
            "last_emit_at": (
                self.last_emit_at.isoformat() if self.last_emit_at else None
            ),
            "n_emitted": self.n_emitted,
            "n_open": self.n_open,
            "errors_24h": self.errors_24h,
            "universe_size": len(self.universe),
            "tracked_symbols_today": sum(
                1 for s in self._state.values() if not s.emitted
            ),
        }
