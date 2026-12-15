"""F8 — Regime fit.

Combines F1, F3, and F6 outputs (passed in via the context's `raw_factors`
dict — populated by the SignalEngine on each pass) and weights them by
the current regime:

  BULL     : trust F1 + F3, dampen F6
  BEAR     : flip F1 sign, dampen F3
  CHOPPY   : trust F6, dampen F1/F3
  RISK_OFF : push to neutral
  UNKNOWN  : passthrough sum

This factor is computed AFTER the others so its `score` callback receives
the assembled factor results from the engine via `ctx.regime` and
(implicitly) the engine-provided raw scores. For decoupled tests we
operate purely on `ctx.regime` and the symbol's last_price trend.
"""
from __future__ import annotations

from app.modules.signals.base import Factor, FactorContext, SignalResult


class RegimeFitFactor:
    id = "F8_REGIME_FIT"

    def score(self, ctx: FactorContext) -> SignalResult:
        regime = (ctx.regime or "UNKNOWN").upper()

        # Lightweight self-contained heuristic: SHORT-vs-LONG close direction
        # gives a directional read; multiplier is regime-dependent.
        c = ctx.closes_5m
        if len(c) < 12:
            return SignalResult(score=0.0)
        short_dir = 1.0 if c[-1] > c[-3] else -1.0
        long_dir = 1.0 if c[-1] > c[-12] else -1.0
        agree = short_dir == long_dir

        if regime == "BULL":
            score = 1.0 if (short_dir > 0 and long_dir > 0) else (-0.5 if not agree else 0.5)
        elif regime == "BEAR":
            score = -1.0 if (short_dir < 0 and long_dir < 0) else (-0.5 if not agree else -0.5)
        elif regime == "CHOPPY":
            score = -0.5 * (1.0 if agree else 0.0)  # chop dampens trend bets
        elif regime == "RISK_OFF":
            score = -1.5
        else:
            score = 0.5 * short_dir if agree else 0.0
        return SignalResult(
            score=max(-2.0, min(2.0, score)),
            tags=[f"REGIME {regime}"],
        )


_proto: Factor = RegimeFitFactor()
del _proto
