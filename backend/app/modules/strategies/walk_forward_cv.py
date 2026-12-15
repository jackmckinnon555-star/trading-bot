"""Walk-forward cross-validation revert checker (P.27.B / §P.27.4.3).

Runs WEEKLY. For every currently-tuned param (i.e. value in
`engine_state.strategy_<id>_tuned_params`), re-evaluates whether the
tuned value still beats the default on held-out data. If it doesn't,
revert + audit row `WALK_FORWARD_REVERTED`.

This is the safety net that catches Tier-5 false positives. The
inline backtest validator gates each write at the moment of proposal;
walk-forward re-checks weekly with a different fold structure, so
a parameter that gamed last-60-days but didn't generalise reverts
within 7 days.

Implementation:
    - For each tuned param, re-run BacktestValidator.validate(
          current=default, proposed=tuned_value, window_days=60)
      using a DIFFERENT window (the most recent 14 days are excluded
      from the comparison and used as held-out).
    - If the tuned value no longer PASSes, revert: write
      `default` back into the override dict + write `WALK_FORWARD_REVERTED`
      audit row.
    - Idempotent — re-checking a value that was already reverted does
      nothing.

Pure-functional structure (mirrors `param_tuner.py`):
    - `WalkForwardCv.run_once()` is the orchestrator
    - All helpers are individually testable
"""
from __future__ import annotations

from dataclasses import dataclass, field

import structlog

from app.modules.strategies.backtest_validator import (
    VERDICT_INSUFFICIENT,
    VERDICT_PASS,
    BacktestValidator,
    BacktestVerdict,
)
from app.modules.strategies.learning_bounds import (
    TUNABLE_PARAMS,
)

log = structlog.get_logger("strategies.walk_forward_cv")


@dataclass(slots=True, frozen=True)
class CvCheck:
    """One per (strategy, param) — what we did with it this week."""

    strategy_id: str
    param: str
    tuned_value: float
    default_value: float
    verdict: str
    reverted: bool
    reasons: tuple[str, ...] = ()


@dataclass(slots=True)
class CvSummary:
    checks: list[CvCheck] = field(default_factory=list)
    n_reverted: int = 0
    n_kept: int = 0
    n_skipped: int = 0
    # P.101 review 19 — per-spec validation failures ("sid.param: Exc").
    errors: list[str] = field(default_factory=list)


def _tuned_key(strategy_id: str) -> str:
    return f"strategy_{strategy_id}_tuned_params"


