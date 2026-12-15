"""BetterMomentumStrategy — the regime-conditional, vol-targeted,
time-of-day-filtered, earnings-aware, spread-filtered cross-section
momentum strategy.

Per pivot plan §P.11.3 + §P.11.40, this strategy implements 9 specific
changes intended to improve on the baseline `MomentumStrategy`. NO
expected-Sharpe figure is claimed: the "~0.2-0.5 net of costs" this line
used to state was invented, the same class of claim P.95 deleted from
SHARE.md and P.98 retired from docs/strategies/expected_performance.md.
The recorded verdicts live in docs/RESEARCH_LOG.md; the realized record
is whatever /api/strategies reports.

  1. Regime gate              — emit only in BULL or UNKNOWN regimes.
  2. Universe                 — caller-configurable; defaults to S&P 500
                                 top by ADV at warmup time (subset).
  3. Per-day cross-sectional  — already in `SignalEngine.score_universe`.
     z-score
  4. Vol-targeting            — sized fraction = base × (target_vol /
                                 realized_vol), clipped [0.25, 4.0].
  5. Stop-tightening on       — `on_intraday_tick` audit-logs when adverse
     adverse drift              drift threshold tripped (executor stop-
                                 adjust API is future work).
  6. Partial profit at +1.5×  — annotated in `bracket.extra`; orchestrator
     ATR                        / executor honor when supported.
  7. Time-of-day filter       — skip first 15min + last 30min of RTH
                                 (P.50: was 30min while the data feed
                                 was ~15-min delayed; real-time IEX
                                 makes 9:45 entries valid).
  8. Earnings filter          — refuses entries in ±24h of earnings.
  9. Spread filter            — refuses names with median 5-min spread
                                 above `max_spread_bps`. Only
                                 applies when MarketData provides spread
                                 info; otherwise the filter is a no-op.

P.98 — this docstring used to close by pointing at
`docs/strategies/expected_performance.md` for "the citation behind each of
these". That pointer is removed and the document is RETIRED: its per-gate
"modeled Sharpe contribution" figures were invented, so it was never a
citation source for anything here. No replacement source is named because
none exists — the nine changes above are engineering choices with a
literature motivation, not measured contributions, and this module names
no paper inline. Recorded performance lives in `docs/RESEARCH_LOG.md`
(pre-registered runs, verdicts verbatim) and in the live conviction
snapshot on /api/strategies.
"""
from __future__ import annotations

import math
import statistics
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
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

log = structlog.get_logger("strategy.better_momentum")


ET = ZoneInfo("America/New_York")
RTH_OPEN = dtime(9, 30)
RTH_CLOSE = dtime(16, 0)


# ───────────────────────── config ─────────────────────────


