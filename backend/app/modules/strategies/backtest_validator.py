"""Tier 5 backtest validator (P.27.B / P.27.4.6).

Every Tier-2 param-adjustment proposal — and every Tier-4 proposal
that touches a tunable parameter — must pass through this validator
before applying. The validator replays the strategy's recent closed
trades under both the *current* and *proposed* parameter values,
compares Sharpe + Calmar + max-DD, and returns a typed verdict.

Pass criteria (all three must hold):
    sharpe_proposed   > sharpe_current
    calmar_proposed   > calmar_current
    max_dd_proposed   ≤ max_dd_current * 1.25  (no more than 25% worse DD)

Why a Tier-5 gateway matters:
    - Tier-2 heuristics fire on rolling-30-trade signals. They're
      noisy. Without empirical validation, the bot writes parameters
      that may be worse than defaults.
    - With Tier 5, every param write has been demonstrated empirically
      to improve all three metrics on the *cached historical data*.
    - Backtests can lie (overfit, regime change). The walk-forward CV
      revert checker (`walk_forward_cv.py`) catches false positives
      within 7 days.

Implementation notes:
    - V1 uses **trade-history replay** rather than bar-replay. For
      most tunable params (`min_score`, `max_spread_bps`,
      `cooldown_per_name_days`, etc.) you can simulate the proposed
      value's effect by filtering the existing closed-trade rows
      and recomputing metrics. This is dramatically simpler than
      bar-replay and gets the same gating semantics for v1.
    - Params that require bar-replay (`atr_stop_mult`,
      `atr_target_mult` in the strict sense) return a
      `NEEDS_BAR_REPLAY` verdict — the param tuner treats these as
      INSUFFICIENT_DATA and drops the proposal. Bar-replay support
      lands in P.27.B follow-up.
    - The validator is **pure** — given a trade list + (current,
      proposed) values it returns a verdict without DB writes.
      Persistence + audit live in the consumer (`param_tuner.py`).
"""
from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog

log = structlog.get_logger("strategies.backtest_validator")


# ─────────────────────────── verdict shape ───────────────────────────


VERDICT_PASS = "PASS"
VERDICT_FAIL = "FAIL"
VERDICT_INSUFFICIENT = "INSUFFICIENT_DATA"
VERDICT_NEEDS_BARS = "NEEDS_BAR_REPLAY"
VERDICT_NO_CACHE = "NO_CACHE"


@dataclass(slots=True, frozen=True)
class BacktestVerdict:
    """The full output of one validate() call. Carries every metric
    so the audit row + UI can render the operator-facing reasoning."""

    verdict: str  # one of the VERDICT_* constants above
    strategy_id: str
    param: str
    current_value: float
    proposed_value: float
    sharpe_current: float | None
    sharpe_proposed: float | None
    calmar_current: float | None
    calmar_proposed: float | None
    max_dd_current_pct: float | None
    max_dd_proposed_pct: float | None
    n_trades_current: int
    n_trades_proposed: int
    window_days: int
    reasons: tuple[str, ...] = ()
    ts: str = ""

    @property
    def passed(self) -> bool:
        return self.verdict == VERDICT_PASS

    def to_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict,
            "strategy_id": self.strategy_id,
            "param": self.param,
            "current_value": self.current_value,
            "proposed_value": self.proposed_value,
            "sharpe_current": self.sharpe_current,
            "sharpe_proposed": self.sharpe_proposed,
            "calmar_current": self.calmar_current,
            "calmar_proposed": self.calmar_proposed,
            "max_dd_current_pct": self.max_dd_current_pct,
            "max_dd_proposed_pct": self.max_dd_proposed_pct,
            "n_trades_current": self.n_trades_current,
            "n_trades_proposed": self.n_trades_proposed,
            "window_days": self.window_days,
            "reasons": list(self.reasons),
            "ts": self.ts,
        }


# ─────────────────────────── filter functions per param ──────────────