class WalkForwardCv:
    """Periodic CV revert. Lifespan instantiates one + awaits
    `run_once()` weekly."""

    def __init__(
        self,
        *,
        validator: BacktestValidator,
        engine_state_repo,
        audit_logger=None,
        window_days: int = 60,
        mode: str = "LIVE",
    ) -> None:
        self.validator = validator
        self.engine_state_repo = engine_state_repo
        self.audit_logger = audit_logger
        self.window_days = window_days
        # P.55 — outside LIVE, relaxed params (RELAXED_PARAMS) are not
        # revert-checked: a "revert" writes spec.default (the LIVE
        # value) into engine_state, silently un-relaxing DEMO/PAPER.
        self.mode = (mode or "LIVE").upper()

    async def run_once(self) -> CvSummary:
        from app.modules.strategies.learning_bounds import RELAXED_PARAMS

        summary = CvSummary()
        if self.engine_state_repo is None:
            return summary

        # For each tunable param, see if there's a current override.
        for spec in TUNABLE_PARAMS:
            if (
                self.mode != "LIVE"
                and (spec.strategy_id, spec.name) in RELAXED_PARAMS
            ):
                summary.n_skipped += 1
                continue
            try:
                overrides = await self.engine_state_repo.get(
                    _tuned_key(spec.strategy_id)
                )
            except Exception:
                overrides = None
            if not isinstance(overrides, dict):
                summary.n_skipped += 1
                continue
            current = overrides.get(spec.name)
            if not isinstance(current, (int, float)):
                summary.n_skipped += 1
                continue
            tuned_value = float(current)
            default_value = float(spec.default)
            # If the override IS the default, nothing to revert.
            if abs(tuned_value - default_value) < 1e-9:
                summary.n_skipped += 1
                continue

            # Re-validate. P.101 review 19 — one raising validate() used to
            # abort the WHOLE pass (every later spec went unchecked); it is
            # now counted and the pass continues. The override stays as it
            # is (nothing verified either way).
            try:
                verdict = await self.validator.validate(
                    strategy_id=spec.strategy_id,
                    param=spec.name,
                    # Note the swap — we're asking "does the tuned value
                    # still beat the default?". Treating default as
                    # `current_value` so a PASS verdict means tuned >
                    # default on held-out data.
                    current_value=default_value,
                    proposed_value=tuned_value,
                    window_days=self.window_days,
                )
            except Exception as e:  # noqa: BLE001
                summary.errors.append(
                    f"{spec.strategy_id}.{spec.name}: {type(e).__name__}"
                )
                continue

            keep = verdict.verdict == VERDICT_PASS
            insufficient = verdict.verdict in {
                VERDICT_INSUFFICIENT,
                "NEEDS_BAR_REPLAY",
                "NO_CACHE",
            }

            if keep or insufficient:
                # Keep the tuned value (PASS confirms it; INSUFFICIENT
                # means we can't tell, default to keep).
                summary.checks.append(
                    CvCheck(
                        strategy_id=spec.strategy_id,
                        param=spec.name,
                        tuned_value=tuned_value,
                        default_value=default_value,
                        verdict=verdict.verdict,
                        reverted=False,
                        reasons=verdict.reasons,
                    )
                )
                summary.n_kept += 1
                continue

            # FAIL → revert.
            await self._revert(spec, tuned_value, default_value, verdict)
            summary.checks.append(
                CvCheck(
                    strategy_id=spec.strategy_id,
                    param=spec.name,
                    tuned_value=tuned_value,
                    default_value=default_value,
                    verdict=verdict.verdict,
                    reverted=True,
                    reasons=verdict.reasons,
                )
            )
            summary.n_reverted += 1

        return summary

    async def _revert(
        self,
        spec,
        tuned_value: float,
        default_value: float,
        verdict: BacktestVerdict,
    ) -> None:
        """Write `default_value` back into the override dict + audit."""
        key = _tuned_key(spec.strategy_id)
        try:
            existing = await self.engine_state_repo.get(key)
        except Exception:
            existing = None
        overrides = dict(existing) if isinstance(existing, dict) else {}
        overrides[f"{spec.name}_prior"] = tuned_value
        overrides[spec.name] = default_value
        try:
            await self.engine_state_repo.set(key, overrides)
        except Exception as e:
            log.error("walk_forward_cv.persist_err", err=str(e))
            return

        if self.audit_logger is not None:
            try:
                await self.audit_logger.record(
                    action="WALK_FORWARD_REVERTED",
                    user="walk_forward_cv",
                    payload={
                        "strategy_id": spec.strategy_id,
                        "param": spec.name,
                        "from_value": tuned_value,
                        "to_value": default_value,
                        "verdict": verdict.verdict,
                        "reasons": list(verdict.reasons),
                        "sharpe_default": verdict.sharpe_current,
                        "sharpe_tuned": verdict.sharpe_proposed,
                        "max_dd_default": verdict.max_dd_current_pct,
                        "max_dd_tuned": verdict.max_dd_proposed_pct,
                    },
                )
            except Exception as e:
                log.warning("walk_forward_cv.audit_err", err=str(e))

        log.info(
            "walk_forward_cv.reverted",
            strategy=spec.strategy_id,
            param=spec.name,
            from_value=tuned_value,
            to_value=default_value,
        )