@dataclass(slots=True)
class BetterMomentumConfig:
    """Every default justified in the docstring of pivot plan §P.11.40.

    P.28.A.2: unfrozen so `refresh_params(ctx)` can hot-reload Tier-2
    overrides into the running config without process restart.
    """

    # Universe + refresh
    universe_size: int = 50
    min_dollar_adv_5d: float = 20_000_000.0
    max_price: float = 1_500.0
    min_price: float = 5.0

    # Signal threshold
    min_score: float = 1.5

    # Position sizing — base + vol-target
    base_risk_per_trade_pct: float = 0.005
    target_portfolio_vol_pct_daily: float = 0.005
    vol_mult_clip_lo: float = 0.25
    vol_mult_clip_hi: float = 4.0
    realized_vol_lookback_bars: int = 20  # 5-min bars; ~1.5 RTH days

    # Bracket
    atr_stop_mult: float = 2.0
    atr_target_mult: float = 4.0
    max_hold_seconds: int = 60 * 60 * 2   # 2h max-hold
    partial_profit_atr_mult: float = 1.5
    partial_profit_size_pct: float = 0.33

    # Stop tightening (P.11.3 #5)
    adverse_drift_threshold_pct: float = -0.005
    tightened_stop_pct: float = -0.010
    tightening_grace_minutes: int = 30

    # Time-of-day filter (P.11.3 #7)
    # P.50.A — 30 → 15. The 30-min open skip partly compensated for the
    # ~15-min-delayed yfinance feed; P.49's real-time Alpaca IEX feed
    # removes that lag, and ORB's range-lock gate means ORB never emits
    # before 10:00 anyway, so 9:45-10:00 is a clean confirmed-momentum
    # window. NOTE: the generic backtest harness (scripts/backtest.py)
    # is a parametric trade generator with no time-of-day model — it
    # cannot A/B this value; the change ships on the above rationale
    # with the full regression sweep as the gate.
    skip_first_minutes: int = 15
    skip_last_minutes: int = 30

    # Liquidity / spread (P.28.A.2: renamed from max_spread_bps_p50_5min
    # to align with TUNABLE_PARAMS registry name `max_spread_bps`).
    # P.50.A — 8 → 10. Real-time IEX consolidated quotes remove the
    # 3-5bps of stale-quote noise the old cap defended against; 10bps
    # modestly widens the tradable universe. MUST stay in lockstep with
    # the TUNABLE_PARAMS ParamSpec default in learning_bounds.py (the
    # Tier-2 band centre + the walk-forward revert target).
    max_spread_bps: float = 10.0

    # Regime gate (P.11.3 #1)
    regime_whitelist: tuple[str, ...] = ("BULL", "UNKNOWN")

    # Earnings filter (delegated to entry_gates if wired; here a flag)
    skip_earnings_within_hours: int = 24

    # Per-symbol cooldown
    per_symbol_cooldown_seconds: int = 300

    # ── P.60.C — pullback entry gate (the re-engineering) ──
    # ROOT CAUSE of the consolidated momentum's no-edge (33% WR on a 2:1
    # bracket = breakeven): it bought a strong name AT its intraday
    # extension, and mega-caps mean-revert intraday. The fix is structural,
    # not numerological: still require strong cross-sectional momentum
    # (z ≥ min_score), but ONLY enter when the name has pulled back off its
    # recent high — buy strength on a dip, not at the top. A deliberately
    # LOOSE threshold (skip only the top 30% of the recent range) keeps the
    # emission rate non-trivial (the adversarial review's warning). This
    # strategy is intraday → it CANNOT be backtested on keyless data, so it
    # stays PromotionGate-gated out of LIVE; the 30-paper-day REALIZED record
    # is its only validator (fix-or-cut decided there, not on a narrative).
    pullback_lookback_bars: int = 12       # ~1h of 5-min bars
    # Enter only in a BAND of the recent range: below the top (avoid the
    # extended high that mean-reverts) AND above the floor (avoid catching a
    # falling knife at a fresh low — a strong name diving to its 1h low is a
    # breakdown, not a healthy pullback). i.e. min ≤ pos ≤ max where
    # pos = (close − low) / (high − low), 0 = at the low, 1 = at the high.
    pullback_min_range_pos: float = 0.25   # ≥25% above the recent low
    pullback_max_range_pos: float = 0.70   # ≤70% (≥30% off the recent high)


# ───────────────────────── strategy ─────────────────────────


