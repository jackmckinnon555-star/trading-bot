"""Kalman-filtered time-varying hedge ratio for pairs trading.

Per pivot plan §P.13.6 / §P.E. A 1D Kalman filter that tracks the
slope β in the dynamic regression:

    y_t = β_t · x_t + ε_t,    ε_t ~ N(0, R)
    β_t = β_{t-1} + ν_t,      ν_t ~ N(0, Q)

State: scalar β. Observation: y_t given x_t.

Why Kalman over a static β: pairs' hedge ratios drift over time as
fundamentals shift. A static β computed at scan time stales fast — the
spread the trader watches drifts away from zero-mean. Kalman re-estimates
β each tick at low computational cost.

Tuning:
  - Process variance `Q` controls how fast β can drift. Smaller Q = stickier;
    larger Q = more reactive (more noise). Default 1e-5 is conservative,
    appropriate for daily / hourly data.
  - Observation variance `R` reflects spread noise. Default 1e-3 is a
    reasonable starting point; recalibrate per pair if the spread is
    noticeably noisier.

Reference: Chen & Velu (2023), Algorithmic Stat Arb Pairs Trading.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class KalmanHedge:
    """1-D Kalman filter on β with optional online intercept tracking.

    Usage:
        kf = KalmanHedge.bootstrap_from_ols(y_history, x_history)
        for y, x in stream:
            kf.update(y, x)
            spread = y - (kf.alpha + kf.beta * x)
            z = kf.zscore(spread)
    """
    beta: float = 1.0          # current slope estimate
    alpha: float = 0.0         # current intercept estimate
    P: float = 1.0             # state covariance for β
    Q: float = 1e-5            # process noise on β
    R: float = 1e-3            # observation noise on y given x

    # Rolling stats on the spread for z-score normalization.
    spread_mean: float = 0.0
    spread_var: float = 1e-6
    n_seen: int = 0

    @classmethod
    def bootstrap_from_ols(
        cls,
        y_history: list[float],
        x_history: list[float],
        *,
        Q: float = 1e-5,
        R: float = 1e-3,
        ewma_decay: float = 0.94,
    ) -> KalmanHedge:
        """Initialize β + α from an OLS fit on the first window of data.

        Lots of pairs work fine starting from β=1, but seeding with OLS
        means the first 20–30 ticks aren't wasted converging.
        """
        n = min(len(y_history), len(x_history))
        if n < 5:
            return cls(beta=1.0, alpha=0.0, Q=Q, R=R)

        y = y_history[-n:]
        x = x_history[-n:]
        x_mean = sum(x) / n
        y_mean = sum(y) / n
        cov = sum((xi - x_mean) * (yi - y_mean) for xi, yi in zip(x, y, strict=False)) / n
        var_x = sum((xi - x_mean) ** 2 for xi in x) / n
        beta = cov / var_x if var_x > 0 else 1.0
        alpha = y_mean - beta * x_mean

        # Seed spread stats from in-sample residuals.
        residuals = [yi - (alpha + beta * xi) for xi, yi in zip(x, y, strict=False)]
        s_mean = sum(residuals) / n
        s_var = sum((r - s_mean) ** 2 for r in residuals) / max(1, n - 1)

        return cls(
            beta=beta,
            alpha=alpha,
            P=1.0,
            Q=Q,
            R=R,
            spread_mean=s_mean,
            spread_var=max(1e-9, s_var),
            n_seen=n,
        )

    # ─────────────────────── update ───────────────────────

    def update(self, y: float, x: float) -> None:
        """One Kalman step. Updates β + α + spread statistics.

        We track α with an EMA so its mean drift doesn't show up in the
        residual. Tracking only β leaves a structural bias when the
        intercept moves.
        """
        # Predict: β_pred = β; P_pred = P + Q
        P_pred = self.P + self.Q

        # Innovation: residual under the prior estimate.
        y_pred = self.alpha + self.beta * x
        innovation = y - y_pred
        S = (x * x) * P_pred + self.R   # innovation variance (scalar)
        if S <= 0:
            S = self.R

        # Kalman gain (scalar): K = P_pred · x / S
        K = (P_pred * x) / S
        self.beta = self.beta + K * innovation
        self.P = (1.0 - K * x) * P_pred

        # Track α as a slow EMA of the residual mean. With β jittering
        # around, we want α to track the mean offset over a longer window.
        ALPHA_EWMA = 0.99
        self.alpha = ALPHA_EWMA * self.alpha + (1 - ALPHA_EWMA) * (y - self.beta * x)

        # Spread statistics (Welford-style online).
        spread = y - (self.alpha + self.beta * x)
        self.n_seen += 1
        delta = spread - self.spread_mean
        self.spread_mean += delta / self.n_seen
        delta2 = spread - self.spread_mean
        # Welford running variance (population variance form).
        self.spread_var = (
            (self.spread_var * (self.n_seen - 1) + delta * delta2)
            / self.n_seen
        )

    def spread(self, y: float, x: float) -> float:
        """Current spread under the most-recent (β, α) estimate."""
        return y - (self.alpha + self.beta * x)

    def zscore(self, spread: float | None = None) -> float:
        """Z-score of current spread (or a supplied spread) against the
        running mean / stdev."""
        if spread is None:
            return 0.0
        if self.spread_var <= 1e-12 or self.n_seen < 5:
            return 0.0
        return (spread - self.spread_mean) / (self.spread_var ** 0.5)

    # ─────────────────────── inspection ───────────────────────

    def snapshot(self) -> dict:
        return {
            "beta": round(self.beta, 6),
            "alpha": round(self.alpha, 6),
            "P": round(self.P, 6),
            "spread_mean": round(self.spread_mean, 6),
            "spread_stdev": round(self.spread_var ** 0.5, 6),
            "n_seen": self.n_seen,
        }
