"""SimulatorEngine — orchestrates a single simulation run.

The engine is fire-and-forget: callers submit a config and get a sim_id.
Progress events stream via WS topic SIMULATOR. Final results land at
`data/backtest/{sim_id}.json` and are also kept in-memory for the duration
of the process.

P.A.2 changes:
  - Optional `bar_source` parameter on `run()` switches replay to Mode A
    (real Alpaca bars). Falls back to Mode B (synthetic) when absent.
  - `data_source` annotation in the persisted result records which mode
    actually ran.
"""
from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

import structlog

from app.modules.simulator.config import SimConfig
from app.modules.simulator.mc import run_monte_carlo, summary_stats
from app.modules.simulator.replay import (
    HistoricalTrade,
    replay_synthetic,
    replay_with_bars,
)
from app.modules.simulator.results import SimResult

log = structlog.get_logger("simulator.engine")


class SimulatorEngine:
    def __init__(
        self,
        *,
        backtest_root: Path,
        broadcaster=None,
    ):
        self.root = backtest_root
        self.broadcaster = broadcaster
        self._results: dict[str, SimResult] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._status: dict[str, dict] = {}

    def run(
        self,
        cfg: SimConfig,
        history: Iterable[HistoricalTrade],
        *,
        bar_source=None,
    ) -> str:
        sim_id = uuid.uuid4().hex[:12]
        self._status[sim_id] = {
            "state": "queued",
            "progress": 0.0,
            "data_source": "real_bars" if bar_source is not None else "synthetic",
            "started_at": datetime.now(UTC).isoformat(),
        }
        task = asyncio.create_task(
            self._run(sim_id, cfg, list(history), bar_source=bar_source)
        )
        self._tasks[sim_id] = task
        return sim_id

    async def _run(
        self,
        sim_id: str,
        cfg: SimConfig,
        history: list[HistoricalTrade],
        *,
        bar_source,
    ) -> None:
        try:
            self._status[sim_id]["state"] = "running"
            self._broadcast(sim_id, "running", 0.0)

            if bar_source is not None:
                outcomes = await replay_with_bars(history, cfg, bar_source=bar_source)
            else:
                outcomes = replay_synthetic(history, cfg)
            self._broadcast(sim_id, "running", 0.5, note="replay_done")

            pnls = [o.pnl for o in outcomes]
            sharpe, sortino, calmar, mdd_pct, ann_ret, pf = summary_stats(
                pnls, starting_equity=cfg.starting_equity
            )

            mc = (
                run_monte_carlo(
                    pnls,
                    runs=cfg.monte_carlo_runs,
                    block=cfg.block_size,
                    seed=cfg.seed,
                )
                if cfg.monte_carlo_runs > 0
                else None
            )
            self._broadcast(sim_id, "running", 0.9, note="mc_done")

            equity_curve: list[tuple[str, float]] = []
            cum = cfg.starting_equity
            for o in outcomes:
                cum += o.pnl
                equity_curve.append((o.ts, cum))

            result = SimResult(
                sim_id=sim_id,
                config={
                    "start": cfg.start.isoformat(),
                    "end": cfg.end.isoformat(),
                    "atr_stop_mult": cfg.atr_stop_mult,
                    "atr_target_mult": cfg.atr_target_mult,
                    "hold_mult": cfg.hold_mult,
                    "min_score": cfg.min_score,
                    "monte_carlo_runs": cfg.monte_carlo_runs,
                    "data_source": self._status[sim_id]["data_source"],
                },
                trades=outcomes,
                equity_curve=equity_curve,
                sharpe=sharpe,
                sortino=sortino,
                calmar=calmar,
                max_drawdown_pct=mdd_pct,
                annualized_return=ann_ret,
                profit_factor=pf,
                monte_carlo=mc,
            )
            self._results[sim_id] = result
            try:
                result.write(self.root)
            except Exception as e:
                log.warning("simulator.persist_err", err=str(e))

            self._status[sim_id]["state"] = "done"
            self._status[sim_id]["progress"] = 1.0
            self._status[sim_id]["finished_at"] = datetime.now(UTC).isoformat()
            self._broadcast(sim_id, "done", 1.0)
        except Exception as e:
            log.exception("simulator.run_err", sim_id=sim_id, err=str(e))
            self._status[sim_id]["state"] = "error"
            self._status[sim_id]["error"] = str(e)
            self._broadcast(sim_id, "error", 1.0, note=str(e))

    def status(self, sim_id: str) -> dict | None:
        return self._status.get(sim_id)

    def result(self, sim_id: str) -> SimResult | None:
        return self._results.get(sim_id)

    async def cancel(self, sim_id: str) -> bool:
        t = self._tasks.get(sim_id)
        if t is None:
            return False
        t.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await t
        self._status[sim_id]["state"] = "canceled"
        return True

    def _broadcast(
        self, sim_id: str, state: str, progress: float, *, note: str = ""
    ) -> None:
        if self.broadcaster is None:
            return
        self.broadcaster.publish(
            "SIMULATOR",
            {
                "sim_id": sim_id,
                "state": state,
                "progress": progress,
                "note": note,
                "ts": datetime.now(UTC).isoformat(),
            },
        )