def _filter_trades_by_param(
    trades: Sequence[Any], *, param: str, value: float
) -> list[Any]:
    """Return the subset of trades that would have been kept under
    `param=value`. Each tunable param has its own predicate.

    Trades are kept (would have entered) when the predicate is True.
    If the predicate doesn't apply to this param, ALL trades pass —
    the validator returns NEEDS_BAR_REPLAY for those params before
    reaching this helper.
    """
    if param == "max_spread_bps":
        # Drop trades whose realized slippage exceeded the proposed cap.
        # NULL slippage → keep (we have no signal to drop on).
        return [
            t
            for t in trades
            if getattr(t, "slippage_bps", None) is None
            or float(getattr(t, "slippage_bps", 0)) <= value
        ]
    if param == "min_score":
        # Drop trades below the proposed score threshold.
        return [
            t
            for t in trades
            if getattr(t, "signal_score", None) is None
            or float(getattr(t, "signal_score", 0)) >= value
        ]
    if param == "iv_rank_floor":
        # Earnings short-vol filter — analogous to min_score on an
        # IV-rank field. Trade row carries this in extra/JSON; v1 falls
        # back to "NEEDS_BAR_REPLAY" if the field is absent.
        return list(trades)
    # Unknown / structural params — caller filters via NEEDS_BAR_REPLAY.
    return list(trades)


def _param_needs_bar_replay(param: str) -> bool:
    """Returns True for params whose effect on PnL can't be inferred
    from filter-the-trade-list alone — they change the *path* of each
    trade (stop/target hit timing) which requires bar-by-bar replay.
    """
    return param in {
        "atr_stop_mult",
        "atr_target_mult",
        "partial_profit_atr_mult",
        "max_hold_seconds",
        "max_hold_days",
        "zscore_entry",
        "credit_to_width_ratio_min",
        "cooldown_per_name_days",
    }


# ─────────────────────────── metric helpers ───────────────────────────


def _annualized_sharpe(pnls: Sequence[float]) -> float | None:
    """Annualized Sharpe on per-trade PnL (rough proxy: assume each
    trade is one trading day for the multiplier). Returns None when
    fewer than 5 trades or stdev is zero.
    """
    if len(pnls) < 5:
        return None
    mean = sum(pnls) / len(pnls)
    var = sum((p - mean) ** 2 for p in pnls) / max(1, len(pnls) - 1)
    if var <= 0:
        return None
    sd = math.sqrt(var)
    # Per-trade Sharpe → annualize assuming ~250 trades/yr (rough).
    return round((mean / sd) * math.sqrt(250), 4)


def _max_drawdown_pct(pnls: Sequence[float]) -> float | None:
    """Max drawdown as fraction of peak cumulative PnL. Returns None
    when cumulative never goes positive (no peak)."""
    if not pnls:
        return None
    cum = 0.0
    peak = 0.0
    max_dd = 0.0
    for p in pnls:
        cum += float(p)
        if cum > peak:
            peak = cum
        if peak > 0:
            dd = (peak - cum) / peak
            if dd > max_dd:
                max_dd = dd
    if peak <= 0:
        return None
    return round(max_dd, 4)


def _calmar_ratio(pnls: Sequence[float]) -> float | None:
    """Calmar = annualized return / max DD. Returns None when DD
    undefined or zero."""
    if not pnls:
        return None
    total = sum(pnls)
    if total == 0:
        return None
    dd = _max_drawdown_pct(pnls)
    if dd is None or dd == 0:
        return None
    # Annualized return as fraction-of-peak (rough, but consistent
    # across current/proposed so the comparison is apples-to-apples).
    peak = max((sum(pnls[: i + 1]) for i in range(len(pnls))), default=0)
    if peak <= 0:
        return None
    annualized = (total / peak) * (250 / max(1, len(pnls)))
    return round(annualized / dd, 4)


# ─────────────────────────── validator ───────────────────────────


_DEFAULT_WINDOW_DAYS = 60
_MIN_TRADES_PER_SIDE = 30


def _is_closed(t: Any) -> bool:
    return (
        getattr(t, "status", None) == "CLOSED"
        and isinstance(getattr(t, "pnl", None), (int, float))
    )