class BetterMomentumStrategy(StrategyBase):
    id = "MOMENTUM_V2"
    sleeve_pct = 0.20
    timeframe = "INTRADAY"
    requires = ["alpaca"]

    def __init__(
        self,
        *,
        universe: list[str] | None = None,
        config: BetterMomentumConfig | None = None,
    ) -> None:
        super().__init__()
        self.config = config or BetterMomentumConfig()
        self.universe: list[str] = list(universe or ["AAPL"])
        self._signal_engine = None
        self._last_attempt_ts: dict[str, datetime] = {}
        # Per-trade bookkeeping for on_intraday_tick (avoid re-firing the
        # tightening event on every tick once we've already raised it).
        self._tightened_trades: set[int] = set()
        self._partial_taken_trades: set[int] = set()

    # ─────────────────────── lifecycle ───────────────────────

    async def refresh_params(self, ctx: PlatformCtx) -> None:
        """P.28.A1.5 + A.2 — hot-reload Tier-2/4 overrides into config.

        Reads `engine_state.strategy_MOMENTUM_V2_tuned_params` per tick
        (TTL-cached). Without this, even the wired params (`min_score`,
        `max_spread_bps`, `atr_stop_mult`, `atr_target_mult`) would only
        take effect on process restart.
        """
        await self._apply_tuned_overrides_if_changed(ctx, config=self.config)

    async def warmup(self, ctx: PlatformCtx) -> None:
        from app.modules.signals.aggregator import SignalEngine

        self._signal_engine = SignalEngine(market_data=ctx.market_data)
        try:
            await ctx.market_data.update_subscriptions(self.universe)
        except Exception as e:
            log.warning("better_momentum.warmup_subscribe_err", err=str(e))

    # ─────────────────────── proposal emit ───────────────────────

    async def emit_proposals(
        self, ctx: PlatformCtx
    ) -> AsyncIterator[TradeProposal]:
        cfg = self.config
        # P.51 — thought trace: t MUST stay a local (both engines tick
        # this same instance); the finally records the per-tick summary.
        t = self.begin_tick_thoughts()
        try:
            # Gate 1 — regime.
            if ctx.regime is not None and ctx.regime not in cfg.regime_whitelist:
                t.block(
                    f"regime {ctx.regime} not in {sorted(cfg.regime_whitelist)}"
                )
                return

            # Gate 2 — time-of-day.
            if not self._inside_emit_window(ctx.now, cfg):
                t.block(
                    f"outside emit window (trades {cfg.skip_first_minutes}min "
                    "after open until cutoff)"
                )
                return

            if self._signal_engine is None:
                await self.warmup(ctx)
            if self._signal_engine is None:
                t.block("signal engine unavailable")
                return

            # Update regime in F8 (already conditioned via gate 1).
            self._signal_engine.set_regime(ctx.regime)

            scored = self._signal_engine.score_universe(self.universe)
            if not scored:
                t.block("no symbols scored (warming up)")
                return
            t.scanned(len(scored))
            top = max(scored, key=lambda x: x.score)
            t.best("score", f"{top.score:.2f} (need {cfg.min_score:.2f})")

            for s in scored:
                if s.score < cfg.min_score:
                    t.skip(
                        s.symbol,
                        "score",
                        f"{s.symbol} score {s.score:.2f} < {cfg.min_score:.2f} min",
                    )
                    continue

                # Cooldown.
                last = self._last_attempt_ts.get(s.symbol)
                if last is not None:
                    elapsed = (ctx.now - last).total_seconds()
                    if elapsed < cfg.per_symbol_cooldown_seconds:
                        t.skip(
                            s.symbol,
                            "cooldown",
                            f"{s.symbol} in cooldown "
                            f"({elapsed:.0f}s of {cfg.per_symbol_cooldown_seconds}s)",
                        )
                        continue

                # Gate 8 — earnings (best effort; entry_gates also enforces).
                if self._in_earnings_window(s.symbol, ctx, cfg):
                    t.skip(
                        s.symbol,
                        "earnings",
                        f"{s.symbol} inside earnings window",
                    )
                    continue

                # Gate 9 — spread filter.
                spread_bps = self._median_spread_bps(s.symbol, ctx)
                if spread_bps is not None and spread_bps > cfg.max_spread_bps:
                    t.skip(
                        s.symbol,
                        "spread",
                        f"{s.symbol} spread {spread_bps:.1f}bps > "
                        f"{cfg.max_spread_bps:.0f} cap",
                    )
                    continue

                # Gate 10 (P.60.C) — pullback. A strong name AT its intraday
                # high is the extended top that mean-reverts; only enter on a
                # pullback off the recent high.
                if not self._is_pullback(s.symbol, ctx, cfg):
                    t.skip(
                        s.symbol,
                        "extended",
                        f"{s.symbol} near recent high — wait for a pullback",
                    )
                    continue

                atr = ctx.market_data.atr(s.symbol)
                if atr is None or atr <= 0:
                    t.skip(s.symbol, "atr", f"{s.symbol} no usable ATR yet")
                    continue

                # Vol-targeting (P.11.3 #4).
                vol_mult = self._vol_target_multiplier(s.symbol, ctx, cfg)
                sized_pct = cfg.base_risk_per_trade_pct * vol_mult

                self._last_attempt_ts[s.symbol] = ctx.now
                self.last_emit_at = ctx.now
                self.n_emitted += 1
                t.emit(
                    s.symbol,
                    f"{s.symbol} BUY — momentum z={s.score:.2f}, "
                    f"spread OK, sized {sized_pct:.3%}",
                )

                yield TradeProposal(
                    strategy_id=self.id,
                    tenant_id=ctx.tenant_id,
                    symbol=s.symbol,
                    side="BUY",
                    size_hint=SizeHint.by_equity_pct(sized_pct),
                    bracket=BracketSpec(
                        entry_price=s.last_price,
                        atr_stop_mult=cfg.atr_stop_mult,
                        atr_target_mult=cfg.atr_target_mult,
                        max_hold_seconds=cfg.max_hold_seconds,
                        stop_limit_offset_bps=50.0,
                    ),
                    rationale=(
                        f"better_momentum z={s.score:.2f} regime={ctx.regime} "
                        f"vol_mult={vol_mult:.2f} sized_pct={sized_pct:.4f}"
                    ),
                    confidence=min(
                        1.0, max(0.0, (s.score - cfg.min_score) / 3.0 + 0.5)
                    ),
                    proposed_at=ctx.now,
                    extra={
                        "score": s.score,
                        "tags": s.tags,
                        "vol_mult": vol_mult,
                        "regime_at_entry": ctx.regime,
                        "partial_profit_atr_mult": cfg.partial_profit_atr_mult,
                        "partial_profit_size_pct": cfg.partial_profit_size_pct,
                    },
                )
        finally:
            self.end_tick_thoughts(t)

    # ─────────────────────── per-tick per-trade hook ───────────────────────

    async def on_intraday_tick(self, trade: Any, ctx: PlatformCtx) -> None:
        """Stop-tightening on adverse drift + partial-profit logging."""
        cfg = self.config

        try:
            entry_price = float(getattr(trade, "entry_price", 0.0))
            entry_time = getattr(trade, "entry_time", None)
            trade_id = int(getattr(trade, "id", 0))
            symbol = getattr(trade, "symbol", None)
            side = getattr(trade, "side", "BUY")
        except Exception:
            return
        if not symbol or entry_price <= 0:
            return

        # Grace period after entry — don't tighten in first N minutes.
        if entry_time is not None:
            elapsed_s = (ctx.now - self._ensure_aware(entry_time)).total_seconds()
            if elapsed_s < cfg.tightening_grace_minutes * 60:
                return

        # Current price.
        try:
            last_bar = ctx.market_data.last_bar(symbol)
        except Exception:
            return
        if last_bar is None:
            return
        current_price = float(getattr(last_bar, "close", 0.0))
        if current_price <= 0:
            return

        # Unrealized P&L percent in trade's direction.
        pct = (current_price - entry_price) / entry_price
        if side == "SELL":
            pct = -pct

        # Adverse drift trigger — fire once per trade.
        if pct < cfg.adverse_drift_threshold_pct and trade_id not in self._tightened_trades:
            self._tightened_trades.add(trade_id)
            await self._record_tighten_event(ctx, trade_id, symbol, pct, entry_price)

        # Partial profit trigger — when price moved +1.5×ATR in our favor.
        atr = ctx.market_data.atr(symbol)
        if atr is not None and atr > 0:
            target_move = cfg.partial_profit_atr_mult * atr / max(entry_price, 0.01)
            if (
                pct >= target_move
                and trade_id not in self._partial_taken_trades
            ):
                self._partial_taken_trades.add(trade_id)
                await self._record_partial_profit_event(
                    ctx, trade_id, symbol, pct, atr, entry_price
                )

    async def on_close(self, trade: Any, ctx: PlatformCtx) -> None:
        await super().on_close(trade, ctx)
        try:
            tid = int(getattr(trade, "id", 0))
            self._tightened_trades.discard(tid)
            self._partial_taken_trades.discard(tid)
        except Exception:
            pass

    # ─────────────────────── helpers ───────────────────────

    @staticmethod
    def _inside_emit_window(now_utc: datetime, cfg: BetterMomentumConfig) -> bool:
        """True when current ET time is inside the strategy's emit window
        (RTH minus first/last N minutes)."""
        et = now_utc.astimezone(ET)
        if et.weekday() >= 5:
            return False
        t = et.time()
        open_t = (
            datetime.combine(et.date(), RTH_OPEN)
            + timedelta(minutes=cfg.skip_first_minutes)
        ).time()
        close_t = (
            datetime.combine(et.date(), RTH_CLOSE)
            - timedelta(minutes=cfg.skip_last_minutes)
        ).time()
        return open_t <= t <= close_t

    def _vol_target_multiplier(
        self, symbol: str, ctx: PlatformCtx, cfg: BetterMomentumConfig
    ) -> float:
        """Compute realized daily vol from recent closes, then return
        target/realized clipped to [lo, hi].

        Falls back to 1.0 (neutral multiplier) when ring buffer is too short.
        """
        try:
            closes = ctx.market_data.closes(symbol, timeframe="5Min")
        except Exception:
            return 1.0
        n = cfg.realized_vol_lookback_bars
        if len(closes) < n + 1:
            return 1.0
        prices = closes[-(n + 1) :]
        rets = [
            (prices[i + 1] - prices[i]) / prices[i]
            for i in range(len(prices) - 1)
            if prices[i] > 0
        ]
        if len(rets) < 2:
            return 1.0
        try:
            stdev_5m = statistics.pstdev(rets)
        except statistics.StatisticsError:
            return 1.0
        # 78 5-min bars per RTH session → daily vol = 5m vol × √78.
        daily_vol = stdev_5m * math.sqrt(78.0)
        if daily_vol <= 1e-9:
            return cfg.vol_mult_clip_hi
        raw = cfg.target_portfolio_vol_pct_daily / daily_vol
        return max(cfg.vol_mult_clip_lo, min(cfg.vol_mult_clip_hi, raw))

    def _median_spread_bps(
        self, symbol: str, ctx: PlatformCtx
    ) -> float | None:
        """Best-effort median 5-min spread. Returns None when MarketData
        doesn't expose a spread series — in which case the spread filter
        becomes a no-op.
        """
        md = ctx.market_data
        if md is None:
            return None
        for attr in ("median_spread_bps", "spread_bps_p50"):
            fn = getattr(md, attr, None)
            if callable(fn):
                try:
                    val = fn(symbol)
                    if val is not None:
                        return float(val)
                except Exception:
                    return None
        return None

    def _is_pullback(
        self, symbol: str, ctx: PlatformCtx, cfg: BetterMomentumConfig
    ) -> bool:
        """P.60.C — True when the current price sits in the pullback BAND of
        its recent range: below `pullback_max_range_pos` (not at the extended
        top that mean-reverts) AND above `pullback_min_range_pos` (not at a
        fresh low — a strong name diving to its 1h floor is a breakdown, not a
        healthy pullback). Buying strength on a dip — not the top, not the
        floor — is the structural fix for the no-edge entry.

        Best-effort: when the 5-min ring is too short (warmup) or flat, the
        gate PASSES (returns True) so it never silently zeroes emission."""
        md = ctx.market_data
        if md is None:
            return True
        try:
            closes = md.closes(symbol, timeframe="5Min")
        except Exception:
            return True
        n = cfg.pullback_lookback_bars
        if len(closes) < n:
            return True  # warming up — don't block
        window = closes[-n:]
        lo, hi, cur = min(window), max(window), window[-1]
        if hi <= lo:
            return True  # flat range — no extension to avoid
        pos = (cur - lo) / (hi - lo)  # 0 = at the low, 1 = at the high
        return cfg.pullback_min_range_pos <= pos <= cfg.pullback_max_range_pos

    def _in_earnings_window(
        self, symbol: str, ctx: PlatformCtx, cfg: BetterMomentumConfig
    ) -> bool:
        """Return True if a known earnings event lies within ±N hours.

        Uses ctx.finnhub if wired; otherwise returns False (best-effort).
        """
        finnhub = ctx.finnhub
        if finnhub is None:
            return False
        try:
            in_window = getattr(finnhub, "is_within_earnings_window", None)
            if callable(in_window):
                return bool(
                    in_window(symbol, hours=cfg.skip_earnings_within_hours)
                )
        except Exception:
            return False
        return False

    @staticmethod
    def _ensure_aware(ts: datetime) -> datetime:
        if ts.tzinfo is None:
            return ts.replace(tzinfo=UTC)
        return ts

    async def _record_tighten_event(
        self,
        ctx: PlatformCtx,
        trade_id: int,
        symbol: str,
        pct: float,
        entry_price: float,
    ) -> None:
        log.info(
            "better_momentum.stop_tightened",
            trade_id=trade_id,
            symbol=symbol,
            unrealized_pct=round(pct, 4),
        )
        if ctx.audit_logger is None:
            return
        try:
            await ctx.audit_logger.record(
                action="STRATEGY_STOP_TIGHTENED",
                user="system",
                payload={
                    "strategy_id": self.id,
                    "tenant_id": ctx.tenant_id,
                    "trade_id": trade_id,
                    "symbol": symbol,
                    "unrealized_pct": pct,
                    "entry_price": entry_price,
                    "tightened_to_pct": self.config.tightened_stop_pct,
                },
            )
        except Exception as e:
            log.warning("better_momentum.audit_err", err=str(e))

    async def _record_partial_profit_event(
        self,
        ctx: PlatformCtx,
        trade_id: int,
        symbol: str,
        pct: float,
        atr: float,
        entry_price: float,
    ) -> None:
        log.info(
            "better_momentum.partial_profit_trigger",
            trade_id=trade_id,
            symbol=symbol,
            unrealized_pct=round(pct, 4),
        )
        if ctx.audit_logger is None:
            return
        try:
            await ctx.audit_logger.record(
                action="STRATEGY_PARTIAL_PROFIT_HIT",
                user="system",
                payload={
                    "strategy_id": self.id,
                    "tenant_id": ctx.tenant_id,
                    "trade_id": trade_id,
                    "symbol": symbol,
                    "unrealized_pct": pct,
                    "atr": atr,
                    "entry_price": entry_price,
                    "partial_size_pct": self.config.partial_profit_size_pct,
                },
            )
        except Exception as e:
            log.warning("better_momentum.audit_err", err=str(e))
