"""Grid56 / Grid75Fine — the canonical ATR/hold sweep grids.

The LinkedIn post's '56-combo' grid:
  4 ATR stop multipliers × 7 ATR target multipliers × 2 hold multipliers
  =  4 * 7 * 2 = 56

After 5 successful Grid56 acceptances, the runner upgrades to Grid75Fine
(5 × 5 × 3 = 75 finer-grained combos around the current best) for
neighborhood exploration.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class AtrCombo:
    atr_stop_mult: float
    atr_target_mult: float
    hold_mult: float

    def neighbors(self, *, step_stop: float = 0.5, step_target: float = 0.5,
                  step_hold: float = 0.5) -> list[AtrCombo]:
        out: list[AtrCombo] = []
        for ds in (-step_stop, 0.0, +step_stop):
            for dt in (-step_target, 0.0, +step_target):
                for dh in (-step_hold, 0.0, +step_hold):
                    if ds == 0 and dt == 0 and dh == 0:
                        continue
                    out.append(
                        AtrCombo(
                            atr_stop_mult=max(0.5, self.atr_stop_mult + ds),
                            atr_target_mult=max(0.5, self.atr_target_mult + dt),
                            hold_mult=max(0.5, self.hold_mult + dh),
                        )
                    )
        return out


# ────────────────────────── Grid56 ──────────────────────────

_GRID56_STOPS  = (1.5, 2.0, 2.5, 3.0)
_GRID56_TARGETS = (2.0, 2.5, 3.0, 3.5, 4.0, 4.5, 5.0)
_GRID56_HOLDS  = (1.0, 2.0)


class Grid56:
    @staticmethod
    def all() -> list[AtrCombo]:
        out: list[AtrCombo] = []
        for s in _GRID56_STOPS:
            for t in _GRID56_TARGETS:
                for h in _GRID56_HOLDS:
                    out.append(AtrCombo(atr_stop_mult=s, atr_target_mult=t, hold_mult=h))
        assert len(out) == 56, f"Grid56 size drift: {len(out)}"
        return out

    @staticmethod
    def contains(combo: AtrCombo) -> bool:
        return (
            combo.atr_stop_mult in _GRID56_STOPS
            and combo.atr_target_mult in _GRID56_TARGETS
            and combo.hold_mult in _GRID56_HOLDS
        )


# ────────────────────────── Grid75Fine ──────────────────────────


class Grid75Fine:
    @staticmethod
    def around(center: AtrCombo) -> list[AtrCombo]:
        """5 × 5 × 3 = 75 combos centered on `center`, finer increments."""
        stops = [round(center.atr_stop_mult + d, 2) for d in (-0.5, -0.25, 0, +0.25, +0.5)]
        targets = [round(center.atr_target_mult + d, 2) for d in (-0.5, -0.25, 0, +0.25, +0.5)]
        holds = [round(center.hold_mult + d, 2) for d in (-0.5, 0, +0.5)]
        out: list[AtrCombo] = []
        for s in stops:
            for t in targets:
                for h in holds:
                    if s <= 0 or t <= 0 or h <= 0:
                        continue
                    out.append(AtrCombo(atr_stop_mult=s, atr_target_mult=t, hold_mult=h))
        return out


def unique_combos(combos: Iterable[AtrCombo]) -> list[AtrCombo]:
    return list(dict.fromkeys(combos))