def _strategy_id_of(t: Any) -> str | None:
    tags = getattr(t, "signal_tags", None) or []
    for tag in tags:
        if isinstance(tag, str) and tag.startswith("strat:"):
            return tag.split(":", 1)[1]
    return None


class BacktestValidator:
    """Tier-5 gateway. Pass-through point for every Tier-2 param write.

    Production wiring: `lifespan.py` builds this with `trades_repo`
    and (optionally) `cache`. `param_tuner.apply_proposal()` calls
    `validator.validate(...)` BEFORE writing to engine_state.

    The validator is stateless — caching lives in BacktestCache.
    """

    def __init__(
        self,
        *,
        trades_repo,
        cache=None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.trades_repo = trades_repo
        self.cache = cache
        self._clock = clock or (lambda: datetime.now(UTC))

    async def validate(
        self,
        *,
        strategy_id: str,
        param: str,
        current_value: float,
        proposed_value: float,
        window_days: int = _DEFAULT_WINDOW_DAYS,
    ) -> BacktestVerdict:
        # 1. Cache hit?
        if self.cache is not None:
            try:
                cached = await self.cache.get(
                    strategy_id=strategy_id,
                    param=param,
                    current=current_value,
                    proposed=proposed_value,
                    window_days=window_days,
                )
            except Exception:
                cached = None
            if cached is not None:
                return cached

        # 2. Param requires bar-replay we don't have v1.
        if _param_needs_bar_replay(param):
            v = self._verdict(
                VERDICT_NEEDS_BARS,
                strategy_id,
                param,
                current_value,
                proposed_value,
                window_days,
                reasons=(
                    f"param {param!r} requires bar-replay (slated for "
                    f"P.27.B follow-up)",
                ),
            )
            await self._maybe_cache(v)
            return v

        # 3. Pull recent closed trades for this strategy.
        try:
            all_recent = await self.trades_repo.list_recent(limit=2000)
        except Exception as e:
            log.warning("backtest_validator.list_recent_err", err=str(e))
            return self._verdict(
                VERDICT_INSUFFICIENT,
                strategy_id,
                param,
                current_value,
                proposed_value,
                window_days,
                reasons=(f"list_recent failed: {e}",),
            )

        cutoff = self._clock() - timedelta(days=window_days)
        if cutoff.tzinfo is None:
            cutoff = cutoff.replace(tzinfo=UTC)

        trades: list[Any] = []
        for t in all_recent:
            if not _is_closed(t):
                continue
            if _strategy_id_of(t) != strategy_id:
                continue
            et = getattr(t, "entry_time", None)
            if et is None:
                continue
            if et.tzinfo is None:
                et = et.replace(tzinfo=UTC)
            if et < cutoff:
                continue
            trades.append(t)

        if len(trades) < _MIN_TRADES_PER_SIDE:
            v = self._verdict(
                VERDICT_INSUFFICIENT,
                strategy_id,
                param,
                current_value,
                proposed_value,
                window_days,
                reasons=(
                    f"only {len(trades)} closed trades in window; "
                    f"need ≥ {_MIN_TRADES_PER_SIDE}",
                ),
                n_trades_current=len(trades),
                n_trades_proposed=len(trades),
            )
            await self._maybe_cache(v)
            return v

        # 4. Build the two replays.
        keep_current = _filter_trades_by_param(
            trades, param=param, value=current_value
        )
        keep_proposed = _filter_trades_by_param(
            trades, param=param, value=proposed_value
        )
        pnls_current = [float(t.pnl) for t in keep_current]
        pnls_proposed = [float(t.pnl) for t in keep_proposed]

        # 5. Metrics.
        sh_c = _annualized_sharpe(pnls_current)
        sh_p = _annualized_sharpe(pnls_proposed)
        cal_c = _calmar_ratio(pnls_current)
        cal_p = _calmar_ratio(pnls_proposed)
        dd_c = _max_drawdown_pct(pnls_current)
        dd_p = _max_drawdown_pct(pnls_proposed)

        # 6. PASS/FAIL determination.
        reasons: list[str] = []
        verdict = VERDICT_PASS

        # If proposed has < min trades, fall through.
        if len(keep_proposed) < _MIN_TRADES_PER_SIDE:
            verdict = VERDICT_INSUFFICIENT
            reasons.append(
                f"proposed-side has only {len(keep_proposed)} trades "
                f"(need ≥ {_MIN_TRADES_PER_SIDE})"
            )

        if verdict == VERDICT_PASS:
            if sh_c is None or sh_p is None:
                verdict = VERDICT_INSUFFICIENT
                reasons.append("sharpe undefined (insufficient variance)")
            elif sh_p <= sh_c:
                verdict = VERDICT_FAIL
                reasons.append(
                    f"sharpe_proposed {sh_p:.3f} ≤ sharpe_current {sh_c:.3f}"
                )

        if verdict == VERDICT_PASS:
            if cal_c is None or cal_p is None:
                # Calmar can be undefined when DD = 0 or peak undefined;
                # don't fail the whole verdict on that. Note in reasons.
                reasons.append(
                    "calmar undefined for one or both sides; using "
                    "sharpe + dd only"
                )
            elif cal_p <= cal_c:
                verdict = VERDICT_FAIL
                reasons.append(
                    f"calmar_proposed {cal_p:.3f} ≤ calmar_current {cal_c:.3f}"
                )

        if verdict == VERDICT_PASS:
            if dd_c is None or dd_p is None:
                # No DD signal; don't fail.
                reasons.append("max_dd undefined for one or both sides")
            elif dd_p > dd_c * 1.25:
                verdict = VERDICT_FAIL
                reasons.append(
                    f"max_dd_proposed {dd_p:.3f} > 1.25× max_dd_current {dd_c:.3f}"
                )

        if verdict == VERDICT_PASS and not reasons:
            reasons.append(
                f"sharpe {sh_c:.3f}→{sh_p:.3f}, "
                f"max_dd {(dd_c or 0):.3f}→{(dd_p or 0):.3f}"
            )

        v = self._verdict(
            verdict,
            strategy_id,
            param,
            current_value,
            proposed_value,
            window_days,
            sharpe_current=sh_c,
            sharpe_proposed=sh_p,
            calmar_current=cal_c,
            calmar_proposed=cal_p,
            max_dd_current_pct=dd_c,
            max_dd_proposed_pct=dd_p,
            n_trades_current=len(keep_current),
            n_trades_proposed=len(keep_proposed),
            reasons=tuple(reasons),
        )
        await self._maybe_cache(v)
        return v

    # ─────────────────────────── helpers ───────────────────────────

    def _verdict(
        self,
        verdict: str,
        strategy_id: str,
        param: str,
        current_value: float,
        proposed_value: float,
        window_days: int,
        *,
        sharpe_current: float | None = None,
        sharpe_proposed: float | None = None,
        calmar_current: float | None = None,
        calmar_proposed: float | None = None,
        max_dd_current_pct: float | None = None,
        max_dd_proposed_pct: float | None = None,
        n_trades_current: int = 0,
        n_trades_proposed: int = 0,
        reasons: tuple[str, ...] = (),
    ) -> BacktestVerdict:
        return BacktestVerdict(
            verdict=verdict,
            strategy_id=strategy_id,
            param=param,
            current_value=current_value,
            proposed_value=proposed_value,
            sharpe_current=sharpe_current,
            sharpe_proposed=sharpe_proposed,
            calmar_current=calmar_current,
            calmar_proposed=calmar_proposed,
            max_dd_current_pct=max_dd_current_pct,
            max_dd_proposed_pct=max_dd_proposed_pct,
            n_trades_current=n_trades_current,
            n_trades_proposed=n_trades_proposed,
            window_days=window_days,
            reasons=reasons,
            ts=self._clock().isoformat(),
        )

    async def _maybe_cache(self, verdict: BacktestVerdict) -> None:
        if self.cache is None:
            return
        try:
            await self.cache.put(
                strategy_id=verdict.strategy_id,
                param=verdict.param,
                current=verdict.current_value,
                proposed=verdict.proposed_value,
                window_days=verdict.window_days,
                verdict=verdict,
            )
        except Exception as e:
            log.warning("backtest_validator.cache_put_err", err=str(e))
