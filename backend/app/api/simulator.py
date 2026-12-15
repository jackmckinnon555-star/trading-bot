"""Simulator API.

Endpoints:
  POST   /api/simulator/run             → {sim_id}
  GET    /api/simulator/status/{sim_id}
  GET    /api/simulator/results/{sim_id}
  DELETE /api/simulator/{sim_id}

P.A.2 changes:
  - `data_source` field on the request: "real" | "synthetic" | "db_trades".
  - "real" pulls actual closed trades from the operator's DB and replays
    against Alpaca historical bars.
  - "db_trades" same as "real" but force-uses synthetic replay (cached
    bars not required).
  - "synthetic" preserves the legacy random-fixture path for unit tests
    and demos when no broker credentials are present.
"""
from __future__ import annotations

from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.modules.simulator.bar_fetcher import BarFetcher
from app.modules.simulator.bar_source import (
    AlpacaBarSource,
    historical_trades_from_db,
)
from app.modules.simulator.config import SimConfig
from app.modules.simulator.engine import SimulatorEngine
from app.modules.simulator.replay import HistoricalTrade

router = APIRouter(prefix="/api/simulator", tags=["simulator"])


class SimRunIn(BaseModel):
    start: date
    end: date
    atr_stop_mult: float = 2.0
    atr_target_mult: float = 4.0
    hold_mult: float = 2.0
    min_score: float = 1.5
    monte_carlo_runs: int = 1_000
    starting_equity: float = 100_000.0
    slippage_bps: float = 5.0
    seed: int | None = None
    data_source: Literal["real", "db_trades", "synthetic"] = "real"
    symbols: list[str] | None = None


def _engine(request: Request) -> SimulatorEngine:
    eng = getattr(request.app.state, "simulator", None)
    if eng is None:
        root = Path("data/backtest")
        eng = SimulatorEngine(
            backtest_root=root,
            broadcaster=getattr(request.app.state, "broadcaster", None),
        )
        request.app.state.simulator = eng
    return eng


def _synthetic_history(*, seed: int = 42) -> list[HistoricalTrade]:
    """Random-fixture history. Used when data_source='synthetic' or when
    real-data access is unavailable. Same behavior as the previous default
    so existing demos don't break."""
    import random

    rng = random.Random(seed)
    out: list[HistoricalTrade] = []
    base = 100.0
    for i in range(180):
        side = "BUY" if rng.random() > 0.4 else "SELL"
        entry = base + rng.gauss(0, 5)
        high = entry + abs(rng.gauss(2, 1.5))
        low = entry - abs(rng.gauss(2, 1.5))
        close = entry + rng.gauss(0, 1.5)
        pnl = (close - entry) if side == "BUY" else (entry - close)
        out.append(
            HistoricalTrade(
                ts=f"2026-{(i % 12) + 1:02d}-{(i % 27) + 1:02d}T14:30:00Z",
                symbol="SYNTH",
                side=side,
                entry_price=entry,
                realized_high=high,
                realized_low=low,
                realized_close=close,
                realized_pnl=pnl,
                realized_minutes=int(rng.uniform(15, 70)),
            )
        )
    return out


def _insufficient_data(reason: str) -> dict[str, Any]:
    return {
        "status": "insufficient_data",
        "sim_id": None,
        "queued": False,
        "n_historical_trades": 0,
        "reason": reason,
    }


@router.post("/run")
async def run(body: SimRunIn, request: Request) -> dict[str, Any]:
    cfg = SimConfig(
        start=body.start,
        end=body.end,
        atr_stop_mult=body.atr_stop_mult,
        atr_target_mult=body.atr_target_mult,
        hold_mult=body.hold_mult,
        min_score=body.min_score,
        monte_carlo_runs=body.monte_carlo_runs,
        starting_equity=body.starting_equity,
        slippage_bps=body.slippage_bps,
        seed=body.seed,
    )
    eng = _engine(request)

    history: list[HistoricalTrade] = []
    bar_source = None
    note = body.data_source

    db = getattr(request.app.state, "db", None)
    alpaca = getattr(request.app.state, "alpaca", None)

    if body.data_source in {"real", "db_trades"} and db is not None:
        # Pull historical trades from the DB.
        start_dt = datetime.combine(body.start, time.min, tzinfo=UTC)
        end_dt = datetime.combine(body.end, time.max, tzinfo=UTC)
        history = await historical_trades_from_db(
            db, start=start_dt, end=end_dt, symbols=body.symbols
        )
        if not history:
            # P.101 C3 — this used to substitute a random fixture and return
            # a sim_id, so a "real" simulation silently reported invented
            # results. No trades means nothing to simulate.
            return _insufficient_data(
                "No closed trades in that date range to replay."
            )
        if body.data_source == "real" and alpaca is not None:
            fetcher = BarFetcher(alpaca=alpaca)
            bar_source = AlpacaBarSource(fetcher)
        # data_source="db_trades" keeps history but skips real bar fetch
        # → replay falls back to Mode B (synthetic) using realized highs/lows
        #   that the DB rows don't carry, so this path's PnL approximation
        #   is poor. Real users should pick "real" instead.
    elif body.data_source == "synthetic":
        history = _synthetic_history(seed=body.seed or 42)
    else:
        return _insufficient_data("The trade database isn't available.")

    sim_id = eng.run(cfg, history, bar_source=bar_source)
    return {
        "sim_id": sim_id,
        "queued": True,
        "data_source": note,
        "n_historical_trades": len(history),
    }


@router.get("/status/{sim_id}")
async def status(sim_id: str, request: Request) -> dict[str, Any]:
    eng = _engine(request)
    s = eng.status(sim_id)
    if s is None:
        raise HTTPException(status_code=404, detail="sim_id not found")
    return s


@router.get("/results/{sim_id}")
async def results(sim_id: str, request: Request) -> dict[str, Any]:
    eng = _engine(request)
    r = eng.result(sim_id)
    if r is None:
        raise HTTPException(status_code=404, detail="results not ready")
    return r.to_json()


@router.delete("/{sim_id}")
async def cancel(sim_id: str, request: Request) -> dict[str, Any]:
    eng = _engine(request)
    ok = await eng.cancel(sim_id)
    return {"canceled": ok}
