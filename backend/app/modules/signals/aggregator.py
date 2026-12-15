"""SignalEngine — full 8-factor cross-section z-score with interactions.

Per plan §3 + §11.2 risk #10:
  1. Each of F1..F8 returns a per-symbol raw score (clipped to [-2, +2]).
  2. Cross-section: z-score every factor's outputs across the universe.
  3. Composite score = Σ(weight_i * z_i) + interactions.
     Interactions:
       + 0.20 * z(F1) * z(F4)              # momentum × volume
       + 0.15 * z(F2) * z(F3)              # trend × VWAP
       - 0.30 * z(F1) * z(F6)              # momentum × reversal (dampener)
  4. F8 (regime_fit) is NOT z-scored — it's already regime-aware.
  5. Top-decile rank emitted.

Adaptive weights live in `learner.weights[factor_id]`. When IcTracker mutes
a factor, the weight is forced to 0.

Default factor weights (sum ~ 1.0):
  F1 0.18, F2 0.12, F3 0.18, F4 0.12, F5 0.10, F6 0.10, F7 0.08, F8 0.12
"""
from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass, field

import structlog

from app.modules.market_data.aggregator import MarketData
from app.modules.signals.base import Factor, FactorContext, SignalResult

log = structlog.get_logger("signals.engine")


DEFAULT_WEIGHTS: dict[str, float] = {
    "F1_SHORT_MOMENTUM": 0.18,
    "F2_MTF_TREND": 0.12,
    "F3_ABOVE_VWAP": 0.18,
    "F4_VOLUME": 0.12,
    "F5_MICROSTRUCTURE": 0.10,
    "F6_REVERSAL": 0.10,
    "F7_VOL_RISK_PREMIUM": 0.08,
    "F8_REGIME_FIT": 0.12,
}


@dataclass(slots=True)
class FactorBreakdown:
    raw: dict[str, float] = field(default_factory=dict)
    z: dict[str, float] = field(default_factory=dict)
    tags: dict[str, list[str]] = field(default_factory=dict)


@dataclass(slots=True)
class ScoredSymbol:
    symbol: str
    score: float
    rank: int
    last_price: float
    tags: list[str]
    breakdown: FactorBreakdown


def _zscore(xs: list[float]) -> list[float]:
    if not xs:
        return []
    n = len(xs)
    m = sum(xs) / n
    var = sum((x - m) ** 2 for x in xs) / max(1, n - 1)
    sd = math.sqrt(var) if var > 0 else 0.0
    if sd <= 0:
        return [0.0] * n
    return [(x - m) / sd for x in xs]


