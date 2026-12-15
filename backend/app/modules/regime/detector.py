"""Regime detector — classifies into BULL/BEAR/CHOPPY/RISK_OFF/BACKTEST/UNKNOWN.

Inputs (all optional — None falls back to UNKNOWN):
  vix          — current VIX level
  spy_pct      — SPY % change from EMA(50) on daily closes
  breadth_pct  — share of GICS sectors with positive 5-day return
  dispersion   — cross-sectional stdev of sector returns

Decision tree:

  vix > 30       → RISK_OFF
  spy_pct > +1.5% AND breadth ≥ 0.65 AND dispersion < 0.012 → BULL
  spy_pct < -1.5% AND breadth ≤ 0.35 AND dispersion < 0.012 → BEAR
  abs(spy_pct) < 0.5% AND dispersion ≥ 0.018 → CHOPPY
  spy_pct > 0 AND breadth ≥ 0.50 → BULL (weak)
  spy_pct < 0 AND breadth ≤ 0.50 → BEAR (weak)
  else → UNKNOWN

When called with `backtest=True`, always returns BACKTEST regardless of inputs.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Regime = Literal["BULL", "BEAR", "CHOPPY", "RISK_OFF", "BACKTEST", "UNKNOWN"]


@dataclass(slots=True)
class RegimeInputs:
    vix: float | None = None
    spy_pct: float | None = None       # vs EMA50, e.g. 0.012 = +1.2%
    breadth_pct: float | None = None   # share of sectors up — 0..1
    dispersion: float | None = None    # stdev of sector 5d returns, raw fraction


@dataclass(slots=True)
class RegimeReading:
    regime: Regime
    score: float
    inputs: RegimeInputs
    reason: str


class RegimeDetector:
    def classify(self, inp: RegimeInputs, *, backtest: bool = False) -> RegimeReading:
        if backtest:
            return RegimeReading(regime="BACKTEST", score=0.0, inputs=inp, reason="backtest_mode")

        if inp.vix is not None and inp.vix > 30.0:
            return RegimeReading(
                regime="RISK_OFF",
                score=-2.0,
                inputs=inp,
                reason=f"VIX={inp.vix:.1f} > 30",
            )

        # Strong directional signal
        if (
            inp.spy_pct is not None
            and inp.breadth_pct is not None
            and inp.dispersion is not None
        ):
            if inp.spy_pct > 0.015 and inp.breadth_pct >= 0.65 and inp.dispersion < 0.012:
                return RegimeReading(
                    regime="BULL",
                    score=+1.5,
                    inputs=inp,
                    reason=f"strong: spy={inp.spy_pct:.2%}, breadth={inp.breadth_pct:.0%}",
                )
            if inp.spy_pct < -0.015 and inp.breadth_pct <= 0.35 and inp.dispersion < 0.012:
                return RegimeReading(
                    regime="BEAR",
                    score=-1.5,
                    inputs=inp,
                    reason=f"strong: spy={inp.spy_pct:.2%}, breadth={inp.breadth_pct:.0%}",
                )
            if abs(inp.spy_pct) < 0.005 and inp.dispersion >= 0.018:
                return RegimeReading(
                    regime="CHOPPY",
                    score=0.0,
                    inputs=inp,
                    reason=f"flat+disperse: spy={inp.spy_pct:.2%}, disp={inp.dispersion:.3f}",
                )

        # Weak directional fallback
        if inp.spy_pct is not None and inp.breadth_pct is not None:
            if inp.spy_pct > 0 and inp.breadth_pct >= 0.50:
                return RegimeReading(
                    regime="BULL",
                    score=+0.5,
                    inputs=inp,
                    reason=f"weak: spy={inp.spy_pct:.2%}, breadth={inp.breadth_pct:.0%}",
                )
            if inp.spy_pct < 0 and inp.breadth_pct <= 0.50:
                return RegimeReading(
                    regime="BEAR",
                    score=-0.5,
                    inputs=inp,
                    reason=f"weak: spy={inp.spy_pct:.2%}, breadth={inp.breadth_pct:.0%}",
                )

        return RegimeReading(
            regime="UNKNOWN",
            score=0.0,
            inputs=inp,
            reason="insufficient_inputs",
        )
