"""Param tuner — Tier 2 of the four-tier learning architecture (P.26).

Tier 2 runs once per day. For each strategy with a tunable parameter,
it pulls recent closed trades + EdgeDecayMonitor signal and decides
whether a *within-band* adjustment is warranted. Within-band means
±20% of the in-code default per `learning_bounds.TIER_2`. Out-of-band
adjustments aren't auto-applied — they're queued for Tier 4 (Claude
meta-critique → HITL operator approval).

The module is **pure-functional**:

  * `evaluate_strategy(spec, trades)` returns a `TunerProposal | None`
    given a single param + recent trades. No DB reads.
  * `apply_proposal(proposal, engine_state_repo, audit_logger)`
    is the only side-effect path; tests can drive everything else
    without hitting the DB.

Design rules (the operator's safety asks from §P.26.6):

  * Never write outside the Tier-2 band. `learning_bounds.clamp_to_tier2`
    is called before every write; `assert_tier_can_write` guards
    against bugs.
  * Require a minimum sample size (default 30 trades) before any
    proposal — otherwise we'd be tuning on noise.
  * Per-strategy cooldown: at most one auto-tune per param per 24h.
    Stops thrashing when a single noisy day flips the heuristic.
  * Every applied tune writes a `PARAM_TUNED_TIER2` audit row plus
    persists the prior value as `<key>_prior` so the operator can
    revert with one click.

What heuristics we ship in v1 (deliberately small set; the LLM does
the bigger thinking in Tier 4):

  * `max_spread_bps` — if median spread on entered trades > current
    threshold * 1.10 over last 30 trades, propose lowering.
  * `min_score` — if win-rate held but n_trades is < 50% of
    expected over last 30d, propose lowering.
  * `atr_stop_mult` — if avg-loss > avg-win * 2.0 over last 30 trades,
    propose raising (cut losers shorter).

Each heuristic is a small named function (`heuristic_max_spread_bps`,
etc.) so they can be unit-tested independently.
"""
from __future__ import annotations

import contextlib
import statistics
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog

from app.modules.strategies.backtest_validator import (
    VERDICT_PASS,
    BacktestValidator,
    BacktestVerdict,
)
from app.modules.strategies.learning_bounds import (
    TIER_2,
    TUNABLE_PARAMS,
    ParamSpec,
    assert_tier_can_write,
    clamp_to_tier2,
    in_tier2_band,
    lookup_param,
)

log = structlog.get_logger("strategies.param_tuner")


_MIN_SAMPLE_SIZE = 30
_COOLDOWN_HOURS = 24


# ─────────────────────────── data shapes ───────────────────────────


@dataclass(slots=True, frozen=True)
class TunerProposal:
    """A within-band Tier-2 adjustment ready to apply.

    `confidence` is a 0..1 self-reported score so the audit log can
    surface "the tuner was 0.6 confident in this." Out-of-band
    proposals aren't expressed here; they get bumped to Tier 4 by the
    caller.
    """

    strategy_id: str
    name: str
    from_value: float
    to_value: float
    reason: str
    confidence: float
    n_trades_observed: int


@dataclass(slots=True, frozen=True)
class TunerSummary:
    """Returned from `run_once()` so tests + the audit panel can see
    what the tuner saw on a single tick."""

    proposals: list[TunerProposal]
    skipped: list[str]   # one string per skipped param ("cooldown", "n<30", …)
    n_strategies: int


# ─────────────────────────── heuristics ───────────────────────────


def _closed_pnls(trades: Sequence[Any]) -> list[float]:
    return [
        float(t.pnl)
        for t in trades
        if getattr(t, "status", None) == "CLOSED"
        and getattr(t, "pnl", None) is not None
    ]


def heuristic_max_spread_bps(
    spec: ParamSpec, trades: Sequence[Any]
) -> tuple[float | None, str | None]:
    """If observed slippage runs hotter than the spread cap, propose
    lowering the cap. Lowering the cap → strategy refuses noisier
    fills → realised slippage drops next window."""
    slippages = [
        float(getattr(t, "slippage_bps", 0))
        for t in trades
        if getattr(t, "slippage_bps", None) is not None
    ]
    if len(slippages) < _MIN_SAMPLE_SIZE:
        return None, None
    median_slip = statistics.median(slippages)
    if median_slip > spec.default * 1.10:
        proposed = spec.default * 0.90  # 10% reduction
        return (
            clamp_to_tier2(spec, proposed),
            f"median_slippage={median_slip:.2f}bps > 1.1*default — tightening cap",
        )
    return None, None


