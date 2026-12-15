"""MomentumDemoStrategy — the always-on demo strategy (P.19.2).

Purpose: when the operator boots the app with no Alpaca credentials, the
dashboard must immediately show motion — open positions, fills, decisions.
Without a strategy emitting in DEMO mode the orchestrator sits idle and
the UI looks broken.

This strategy is deliberately simple:
  * Cycles through a hard-coded universe of liquid US tickers.
  * Every emit cycle, picks one symbol whose synthetic price has drifted
    > momentum_threshold_pct from a short rolling baseline.
  * Emits a BUY proposal with a wide bracket so positions stay open long
    enough to be visible in the UI before they get force-flat at EOD.
  * Throttled to ~once every `min_interval_s` seconds — keeps the
    operator's eye on individual decisions instead of a firehose.

It is NOT meant to make money. It is meant to make the dashboard alive.
The PaperExecutor + DemoBroker handle the rest of the trade lifecycle
(entry, fills, target/stop, EOD flatten) using the same code paths the
real momentum strategies use.

Implementation note: this is a plain class (not @dataclass) because
@dataclass(slots=True) breaks `super().__init__()` when inheriting from
a non-dataclass base — the dataclass-generated subclass has a different
identity than the one super() resolves against.
"""
from __future__ import annotations

import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import structlog

from app.modules.strategies.base import (
    BracketSpec,
    PlatformCtx,
    SizeHint,
    StrategyBase,
    TradeProposal,
)

log = structlog.get_logger("strat.momentum_demo")


# Mixed-tier demo universe — mega-caps (visible names operators recognize)
# blended with high-vol liquid mid-caps so the dashboard demonstrates the
# bot can trade across the full S&P 500 ADV-filtered space, not just
# household names. The real `BetterMomentumStrategy` runs against a
# top-50-by-$ADV universe selected at runtime; the demo's universe is
# fixed only to make the visual feed reproducible.
#
# Tier map (informational):
#   * mega-caps   — AAPL MSFT NVDA GOOGL AMZN META
#   * high-beta   — TSLA AMD AVGO COIN PLTR
#   * mid-cap     — SOFI RIVN AFRM SHOP NET
#   * other       — INTC CRM
_DEMO_UNIVERSE: tuple[str, ...] = (
    "AAPL", "MSFT", "NVDA", "GOOGL", "AMZN", "META",
    "TSLA", "AMD", "AVGO", "COIN", "PLTR",
    "SOFI", "RIVN", "AFRM", "SHOP", "NET",
    "INTC", "CRM",
)


class _SymbolState:
    """Minimal per-symbol bookkeeping (avoid dataclass to sidestep slots
    inheritance gotcha)."""

    __slots__ = ("last_emit_at", "last_price", "rolling_baseline")

    def __init__(self) -> None:
        self.last_price: float = 0.0
        self.rolling_baseline: float = 0.0
        self.last_emit_at: datetime | None = None


