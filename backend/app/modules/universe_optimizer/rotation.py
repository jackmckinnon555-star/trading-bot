"""Universe rotator — drops bottom-K, adds top-K every `interval` minutes.

Per plan Step 22 acceptance: 1-hour smoke run shows ~5 swaps every 30 min.
Rotation is incremental (not a full re-pick) so we don't churn subscriptions.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

import structlog

from app.modules.universe_optimizer.selector import (
    CandidateMeta,
    SelectorConfig,
    UniverseSelector,
)

log = structlog.get_logger("universe.rotation")


@dataclass(slots=True)
class RotationResult:
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    final: list[str] = field(default_factory=list)


class UniverseRotator:
    def __init__(
        self,
        *,
        selector: UniverseSelector | None = None,
        config: SelectorConfig | None = None,
        rotate_size: int = 5,
    ):
        self.selector = selector or UniverseSelector(config=config)
        self.rotate_size = rotate_size

    def rotate(
        self,
        *,
        current: Iterable[str],
        candidates: list[tuple[str, float]],   # (symbol, score) for ALL eligible
        meta: dict[str, CandidateMeta],
    ) -> RotationResult:
        cur_list = list(current)
        cur_set = set(cur_list)

        # Score every member of `candidates` against the same filter set.
        # The *full* selector pick gives us the ideal universe; we then take the
        # top-rotate_size that aren't already in current and the bottom-rotate_size
        # currently held.
        ideal = self.selector.select(candidates, meta).selected
        ideal_set = set(ideal)

        # Symbols dropping out: those held now that aren't in the ideal pick.
        dropouts = [s for s in cur_list if s not in ideal_set][: self.rotate_size]
        # Newcomers: those in ideal not currently held.
        newcomers = [s for s in ideal if s not in cur_set][: self.rotate_size]

        next_universe = [s for s in cur_list if s not in dropouts] + newcomers
        # Cap at selector.config.n
        next_universe = next_universe[: self.selector.config.n]

        log.info(
            "universe.rotated",
            removed=len(dropouts),
            added=len(newcomers),
            final_n=len(next_universe),
        )
        return RotationResult(
            added=newcomers,
            removed=dropouts,
            final=next_universe,
        )
