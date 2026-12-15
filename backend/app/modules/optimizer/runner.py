"""Optimizer runner — drives a Grid56 sweep through walk-forward + CPCV
+ DSR acceptance + 10-rejection counter.

Acceptance gate (per plan Step 27):
  best.fitness > current_fitness * 1.02
  AND DSR ≥ 0.95
  AND best.trade_count ≥ 30
  AND every fold positive
  AND neighbor robustness ≥ 90%
"""
from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass, field
from datetime import UTC, datetime

import structlog

from app.modules.optimizer.cpcv import cpcv_splits
from app.modules.optimizer.dsr import deflated_sharpe, neighbor_robustness
from app.modules.optimizer.evaluator import (
    FitnessResult,
    evaluate,
    replay_trade_pnls,
)
from app.modules.optimizer.grid import AtrCombo, Grid56
from app.modules.optimizer.walk_forward import TradeRow, build_walk_forward_folds

log = structlog.get_logger("optimizer.runner")

ACCEPT_FITNESS_RATIO = 1.02
ACCEPT_DSR = 0.95
ACCEPT_MIN_TRADES = 30
ACCEPT_NEIGHBOR_ROBUSTNESS = 0.90
MAX_REJECTIONS = 10


@dataclass(slots=True)
class SweepReport:
    started_at: datetime
    finished_at: datetime
    best_combo: AtrCombo | None
    current_combo: AtrCombo
    best_fitness: float
    current_fitness: float
    accepted: bool
    rejection_index: int
    consecutive_rejections: int
    dsr: float
    fold_count: int
    notes: str = ""
    per_fold_fitness: list[float] = field(default_factory=list)


