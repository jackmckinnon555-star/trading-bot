"""MomentumStrategy — wraps the existing F1–F8 SignalEngine as a Strategy
plugin.

This is the BASELINE strategy. Per pivot plan §P.1.1, if `MomentumStrategy`
matches the dedicated event/options/pairs strategies on Sharpe over 6
months, that's a falsification signal — pivot to SaaS exclusively.

Reuses everything that already exists:
  - `app.modules.signals.aggregator.SignalEngine`
  - `app.modules.market_data.aggregator.MarketData`
  - `app.modules.signals.factors.f1..f8`
"""
from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any

import structlog

from app.modules.strategies.base import (
    BracketSpec,
    PlatformCtx,
    SizeHint,
    StrategyBase,
    TradeProposal,
)

log = structlog.get_logger("strategy.momentum")


class MomentumStrategy(StrategyBase):
    """8-factor cross-section momentum on a fixed universe.

    Emits one TradeProposal per RTH tick when the top-ranked symbol's
    composite score >= min_score AND no existing OPEN trade for that symbol.

    INTRADAY timeframe → orchestrator polls every tick (default 5s).
    """

    id = "MOMENTUM_BASELINE"
    sleeve_pct = 0.20
    timeframe = "INTRADAY"
    requires = ["alpaca"]   # needs MarketData wired

    def __init__(
        self,
        *,
        universe: list[str] | None = None,
        min_score: float = 1.5,
        risk_per_trade_pct: float = 0.005,
        per_symbol_cooldown_s: float = 300.0,
        atr_stop_mult: float = 2.0,
        atr_target_mult: float = 4.0,
        max_hold_seconds: int = 60 * 60,
    ):
        super().__init__()
        self.universe = list(universe or ["AAPL"])
        self.min_score = min_score
        self.risk_per_trade_pct = risk_per_trade_pct
        self.per_symbol_cooldown_s = per_symbol_cooldown_s
        self.atr_stop_mult = atr_stop_mult
        self.atr_target_mult = atr_target_mult
        self.max_hold_seconds = max_hold_seconds
        self._last_attempt_ts: dict[str, datetime] = {}
        self._signal_engine = None  # lazy

    async def warmup(self, ctx: PlatformCtx) -> None:
        # Build a SignalEngine on first warmup. Reuses the platform's
        # MarketData so ring buffers / ATR / VWAP are shared.
        from app.modules.signals.aggregator import SignalEngine

        self._signal_engine = SignalEngine(market_data=ctx.market_data)
        # Ensure MarketData is subscribed to our universe.
        try:
            await ctx.market_data.update_subscriptions(self.universe)
        except Exception as e:
            log.warning("momentum.warmup_subscribe_err", err=str(e))

    async def emit_proposals(
        self, ctx: PlatformCtx
    ) -> AsyncIterator[TradeProposal]:
        # P.51 — thought trace: t MUST stay a local (both engines tick
        # this same instance); the finally records the per-tick summary.
        t = self.begin_tick_thoughts()
        try:
            if self._signal_engine is None:
                await self.warmup(ctx)
            if self._signal_engine is None:
                t.block("signal engine unavailable (warmup failed)")
                return  # warmup failed; bail this tick

            # Update regime context for F8.
            self._signal_engine.set_regime(ctx.regime)

            scored = self._signal_engine.score_universe(self.universe)
            if not scored:
                t.block("no symbols scored (warming up)")
                return
            t.scanned(len(scored))

            now = ctx.now
            for s in scored:
                if s.score < self.min_score:
                    t.skip(
                        s.symbol,
                        "score",
                        f"{s.symbol} score {s.score:.2f} < "
                        f"{self.min_score:.2f} min",
                    )
                    continue

                # Per-symbol cooldown (prevents repeat entries on the same name).
                last = self._last_attempt_ts.get(s.symbol)
                if last is not None:
                    elapsed = (now - last).total_seconds()
                    if elapsed < self.per_symbol_cooldown_s:
                        t.skip(
                            s.symbol,
                            "cooldown",
                            f"{s.symbol} in cooldown ({elapsed:.0f}s of "
                            f"{self.per_symbol_cooldown_s:.0f}s)",
                        )
                        continue

                # Skip if we already have an OPEN trade for this symbol.
                # We can't reach the executor's trades repo from PlatformCtx
                # cleanly — instead orchestrator dedupes via its own
                # symbol_proposal_dedupe map. For per-symbol-position checks the
                # risk harness's existing entry_gates will catch it.

                atr = ctx.market_data.atr(s.symbol)
                if atr is None or atr <= 0:
                    t.skip(s.symbol, "atr", f"{s.symbol} no usable ATR yet")
                    continue

                self._last_attempt_ts[s.symbol] = now
                self.last_emit_at = now
                self.n_emitted += 1
                t.emit(
                    s.symbol,
                    f"{s.symbol} BUY — momentum score {s.score:.2f} >= "
                    f"{self.min_score:.2f} min",
                )

                yield TradeProposal(
                    strategy_id=self.id,
                    tenant_id=ctx.tenant_id,
                    symbol=s.symbol,
                    side="BUY",  # baseline is long-only
                    size_hint=SizeHint.by_equity_pct(self.risk_per_trade_pct),
                    bracket=BracketSpec(
                        entry_price=s.last_price,
                        atr_stop_mult=self.atr_stop_mult,
                        atr_target_mult=self.atr_target_mult,
                        max_hold_seconds=self.max_hold_seconds,
                        stop_limit_offset_bps=50.0,
                    ),
                    rationale=(
                        f"momentum score={s.score:.2f} rank={getattr(s, 'rank', None)} "
                        f"tags={s.tags[:3]}"
                    ),
                    confidence=min(1.0, max(0.0, (s.score - self.min_score) / 3.0 + 0.5)),
                    proposed_at=now,
                    extra={"score": s.score, "tags": s.tags, "rank": getattr(s, "rank", None)},
                )
        finally:
            self.end_tick_thoughts(t)

    async def on_fill(self, fill: Any, ctx: PlatformCtx) -> None:
        self.n_open += 1

    async def on_close(self, trade: Any, ctx: PlatformCtx) -> None:
        self.n_open = max(0, self.n_open - 1)
