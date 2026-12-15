"""Hard per-tier guardrails — terminal cap layer above the optimizer.

The optimizer can mutate atr_stop_mult/atr_target_mult/hold_mult freely,
but these guardrails hard-clip the resulting bracket levels so a runaway
optimizer cannot widen stops past the LinkedIn-screenshot caps.

Per Step 23:
  CHEAP     : -2.5% / +4.0% / 45-min hold
  MID       : -2.5% / +3.0% / 60-min hold
  EXPENSIVE : -1.0% / +3.5% / 70-min hold
"""
from __future__ import annotations

from dataclasses import dataclass

from app.modules.risk.config import GUARDRAILS, PriceTier, classify_price_tier


@dataclass(slots=True)
class GuardedLevels:
    stop_price: float
    target_price: float
    max_hold_seconds: int
    binding: list[str]   # which guardrails clipped (for telemetry)


def apply_guardrails(
    *,
    side: str,
    entry_price: float,
    proposed_stop: float,
    proposed_target: float,
    proposed_hold_s: int,
) -> GuardedLevels:
    tier: PriceTier = classify_price_tier(entry_price)
    g = GUARDRAILS[tier]
    binding: list[str] = []

    if side == "BUY":
        guard_stop = entry_price * (1 + g.stop_pct)
        guard_target = entry_price * (1 + g.target_pct)
        # Tighten if proposed is wider than guardrail.
        clipped_stop = max(proposed_stop, guard_stop)
        if clipped_stop != proposed_stop:
            binding.append(f"{tier}_STOP_CAP")
        clipped_target = min(proposed_target, guard_target)
        if clipped_target != proposed_target:
            binding.append(f"{tier}_TARGET_CAP")
    else:
        guard_stop = entry_price * (1 - g.stop_pct)
        guard_target = entry_price * (1 - g.target_pct)
        clipped_stop = min(proposed_stop, guard_stop)
        if clipped_stop != proposed_stop:
            binding.append(f"{tier}_STOP_CAP")
        clipped_target = max(proposed_target, guard_target)
        if clipped_target != proposed_target:
            binding.append(f"{tier}_TARGET_CAP")

    clipped_hold = min(proposed_hold_s, g.max_hold_seconds)
    if clipped_hold != proposed_hold_s:
        binding.append(f"{tier}_HOLD_CAP")

    return GuardedLevels(
        stop_price=round(clipped_stop, 2),
        target_price=round(clipped_target, 2),
        max_hold_seconds=clipped_hold,
        binding=binding,
    )
