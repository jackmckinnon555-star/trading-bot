"""SleeveAllocator — dynamic per-strategy capital allocation.

Per pivot plan §P.B.5:
  - Equal-weight initial allocation (across enabled strategies).
  - After ≥ `min_trades_per_strategy` trades on every strategy, reallocate
    proportionally to rolling Sharpe (clipped at 0; Sharpe ≤ 0 → minimum
    allocation).
  - Caps any single strategy at `max_pct` of total equity (default 60%).
  - Strategies tagged "exploration" stay at a fixed minimum so new ideas
    aren't starved before they have a track record.

This is *separate* from the per-trade sizing (which RiskSizer handles).
The allocator's output is a fraction of equity per strategy that gets
multiplied with the strategy's per-trade `fraction_equity` SizeHint at
proposal time. e.g. a strategy with sleeve=0.30 emitting a SizeHint of
0.005 (0.5% per trade) effectively risks 0.15% of total equity per trade.

The allocator runs as a periodic recompute (default once per day after
the daily report). It does NOT mutate proposals in flight; it only
updates the per-strategy multiplier used for the NEXT proposal.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass
from datetime import UTC, datetime

import structlog

log = structlog.get_logger("strategies.sleeve")


@dataclass(slots=True)
class StrategyMetrics:
    strategy_id: str
    n_trades: int
    sharpe: float
    profit_factor: float
    max_drawdown_pct: float
    last_30d_pnl: float


@dataclass(slots=True)
class SleeveAllocation:
    strategy_id: str
    sleeve_pct: float                      # fraction of total equity
    reason: str
    locked: bool = False                   # explicit operator override


@dataclass
class SleeveAllocatorConfig:
    min_trades_per_strategy: int = 30
    max_pct_per_strategy: float = 0.60
    min_pct_per_strategy: float = 0.05
    exploration_floor_pct: float = 0.05
    sharpe_floor: float = 0.0


class SleeveAllocator:
    def __init__(
        self,
        *,
        config: SleeveAllocatorConfig | None = None,
    ):
        self.config = config or SleeveAllocatorConfig()
        self._allocations: dict[str, SleeveAllocation] = {}
        self._operator_locks: dict[str, float] = {}
        self.last_recompute_at: datetime | None = None

    # ──────────────────────────── Public API ────────────────────────────

    def lock(self, strategy_id: str, sleeve_pct: float) -> None:
        """Operator override: pin a strategy to a specific sleeve_pct."""
        if not (0.0 <= sleeve_pct <= 1.0):
            raise ValueError(f"sleeve_pct must be in [0,1], got {sleeve_pct}")
        self._operator_locks[strategy_id] = sleeve_pct
        log.info("sleeve.locked", strategy=strategy_id, sleeve_pct=sleeve_pct)

    def unlock(self, strategy_id: str) -> None:
        self._operator_locks.pop(strategy_id, None)
        log.info("sleeve.unlocked", strategy=strategy_id)

    def get(self, strategy_id: str) -> float:
        """Current sleeve_pct for a strategy. Returns equal-weight default
        when the strategy hasn't been allocated yet (e.g. just registered)."""
        if strategy_id in self._operator_locks:
            return self._operator_locks[strategy_id]
        alloc = self._allocations.get(strategy_id)
        if alloc is None:
            return self.config.min_pct_per_strategy
        return alloc.sleeve_pct

    def all_allocations(self) -> list[SleeveAllocation]:
        return list(self._allocations.values())

    def recompute(
        self,
        metrics: list[StrategyMetrics],
        *,
        exploration_strategies: set[str] | None = None,
    ) -> dict[str, SleeveAllocation]:
        """Run the reallocation given fresh per-strategy metrics. Returns
        the new allocations and stores them internally."""
        cfg = self.config
        explore = exploration_strategies or set()
        eligible = [
            m
            for m in metrics
            if m.n_trades >= cfg.min_trades_per_strategy
            and m.strategy_id not in explore
        ]

        new_allocs: dict[str, SleeveAllocation] = {}
        metric_ids = {m.strategy_id for m in metrics}

        # Step 1: explicit operator locks always win.
        # P.97 post-ship audit — a lock for an id that is NOT in this
        # evaluation (unregistered / capability-skipped / a typo) is
        # recorded but does NOT deduct from the shared budget: it cannot
        # consume capital, so charging every registered strategy for it was
        # a phantom cut.
        locked_total = 0.0
        for sid, pct in self._operator_locks.items():
            new_allocs[sid] = SleeveAllocation(
                strategy_id=sid,
                sleeve_pct=pct,
                reason="operator_lock",
                locked=True,
            )
            if sid in metric_ids:
                locked_total += pct

        # Step 2: exploration strategies get a fixed floor each.
        explore_total = 0.0
        for sid in explore:
            if sid in new_allocs:
                continue
            new_allocs[sid] = SleeveAllocation(
                strategy_id=sid,
                sleeve_pct=cfg.exploration_floor_pct,
                reason="exploration_floor",
            )
            explore_total += cfg.exploration_floor_pct

        # Step 3: compute the budget left for performance-allocated strategies.
        budget = max(0.0, 1.0 - locked_total - explore_total)
        if not eligible or budget <= 0:
            # No eligible strategies → everyone with too-few-trades stays
            # at the floor. We do NOT spread the budget equally — that would
            # give untested strategies real capital, which is the opposite
            # of the "earn your sleeve" semantic.
            for m in metrics:
                if m.strategy_id in new_allocs:
                    continue
                new_allocs[m.strategy_id] = SleeveAllocation(
                    strategy_id=m.strategy_id,
                    sleeve_pct=cfg.min_pct_per_strategy,
                    reason=f"insufficient_history(n={m.n_trades}<{cfg.min_trades_per_strategy})",
                )
            self._allocations = new_allocs
            self.last_recompute_at = datetime.now(UTC)
            return new_allocs

        # Step 4: allocate proportionally to max(0, sharpe). Skip locked
        # strategies — their lock takes precedence over performance.
        weights: dict[str, float] = {}
        for m in eligible:
            if m.strategy_id in self._operator_locks:
                continue
            w = max(cfg.sharpe_floor, m.sharpe)
            # PF and max-DD adjustments — light touch to avoid over-fitting:
            #   PF < 1 → scale down (penalize losers).
            #   max_dd > 20% → scale down (penalize fragile strategies).
            if m.profit_factor < 1.0:
                w *= 0.5
            if m.max_drawdown_pct > 0.20:
                w *= 0.5
            weights[m.strategy_id] = w

        total_w = sum(weights.values())
        if total_w <= 0:
            # Every eligible strategy has Sharpe ≤ 0 → floor each, with a
            # note that performance is too poor for proportional allocation.
            for sid in weights:
                new_allocs[sid] = SleeveAllocation(
                    strategy_id=sid,
                    sleeve_pct=cfg.min_pct_per_strategy,
                    reason="negative_sharpe_floor",
                )
        else:
            # First-pass proportional allocation. Track which slots are
            # "pinned" at the floor (zero weight) so renormalization
            # doesn't scale them up beyond the floor.
            pinned_at_floor: set[str] = set()
            for sid, w in weights.items():
                if w <= 0:
                    new_allocs[sid] = SleeveAllocation(
                        strategy_id=sid,
                        sleeve_pct=cfg.min_pct_per_strategy,
                        reason="zero_weight_floor",
                    )
                    pinned_at_floor.add(sid)
                    continue
                pct = budget * (w / total_w)
                pct = min(cfg.max_pct_per_strategy, pct)
                pct = max(cfg.min_pct_per_strategy, pct)
                new_allocs[sid] = SleeveAllocation(
                    strategy_id=sid,
                    sleeve_pct=pct,
                    reason=f"sharpe_proportional(w={w:.3f}/total={total_w:.3f})",
                )

            # Renormalize so allocations sum to (1.0 - locked - explore).
            # Floor-pinned and capped strategies are EXCLUDED from
            # rebalancing — only proportional ones flex.
            flex_sids = [
                sid
                for sid in weights
                if sid not in pinned_at_floor
                and new_allocs[sid].sleeve_pct < cfg.max_pct_per_strategy - 1e-9
            ]
            non_flex_total = sum(
                new_allocs[sid].sleeve_pct
                for sid in weights
                if sid not in flex_sids
            )
            flex_budget = budget - non_flex_total
            flex_total = sum(
                new_allocs[sid].sleeve_pct for sid in flex_sids
            )
            if flex_sids and flex_total > 0 and abs(flex_total - flex_budget) > 1e-6 and flex_budget > 0:
                scale = flex_budget / flex_total
                for sid in flex_sids:
                    cur = new_allocs[sid]
                    scaled = cur.sleeve_pct * scale
                    new_allocs[sid] = SleeveAllocation(
                        strategy_id=sid,
                        sleeve_pct=min(
                            cfg.max_pct_per_strategy,
                            max(cfg.min_pct_per_strategy, scaled),
                        ),
                        reason=cur.reason + "_normalized",
                    )

        # Step 5: any strategy with too few trades gets the min_pct floor.
        for m in metrics:
            if m.strategy_id in new_allocs:
                continue
            new_allocs[m.strategy_id] = SleeveAllocation(
                strategy_id=m.strategy_id,
                sleeve_pct=cfg.min_pct_per_strategy,
                reason=f"insufficient_history(n={m.n_trades}<{cfg.min_trades_per_strategy})",
            )

        self._allocations = new_allocs
        self.last_recompute_at = datetime.now(UTC)
        log.info(
            "sleeve.recomputed",
            n_strategies=len(new_allocs),
            allocations={a.strategy_id: round(a.sleeve_pct, 3) for a in new_allocs.values()},
        )
        return new_allocs


def rolling_sharpe(pnls: list[float]) -> float:
    """Compute a unitless Sharpe ratio (mean / stdev). Used by the allocator."""
    if len(pnls) < 5:
        return 0.0
    m = statistics.mean(pnls)
    s = statistics.pstdev(pnls)
    if s <= 0:
        return 0.0
    return m / s


def max_drawdown_pct(pnls: list[float], starting_equity: float = 100_000.0) -> float:
    cum = 0.0
    peak = 0.0
    mdd = 0.0
    for p in pnls:
        cum += p
        peak = max(peak, cum)
        mdd = min(mdd, cum - peak)
    if starting_equity <= 0:
        return 0.0
    return abs(mdd) / starting_equity


def profit_factor(pnls: list[float]) -> float:
    wins = sum(p for p in pnls if p > 0)
    losses = abs(sum(p for p in pnls if p < 0))
    if losses <= 0:
        return float("inf") if wins > 0 else 0.0
    return wins / losses