def heuristic_min_score(
    spec: ParamSpec, trades: Sequence[Any]
) -> tuple[float | None, str | None]:
    """If trade count is far below expectation, lower the score
    threshold (within band). Validates against win_rate to make sure
    we're not just trading noise."""
    pnls = _closed_pnls(trades)
    if len(pnls) < _MIN_SAMPLE_SIZE:
        return None, None
    wins = [p for p in pnls if p > 0]
    win_rate = len(wins) / len(pnls)
    expected_trades_per_30d = 60  # rough heuristic; varies per strategy
    if len(pnls) < expected_trades_per_30d * 0.8 and win_rate >= 0.50:
        proposed = spec.default * 0.95  # 5% reduction
        return (
            clamp_to_tier2(spec, proposed),
            f"n_trades={len(pnls)} < 50% expected, win_rate={win_rate:.2f} ok — easing threshold",
        )
    return None, None


def heuristic_atr_stop_mult(
    spec: ParamSpec, trades: Sequence[Any]
) -> tuple[float | None, str | None]:
    """If avg loss > 2× avg win, the stop is too loose. Raise multiplier
    (which paradoxically tightens the stop on a percentage basis if
    the underlying logic uses ATR * mult — strategy author confirms
    direction)."""
    pnls = _closed_pnls(trades)
    if len(pnls) < _MIN_SAMPLE_SIZE:
        return None, None
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    if not wins or not losses:
        return None, None
    avg_win = sum(wins) / len(wins)
    avg_loss_abs = abs(sum(losses) / len(losses))
    if avg_loss_abs > avg_win * 2.0:
        proposed = spec.default * 1.10  # 10% increase
        return (
            clamp_to_tier2(spec, proposed),
            f"avg_loss={avg_loss_abs:.2f} > 2*avg_win={avg_win:.2f} — adjusting stop",
        )
    return None, None


# Map param name → heuristic function. New params extend this dict.
_HEURISTICS: dict[str, Callable[[ParamSpec, Sequence[Any]], tuple[float | None, str | None]]] = {
    "max_spread_bps": heuristic_max_spread_bps,
    "min_score": heuristic_min_score,
    "atr_stop_mult": heuristic_atr_stop_mult,
}


# ─────────────────────────── gradient method (P.27.B) ──────────────────


_GRADIENT_STEP_PCT = 0.05  # try ±5% from current value


async def propose_via_gradient(
    spec: ParamSpec,
    *,
    validator: BacktestValidator,
    current_value: float | None = None,
    confidence: float = 0.7,
) -> TunerProposal | None:
    """Tier-2 gradient method (P.27.4.3 mature spec).

    Asks the Tier-5 validator: "is current * 1.05 better than current?"
    and "is current * 0.95 better than current?". Picks the side with
    a PASS verdict. If both PASS, picks the one with a larger
    Sharpe delta. If neither, returns None.

    The validator caches identical (current, proposed, window) tuples
    so repeated calls are cheap once the first replay completes.

    Honours Tier-2 bounds via `clamp_to_tier2` — proposed values
    clamped before validating so we never ask the validator about an
    out-of-band value.
    """
    base = float(current_value if current_value is not None else spec.default)
    proposed_up = clamp_to_tier2(spec, base * (1.0 + _GRADIENT_STEP_PCT))
    proposed_down = clamp_to_tier2(spec, base * (1.0 - _GRADIENT_STEP_PCT))

    candidates: list[tuple[BacktestVerdict, float]] = []
    for proposed in (proposed_up, proposed_down):
        if abs(proposed - base) < 1e-9:
            continue  # clamp pinned us at the band edge
        try:
            verdict = await validator.validate(
                strategy_id=spec.strategy_id,
                param=spec.name,
                current_value=base,
                proposed_value=proposed,
            )
        except Exception as e:
            log.warning(
                "param_tuner.gradient_validate_err",
                strategy=spec.strategy_id,
                param=spec.name,
                err=str(e),
            )
            continue
        if verdict.verdict == VERDICT_PASS:
            candidates.append((verdict, proposed))

    if not candidates:
        return None

    # Prefer the one with the larger Sharpe improvement.
    def _delta(v: BacktestVerdict) -> float:
        if v.sharpe_proposed is None or v.sharpe_current is None:
            return 0.0
        return v.sharpe_proposed - v.sharpe_current

    candidates.sort(key=lambda t: _delta(t[0]), reverse=True)
    best_verdict, best_value = candidates[0]
    n = best_verdict.n_trades_proposed
    return TunerProposal(
        strategy_id=spec.strategy_id,
        name=spec.name,
        from_value=base,
        to_value=best_value,
        reason=(
            f"gradient: sharpe {best_verdict.sharpe_current:.3f}→"
            f"{best_verdict.sharpe_proposed:.3f}; "
            f"max_dd {(best_verdict.max_dd_current_pct or 0):.3f}→"
            f"{(best_verdict.max_dd_proposed_pct or 0):.3f}"
        ),
        confidence=confidence,
        n_trades_observed=n,
    )