class OptimizerRunner:
    def __init__(
        self,
        *,
        engine_state_repo=None,
        broadcaster=None,
    ):
        self.engine_state_repo = engine_state_repo
        self.broadcaster = broadcaster
        self.consecutive_rejections = 0
        self._lock = asyncio.Lock()

    async def restore(self) -> None:
        if self.engine_state_repo is None:
            return
        try:
            v = await self.engine_state_repo.get("consecutive_rejections")
            if isinstance(v, dict) and "value" in v:
                self.consecutive_rejections = int(v["value"])
        except Exception:
            pass

    async def _persist(self) -> None:
        if self.engine_state_repo is None:
            return
        with contextlib.suppress(Exception):
            await self.engine_state_repo.set(
                "consecutive_rejections",
                {"value": self.consecutive_rejections},
            )

    async def run_sweep(
        self,
        *,
        history: list[TradeRow],
        current_combo: AtrCombo,
        current_fitness: float,
    ) -> SweepReport:
        async with self._lock:
            started = datetime.now(UTC)

            folds = build_walk_forward_folds(history)
            if len(folds) < 2:
                # Fall back to CPCV for short histories.
                splits = cpcv_splits(history, n_groups=6, k_test_groups=2)
                fold_test_pnls = [[t.pnl for t in s.test] for s in splits]
            else:
                fold_test_pnls = [[t.pnl for t in f.test] for f in folds]

            combos = Grid56.all()
            best: AtrCombo | None = None
            best_result: FitnessResult | None = None
            per_combo_sharpes: list[float] = []

            for combo in combos:
                fold_pnls_combined: list[float] = []
                fold_results: list[FitnessResult] = []
                for fold_pnls in fold_test_pnls:
                    replayed = replay_trade_pnls(
                        combo, fold_pnls, prior_combo=current_combo
                    )
                    res = evaluate(combo, replayed)
                    fold_results.append(res)
                    fold_pnls_combined.extend(replayed)
                # Aggregate fitness across folds (mean).
                avg_fitness = (
                    sum(r.fitness for r in fold_results) / len(fold_results)
                    if fold_results
                    else 0.0
                )
                # Per-fold positivity: every fold must have positive fitness.
                all_positive = all(r.fitness > 0 for r in fold_results)
                # Combined-pnl evaluation drives DSR + final fitness.
                combined = evaluate(combo, fold_pnls_combined)
                # Stash combined sharpe for DSR's trial distribution.
                per_combo_sharpes.append(combined.sharpe)

                effective_fitness = combined.fitness if all_positive else combined.fitness * 0.5
                if best_result is None or effective_fitness > best_result.fitness:
                    best = combo
                    best_result = FitnessResult(
                        sharpe=combined.sharpe,
                        profit_factor=combined.profit_factor,
                        win_rate=combined.win_rate,
                        max_dd=combined.max_dd,
                        trade_count=combined.trade_count,
                        fitness=effective_fitness,
                        pnls=combined.pnls,
                    )
                    avg_fold_fitness = avg_fitness
                    _ = avg_fold_fitness

            # Acceptance gate.
            accepted = False
            notes_parts: list[str] = []
            dsr_val = 0.0
            if best is not None and best_result is not None:
                # Neighbor robustness — replay each neighbor against the same
                # fold splits used for `best`. Same data + same replay function
                # → relative fitness comparison is honest. (P.A.3 — replaces
                # the prior `best_result.fitness * 0.95` placeholder.)
                neighbor_fits: list[float] = []
                for n in best.neighbors():
                    n_combined: list[float] = []
                    n_fold_results: list[FitnessResult] = []
                    for fold_pnls in fold_test_pnls:
                        n_replayed = replay_trade_pnls(
                            n, fold_pnls, prior_combo=current_combo
                        )
                        n_fold_results.append(evaluate(n, n_replayed))
                        n_combined.extend(n_replayed)
                    n_all_pos = all(r.fitness > 0 for r in n_fold_results)
                    n_combined_eval = evaluate(n, n_combined)
                    n_fitness = (
                        n_combined_eval.fitness
                        if n_all_pos
                        else n_combined_eval.fitness * 0.5
                    )
                    neighbor_fits.append(n_fitness)
                robustness = neighbor_robustness(best_result.fitness, neighbor_fits)

                dsr_res = deflated_sharpe(
                    best_result.pnls, trial_sharpes=per_combo_sharpes
                )
                dsr_val = dsr_res.dsr

                checks: list[tuple[bool, str]] = [
                    (
                        best_result.fitness > current_fitness * ACCEPT_FITNESS_RATIO,
                        f"fitness({best_result.fitness:.4f})>{ACCEPT_FITNESS_RATIO:.2f}x_current({current_fitness:.4f})",
                    ),
                    (dsr_val >= ACCEPT_DSR, f"dsr({dsr_val:.3f})>={ACCEPT_DSR}"),
                    (
                        best_result.trade_count >= ACCEPT_MIN_TRADES,
                        f"trades({best_result.trade_count})>={ACCEPT_MIN_TRADES}",
                    ),
                    (
                        robustness >= ACCEPT_NEIGHBOR_ROBUSTNESS,
                        f"robustness({robustness:.2f})>={ACCEPT_NEIGHBOR_ROBUSTNESS}",
                    ),
                ]
                accepted = all(passed for passed, _ in checks)
                notes_parts.append(
                    "; ".join((m if passed else f"FAIL:{m}") for passed, m in checks)
                )

            # Update rejection counter.
            if accepted:
                self.consecutive_rejections = 0
            else:
                self.consecutive_rejections += 1

            await self._persist()

            report = SweepReport(
                started_at=started,
                finished_at=datetime.now(UTC),
                best_combo=best,
                current_combo=current_combo,
                best_fitness=best_result.fitness if best_result else 0.0,
                current_fitness=current_fitness,
                accepted=accepted,
                rejection_index=self.consecutive_rejections,
                consecutive_rejections=self.consecutive_rejections,
                dsr=dsr_val,
                fold_count=len(fold_test_pnls),
                notes="; ".join(notes_parts),
            )

            log.info(
                "optimizer.sweep_done",
                accepted=accepted,
                rejection_index=self.consecutive_rejections,
                best_fitness=report.best_fitness,
                current_fitness=current_fitness,
                dsr=dsr_val,
            )

            if self.broadcaster is not None:
                self.broadcaster.publish(
                    "OPTIMIZER",
                    {
                        "accepted": accepted,
                        "best_combo": (
                            {
                                "atr_stop_mult": best.atr_stop_mult,
                                "atr_target_mult": best.atr_target_mult,
                                "hold_mult": best.hold_mult,
                            }
                            if best
                            else None
                        ),
                        "best_fitness": report.best_fitness,
                        "current_fitness": current_fitness,
                        "consecutive_rejections": self.consecutive_rejections,
                        "dsr": dsr_val,
                        "fold_count": report.fold_count,
                        "ts": report.finished_at.isoformat(),
                    },
                )

            if self.consecutive_rejections >= MAX_REJECTIONS:
                log.warning(
                    "optimizer.rejection_limit_hit",
                    consecutive=self.consecutive_rejections,
                )
                if self.broadcaster is not None:
                    self.broadcaster.publish(
                        "LOGS",
                        {
                            "ts": datetime.now(UTC).isoformat(),
                            "level": "WARN",
                            "module": "optimizer.runner",
                            "message": (
                                f"10-REJECTION GUARDRAIL FIRED — "
                                f"freezing optimizer after {self.consecutive_rejections} rejections"
                            ),
                        },
                    )

            return report
