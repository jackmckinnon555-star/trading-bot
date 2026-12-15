"""Universe selector — score-driven Top-N picker with hard liquidity / vol /
sector / kill-list filters.

Per plan Step 22:
  - Top N by composite signal score (default N=30 on Basic, 50 on ATP).
  - Liquidity floor: 5-day ADV in dollars ≥ $20M.
  - Vol floor: ATR/price ≥ 0.30% — too quiet to trade.
  - Vol ceiling: ATR/price ≤ 5.00% — too volatile (penny / event-driven).
  - Sector cap: ≤ 30% of universe in any single sector.
  - Kill-list: any symbol in `data/universe/kill_list.json` is excluded.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

import structlog

log = structlog.get_logger("universe.selector")


@dataclass(slots=True)
class CandidateMeta:
    sector: str
    five_day_adv_usd: float       # 5-day average dollar volume
    last_price: float
    atr14: float


@dataclass(slots=True)
class SelectorConfig:
    n: int = 30
    min_adv_usd: float = 20_000_000.0
    min_vol_pct: float = 0.003
    max_vol_pct: float = 0.05
    sector_cap_pct: float = 0.30
    kill_list: set[str] = field(default_factory=set)


@dataclass(slots=True)
class SelectionResult:
    selected: list[str]
    rejected: dict[str, str]      # symbol → reason
    sector_counts: dict[str, int]


class UniverseSelector:
    def __init__(self, *, config: SelectorConfig | None = None):
        self.config = config or SelectorConfig()

    def select(
        self,
        candidates: Iterable[tuple[str, float]],   # (symbol, composite_score)
        meta: Mapping[str, CandidateMeta],
    ) -> SelectionResult:
        cfg = self.config
        # Sort candidates by score descending.
        sorted_cands = sorted(candidates, key=lambda kv: kv[1], reverse=True)

        chosen: list[str] = []
        rejected: dict[str, str] = {}
        sector_counts: dict[str, int] = {}
        max_per_sector = max(1, int(cfg.n * cfg.sector_cap_pct))

        for sym, _score in sorted_cands:
            if len(chosen) >= cfg.n:
                rejected[sym] = "below_n"
                continue
            if sym in cfg.kill_list:
                rejected[sym] = "kill_list"
                continue
            m = meta.get(sym)
            if m is None:
                rejected[sym] = "no_metadata"
                continue
            if m.last_price <= 0 or m.atr14 <= 0:
                rejected[sym] = "bad_inputs"
                continue
            adv_usd = m.five_day_adv_usd
            if adv_usd < cfg.min_adv_usd:
                rejected[sym] = f"adv_${adv_usd / 1e6:.1f}M_below_floor"
                continue
            vol_ratio = m.atr14 / m.last_price
            if vol_ratio < cfg.min_vol_pct:
                rejected[sym] = f"vol_{vol_ratio:.3%}_below_floor"
                continue
            if vol_ratio > cfg.max_vol_pct:
                rejected[sym] = f"vol_{vol_ratio:.3%}_above_ceiling"
                continue
            sector_count = sector_counts.get(m.sector, 0)
            if sector_count >= max_per_sector:
                rejected[sym] = f"sector_cap_{m.sector}"
                continue
            chosen.append(sym)
            sector_counts[m.sector] = sector_count + 1

        log.info(
            "universe.selected",
            n=len(chosen),
            target=cfg.n,
            rejected=len(rejected),
            sectors=sector_counts,
        )
        return SelectionResult(
            selected=chosen,
            rejected=rejected,
            sector_counts=sector_counts,
        )