# ─────────────────────────── evaluator ───────────────────────────


def evaluate_strategy(
    spec: ParamSpec,
    trades: Sequence[Any],
    *,
    confidence: float = 0.6,
) -> TunerProposal | None:
    """Run the registered heuristic for `spec.name` against `trades`.

    Returns a TunerProposal IF a within-band adjustment is warranted,
    else None. Always emits within Tier-2 bounds — outside-band
    adjustments are silently dropped (caller can route them to Tier 4
    via a separate path; not implemented in v1).
    """
    fn = _HEURISTICS.get(spec.name)
    if fn is None:
        return None
    proposed, reason = fn(spec, trades)
    if proposed is None or reason is None:
        return None
    if not in_tier2_band(spec, proposed):
        # Defensive: the heuristic already clamps, but in case a future
        # heuristic forgets, drop the proposal rather than write
        # outside the band.
        log.warning(
            "param_tuner.dropped_oob_proposal",
            strategy=spec.strategy_id,
            param=spec.name,
            proposed=proposed,
            band=(),  # populated at call site if useful
        )
        return None
    return TunerProposal(
        strategy_id=spec.strategy_id,
        name=spec.name,
        from_value=spec.default,
        to_value=proposed,
        reason=reason,
        confidence=confidence,
        n_trades_observed=len(_closed_pnls(trades)),
    )


# ─────────────────────────── apply ───────────────────────────


def _cooldown_key(strategy_id: str, name: str) -> str:
    return f"param_tuner_last_apply_{strategy_id}_{name}"


def _tuned_key(strategy_id: str) -> str:
    return f"strategy_{strategy_id}_tuned_params"


async def _is_in_cooldown(repo, strategy_id: str, name: str) -> bool:
    """True if `_COOLDOWN_HOURS` haven't elapsed since the last apply
    for this (strategy, param) pair."""
    if repo is None:
        return False
    try:
        v = await repo.get(_cooldown_key(strategy_id, name))
    except Exception:
        return False
    if not isinstance(v, str):
        return False
    try:
        last = datetime.fromisoformat(v)
    except ValueError:
        return False
    if last.tzinfo is None:
        last = last.replace(tzinfo=UTC)
    return datetime.now(UTC) - last < timedelta(hours=_COOLDOWN_HOURS)


