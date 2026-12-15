"""Simulation result types + on-disk JSONL persistence."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


@dataclass(slots=True)
class TradeOutcome:
    ts: str
    symbol: str
    side: str
    entry_price: float
    exit_price: float
    qty: int
    pnl: float
    reason: str


@dataclass(slots=True)
class MonteCarloStats:
    sharpe_mean: float
    sharpe_p05: float
    sharpe_p95: float
    pnl_mean: float
    pnl_p05: float
    pnl_p95: float
    max_dd_mean: float
    max_dd_p05: float
    max_dd_p95: float


@dataclass(slots=True)
class SimResult:
    sim_id: str
    config: dict[str, Any]
    trades: list[TradeOutcome] = field(default_factory=list)
    equity_curve: list[tuple[str, float]] = field(default_factory=list)
    sharpe: float = 0.0
    sortino: float = 0.0
    calmar: float = 0.0
    max_drawdown_pct: float = 0.0
    annualized_return: float = 0.0
    profit_factor: float = 0.0
    monte_carlo: MonteCarloStats | None = None

    def to_json(self) -> dict[str, Any]:
        d: dict[str, Any] = asdict(self)
        return d

    def write(self, root: Path) -> Path:
        root.mkdir(parents=True, exist_ok=True)
        path = root / f"{self.sim_id}.json"
        path.write_text(json.dumps(self.to_json(), indent=2))
        return path
