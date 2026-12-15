"""BotEngine — main 5-second tick loop.

Step 17 acceptance: runs during RTH (09:30–16:00 ET). Universe = ["AAPL"].
One factor (F3 AboveVWAP). Submits a bracket if score ≥ threshold and we
have no existing OPEN position for that symbol.

Subsequent steps replace pieces of this engine without touching the loop:
  Step 19  → wires the full 8-factor SignalEngine
  Step 21  → adds regime gating
  Step 22  → swaps the static universe for the dynamic UniverseSelector
  Step 23  → wires entry_gates + guardrails + time-exit
  Step 26+ → optimizer schedule
"""
from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Iterable
from datetime import UTC, datetime
from datetime import time as dtime
from zoneinfo import ZoneInfo

import structlog

from app.modules.executor.kill_switch import KillSwitch
from app.modules.executor.paper import PaperExecutor
from app.modules.executor.reconciler import Reconciler
from app.modules.market_data.aggregator import MarketData
from app.modules.market_data.models import Account, Fill
from app.modules.risk.sizing import HistoricalStats, RiskSizer, SizerInputs
from app.modules.signals.aggregator import ScoredSymbol, SignalEngine

log = structlog.get_logger("engine")
ET = ZoneInfo("America/New_York")
RTH_OPEN = dtime(9, 30)
RTH_CLOSE = dtime(16, 0)
TICK_SECONDS = 5.0


class BotEngine:
    def __init__(
        self,
        *,
        market_data: MarketData,
        signal_engine: SignalEngine,
        sizer: RiskSizer,
        executor: PaperExecutor,
        reconciler: Reconciler,
        kill_switch: KillSwitch,
        broadcaster=None,
        universe: Iterable[str] = ("AAPL",),
        min_score: float = 1.5,
        per_symbol_cooldown_s: float = 300.0,
    ):
        self.md = market_data
        self.signals = signal_engine
        self.sizer = sizer
        self.executor = executor
        self.reconciler = reconciler
        self.kill = kill_switch
        self.broadcaster = broadcaster

        self.universe = list(universe)
        self.min_score = min_score
        self.per_symbol_cooldown_s = per_symbol_cooldown_s

        self.paused = False
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        self._symbol_locks: dict[str, asyncio.Lock] = {}
        self._last_attempt: dict[str, float] = {}
        self._last_account_equity: float | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        if self.running:
            return
        self._stop.clear()
        await self.md.start(symbols=self.universe)
        await self.reconciler.start()
        # Wire fills → executor.handle_fill
        self.md.alpaca.on_fill(self._on_fill)
        self._task = asyncio.create_task(self._loop(), name="bot.engine")
        log.info("engine.started", universe=self.universe)

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None
        await self.reconciler.stop()
        await self.md.stop()
        log.info("engine.stopped")

    async def pause(self) -> None:
        self.paused = True
        log.info("engine.paused")

    async def resume(self) -> None:
        self.paused = False
        log.info("engine.resumed")

    # ────────────────────────── tick loop ──────────────────────────

    async def _loop(self) -> None:
        last_tick = 0.0
        while not self._stop.is_set():
            try:
                await self._tick()
            except Exception:
                log.exception("engine.tick_err")
            # Pace to TICK_SECONDS even if tick took some time.
            now = asyncio.get_event_loop().time()
            elapsed = now - last_tick
            sleep_for = max(0.5, TICK_SECONDS - elapsed)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=sleep_for)
                break
            except TimeoutError:
                pass
            last_tick = asyncio.get_event_loop().time()

    async def _tick(self) -> None:
        if self.kill.killed or self.paused:
            return
        if not self._is_rth():
            return

        # Refresh equity (cheap: cached behind alpaca's own short-lived state).
        try:
            acct: Account = await self.md.alpaca.get_account()
            self._last_account_equity = acct.equity
        except Exception as e:
            log.warning("engine.account_err", err=str(e))
            return

        scored = self.signals.score_universe(self.universe)
        for s in scored:
            if s.score < self.min_score:
                continue
            await self._consider(s, equity=self._last_account_equity or 0.0)

    async def _consider(self, s: ScoredSymbol, *, equity: float) -> None:
        # Per-symbol cooldown.
        loop = asyncio.get_event_loop()
        last = self._last_attempt.get(s.symbol, 0.0)
        if loop.time() - last < self.per_symbol_cooldown_s:
            return

        lock = self._symbol_locks.setdefault(s.symbol, asyncio.Lock())
        async with lock:
            # Skip if we already have an OPEN trade for this symbol.
            existing = await self.executor.trades.list_open(symbol=s.symbol)
            if existing:
                return

            atr = self.md.atr(s.symbol)
            if atr is None:
                return

            ring = self.md.rings.get(s.symbol)
            volumes = ring.volumes("5Min")
            five_day_adv = (
                sum(volumes[-78 * 5 :]) / 5 if len(volumes) >= 78 * 5 else 0.0
            )

            inp = SizerInputs(
                symbol=s.symbol,
                side="BUY",
                entry_price=s.last_price,
                atr14=atr,
                equity=equity,
                five_day_adv_shares=five_day_adv,
                history=HistoricalStats(),
            )
            plan = self.sizer.size(inp)
            if plan is None:
                return

            self._last_attempt[s.symbol] = loop.time()
            try:
                await self.executor.submit(
                    plan,
                    signal_score=s.score,
                    signal_tags=s.tags,
                )
            except Exception as e:
                log.exception("engine.submit_err", symbol=s.symbol, err=str(e))

    async def _on_fill(self, fill: Fill) -> None:
        # Best-effort: pass the trade's signal_price (entry_price).
        trade = await self.executor.trades.get_by_alpaca_order_id(fill.order_id)
        signal_price = trade.entry_price if trade else None
        try:
            await self.executor.handle_fill(fill, signal_price=signal_price)
        except Exception:
            log.exception("engine.fill_handler_err", order_id=fill.order_id)

    # ────────────────────────── helpers ──────────────────────────

    @staticmethod
    def _is_rth() -> bool:
        now_et = datetime.now(UTC).astimezone(ET)
        if now_et.weekday() >= 5:
            return False
        t = now_et.time()
        return RTH_OPEN <= t <= RTH_CLOSE

    def update_universe(self, symbols: Iterable[str]) -> None:
        new = list(symbols)
        if set(new) == set(self.universe):
            return
        self.universe = new
        # Bar subscriptions are refreshed by MarketData.update_subscriptions
        # (caller's responsibility — typically the universe rotator in Step 22).
        log.info("engine.universe_updated", count=len(new))

    def is_healthy(self, *, max_silence_s: float = 30.0) -> bool:
        # Liveness signal — checked by /api/health.
        return self.running and not self.kill.killed