async def apply_proposal(
    proposal: TunerProposal,
    *,
    engine_state_repo,
    audit_logger=None,
    validator: BacktestValidator | None = None,
    freeze_windows_repo=None,
) -> bool:
    """Persist `proposal` to engine_state and audit it.

    Returns True if applied, False otherwise (e.g. bounds-violation
    safety assert raised, repo unavailable, Tier-5 validator
    rejected). Idempotent for repeated calls within the same session
    — the cooldown check is the consumer's responsibility before
    calling this.

    P.27.B — when `validator` is provided, every write goes through
    Tier 5 first. PASS / INSUFFICIENT_DATA / NEEDS_BAR_REPLAY allow
    the write; FAIL drops it + writes `BACKTEST_REJECTED_PROPOSAL`
    audit row. The double-check matters because a heuristic-derived
    proposal can be "in band" yet empirically worse than current.
    """
    spec = lookup_param(proposal.strategy_id, proposal.name)
    if spec is None:
        log.warning(
            "param_tuner.no_spec_for_proposal",
            strategy=proposal.strategy_id,
            name=proposal.name,
        )
        return False

    # P.28.C4 — freeze window gate. Skip when this (strategy, param)
    # is currently frozen by operator declaration. Audited so the
    # operator can see "your tune was blocked because of FOMC freeze".
    if freeze_windows_repo is not None:
        try:
            from app.db.repos.freeze_windows_repo import is_frozen as _is_frozen

            active = await freeze_windows_repo.list_active()
            blocked, reason = _is_frozen(
                active,
                strategy_id=proposal.strategy_id,
                param=proposal.name,
            )
            if blocked:
                if audit_logger is not None:
                    with contextlib.suppress(Exception):
                        await audit_logger.record(
                            action="PARAM_TUNE_BLOCKED_FROZEN",
                            user="param_tuner",
                            payload={
                                "strategy_id": proposal.strategy_id,
                                "param": proposal.name,
                                "freeze_reason": reason,
                                "from_value": proposal.from_value,
                                "to_value": proposal.to_value,
                            },
                        )
                return False
        except Exception as e:
            log.warning(
                "param_tuner.freeze_check_err",
                strategy=proposal.strategy_id,
                param=proposal.name,
                err=str(e),
            )

    # Defence in depth — fail loudly if anyone ever passes an
    # out-of-band proposal here.
    try:
        assert_tier_can_write(TIER_2, spec=spec, proposed=proposal.to_value)
    except ValueError as e:
        log.error(
            "param_tuner.bounds_violation",
            strategy=proposal.strategy_id,
            name=proposal.name,
            err=str(e),
        )
        return False

    # P.27.B — Tier 5 gateway. Skipped only when the caller doesn't
    # pass a validator (e.g. legacy test fixtures without one).
    if validator is not None:
        try:
            verdict = await validator.validate(
                strategy_id=proposal.strategy_id,
                param=proposal.name,
                current_value=proposal.from_value,
                proposed_value=proposal.to_value,
            )
        except Exception as e:
            log.warning(
                "param_tuner.tier5_validate_err",
                strategy=proposal.strategy_id,
                param=proposal.name,
                err=str(e),
            )
            verdict = None

        if verdict is not None:
            if verdict.verdict == "FAIL":
                if audit_logger is not None:
                    with contextlib.suppress(Exception):
                        await audit_logger.record(
                            action="BACKTEST_REJECTED_PROPOSAL",
                            user="param_tuner",
                            payload={
                                "strategy_id": proposal.strategy_id,
                                "param": proposal.name,
                                "from_value": proposal.from_value,
                                "to_value": proposal.to_value,
                                "verdict": verdict.verdict,
                                "reasons": list(verdict.reasons),
                                "sharpe_current": verdict.sharpe_current,
                                "sharpe_proposed": verdict.sharpe_proposed,
                            },
                        )
                log.info(
                    "param_tuner.tier5_rejected",
                    strategy=proposal.strategy_id,
                    param=proposal.name,
                    reasons=list(verdict.reasons),
                )
                return False
            if verdict.verdict == VERDICT_PASS and audit_logger is not None:
                with contextlib.suppress(Exception):
                    await audit_logger.record(
                        action="BACKTEST_VALIDATED_PROPOSAL",
                        user="param_tuner",
                        payload={
                            "strategy_id": proposal.strategy_id,
                            "param": proposal.name,
                            "from_value": proposal.from_value,
                            "to_value": proposal.to_value,
                            "sharpe_current": verdict.sharpe_current,
                            "sharpe_proposed": verdict.sharpe_proposed,
                            "max_dd_current_pct": verdict.max_dd_current_pct,
                            "max_dd_proposed_pct": verdict.max_dd_proposed_pct,
                        },
                    )
            # INSUFFICIENT_DATA / NEEDS_BAR_REPLAY / NO_CACHE all fall
            # through — we apply but the audit reasons captures the
            # advisory. (Operator + walk-forward CV catches over time.)

    if engine_state_repo is None:
        return False

    # Read current overrides, update, write back. Preserve prior
    # value as `<name>_prior` so the operator can one-click revert
    # via a future "revert to prior" button.
    try:
        existing = await engine_state_repo.get(_tuned_key(proposal.strategy_id))
    except Exception:
        existing = None
    overrides: dict[str, Any] = (
        dict(existing) if isinstance(existing, dict) else {}
    )
    overrides[f"{proposal.name}_prior"] = overrides.get(
        proposal.name, proposal.from_value
    )
    overrides[proposal.name] = proposal.to_value
    try:
        await engine_state_repo.set(
            _tuned_key(proposal.strategy_id), overrides
        )
        await engine_state_repo.set(
            _cooldown_key(proposal.strategy_id, proposal.name),
            datetime.now(UTC).isoformat(),
        )
    except Exception as e:
        log.error("param_tuner.persist_err", err=str(e))
        return False

    if audit_logger is not None:
        try:
            await audit_logger.record(
                action="PARAM_TUNED_TIER2",
                user="param_tuner",
                payload={
                    "strategy_id": proposal.strategy_id,
                    "param": proposal.name,
                    "from_value": proposal.from_value,
                    "to_value": proposal.to_value,
                    "reason": proposal.reason,
                    "confidence": proposal.confidence,
                    "n_trades_observed": proposal.n_trades_observed,
                },
            )
        except Exception as e:
            log.warning("param_tuner.audit_err", err=str(e))

    log.info(
        "param_tuner.applied",
        strategy=proposal.strategy_id,
        param=proposal.name,
        from_value=proposal.from_value,
        to_value=proposal.to_value,
        reason=proposal.reason,
    )
    return True


