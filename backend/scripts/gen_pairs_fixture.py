"""scripts/gen_pairs_fixture.py — deterministic cointegrated-pair fixture.

P.42 — produces `tests/fixtures/pairs/pairs.jsonl`, the replay fixture
for `PairsStatArbStrategy`'s backtest (`scripts/backtest.py`'s
`_generate_pairs_stat_arb_trades`).

Each output line is one pair:

    {
      "y_symbol": "PAIR01Y",
      "x_symbol": "PAIR01X",
      "start_date": "2025-01-02",
      "y_closes": [ ...400 daily closes... ],
      "x_closes": [ ...400 daily closes... ]
    }

Construction (genuine cointegration, not a win-rate table):

  * `x` is a geometric random walk (the independent leg).
  * `spread` is an Ornstein-Uhlenbeck process — mean-reverting with a
    ~14-bar half-life — so it is STATIONARY.
  * `y = beta * x + spread_level`. Because `spread` is stationary,
    `y` and `x` are genuinely cointegrated: an Engle-Granger test on
    the series returns p < 0.05, and the Kalman z-score oscillates
    through ±2σ, producing real entry/exit round-trips.

A couple of pairs are deliberately built NON-cointegrated (two
independent random walks) so the backtest exercises the
`is_cointegrated` skip path — same honesty rule as the earnings
fixture carrying adverse events.

Deterministic: seeded RNG, so re-running reproduces byte-identical
output. Re-generate with:

    python -m scripts.gen_pairs_fixture
"""
from __future__ import annotations

import json
import math
import random
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT_PATH = ROOT / "tests" / "fixtures" / "pairs" / "pairs.jsonl"

N_PAIRS = 12              # 10 cointegrated + 2 non-cointegrated decoys
N_BARS = 450              # daily closes per series (250 scan + 200 trade)
START = date(2025, 1, 2)
SEED = 20260520

# Mean-reversion speed of the OU spread. theta=0.14 -> AR(1) phi=0.86,
# half-life ln(2)/0.14 ~= 5 bars. Fast enough that the Engle-Granger
# ADF test has strong power to reject the unit root on a 250-bar scan
# window (a slow OU, phi~0.95, is statistically indistinguishable from
# a random walk at these sample sizes).
OU_THETA = 0.14


def _trading_dates(start: date, n: int) -> list[str]:
    """n weekday dates starting at `start` (skips Sat/Sun)."""
    out: list[str] = []
    d = start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def _random_walk(rng: random.Random, n: int, *, s0: float, sigma: float) -> list[float]:
    """Geometric random walk of length n."""
    out = [s0]
    for _ in range(n - 1):
        out.append(out[-1] * math.exp(rng.gauss(0.0, sigma)))
    return out


def _ou_spread(
    rng: random.Random, n: int, *, theta: float, sigma: float
) -> list[float]:
    """Ornstein-Uhlenbeck (mean-reverting) spread, mean 0."""
    out = [0.0]
    for _ in range(n - 1):
        prev = out[-1]
        out.append(prev * (1.0 - theta) + rng.gauss(0.0, sigma))
    return out


def _build_cointegrated_pair(
    rng: random.Random, idx: int, *, with_break: bool = False
) -> dict[str, object]:
    """A genuinely cointegrated pair.

    When `with_break` is set, the spread takes a large PERSISTENT level
    shift partway through the trading window — a structural break. The
    cointegration scan (first 250 bars) is untouched so the pair still
    passes the Engle-Granger gate, and the spread keeps mean-reverting
    AFTER the break (just around a new, offset level). A position open
    across the break is carried 5–8σ underwater → it hits the stop or
    times out wide → a genuine losing trade. Real pairs do exactly
    this: a cointegrating relationship can step to a new equilibrium.
    """
    beta = rng.uniform(0.80, 1.25)
    x = _random_walk(rng, N_BARS, s0=rng.uniform(40.0, 90.0), sigma=0.012)
    # Stationary OU spread — see OU_THETA note above.
    ou_sigma = rng.uniform(0.9, 1.5)
    spread = _ou_spread(rng, N_BARS, theta=OU_THETA, sigma=ou_sigma)
    if with_break:
        # Break somewhere in the trading window (well past the 250-bar
        # scan window). A persistent jump of 5-8 stationary-stdevs is
        # added to every bar from break_at onward; the OU continues to
        # mean-revert, now around the shifted level.
        break_at = rng.randint(300, 380)
        stationary_sd = ou_sigma / math.sqrt(2 * OU_THETA - OU_THETA**2)
        jump = rng.choice((-1.0, 1.0)) * rng.uniform(5.0, 8.0) * stationary_sd
        for t in range(break_at, N_BARS):
            spread[t] += jump
    y = [round(beta * xi + si, 2) for xi, si in zip(x, spread, strict=True)]
    x = [round(xi, 2) for xi in x]
    return {
        "y_symbol": f"PAIR{idx:02d}Y",
        "x_symbol": f"PAIR{idx:02d}X",
        "start_date": START.isoformat(),
        "y_closes": y,
        "x_closes": x,
        "_cointegrated": True,   # ground-truth label (informational)
        "_has_break": with_break,
    }


def _build_decoy_pair(rng: random.Random, idx: int) -> dict[str, object]:
    """Two INDEPENDENT random walks — not cointegrated. The backtest's
    Engle-Granger gate should skip these."""
    x = _random_walk(rng, N_BARS, s0=rng.uniform(40.0, 90.0), sigma=0.013)
    y = _random_walk(rng, N_BARS, s0=rng.uniform(40.0, 90.0), sigma=0.013)
    return {
        "y_symbol": f"PAIR{idx:02d}Y",
        "x_symbol": f"PAIR{idx:02d}X",
        "start_date": START.isoformat(),
        "y_closes": [round(v, 2) for v in y],
        "x_closes": [round(v, 2) for v in x],
        "_cointegrated": False,
    }


def main() -> int:
    rng = random.Random(SEED)
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, object]] = []
    for i in range(1, N_PAIRS + 1):
        if i > N_PAIRS - 2:
            # Pairs 11 + 12 are decoys (non-cointegrated).
            rows.append(_build_decoy_pair(rng, i))
        else:
            # Of the 10 cointegrated pairs, 3 carry a structural break
            # in the trading window (pairs 08, 09, 10) so the backtest
            # exercises genuine losing trades.
            rows.append(
                _build_cointegrated_pair(rng, i, with_break=i >= N_PAIRS - 4)
            )

    with OUT_PATH.open("w", encoding="utf-8", newline="\n") as fh:
        for row in rows:
            fh.write(json.dumps(row) + "\n")

    coint = sum(1 for r in rows if r["_cointegrated"])
    broken = sum(1 for r in rows if r.get("_has_break"))
    print(
        f"wrote {len(rows)} pairs ({coint} cointegrated [{broken} with "
        f"structural break] + {len(rows) - coint} decoy) x {N_BARS} bars "
        f"-> {OUT_PATH}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
