"""HelloWorldStrategy — a no-op plugin used to verify orchestrator behavior:

  - That a second strategy can run alongside MomentumStrategy without
    interference (per pivot plan §P.B acceptance gate).
  - That a strategy crashing in `emit_proposals` does NOT take down the
    orchestrator (failure-isolation test).

Set `crash_on_tick=N` to raise on the Nth tick. Set `crash_on_warmup=True`
to raise during warmup. Both behaviors must be observable via the
orchestrator's per-strategy error_count.
"""
from __future__ import annotations

from collections.abc import AsyncIterator

from app.modules.strategies.base import (
    PlatformCtx,
    StrategyBase,
    TradeProposal,
)


class HelloWorldStrategy(StrategyBase):
    id = "HELLO_WORLD"
    sleeve_pct = 0.0      # never gets capital
    counts_toward_pnl = False  # P.60.A — inert smoke stub, never scored
    timeframe = "INTRADAY"
    requires: list[str] = []  # zero capabilities

    def __init__(
        self,
        *,
        crash_on_warmup: bool = False,
        crash_on_tick: int | None = None,
        emit_no_proposals: bool = True,
    ):
        super().__init__()
        self.crash_on_warmup = crash_on_warmup
        self.crash_on_tick = crash_on_tick
        self.emit_no_proposals = emit_no_proposals
        self.tick_count: int = 0

    async def warmup(self, ctx: PlatformCtx) -> None:
        if self.crash_on_warmup:
            raise RuntimeError("hello_world.crash_on_warmup")

    async def emit_proposals(
        self, ctx: PlatformCtx
    ) -> AsyncIterator[TradeProposal]:
        self.tick_count += 1
        if self.crash_on_tick is not None and self.tick_count == self.crash_on_tick:
            raise RuntimeError(
                f"hello_world.crash_on_tick at tick {self.tick_count}"
            )
        # Nothing to emit; this strategy is intentionally inert.
        if self.emit_no_proposals:
            return
        # If asked to emit, emit a never-going-to-fire proposal on a synthetic symbol.
        if False:
            yield  # pragma: no cover