# ─────────────────────────── orchestrator ───────────────────────────


class ParamTuner:
    """Stateful coordinator that pulls trades + drives evaluators.

    Lifespan instantiates one and awaits `run_once()` periodically
    (~daily). Tests can drive `run_once()` with a mock TradesRepo +
    EngineStateRepo + AuditLogger.
    """

    def __init__(
        self,
        *,
        trades_repo,
        engine_state_repo,
        audit_logger=None,
        validator: BacktestValidator | None = None,
        freeze_windows_repo=None,
        lookback_hours: int = 24 * 14,  # 14 days
        mode: str = "LIVE",
    ):
        self.trades_repo = trades_repo
        self.engine_state_repo = engine_state_repo
        self.audit_logger = audit_logger
        # P.27.B — Tier 5 gateway. When wired, every proposal apply
        # goes through it. Heuristic-derived proposals + gradient
        # proposals both gate.
        self.validator = validator
        # P.28.C4 — freeze windows gate. When wired, tunes against a
        # currently-frozen (strategy, param) skip with audit.
        self.freeze_windows_repo = freeze_windows_repo
        self.lookback_hours = lookback_hours
        # P.55 — outside LIVE, params in RELAXED_PARAMS run with the
        # DEMO/PAPER relaxed constructor values; a Tier-2 write would
        # land in engine_state and silently overwrite them with a
        # LIVE-band value mid-session. Such params are skipped.
        self.mode = (mode or "LIVE").upper()

    async def run_once(self) -> TunerSummary:
        proposals: list[TunerProposal] = []
        skipped: list[str] = []
        seen_strategies: set[str] = set()
        # One trade pull serves all params.
        try:
            recent = await self.trades_repo.list_recent(limit=2000)
        except Exception as e:
            log.warning("param_tuner.list_recent_err", err=str(e))
            return TunerSummary(proposals=[], skipped=["list_recent_failed"], n_strategies=0)

        # Filter to lookback window.
        cutoff = datetime.now(UTC) - timedelta(hours=self.lookback_hours)
        windowed: list[Any] = []
        for t in recent:
            et = getattr(t, "entry_time", None)
            if et is None:
                continue
            if et.tzinfo is None:
                et = et.replace(tzinfo=UTC)
            if et >= cutoff:
                windowed.append(t)

        from app.modules.strategies.learning_bounds import RELAXED_PARAMS

        for spec in TUNABLE_PARAMS:
            seen_strategies.add(spec.strategy_id)
            # P.55 — relaxed params are not auto-tuned outside LIVE.
            if (
                self.mode != "LIVE"
                and (spec.strategy_id, spec.name) in RELAXED_PARAMS
            ):
                skipped.append(
                    f"{spec.strategy_id}.{spec.name}:"
                    f"relaxed_in_{self.mode.lower()}"
                )
                continue
            # Cooldown gate.
            if await _is_in_cooldown(
                self.engine_state_repo, spec.strategy_id, spec.name
            ):
                skipped.append(f"{spec.strategy_id}.{spec.name}:cooldown")
                continue
            # Filter trades to this strategy.
            strat_trades = [
                t for t in windowed
                if any(
                    isinstance(tag, str)
                    and tag == f"strat:{spec.strategy_id}"
                    for tag in (getattr(t, "signal_tags", None) or [])
                )
            ]
            # P.27.B — gradient method first (when validator wired);
            # falls back to legacy heuristics. Either path produces a
            # proposal that the apply call routes through Tier 5 again
            # before write (defence in depth).
            proposal: TunerProposal | None = None
            if self.validator is not None:
                try:
                    proposal = await propose_via_gradient(
                        spec, validator=self.validator
                    )
                except Exception as e:
                    log.warning(
                        "param_tuner.gradient_err",
                        strategy=spec.strategy_id,
                        param=spec.name,
                        err=str(e),
                    )
            if proposal is None:
                proposal = evaluate_strategy(spec, strat_trades)
            if proposal is None:
                skipped.append(f"{spec.strategy_id}.{spec.name}:no_proposal")
                continue
            applied = await apply_proposal(
                proposal,
                engine_state_repo=self.engine_state_repo,
                audit_logger=self.audit_logger,
                validator=self.validator,
                freeze_windows_repo=self.freeze_windows_repo,
            )
            if applied:
                proposals.append(proposal)
            else:
                skipped.append(
                    f"{spec.strategy_id}.{spec.name}:apply_or_tier5_failed"
                )

        return TunerSummary(
            proposals=proposals,
            skipped=skipped,
            n_strategies=len(seen_strategies),
        )
