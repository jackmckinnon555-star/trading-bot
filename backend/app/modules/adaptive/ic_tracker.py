"""IcTracker — rolling Information Coefficient per factor.

For each factor:
  - Window: last 100 trades (configurable).
  - Per-trade observation: (factor_z_at_entry, trade_outcome_pnl).
  - IC = Spearman rank correlation between factor_z and outcome.

Mute / unmute logic (per plan Step 28):
  - Auto-mute if IC < -0.02 over ≥ 50 observations.
  - Auto-unmute if IC > +0.05 over ≥ 100 observations.

Persisted to `factor_ic_snapshots` once per day. Restart-safe via
engine_state.ic_tracker_state.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

import structlog

log = structlog.get_logger("adaptive.ic")

WINDOW = 100
MUTE_THRESHOLD = -0.02
MUTE_MIN_OBS = 50
UNMUTE_THRESHOLD = 0.05
UNMUTE_MIN_OBS = 100


def _spearman(xs: list[float], ys: list[float]) -> float:
    n = len(xs)
    if n < 5 or n != len(ys):
        return 0.0
    rank_x = _rank(xs)
    rank_y = _rank(ys)
    mean_x = sum(rank_x) / n
    mean_y = sum(rank_y) / n
    cov = sum((rank_x[i] - mean_x) * (rank_y[i] - mean_y) for i in range(n))
    var_x = sum((r - mean_x) ** 2 for r in rank_x)
    var_y = sum((r - mean_y) ** 2 for r in rank_y)
    if var_x <= 0 or var_y <= 0:
        return 0.0
    return cov / ((var_x ** 0.5) * (var_y ** 0.5))


def _rank(xs: list[float]) -> list[float]:
    sorted_with_idx = sorted(enumerate(xs), key=lambda kv: kv[1])
    ranks = [0.0] * len(xs)
    i = 0
    while i < len(sorted_with_idx):
        j = i
        while j + 1 < len(sorted_with_idx) and sorted_with_idx[j + 1][1] == sorted_with_idx[i][1]:
            j += 1
        avg = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[sorted_with_idx[k][0]] = avg
        i = j + 1
    return ranks


@dataclass
class FactorIc:
    factor_id: str
    obs: deque[tuple[float, float]] = field(default_factory=lambda: deque(maxlen=WINDOW))
    muted: bool = False

    def add(self, factor_z: float, pnl: float) -> None:
        self.obs.append((factor_z, pnl))

    def ic(self) -> float:
        if not self.obs:
            return 0.0
        zs = [o[0] for o in self.obs]
        ps = [o[1] for o in self.obs]
        return _spearman(zs, ps)

    def n(self) -> int:
        return len(self.obs)


class IcTracker:
    def __init__(self) -> None:
        self.factors: dict[str, FactorIc] = {}

    def get(self, factor_id: str) -> FactorIc:
        f = self.factors.get(factor_id)
        if f is None:
            f = FactorIc(factor_id=factor_id)
            self.factors[factor_id] = f
        return f

    def add_trade_obs(
        self,
        *,
        per_factor_z: dict[str, float],
        pnl: float,
    ) -> None:
        for fid, z in per_factor_z.items():
            self.get(fid).add(z, pnl)
        self._update_mutes()

    def _update_mutes(self) -> dict[str, bool]:
        changes: dict[str, bool] = {}
        for fid, f in self.factors.items():
            n = f.n()
            ic = f.ic()
            if not f.muted and n >= MUTE_MIN_OBS and ic < MUTE_THRESHOLD:
                f.muted = True
                changes[fid] = True
                log.warning("ic.mute", factor=fid, ic=ic, n=n)
            elif f.muted and n >= UNMUTE_MIN_OBS and ic > UNMUTE_THRESHOLD:
                f.muted = False
                changes[fid] = False
                log.info("ic.unmute", factor=fid, ic=ic, n=n)
        return changes

    def snapshot(self) -> list[dict]:
        rows: list[dict] = []
        for fid, f in self.factors.items():
            rows.append(
                {
                    "factor_id": fid,
                    "rolling_ic": f.ic(),
                    "n_trades": f.n(),
                    "muted": int(f.muted),
                }
            )
        return rows

    def to_json(self) -> dict:
        return {
            fid: {
                "obs": list(f.obs),
                "muted": f.muted,
            }
            for fid, f in self.factors.items()
        }

    @classmethod
    def from_json(cls, payload: dict) -> IcTracker:
        inst = cls()
        for fid, blob in (payload or {}).items():
            f = inst.get(fid)
            for z, p in blob.get("obs", []):
                f.add(float(z), float(p))
            f.muted = bool(blob.get("muted", False))
        return inst

    def muted_set(self) -> set[str]:
        return {fid for fid, f in self.factors.items() if f.muted}