class MomentumDemoStrategy(StrategyBase):
    """Demo-mode-only autonomous trading strategy.

    Wired by `lifespan.py` only when `settings.mode == "DEMO"`. In PAPER
    or LIVE the registered strategies (BetterMomentum / Calendar /
    LlmEvent) take over.
    """

    id = "MOMENTUM_DEMO"
    # P.60.A — was 0.50; dropped to 0.05. This is a non-edge visual
    # heartbeat (random-walk drift, "NOT meant to make money" per the
    # module docstring). A half-equity sleeve let its deliberately-random
    # P&L dominate the book; `counts_toward_pnl=False` also excludes it
    # from every scored expectancy / sleeve / promotion aggregate.
    sleeve_pct = 0.05
    counts_toward_pnl = False
    # P.61 — STOP IT TRADING. A random-walk heartbeat cannot have an edge; it
    # was the single biggest bleeder (-$4,009). It keeps ticking + emitting
    # thoughts for BOT THINKING liveness, but the orchestrator skips its submit
    # and the baseline runner excludes it, so it places no real or virtual order.
    visual_only = True
    timeframe = "INTRADAY"
    requires: list[str] = []

    def __init__(
        self,
        *,
        min_interval_s: int | None = None,
        max_concurrent: int = 3,
        # Threshold is intentionally generous — synthetic-bar drift is
        # ~0.3% per bar but the EWMA baseline tracks the price tightly,
        # so the *post-baseline* drift is tiny. 5 bps fires reliably.
        momentum_threshold_pct: float = 0.0005,
        risk_per_trade_pct: float = 0.005,
        target_atr_mult: float = 3.0,
        stop_atr_mult: float = 1.5,
        hold_minutes: int = 30,
    ) -> None:
        super().__init__()
        # P.41.F F5 — env override lets integration tests run on a fast
        # clock without paying the friend-shareable 8s heartbeat cost.
        if min_interval_s is None:
            try:
                min_interval_s = int(
                    os.environ.get("TRA_DEMO_MIN_INTERVAL_S", "8")
                )
            except (TypeError, ValueError):
                min_interval_s = 8
        self.min_interval_s = min_interval_s
        self.max_concurrent = max_concurrent
        self.momentum_threshold_pct = momentum_threshold_pct
        self.risk_per_trade_pct = risk_per_trade_pct
        self.target_atr_mult = target_atr_mult
        self.stop_atr_mult = stop_atr_mult
        self.hold_minutes = hold_minutes
        self._state: dict[str, _SymbolState] = {
            sym: _SymbolState() for sym in _DEMO_UNIVERSE
        }
        self._last_global_emit: datetime | None = None
        self._cycle_index: int = 0

    # ──────────────────────────────────────────────────────────────────
    async def emit_proposals(
        self, ctx: PlatformCtx
    ) -> AsyncIterator[TradeProposal]:
        # P.51 — thought trace: t MUST stay a local (both engines tick
        # this same instance); the finally records the per-tick summary.
        t = self.begin_tick_thoughts()
        try:
            log.info(
                "momentum_demo.tick_in",
                cycle_idx=self._cycle_index,
                open_positions=len(ctx.open_positions or {}),
            )
            # Per-tick throttle — orchestrator ticks every 5s; we want emits
            # every ~min_interval_s seconds so each decision is readable.
            now = datetime.now(UTC)
            if (
                self._last_global_emit is not None
                and now - self._last_global_emit
                < timedelta(seconds=self.min_interval_s)
            ):
                elapsed_s = (now - self._last_global_emit).total_seconds()
                t.block(
                    f"waiting — {elapsed_s:.0f}s of {self.min_interval_s}s "
                    "min interval since last emit"
                )
                return

            # Cap open positions so the demo dashboard stays under control.
            open_count = len(ctx.open_positions or {})
            if open_count >= self.max_concurrent:
                log.info(
                    "momentum_demo.cap_open",
                    open=open_count,
                    cap=self.max_concurrent,
                )
                t.block(
                    f"at max open positions ({open_count}/{self.max_concurrent})"
                )
                return

            # Cycle through the universe so every symbol gets airtime.
            for _ in range(len(_DEMO_UNIVERSE)):
                sym = _DEMO_UNIVERSE[self._cycle_index % len(_DEMO_UNIVERSE)]
                self._cycle_index += 1
                t.scanned(1)
                if ctx.open_positions and sym in ctx.open_positions:
                    t.skip(sym, "open", f"{sym} position already open")
                    continue

                price = self._latest_price(sym, ctx)
                log.info(
                    "momentum_demo.cycle",
                    symbol=sym,
                    price=price,
                    cycle=self._cycle_index,
                )
                if price is None:
                    t.skip(sym, "price", f"{sym} no price available")
                    continue
                st = self._state[sym]
                if st.rolling_baseline <= 0:
                    # First sighting — seed the baseline.
                    st.rolling_baseline = price
                    st.last_price = price
                    t.skip(
                        sym,
                        "baseline",
                        f"{sym} seeding baseline at ${price:.2f} — "
                        "no drift reference yet",
                    )
                    continue

                drift = (price - st.rolling_baseline) / max(
                    st.rolling_baseline, 0.01
                )
                st.last_price = price
                # Slow EWMA so "what counts as drift" walks with the price.
                st.rolling_baseline = st.rolling_baseline * 0.95 + price * 0.05

                if abs(drift) < self.momentum_threshold_pct:
                    t.skip(
                        sym,
                        "drift",
                        f"{sym} drift {drift * 100:+.2f}% < "
                        f"±{self.momentum_threshold_pct * 100:.2f}% trigger",
                    )
                    continue
                # Demo only goes long — keeps the dashboard easy to read.
                side = "BUY"

                atr_estimate = max(0.01, abs(price) * 0.005)
                stop = round(price - self.stop_atr_mult * atr_estimate, 2)
                target = round(price + self.target_atr_mult * atr_estimate, 2)
                confidence = min(1.0, max(0.4, 0.5 + abs(drift) * 50.0))
                self._last_global_emit = now
                st.last_emit_at = now
                log.info(
                    "momentum_demo.emit",
                    symbol=sym,
                    price=price,
                    drift_pct=round(drift * 100, 3),
                    conf=round(confidence, 2),
                )
                t.emit(
                    sym,
                    f"{sym} BUY — drift {drift * 100:+.2f}% above trigger "
                    f"@ ${price:.2f}",
                )
                yield TradeProposal(
                    strategy_id=self.id,
                    tenant_id=ctx.tenant_id,
                    symbol=sym,
                    side=side,
                    size_hint=SizeHint.by_equity_pct(self.risk_per_trade_pct),
                    bracket=BracketSpec(
                        entry_price=price,
                        stop_price=stop,
                        target_price=target,
                        max_hold_seconds=self.hold_minutes * 60,
                    ),
                    rationale=(
                        f"demo momentum {drift * 100:+.2f}% from baseline "
                        f"({sym} @ ${price:.2f})"
                    ),
                    confidence=confidence,
                    extra={
                        "demo": True,
                        "drift_pct": round(drift * 100, 3),
                        "baseline": round(st.rolling_baseline, 2),
                        "tags": ["DEMO", "MOMENTUM"],
                    },
                )
                return  # one proposal per tick — readable feed
        finally:
            self.end_tick_thoughts(t)

    # ──────────────────────────────────────────────────────────────────
    def _latest_price(self, symbol: str, ctx: PlatformCtx) -> float | None:
        """Compute a per-symbol synthetic price drift.

        DemoBroker's bar-pump cadence (5s) is slower than the strategy
        tick (~5s but variable on cold start), and the broker's
        `_last_price` cache only lazily updates on bar emissions. To
        guarantee the dashboard shows live decisions every few seconds
        we drive a deterministic walk inside the strategy itself —
        anchored at $100 per symbol with a small Gaussian step per
        cycle. This is purely cosmetic for DEMO; PAPER/LIVE strategies
        read MarketData closes as before.
        """
        # 1 — try broker cache (works once parquet replay is primed).
        if ctx.market_data is not None:
            alpaca = getattr(ctx.market_data, "alpaca", None)
            if alpaca is not None:
                last_map = getattr(alpaca, "_last_price", None)
                if isinstance(last_map, dict):
                    p = last_map.get(symbol)
                    if p is not None and p > 0:
                        # Also let our own walk drift around the broker
                        # price so cycles don't all look identical.
                        drift_step = self._cycle_index % 17 - 8  # ±8
                        return float(p) * (1.0 + drift_step * 0.0008)
        # 2 — fall back to a self-anchored deterministic walk.
        # Each call advances the symbol's "step", producing a fresh
        # pseudo-random ±0.4% move from the prior synthetic price.
        st = self._state.get(symbol)
        if st is None:
            return None
        if st.last_price <= 0:
            st.last_price = 100.0  # arbitrary anchor
        # Mix the cycle index + symbol hash into a deterministic-ish jitter.
        jitter_basis = (hash((symbol, self._cycle_index)) & 0xFFFF) / 0xFFFF
        signed = (jitter_basis - 0.5) * 2.0  # [-1, +1]
        step = signed * 0.004                 # ±0.4%
        st.last_price = max(1.0, st.last_price * (1.0 + step))
        return st.last_price