class SignalEngine:
    def __init__(
        self,
        *,
        market_data: MarketData,
        factors: list[Factor] | None = None,
        weights: dict[str, float] | None = None,
        muted: set[str] | None = None,
    ):
        self.md = market_data
        if factors is None:
            from app.modules.signals.factors.f1_short_momentum import ShortMomentumFactor
            from app.modules.signals.factors.f2_mtf_trend import MtfTrendFactor
            from app.modules.signals.factors.f3_above_vwap import AboveVwapFactor
            from app.modules.signals.factors.f4_volume import VolumeFactor
            from app.modules.signals.factors.f5_microstructure import MicrostructureFactor
            from app.modules.signals.factors.f6_reversal import ReversalFactor
            from app.modules.signals.factors.f7_vol_risk_premium import VolRiskPremiumFactor
            from app.modules.signals.factors.f8_regime_fit import RegimeFitFactor
            factors = [
                ShortMomentumFactor(),
                MtfTrendFactor(),
                AboveVwapFactor(),
                VolumeFactor(),
                MicrostructureFactor(),
                ReversalFactor(),
                VolRiskPremiumFactor(),
                RegimeFitFactor(),
            ]
        self.factors = factors
        self.weights = {**DEFAULT_WEIGHTS, **(weights or {})}
        self.muted: set[str] = muted or set()
        self.current_regime: str | None = None

    # ────────────────────────── public ──────────────────────────

    def set_regime(self, regime: str | None) -> None:
        self.current_regime = regime

    def set_weights(self, weights: dict[str, float]) -> None:
        self.weights = {**DEFAULT_WEIGHTS, **weights}

    def mute(self, factor_id: str) -> None:
        self.muted.add(factor_id)

    def unmute(self, factor_id: str) -> None:
        self.muted.discard(factor_id)

    def score_universe(self, symbols: Iterable[str]) -> list[ScoredSymbol]:
        sym_list = list(symbols)
        if not sym_list:
            return []
        # Phase 1: per-factor raw scores per symbol.
        raw_per_factor: dict[str, list[float]] = {f.id: [] for f in self.factors}
        per_symbol_breakdown: list[FactorBreakdown] = []
        last_prices: list[float] = []
        valid_indices: list[int] = []

        for idx, sym in enumerate(sym_list):
            ctx = self._ctx_for(sym)
            if ctx is None:
                # Skip but maintain index alignment by zero-filling factor outputs
                for f in self.factors:
                    raw_per_factor[f.id].append(0.0)
                per_symbol_breakdown.append(FactorBreakdown())
                last_prices.append(0.0)
                continue
            valid_indices.append(idx)
            bd = FactorBreakdown()
            for f in self.factors:
                if f.id in self.muted:
                    raw_per_factor[f.id].append(0.0)
                    bd.raw[f.id] = 0.0
                    bd.tags[f.id] = []
                    continue
                try:
                    r: SignalResult = f.score(ctx).clip()
                except Exception as e:
                    log.warning(
                        "signals.factor_err", factor=f.id, sym=sym, err=str(e)
                    )
                    r = SignalResult(score=0.0)
                raw_per_factor[f.id].append(r.score)
                bd.raw[f.id] = r.score
                bd.tags[f.id] = r.tags
            per_symbol_breakdown.append(bd)
            last_prices.append(ctx.last_price)

        # Phase 2: cross-section z-score per factor (skip F8 — regime factor).
        z_per_factor: dict[str, list[float]] = {}
        for fid, raws in raw_per_factor.items():
            if fid == "F8_REGIME_FIT":
                z_per_factor[fid] = list(raws)  # passthrough
            else:
                z_per_factor[fid] = _zscore(raws)
            # Persist z back into per-symbol breakdowns.
            for i, z in enumerate(z_per_factor[fid]):
                per_symbol_breakdown[i].z[fid] = z

        # Phase 3: composite + interactions.
        composite: list[float] = []
        for i in range(len(sym_list)):
            score = 0.0
            for fid in raw_per_factor:
                w = self.weights.get(fid, 0.0)
                score += w * z_per_factor[fid][i]
            # Non-linear interactions.
            z1 = z_per_factor.get("F1_SHORT_MOMENTUM", [0.0])[i] if i < len(z_per_factor.get("F1_SHORT_MOMENTUM", [])) else 0.0
            z2 = z_per_factor.get("F2_MTF_TREND", [0.0])[i] if i < len(z_per_factor.get("F2_MTF_TREND", [])) else 0.0
            z3 = z_per_factor.get("F3_ABOVE_VWAP", [0.0])[i] if i < len(z_per_factor.get("F3_ABOVE_VWAP", [])) else 0.0
            z4 = z_per_factor.get("F4_VOLUME", [0.0])[i] if i < len(z_per_factor.get("F4_VOLUME", [])) else 0.0
            z6 = z_per_factor.get("F6_REVERSAL", [0.0])[i] if i < len(z_per_factor.get("F6_REVERSAL", [])) else 0.0
            score += 0.20 * z1 * z4
            score += 0.15 * z2 * z3
            score += -0.30 * z1 * z6
            composite.append(score)

        # Phase 4: rank.
        order = sorted(range(len(sym_list)), key=lambda i: composite[i], reverse=True)
        rank_of: dict[int, int] = {idx: r + 1 for r, idx in enumerate(order)}

        out: list[ScoredSymbol] = []
        for i, sym in enumerate(sym_list):
            if i not in valid_indices:
                continue
            tags = []
            for fid, lst in per_symbol_breakdown[i].tags.items():
                tags.extend(lst)
            out.append(
                ScoredSymbol(
                    symbol=sym,
                    score=composite[i],
                    rank=rank_of[i],
                    last_price=last_prices[i],
                    tags=tags,
                    breakdown=per_symbol_breakdown[i],
                )
            )
        out.sort(key=lambda s: s.score, reverse=True)
        return out

    # ────────────────────────── helpers ──────────────────────────

    def _ctx_for(self, symbol: str) -> FactorContext | None:
        last_bar = self.md.last_bar(symbol, timeframe="5Min")
        if last_bar is None:
            return None
        ring = self.md.rings.get(symbol)
        return FactorContext(
            symbol=symbol,
            closes_5m=ring.closes("5Min"),
            highs_5m=ring.highs("5Min"),
            lows_5m=ring.lows("5Min"),
            volumes_5m=ring.volumes("5Min"),
            vwap_5m=self.md.vwap(symbol, "5Min"),
            closes_15m=ring.closes("15Min"),
            closes_1h=ring.closes("1H"),
            last_price=last_bar.close,
            atr14=self.md.atr(symbol),
            quote_spread_bps=None,
            relative_volume=self.md.relative_volume(symbol),
            regime=self.current_regime,
        )
