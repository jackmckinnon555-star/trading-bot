"""StrategyOrchestrator — runs N Strategy plugins concurrently, fans broker
fills to the right strategy, and routes proposals through the risk harness.

Per pivot plan §P.B.2:
  - Per-strategy lock prevents same-strategy concurrent ticks.
  - Per-strategy task supervision: if one strategy crashes, others survive.
  - Per-strategy track record + IC tracker.
  - Conflict resolution: if two strategies emit on the same (symbol, side),
    the higher-confidence proposal wins; the loser gets an audit-log skip.

The orchestrator REPLACES the single-strategy `BotEngine` as the primary
event loop. `BotEngine` survives as `MomentumStrategy`'s internals.
"""
from __future__ import annotations

import asyncio
import contextlib
import inspect
import time
from collections import Counter, deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from datetime import time as dtime
from typing import Any
from zoneinfo import ZoneInfo

import structlog

from app.modules.strategies.base import (
    PlatformCtx,
    Strategy,
    TradeProposal,
)

log = structlog.get_logger("orchestrator")


def _serialize_proposal(p: TradeProposal) -> dict[str, Any]:
    """Compact dict form for storage in pending_review.proposal_json."""
    bracket = p.bracket
    return {
        "strategy_id": p.strategy_id,
        "tenant_id": p.tenant_id,
        "symbol": p.symbol,
        "side": p.side,
        "size_hint": {
            "fraction_equity": p.size_hint.fraction_equity,
            "target_dollars": p.size_hint.target_dollars,
            "fixed_qty": p.size_hint.fixed_qty,
        },
        "bracket": {
            "entry_price": bracket.entry_price,
            "stop_price": bracket.stop_price,
            "target_price": bracket.target_price,
            "atr_stop_mult": bracket.atr_stop_mult,
            "atr_target_mult": bracket.atr_target_mult,
            "max_hold_seconds": bracket.max_hold_seconds,
            "stop_limit_offset_bps": bracket.stop_limit_offset_bps,
        },
        "rationale": p.rationale,
        "confidence": p.confidence,
        "proposed_at": p.proposed_at.isoformat() if p.proposed_at else None,
        "extra": dict(p.extra or {}),
    }


def _deserialize_proposal(d: dict[str, Any], *, review_id: int) -> TradeProposal:
    """Reconstruct a TradeProposal from `pending_review.proposal_json`.

    Stamps `extra._hitl_review_id` so the orchestrator's HITL gate doesn't
    re-park a re-dispatched proposal (infinite loop avoidance).
    """
    from app.modules.strategies.base import (
        BracketSpec,
        SizeHint,
    )
    from app.modules.strategies.base import (
        TradeProposal as _TP,
    )

    sh_d = d.get("size_hint") or {}
    if sh_d.get("fixed_qty") is not None:
        size = SizeHint.fixed(int(sh_d["fixed_qty"]))
    elif sh_d.get("target_dollars") is not None:
        size = SizeHint.by_dollars(float(sh_d["target_dollars"]))
    else:
        size = SizeHint.by_equity_pct(float(sh_d.get("fraction_equity") or 0.005))

    bk = d.get("bracket") or {}
    bracket = BracketSpec(
        entry_price=float(bk.get("entry_price") or 0.0),
        stop_price=bk.get("stop_price"),
        target_price=bk.get("target_price"),
        atr_stop_mult=bk.get("atr_stop_mult"),
        atr_target_mult=bk.get("atr_target_mult"),
        max_hold_seconds=int(bk.get("max_hold_seconds") or 3600),
        stop_limit_offset_bps=float(bk.get("stop_limit_offset_bps") or 50.0),
    )

    proposed_at = d.get("proposed_at")
    if isinstance(proposed_at, str):
        try:
            proposed_at_dt = datetime.fromisoformat(proposed_at)
        except Exception:
            proposed_at_dt = datetime.now(UTC)
    else:
        proposed_at_dt = datetime.now(UTC)

    extra = dict(d.get("extra") or {})
    extra["_hitl_review_id"] = review_id

    return _TP(
        strategy_id=str(d.get("strategy_id") or "UNKNOWN"),
        tenant_id=str(d.get("tenant_id") or "default"),
        symbol=str(d["symbol"]),
        side=str(d["side"]),  # type: ignore[arg-type]
        size_hint=size,
        bracket=bracket,
        rationale=str(d.get("rationale") or ""),
        confidence=float(d.get("confidence") or 0.5),
        proposed_at=proposed_at_dt,
        extra=extra,
    )
ET = ZoneInfo("America/New_York")
RTH_OPEN = dtime(9, 30)
RTH_CLOSE = dtime(16, 0)
DEFAULT_TICK_SECONDS = 5.0
# P.99 INC-2 — how long a PENDING_FILL row's max-hold close may stay refused
# (the broker has not confirmed the entry cancel) before it raises
# TRADE_CLOSE_FAILED. The reconciler books a fill within ~30 s, so a refusal
# this long means the order needs a human look.
PENDING_ENTRY_CANCEL_ALARM_S = 30 * 60.0
# P.91 — a LIVE account read failing continuously for this long is
# audited CRITICAL (LIVE_BROKER_READ_STALLED); recovery is audited too.
LIVE_BROKER_STALL_S = 10 * 60


# P.91 review C6 — STRUCTURAL disable reasons. A strategy disabled for one of
# these cannot be turned back on by the generic enable paths (the operator's
# `/enable`, the boot override replay, a self-refine STRATEGY_ENABLE) because
# the reason is a platform fact, not a judgment: no options routing exists
# anywhere, and LIVE is long-only while `allow_shorts` is False. Only the
# registry (which re-evaluates the fact) or an explicit `force=True` may
# clear them. The registry imports these so the strings can't drift.
OPTIONS_ROUTING_UNAVAILABLE = "options_routing_unavailable"
REQUIRES_SHORTING_LIVE_LONG_ONLY = "requires_shorting: LIVE is long-only"
# P.98 E — a `baseline_only` strategy (ORB_SIP, the validation-book-only
# "Stocks in Play" probe) is registered in the primary orchestrator so it is
# visible in the roster with an honest reason, but never ENABLED there: the
# $10k validation book is deliberately its ONLY evidence path. That is an
# operator decision about evidence, so the generic enable paths must refuse
# it exactly like the platform facts above; lifting it is a deliberate act
# (the registry re-evaluating the flag, or an explicit force).
BASELINE_ONLY_PROBE = "BASELINE_ONLY_PROBE"
STRUCTURAL_DISABLE_REASONS: frozenset[str] = frozenset(
    {
        OPTIONS_ROUTING_UNAVAILABLE,
        REQUIRES_SHORTING_LIVE_LONG_ONLY,
        BASELINE_ONLY_PROBE,
    }
)


def is_structural_disable_reason(reason: str | None) -> bool:
    """True when `reason` (as recorded on `StrategySlot.disabled_reason`) is
    one of the STRUCTURAL reasons the generic enable paths must refuse."""
    if not reason:
        return False
    return str(reason) in STRUCTURAL_DISABLE_REASONS


@dataclass(slots=True)
class StrategySlot:
    """Per-strategy bookkeeping inside the orchestrator."""
    strategy: Strategy
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    task: asyncio.Task | None = None
    open_trade_ids: set[int] = field(default_factory=set)
    last_emit_at: datetime | None = None
    last_error: str | None = None
    error_count: int = 0
    enabled: bool = True
    # P.91 review C6 — WHY the slot is disabled (last `disable(reason=)`);
    # None once enabled. Structural reasons make the disable sticky.
    disabled_reason: str | None = None


# P.98 — sizing-chain flags (every one a rollback lever; defaults = the
# operator's Sep 9 2026 decisions). `build_orchestrator` passes the Settings
# values; direct constructions (tests, legacy callers) get these defaults.
_DEFAULT_SIZING_FLAGS: dict[str, bool] = {
    "notional_caps_enabled": True,          # A1
    "honor_strategy_risk_pct": True,        # A2
    "kelly_cap_enabled": True,              # D
    "honor_registered_holds_multi_day": True,  # C
}


def _skip_bucket(reason: str) -> str:
    """P.98 A4 — collapse a skip reason to its counter bucket.

    `conviction_gate: observing…` → `conviction_gate`;
    `executor_blocked:paper_ceiling:position_value:…` →
    `executor_blocked:paper_ceiling`; `executor_exception:KeyError` →
    `executor_exception`.
    """
    parts = str(reason or "unknown").split(":")
    head = parts[0].strip() or "unknown"
    if head == "executor_blocked" and len(parts) > 1 and parts[1].strip():
        return f"{head}:{parts[1].strip()}"
    return head


def _learner_regime_key(owner: object, regime: object) -> str:
    """P.98 review2 [K3] — the regime bucket the adaptive learner keys on.

    The ENFORCED regime only. While `regime_enforce_gates` is False
    (measure-only, the operator's Sep 9 2026 choice) every sizing query and
    every learn-from-close update uses UNKNOWN, so observing a regime can
    never change order size — and query == accrue, so UNKNOWN keeps tracking
    global_mean. Attribution (trade row, cost snapshot, submit audit) keeps
    the observed label."""
    if not getattr(owner, "regime_enforce_gates", False):
        return "UNKNOWN"
    return str(regime or "UNKNOWN")


def _sleeve_risk_multiplier(strategy: object) -> float:
    """P.61 — position-size multiplier from a strategy's CURRENT sleeve relative
    to its BASE (class-default) sleeve.

    Returns 1.0 at the base sleeve (a no-op — proven strategies keep their tuned
    sizing), <1.0 once the DrawdownThrottle / SleeveAllocator / LifecycleManager
    cuts the instance sleeve below base, and 0.0 when a strategy is fully
    throttled. Clamped to [0,1] so a reallocation ABOVE base never up-sizes
    beyond a strategy's own per-trade risk. base<=0 (e.g. HELLO_WORLD) → 1.0.

    Reading the CLASS attribute for the base works because the throttle mutates
    the INSTANCE attribute (`slot.strategy.sleeve_pct = x`), which shadows but
    does not overwrite the class default.
    """
    try:
        cur = float(getattr(strategy, "sleeve_pct", 0.0) or 0.0)
        base = float(getattr(type(strategy), "sleeve_pct", 0.0) or 0.0)
    except (TypeError, ValueError):
        return 1.0
    if base <= 0.0:
        return 1.0
    return max(0.0, min(1.0, cur / base))


def _micro_throttle_multiplier(strategy: object) -> float:
    """P.63.D — per-strategy micro-throttle multiplier (default 1.0).

    A dedicated lever the PerStrategyThrottle sets below 1.0 to de-risk a single
    strategy in a rolling drawdown, independent of `sleeve_pct`. Clamped [0,1]
    so it can only ever shrink, never up-size.
    """
    try:
        m = float(getattr(strategy, "micro_throttle_mult", 1.0) or 1.0)
    except (TypeError, ValueError):
        return 1.0
    return max(0.0, min(1.0, m))


class StrategyOrchestrator:
    def __init__(
        self,
        *,
        tenant_id: str = "default",
        market_data,
        sizer,
        executor,
        kill_switch,
        broadcaster=None,
        audit_logger=None,
        anthropic=None,
        finnhub=None,
        edgar=None,
        event_router=None,
        db=None,
        regime_history=None,
        engine_state_repo=None,
        tick_seconds: float = DEFAULT_TICK_SECONDS,
        rth_only: bool = True,
        emit_watchdog=None,
        conviction_gate=None,
        equity_curve_repo=None,
        live_ceiling_config=None,
        sizing_flags: dict[str, bool] | None = None,
        regime_enforce_gates: bool = False,
    ):
        self.tenant_id = tenant_id
        self.md = market_data
        self.sizer = sizer
        self.executor = executor
        # P.98 — sizing-chain flags (A1 notional caps, A2 honor SizeHint,
        # D quarter-Kelly, C multi-day hold cap). See _DEFAULT_SIZING_FLAGS.
        self.sizing_flags: dict[str, bool] = {
            **_DEFAULT_SIZING_FLAGS,
            **{k: bool(v) for k, v in (sizing_flags or {}).items()},
        }
        # P.98 F — measure-only by default: the detector's reading lands on
        # `ctx.regime_observed` every tick; `ctx.regime` (what the registered
        # regime gates key off) is stamped only when this is True.
        self.regime_enforce_gates = bool(regime_enforce_gates)
        # P.91 — the operator-editable LIVE limits (`app.state.
        # live_ceiling_config`, shared by reference with the executor). The
        # orchestrator reads `allow_shorts` for the LIVE long-only SELL veto.
        # None → the veto still applies in LIVE (fail toward long-only).
        self.live_ceiling_config = live_ceiling_config
        # P.91 — the LiveRampAllocator (`app.state.live_ramp`), attached by
        # lifespan/soft_restart AFTER construction (mirrors adaptive_learner).
        # In LIVE, a strategy whose ramp has not started sizes to NOTHING;
        # a started ramp's week cap becomes the sizer's base per-trade risk.
        self.live_ramp = None
        # P.91 Batch 4 review R1 — a SAFETY disable must survive a restart.
        # `disable()` only mutates in-memory slot state, and LIVE
        # re-registers every strategy disabled at boot, so an automated
        # stand-down (Tier-3 lifecycle, LLM cost governor, emit-storm
        # watchdog, approved self-refine) left the operator's persisted
        # `strategy_enabled_overrides_live` entry saying `enabled: True`
        # -> the next boot/soft_restart replay re-armed real money.
        # lifespan/soft_restart attach a sink here in LIVE that persists
        # the stand-down; None (DEMO/PAPER/tests) = today's behaviour.
        self.on_disable: Any = None
        # P.91 — LIVE broker-read stall tracking (`_refresh_account_cache`):
        # monotonic ts of the first consecutive failure, and whether the
        # CRITICAL LIVE_BROKER_READ_STALLED audit has fired for this episode.
        self._acct_fail_since: float | None = None
        self._acct_stalled_audited = False
        self.kill = kill_switch
        self.broadcaster = broadcaster
        self.audit = audit_logger
        self.anthropic = anthropic
        self.finnhub = finnhub
        self.edgar = edgar
        self.event_router = event_router
        self.db = db
        self.regime_history = regime_history
        # P.28.A1.5 — strategies use this to refresh tuned params per tick.
        self.engine_state_repo = engine_state_repo
        self.tick_seconds = tick_seconds
        self.rth_only = rth_only
        # P.63.D — per-symbol realized p50 slippage (bps), refreshed by the
        # conviction loop. Used as cost CONTEXT when resolving same-symbol
        # proposal conflicts (a per-symbol cost can't fairly break a same-symbol
        # tie, so confidence stays the decider — this only annotates the audit).
        self._symbol_slippage_p50: dict[str, float] = {}
        # P.41.E E9 — per-strategy emit-rate watchdog. Optional; when not
        # provided, no rate-limiting (tests + legacy callers).
        self.emit_watchdog = emit_watchdog
        # P.61 — conviction gate (DEMO/PAPER overlay). When set, a strategy
        # places PRIMARY capital only once its realized record proves an edge;
        # unproven strategies emit + shadow-trade but risk $0. Optional → no
        # gating (tests + legacy callers + LIVE, which the PromotionGate covers).
        self.conviction_gate = conviction_gate
        # P.70.A — adaptive alpha-learning loop. When wired (lifespan attaches
        # the AdaptiveLearner), closed trades accumulate per-context realized
        # outcomes and a DORMANT-until-100-trades, clamped sizing multiplier is
        # folded into risk_mult. None → no learning (tests + legacy callers).
        self.adaptive_learner = None

        self.slots: dict[str, StrategySlot] = {}
        self.paused = False
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self._symbol_proposal_dedupe: dict[tuple[str, str], TradeProposal] = {}
        # P.60.A — symbols accepted (submitted) THIS tick but whose fills
        # haven't landed in open_positions yet. Two uses: (1) the
        # open-symbol guard rejects a second strategy stacking the same
        # symbol within a tick before the first fills; (2) the SmartSizer
        # correlation gate folds these into the book so a correlated
        # cluster (e.g. 3 mega-cap longs in one tick) can be killed
        # BEFORE the fills arrive — the gap that let the momentum
        # strategies triple-down on META. Cleared each tick alongside the
        # dedupe map.
        self._pending_open_symbols: set[str] = set()
        # P.98 A4 — per-reason proposal-skip counter since boot (see
        # `_skip_bucket`); surfaced as `proposal_skips_since_boot` on
        # /api/health/summary so `executor_returned_none` stops being an
        # unexplained bucket.
        self.skip_counts: Counter[str] = Counter()
        # P.98 A1 — Σ |qty × entry| accepted earlier THIS tick (reset with
        # `_pending_open_symbols`), so the sizer's exposure headroom sees
        # same-tick submits the tick-start book read cannot.
        self._pending_open_notional: float = 0.0
        # P.90 B10 — per-symbol entry-attempt clock (monotonic seconds) for
        # the entry-gate cooldown. In-memory: a restart resets the clock,
        # which only ever ALLOWS an entry sooner (never blocks one longer).
        self._entry_attempt_at: dict[str, float] = {}
        # P.90 C3 — cached broker market clock (holiday/early-close aware)
        # + its monotonic fetch time. None until the first successful fetch.
        self._market_clock: Any = None
        self._market_clock_ts: float = 0.0

        # P.14 F2 — rolling equity cache feeds SmartSizer's drawdown
        # haircut. Populated by `_refresh_account_cache` once per tick;
        # capped at 90 snapshots so memory is bounded.
        self._equity_history: deque[float] = deque(maxlen=90)
        self._cached_equity: float = 0.0
        # P.77.0 — last-known-equity fallback for the sizing cache. When the
        # broker account read fails AND the cache is still empty (0.0), fall
        # back to the most recent persisted `account_equity` snapshot (the
        # P.74 pattern the P/L header already uses) so a persistent broker
        # error can't pin ctx.equity at 0 and silently stall all sizing —
        # the exact failure that produced ONE trade in four days (July 2026:
        # Alpaca made `daytrading_buying_power` null → every get_account()
        # raised → cache stayed at its 0.0 boot value forever). The wiring
        # layer (build_orchestrator) passes this repo ONLY in DEMO/PAPER;
        # LIVE keeps strict fail-safe behavior (repo stays None there).
        self.equity_curve_repo = equity_curve_repo
        self._equity_fallback_logged = False

        # P.60.G — tick-latency observability. The P.60.G optimization audit
        # found every speculative perf change was already-done, speculative,
        # or compliance-protected (the audit fsync must NOT go async per
        # P.43.1). The honest deliverable is MEASUREMENT: record per-tick
        # wall time + a per-component breakdown into a bounded ring and emit a
        # P50/P99/max rollup once per window so "is the tick path keeping up?"
        # is answered by data, not assumption. Pure observability — a timing
        # bug can never break a tick (the recorder is fully exception-guarded).
        self._tick_durations: deque[dict[str, float]] = deque(maxlen=600)
        self._tick_count: int = 0
        self._tick_rollup_every: int = 60  # ~5 min at the 5s tick cadence

    # ──────────────────────────── Registration ────────────────────────────

    def register(self, strategy: Strategy) -> list[str]:
        """Add a strategy. Skipped (with WARN) when its `requires`
        aren't met.

        P.55 — returns the list of MISSING capabilities (empty on
        success or duplicate) so callers can surface WHY a strategy
        isn't running instead of it silently vanishing (e.g. the BOT
        THINKING strip's "blocked — needs Anthropic key" line).
        Existing callers that ignore the return are unaffected."""
        if strategy.id in self.slots:
            log.warning("orch.dup_register", strategy=strategy.id)
            return []
        # Validate capability requirements at registration. We only need a
        # synchronous capability-check ctx here — open_positions / equity
        # would be DB queries that don't apply at boot time.
        ctx = self._build_capability_ctx()
        missing = [c for c in (strategy.requires or []) if not ctx.has(c)]
        if missing:
            log.warning(
                "orch.skipped_strategy_missing_caps",
                strategy=strategy.id,
                missing=missing,
            )
            return missing
        self.slots[strategy.id] = StrategySlot(strategy=strategy)
        log.info(
            "orch.registered",
            strategy=strategy.id,
            sleeve=strategy.sleeve_pct,
            timeframe=strategy.timeframe,
        )
        return []

    def list_strategies(self) -> list[dict[str, Any]]:
        return [
            {
                "id": s.strategy.id,
                "sleeve_pct": s.strategy.sleeve_pct,
                "timeframe": s.strategy.timeframe,
                "enabled": s.enabled,
                "open_trades": len(s.open_trade_ids),
                "last_emit_at": (
                    s.last_emit_at.isoformat() if s.last_emit_at else None
                ),
                "error_count": s.error_count,
                "last_error": s.last_error,
                "health": s.strategy.health(),
            }
            for s in self.slots.values()
        ]

    def disable(self, strategy_id: str, *, reason: str = "manual") -> bool:
        slot = self.slots.get(strategy_id)
        if slot is None:
            return False
        slot.enabled = False
        # P.91 review C6 — remember WHY. A structural reason (no options
        # routing / LIVE long-only) must survive later generic enables; a
        # non-structural one must never OVERWRITE a still-standing
        # structural one (e.g. the promotion gate disabling an already
        # options-blocked strategy would otherwise "downgrade" the reason
        # and make it enable-able).
        prev = slot.disabled_reason
        if is_structural_disable_reason(prev) and not is_structural_disable_reason(reason):
            log.info(
                "orch.disabled",
                strategy=strategy_id,
                reason=reason,
                structural_reason_kept=prev,
            )
            return True
        slot.disabled_reason = str(reason) if reason else "manual"
        log.info("orch.disabled", strategy=strategy_id, reason=reason)
        self._notify_disabled(strategy_id, slot.disabled_reason)
        return True

    def _notify_disabled(self, strategy_id: str, reason: str) -> None:
        """P.91 Batch 4 review R1 — tell the (optional) LIVE sink a slot was
        disabled so the stand-down can be PERSISTED. Never raises: a sink
        bug must not break the disable itself (containment comes first)."""
        sink = getattr(self, "on_disable", None)
        if sink is None:
            return
        try:
            sink(strategy_id, reason)
        except Exception as e:  # noqa: BLE001
            log.warning(
                "orch.on_disable_sink_err",
                strategy=strategy_id,
                reason=reason,
                err=str(e),
            )

    def enable(self, strategy_id: str, *, force: bool = False) -> bool:
        """Enable a registered strategy. P.91 review C6 — refuses (returns
        False, leaves the slot disabled) when the slot carries a STRUCTURAL
        disable reason unless `force=True`. `force` is for the registry
        (which has just re-evaluated the structural fact) — never for an
        operator/UI/replay path."""
        slot = self.slots.get(strategy_id)
        if slot is None:
            return False
        if is_structural_disable_reason(slot.disabled_reason) and not force:
            log.warning(
                "orch.enable_refused_structural",
                strategy=strategy_id,
                reason=slot.disabled_reason,
            )
            return False
        slot.enabled = True
        slot.error_count = 0
        slot.last_error = None
        slot.disabled_reason = None
        log.info("orch.enabled", strategy=strategy_id)
        return True

    def disabled_reason_for(self, strategy_id: str) -> str | None:
        """P.91 review C6 — the recorded reason a slot is disabled (None when
        unknown or enabled)."""
        slot = self.slots.get(strategy_id)
        if slot is None or slot.enabled:
            return None
        return slot.disabled_reason

    # ──────────────────────────── Lifecycle ────────────────────────────

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        if self.running:
            return
        self._stop.clear()

        # Warm up each strategy in isolation; failures are logged but don't
        # block other strategies from starting.
        for slot in self.slots.values():
            try:
                await slot.strategy.warmup(await self._build_ctx())
            except Exception as e:
                slot.last_error = f"warmup: {e}"
                slot.error_count += 1
                log.exception("orch.warmup_err", strategy=slot.strategy.id)

        self._task = asyncio.create_task(self._loop(), name="orchestrator.loop")
        # P.101 review 19 — when the loop started, so the wiring check can
        # tell a loop that hangs before its FIRST completed pass (boot or
        # post-soft_restart) from one that has not had time to finish it.
        self.loop_started_at = datetime.now(UTC)
        log.info("orch.started", strategies=list(self.slots.keys()))

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None
        await self._drain_inflight_ticks()
        log.info("orch.stopped")

    async def _drain_inflight_ticks(self, timeout_s: float = 10.0) -> None:
        """P.95 review (MED) — wait for in-flight strategy ticks to finish.

        A2 swapped `await asyncio.gather(...)` for `ensure_future` +
        `asyncio.wait`. Cancelling `self._task` used to propagate into the
        child coroutines; it no longer does, and nothing else touched
        `_inflight_ticks` — so `stop()` returned while a tick could still
        be inside `executor.submit`. Two real consequences:

          * shutdown: `lifespan` then stops the write queue and closes the
            DB, so a submit that already reached the broker fails its
            `trades.insert` — a real position with no book row, exactly
            the orphan A2 set out to avoid;
          * soft_restart: the surviving task holds the OLD LIVE executor,
            so a stalled submit could place a REAL order seconds after the
            operator switched the app to PAPER/DEMO.

        Deliberately does NOT cancel — that is the whole A2 argument
        (cancelling mid-submit orphans a broker order). It WAITS, bounded,
        and reports anything still running so a genuinely hung submit
        remains visible rather than silently racing teardown.
        """
        inflight = getattr(self, "_inflight_ticks", None) or {}
        pending = [t for t in inflight.values() if not t.done()]
        if not pending:
            return
        log.info("orch.draining_inflight_ticks", count=len(pending))
        try:
            _done, still = await asyncio.wait(pending, timeout=timeout_s)
        except Exception as e:  # noqa: BLE001 — teardown must never raise
            log.warning("orch.drain_err", err=str(e))
            return
        if still:
            log.warning(
                "orch.inflight_ticks_still_running",
                count=len(still),
                detail=(
                    "a strategy tick did not finish within the drain "
                    "window; it is left running rather than cancelled "
                    "(cancelling mid-submit can orphan a broker order)"
                ),
            )

    async def pause(self) -> None:
        self.paused = True

    async def resume(self) -> None:
        self.paused = False

    # ──────────────────────────── Tick loop ────────────────────────────

    async def _loop(self) -> None:
        last = 0.0
        # Hard floor of 10ms to prevent runaway when tick_seconds is misconfigured.
        # The PRODUCTION tick is 5s; tests use 50ms.
        sleep_floor = 0.01
        while not self._stop.is_set():
            try:
                await self._tick()
            except Exception:
                log.exception("orch.tick_err")
            now = asyncio.get_event_loop().time()
            sleep_for = max(sleep_floor, self.tick_seconds - (now - last))
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=sleep_for)
                break
            except TimeoutError:
                pass
            last = asyncio.get_event_loop().time()

    async def _tick(self) -> None:
        # P.90 A5 — EXIT MANAGEMENT runs BEFORE every idle gate. A breaker
        # PAUSE (−3%) or an engaged kill must block ENTRIES, never the
        # machinery that closes overdue positions — the old ordering meant
        # the bot's worst days were exactly the days time-based exits were
        # switched off, while the day-TIF legs still expired at the close.
        # (A partially-failed kill likewise leaves residuals that only the
        # sweep will retry.)
        # P.90 C3 — refresh the real market clock FIRST: both the exit
        # machinery's in-session gate and the entry RTH gate below consult
        # it this same tick.
        try:
            await self._refresh_market_clock()
        except Exception:
            log.warning("orch.market_clock_refresh_err", exc_info=True)
        try:
            await self._run_exit_management()
        except Exception:
            log.warning("orch.exit_mgmt_err", exc_info=True)
        # P.95 review (HIGH): the loop is ALIVE on every path below — it
        # ran, decided there was nothing to trade, and returned. Stamp
        # loop-liveness here or `engine_tick_fresh` reports a CRITICAL
        # "dead trading loop" every night, every weekend, and — worst —
        # ~2 minutes after the daily-loss breaker calls `pause()`, i.e.
        # during the one incident where the operator most needs an
        # accurate picture. (Exits genuinely DO keep running: P.90 A5 puts
        # `_run_exit_management()` above these gates, so the alert's claim
        # that exit management stopped was actively false.)
        if self.paused:
            self._think_engine_state("engine paused — no strategies evaluating")
            self._stamp_loop()
            return
        if self.kill is not None and getattr(self.kill, "killed", False):
            self._think_engine_state("kill switch engaged — trading halted")
            self._stamp_loop()
            return
        if self.rth_only and not self._is_rth():
            self._think_engine_state(
                "outside regular trading hours (9:30–16:00 ET) — sleeping"
            )
            self._stamp_loop()
            return
        self._think_engine_state(None)  # running: clear the idle note state

        # P.60.G — start the per-tick latency clock (real work only; the
        # idle early-returns above are not timed).
        _t0 = time.perf_counter()
        _marks: dict[str, float] = {}

        # Refresh equity cache once per tick so SmartSizer's drawdown
        # haircut sees real data (P.14 F2).
        await self._refresh_account_cache()
        _marks["account_ms"] = (time.perf_counter() - _t0) * 1000.0

        # P.62.E1 — reset ALL per-tick accumulators at the TRUE start of the
        # tick, BEFORE _dispatch_approved_reviews() (which can submit an APPROVED
        # HITL order and increment the executor's same-tick pending-open
        # count/value). Resetting AFTER dispatch wiped that order's pending
        # count, so a strategy proposal later in the same tick under-counted the
        # book and could breach the LIVE concurrent cap by 1.
        #   • _symbol_proposal_dedupe — intra-tick (symbol,side) conflict resolve
        #     (P.45.Z); must NOT persist across ticks or it permanently blocks
        #     later proposals at confidence ≤ the first one.
        #   • _pending_open_symbols — per-tick open guard (P.60.A); fills land in
        #     open_positions by the next tick's _build_ctx.
        #   • reset_tick_pending — zeroes the executor's same-tick LIVE
        #     pending-open count + value (guarded; DEMO/test executors may lack it).
        self._symbol_proposal_dedupe.clear()
        self._pending_open_symbols.clear()
        self._pending_open_notional = 0.0  # P.98 A1
        _rtp = getattr(self.executor, "reset_tick_pending", None)
        if callable(_rtp):
            _rtp()

        # T1.D — pick up any APPROVED HITL reviews and dispatch them
        # through the normal proposal path. Idempotent + cheap when no
        # rows are pending (single SELECT per tick).
        try:
            await self._dispatch_approved_reviews()
        except Exception as e:
            # P.41.G G7 — promoted from .debug() so silent HITL dispatch
            # failures surface in the operator's Slack feed instead of
            # only showing in dev consoles with --log-level=DEBUG.
            log.warning("orch.hitl_dispatch_loop_err", err=str(e))

        # (P.89's max-hold sweep now runs inside _run_exit_management at the
        # top of the tick, BEFORE the paused/kill gates — P.90 A5.)
        _marks["reviews_ms"] = (
            time.perf_counter() - _t0
        ) * 1000.0 - _marks["account_ms"]

        ctx = await self._build_ctx()
        _marks["build_ctx_ms"] = (time.perf_counter() - _t0) * 1000.0 - (
            _marks["account_ms"] + _marks["reviews_ms"]
        )

        # (per-tick accumulators were reset above, before HITL dispatch — P.62.E1)

        # Run every enabled strategy concurrently with per-strategy isolation.
        # Pair (slot, coro) so we can map results back even when some slots
        # are disabled (zip-on-values would otherwise misalign indexes).
        # P.95 A2 — a stalled strategy must not take the tick down with it.
        #
        # This used to be a bare `asyncio.gather` with no timeout, so
        # anything that hung inside `executor.submit` hung `_tick()`
        # forever — and `_run_exit_management()` runs at the TOP of the
        # tick, so the max-hold sweep and the 15:55 EOD flatten stopped for
        # the life of the process. The `try/except Exception` below cannot
        # catch a hang, so it was completely silent.
        #
        # `asyncio.wait` with a timeout, NOT `wait_for`: cancelling a hung
        # `_run_strategy_tick` can raise CancelledError inside
        # `_submit_inner` between `submit_bracket` returning and
        # `trades.insert` succeeding, leaving a real broker order with no
        # book row and skipping the `_note_untracked_order` bookkeeping
        # that exists for exactly that window. Trading a silent hang for a
        # silent orphan is not an improvement — so a stalled task is LEFT
        # RUNNING, and the per-slot in-flight guard below skips that slot
        # on later ticks so it cannot accrue one task per tick.
        inflight: dict[str, asyncio.Task] = getattr(self, "_inflight_ticks", None) or {}
        self._inflight_ticks = inflight

        active: list[tuple[StrategySlot, asyncio.Task]] = []
        for slot in self.slots.values():
            if not slot.enabled:
                continue
            sid = slot.strategy.id
            running = inflight.get(sid)
            if running is not None and not running.done():
                # Still stalled from an earlier tick — skip, don't stack.
                continue
            task = asyncio.ensure_future(self._run_strategy_tick(slot, ctx))
            inflight[sid] = task

            def _drop_if_current(_t: asyncio.Task, _sid: str = sid) -> None:
                # P.95 review (HIGH): pop ONLY when the finished task is
                # still the mapped one. A done-callback is queued via
                # call_soon, so a STALLED task's callback can fire AFTER a
                # later tick already installed a replacement. Popping by
                # sid alone then deleted the NEWER task's entry — defeating
                # the in-flight guard (the slot stacks a task per tick
                # again) and retracting the stall CRITICAL with a false
                # STRATEGY_TICK_RECOVERED.
                if inflight.get(_sid) is _t:
                    inflight.pop(_sid, None)

            task.add_done_callback(_drop_if_current)
            active.append((slot, task))
        if not active:
            _marks["strategies_ms"] = 0.0
            self._record_tick_latency(_t0, _marks)
            self._stamp_tick()
            return

        done, pending = await asyncio.wait(
            [t for _, t in active], timeout=self._strategy_tick_timeout_s()
        )
        _marks["strategies_ms"] = (time.perf_counter() - _t0) * 1000.0 - (
            _marks["account_ms"] + _marks["reviews_ms"] + _marks["build_ctx_ms"]
        )
        for slot, task in active:
            if task in pending:
                # Left running deliberately (see above).
                await self._note_tick_stalled(slot.strategy.id)
                continue
            res = task.exception() if not task.cancelled() else None
            if res is not None:
                slot.error_count += 1
                slot.last_error = f"tick: {res}"
                log.warning(
                    "orch.strategy_tick_err",
                    strategy=slot.strategy.id,
                    err=str(res),
                )
            else:
                await self._note_tick_recovered(slot.strategy.id)
        self._record_tick_latency(_t0, _marks)
        self._stamp_tick()

    # ───────────────────── P.95 A2/A3 — tick liveness ─────────────────────

    def _strategy_tick_timeout_s(self) -> float:
        """A STALL detector, not a latency budget.

        Deliberately generous: the point is to notice "this strategy is
        never coming back", not to police a slow one. Env-overridable so
        an operator can widen it without a rebuild.
        """
        import os

        try:
            override = float(os.getenv("TRA_STRATEGY_TICK_TIMEOUT_S", "") or 0)
        except ValueError:
            override = 0.0
        if override > 0:
            return override
        return max(30.0, float(getattr(self, "tick_seconds", 5.0) or 5.0) * 3.0)

    def _stamp_loop(self) -> None:
        """LOOP liveness — "the tick loop completed a pass".

        Deliberately separate from `last_tick_at` ("the loop completed a
        pass that EVALUATED strategies"). One attribute cannot mean both:
        the wiring check needs "is the loop alive", while the unclean-
        shutdown record (`lifespan`) uses `last_tick_at` to tell the
        operator how much exit management was missed. Collapsing them
        would either cry wolf all night or corrupt that number.

        Stamped only at a COMPLETION point, never on entry — a tick that
        hangs part-way (the A1 deadlock class) must still read as dead.
        """
        from datetime import UTC, datetime

        try:
            self.last_loop_at = datetime.now(UTC)
        except Exception:  # noqa: BLE001 — telemetry must never break a tick
            pass

    def _stamp_tick(self) -> None:
        """P.95 A3 — the liveness signal the app did not have.

        `heartbeat_repo.bump` has ~30 call sites and every one is in
        `lifespan.py`: the auxiliary loops were all monitored and the loop
        that actually TRADES was not. So the A1 deadlock was invisible to
        every indicator — tray green, `/api/health/summary` green, wiring
        check green, engine dead.

        In memory only: at a ~5-8s cadence a DB heartbeat would be ~10k
        `engine_state` writes a day. `ops/wiring_check` reads this
        attribute instead, which costs nothing and reuses the existing
        red-gap → CRITICAL-audit → alert-fan-out path.

        Stamped on EVERY completed tick, including one where a strategy
        stalled — it means "the loop is alive", never "everything went
        well". Conflating those would make a stall look like a dead engine
        and vice versa.
        """
        from datetime import UTC, datetime

        try:
            now = datetime.now(UTC)
            self.last_tick_at = now
            # A trading tick is also a completed loop pass.
            self.last_loop_at = now
        except Exception:  # noqa: BLE001 — telemetry must never break a tick
            pass

    async def _note_tick_stalled(self, strategy_id: str) -> None:
        """CRITICAL audit, once per stall EPISODE (not per tick).

        Mirrors the `LIVE_BROKER_READ_STALLED` pattern already in this
        file, so it inherits the health badge, the incident ledger and the
        alert fan-out with no new machinery.
        """
        try:
            stalled: set[str] = getattr(self, "_stalled_ticks", None) or set()
            self._stalled_ticks = stalled
            if strategy_id in stalled:
                return
            stalled.add(strategy_id)
            log.error("orch.strategy_tick_stalled", strategy=strategy_id)
            await self._audit_action(
                "STRATEGY_TICK_STALLED",
                {
                    "strategy_id": strategy_id,
                    "timeout_s": self._strategy_tick_timeout_s(),
                    "note": (
                        "the strategy tick did not return within the stall "
                        "timeout; it is left running (never cancelled - a "
                        "cancel can orphan a broker order) and skipped on "
                        "later ticks. Exit management is unaffected."
                    ),
                },
            )
        except Exception:  # noqa: BLE001 — a watchdog bug must not break a tick
            log.warning("orch.tick_stall_note_err", exc_info=True)

    async def _note_tick_recovered(self, strategy_id: str) -> None:
        try:
            stalled: set[str] = getattr(self, "_stalled_ticks", None) or set()
            if strategy_id not in stalled:
                return
            stalled.discard(strategy_id)
            log.info("orch.strategy_tick_recovered", strategy=strategy_id)
            await self._audit_action(
                "STRATEGY_TICK_RECOVERED", {"strategy_id": strategy_id}
            )
        except Exception:  # noqa: BLE001
            log.warning("orch.tick_recover_note_err", exc_info=True)

    async def _audit_action(self, action: str, payload: dict) -> None:
        """Best-effort audit that tolerates every stub `self` in the tests."""
        audit = getattr(self, "audit_logger", None) or getattr(self, "audit", None)
        if audit is None:
            return
        rec = getattr(audit, "record", None)
        if rec is None:
            return
        try:
            await rec(action=action, user="system", payload=payload)
        except Exception:  # noqa: BLE001
            log.warning("orch.audit_emit_err", action=action, exc_info=True)

    def _record_tick_latency(
        self, t0: float, marks: dict[str, float]
    ) -> None:
        """P.60.G — record one tick's wall time + per-component breakdown and
        emit a P50/P99/max rollup once per `_tick_rollup_every` ticks. Pure
        observability: fully exception-guarded so a timing bug can NEVER break
        a trading tick. Per-tick detail is DEBUG (off by default); the rollup
        is INFO so the operator gets a periodic 'tick health' line in the log."""
        try:
            total_ms = (time.perf_counter() - t0) * 1000.0
            rec = dict(marks)
            rec["total_ms"] = total_ms
            self._tick_durations.append(rec)
            self._tick_count += 1
            log.debug(
                "orch.tick_timing",
                total_ms=round(total_ms, 1),
                account_ms=round(marks.get("account_ms", 0.0), 1),
                reviews_ms=round(marks.get("reviews_ms", 0.0), 1),
                build_ctx_ms=round(marks.get("build_ctx_ms", 0.0), 1),
                strategies_ms=round(marks.get("strategies_ms", 0.0), 1),
            )
            if self._tick_count % self._tick_rollup_every != 0:
                return
            window = list(self._tick_durations)[-self._tick_rollup_every :]
            totals = sorted(r["total_ms"] for r in window)
            n = len(totals)
            if n == 0:
                return

            def _pct(p: float) -> float:
                idx = min(n - 1, max(0, int(round(p * (n - 1)))))
                return totals[idx]

            def _comp_p50(key: str) -> float:
                vals = sorted(r.get(key, 0.0) for r in window)
                return vals[len(vals) // 2]

            log.info(
                "orch.tick_latency_rollup",
                ticks=n,
                p50_ms=round(_pct(0.50), 1),
                p99_ms=round(_pct(0.99), 1),
                max_ms=round(totals[-1], 1),
                budget_ms=5000,
                account_p50_ms=round(_comp_p50("account_ms"), 1),
                reviews_p50_ms=round(_comp_p50("reviews_ms"), 1),
                build_ctx_p50_ms=round(_comp_p50("build_ctx_ms"), 1),
                strategies_p50_ms=round(_comp_p50("strategies_ms"), 1),
            )
        except Exception:  # pragma: no cover - never break a tick on telemetry
            log.debug("orch.tick_latency_record_failed", exc_info=True)

    async def _run_strategy_tick(
        self, slot: StrategySlot, ctx: PlatformCtx
    ) -> None:
        # error_count + last_error are bumped by the outer `_tick` handler
        # so a failure increments exactly once. Per-stage info is in the
        # raised exception's message via the `f"{stage}: {e}"` re-raise.
        if slot.lock.locked():
            # Skip this tick — previous tick still processing.
            return
        async with slot.lock:
            # 0. P.28.A1.5 — refresh tuned params from engine_state. The
            # default `refresh_params` is a no-op; strategies that opt
            # into live tuning override it (TTL-cached read, idempotent
            # when nothing changed). Failures are logged but never
            # block emit_proposals — a stale config is better than
            # blocking a tick.
            try:
                await slot.strategy.refresh_params(ctx)
            except Exception:
                log.exception(
                    "strategy.refresh_params_err",
                    strategy_id=slot.strategy.id,
                )

            # 1. Per-tick intraday hook for each open trade. Strategies that
            # implement adverse-drift tightening / trailing / partial-profit
            # logic do their work here. One trade's failure does not block
            # the strategy's other trades or its emit_proposals call.
            await self._run_intraday_ticks(slot, ctx)

            try:
                proposals_iter = slot.strategy.emit_proposals(ctx)
            except Exception as e:
                raise RuntimeError(f"emit_init: {e}") from e

            try:
                async for proposal in proposals_iter:
                    slot.last_emit_at = datetime.now(UTC)
                    await self._handle_proposal(slot, proposal)
            except Exception as e:
                raise RuntimeError(f"emit: {e}") from e

    async def _run_intraday_ticks(
        self, slot: StrategySlot, ctx: PlatformCtx
    ) -> None:
        """Call `on_intraday_tick` once per open trade owned by this strategy.

        Failures are logged + counted but do not propagate — one bad trade
        must never block the strategy's emit cycle or its other trades.
        """
        if not slot.open_trade_ids:
            return
        # Pull live trade rows so the strategy gets fresh price + state.
        trades_repo = getattr(self.executor, "trades", None)
        if trades_repo is None:
            return
        trade_ids = list(slot.open_trade_ids)
        # P.50.B4 — ONE batch fetch per tick instead of N `get()` calls
        # (was ~17k queries/day at 10 open trades). `getattr` fallback
        # keeps duck-typed test/fake repos without `list_by_ids` working
        # on the original per-id path.
        trades_by_id: dict[int, Any] = {}
        batch = getattr(trades_repo, "list_by_ids", None)
        if batch is not None:
            try:
                rows = await batch(trade_ids)
                trades_by_id = {t.id: t for t in rows}
            except Exception as e:
                log.warning(
                    "orch.intraday_tick_batch_err",
                    strategy=slot.strategy.id,
                    err=str(e),
                )
                batch = None  # fall through to per-id loads
        for trade_id in trade_ids:
            if batch is not None:
                trade = trades_by_id.get(trade_id)
            else:
                try:
                    trade = await trades_repo.get(trade_id)
                except Exception as e:
                    log.warning(
                        "orch.intraday_tick_load_err",
                        strategy=slot.strategy.id,
                        trade_id=trade_id,
                        err=str(e),
                    )
                    continue
            if trade is None or getattr(trade, "status", None) != "OPEN":
                # Trade closed / canceled out from under us — drop the ref.
                slot.open_trade_ids.discard(trade_id)
                continue
            try:
                await slot.strategy.on_intraday_tick(trade, ctx)
            except Exception as e:
                slot.error_count += 1
                slot.last_error = f"on_intraday_tick: {e}"
                log.warning(
                    "orch.on_intraday_tick_err",
                    strategy=slot.strategy.id,
                    trade_id=trade_id,
                    err=str(e),
                )
            # P.97 C2 — an OPTIONAL strategy-requested close of its OWN
            # open trade. This is the resize path for VOL_MANAGED_SPY: a
            # bracket platform has no in-place position resize, so a
            # weight change closes the row here and re-enters at the new
            # size on a later emit cycle. Deliberately narrow: only the
            # OWNING strategy's trades ever reach this pass, and the hook
            # can only CLOSE (risk-reducing) — it can never open or
            # amend. Best-effort; a hook error never blocks the tick.
            wants_close = getattr(slot.strategy, "wants_close", None)
            if wants_close is not None:
                try:
                    close_reason = await wants_close(trade, ctx)
                except Exception as e:
                    close_reason = None
                    log.warning(
                        "orch.wants_close_err",
                        strategy=slot.strategy.id,
                        trade_id=trade_id,
                        err=str(e),
                    )
                if close_reason:
                    try:
                        ok = await self.executor.close(
                            int(trade.id), reason=str(close_reason)[:24]
                        )
                        if ok:
                            slot.open_trade_ids.discard(trade_id)
                            continue  # closed — max-hold check is moot
                    except Exception as e:
                        log.warning(
                            "orch.wants_close_close_err",
                            strategy=slot.strategy.id,
                            trade_id=trade_id,
                            err=str(e),
                        )
            # P.57 — centralized max-hold enforcement (all modes). The
            # Alpaca bracket legs are day-TIF (they cancel at the close),
            # so a PAPER position that hit neither stop nor target would
            # otherwise ride past its intended horizon — overnight,
            # unprotected — until a manual/reconciler close. Close it once
            # it exceeds its OWN max_hold_seconds. DemoBroker self-enforces
            # internally; executor.close() no-ops if the row isn't OPEN.
            # Resolve the helper via the class (not `self`) so the
            # duck-typed SimpleNamespace `self` used by some unit tests
            # still works — a trade with no max_hold_seconds returns early.
            await StrategyOrchestrator._enforce_max_hold(self, slot, trade)

    async def _enforce_max_hold(
        self, slot: StrategySlot | None, trade: Any
    ) -> None:
        """Force-close `trade` when its age exceeds its `max_hold_seconds`.

        Best-effort: a per-trade max_hold of 0/None means "no horizon"
        (skip), and any close failure is logged but never blocks the tick
        loop. Reads each trade's OWN value, so multi-day strategies (e.g.
        PAIRS) that set a multi-day horizon are respected.

        P.89 — `slot` may be None: the DB-driven sweep enforces trades no
        in-memory slot tracks (refs are lost on every app restart).
        """
        mh = getattr(trade, "max_hold_seconds", None)
        et = getattr(trade, "entry_time", None)
        if not mh or et is None:
            return
        closer = getattr(self.executor, "close", None)
        if closer is None:
            return
        try:
            now = datetime.now(UTC).replace(tzinfo=None)
            et_naive = (
                et.replace(tzinfo=None) if getattr(et, "tzinfo", None) else et
            )
            age = (now - et_naive).total_seconds()
        except Exception:
            return
        if age < float(mh):
            return
        tid = getattr(trade, "id", None)
        if tid is None:
            return
        strat_id = slot.strategy.id if slot is not None else "(db sweep)"
        # P.90 C10 — a re-adopted orphan (a position the book had lost and
        # the reconciler recovered) closes as ORPHAN_RECOVERED, not
        # MAX_HOLD: a 9-day naked position is not a routine time exit and
        # must not enter the strategy's expectancy record as one.
        close_reason = "MAX_HOLD"
        with contextlib.suppress(Exception):
            if "orphan_readopted" in (getattr(trade, "signal_tags", None) or []):
                close_reason = "ORPHAN_RECOVERED"
        try:
            ok = await closer(int(tid), reason=close_reason)
            if slot is not None:
                slot.open_trade_ids.discard(int(tid))
            if ok is False:
                # close() also returns False for a row that is no longer
                # OPEN (e.g. a stop/target fill from the trade stream
                # closed it between our fetch and this call). That is a
                # benign race, not a failed close — re-check before
                # alarming.
                cur = None
                with contextlib.suppress(Exception):
                    repo = getattr(self.executor, "trades", None)
                    if repo is not None:
                        cur = await repo.get(int(tid))
                        if cur is None or getattr(cur, "status", None) != "OPEN":
                            StrategyOrchestrator._clear_close_refusal(
                                self, int(tid)
                            )
                            return
                phase = getattr(cur if cur is not None else trade, "sm_state", None)
                pending_entry = phase == "PENDING_FILL"
                if slot is not None:
                    # P.99 review — the DB sweep at the top of this tick
                    # already tried this row under the same in-session gate,
                    # retries it every tick and owns the warn/alarm below. A
                    # second refusal from the strategy's own pass seconds
                    # later is not "the next sweep was refused too".
                    log.warning(
                        "orch.max_hold_close_refused_slot",
                        strategy=strat_id,
                        trade_id=tid,
                        age_s=int(age),
                        pending_entry=pending_entry,
                    )
                    return
                # P.99 INC-1 — one refused sweep is not an incident yet: a
                # bracket leg's cancel settles asynchronously and the next
                # sweep, seconds later, normally closes. Warn on the first
                # refusal; alarm only when the next sweep is refused too (on
                # 2026-09-10 two TRADE_CLOSE_FAILED rows fired for closes that
                # went through on the following sweep). The refusal's phase is
                # kept with it: an entry-cancel refusal followed by a refused
                # position close is a first refusal of a new kind, not a repeat.
                first_refused_at = StrategyOrchestrator._note_close_refusal(
                    self, int(tid), phase=phase
                )
                if first_refused_at is None:
                    log.warning(
                        "orch.max_hold_close_refused_once",
                        strategy=strat_id,
                        trade_id=tid,
                        age_s=int(age),
                        pending_entry=pending_entry,
                    )
                    return
                if (
                    pending_entry
                    and time.monotonic() - first_refused_at
                    < PENDING_ENTRY_CANCEL_ALARM_S
                ):
                    # P.99 INC-2 — a PENDING_FILL row holds no position unless
                    # its entry filled, and close() now refuses until the
                    # broker CONFIRMS the entry cancel (or reports a fill,
                    # which the reconciler then books). Not a failed close
                    # unless it stays unconfirmed for a long time.
                    log.info(
                        "orch.pending_entry_cancel_unconfirmed",
                        strategy=strat_id,
                        trade_id=tid,
                    )
                    return
                # P.89 — close() now refuses to record a phantom close when
                # the broker never received the sell. Surface it LOUDLY: the
                # position is still live past its horizon and will be
                # retried every tick until the close executes. The ERROR +
                # audit row are rate-limited per trade (the RETRY is not) so
                # a close that stays stuck for hours can't flood the
                # hash-chained audit log at tick cadence.
                cache = getattr(self, "_close_fail_last_audit", None)
                if cache is None:
                    cache = {}
                    with contextlib.suppress(Exception):
                        self._close_fail_last_audit = cache
                now_mono = time.monotonic()
                last = cache.get(int(tid))
                if last is not None and (now_mono - last) < 600.0:
                    return
                cache[int(tid)] = now_mono
                log.error(
                    "orch.max_hold_close_refused",
                    strategy=strat_id,
                    trade_id=tid,
                    age_s=int(age),
                    pending_entry=pending_entry,
                )
                _audit = getattr(self, "audit", None)
                if _audit is not None:
                    with contextlib.suppress(Exception):
                        await _audit.record(
                            action="TRADE_CLOSE_FAILED",
                            user="system",
                            payload={
                                "trade_id": int(tid),
                                "symbol": getattr(trade, "symbol", None),
                                "reason": close_reason,
                                "age_s": int(age),
                                "pending_entry": pending_entry,
                                "note": (
                                    "the broker has not confirmed the entry "
                                    "order's cancel for 30+ minutes — if it "
                                    "filled, the reconciler books the "
                                    "position; otherwise check the order at "
                                    "the broker"
                                    if pending_entry
                                    else "broker close did not execute — the "
                                    "position is still live; retrying every "
                                    "tick"
                                ),
                            },
                        )
                return
            StrategyOrchestrator._clear_close_refusal(self, int(tid))
            log.info(
                "orch.max_hold_close",
                strategy=strat_id,
                trade_id=tid,
                age_s=int(age),
                max_hold_s=int(mh),
            )
            if ok is True:
                # P.98 review2 [K4] — ONE audited row per EXECUTED close
                # (never per refused-close retry tick).
                await StrategyOrchestrator._audit_max_hold_closed(
                    self, slot, trade, reason=close_reason, age_s=age
                )
        except Exception as e:
            log.warning(
                "orch.max_hold_close_err",
                strategy=strat_id,
                trade_id=tid,
                err=str(e),
            )

    async def _audit_max_hold_closed(
        self, slot: Any, trade: Any, *, reason: str, age_s: float
    ) -> None:
        """P.98 review2 [K4] — ONE `STRATEGY_MAX_HOLD_CLOSED` row per
        executed max-hold close, carrying the registered/applied hold pair so
        LIVE DECISIONS can say "max hold reached (designed 30d, applied 30d)".
        Called only after close() returned True. Never raises: an audit
        failure can never touch the close."""
        audit = getattr(self, "audit", None)
        if audit is None:
            return
        try:
            fields = StrategyOrchestrator._max_hold_exit_fields(self, slot, trade)
            await audit.record(
                action="STRATEGY_MAX_HOLD_CLOSED",
                user="system",
                payload={
                    "trade_id": int(trade.id),
                    "symbol": getattr(trade, "symbol", None),
                    "strategy_id": fields["strategy_id"],
                    "reason": reason,
                    "age_seconds": int(age_s),
                    "max_hold_seconds_registered": fields["registered"],
                    "max_hold_seconds_applied": fields["applied"],
                    "hold_cap_source": fields["source"],
                    "hold_truncated": fields["truncated"],
                },
            )
        except Exception as e:  # noqa: BLE001
            log.warning("orch.max_hold_close_audit_err", err=str(e))

    def _max_hold_exit_fields(self, slot: Any, trade: Any) -> dict[str, Any]:
        """P.98 review2 [K4] — the hold facts for a max-hold exit, never a
        guess. The strategy comes from the slot (slot path) or the row's
        `strat:<id>` tag resolved against the registered slots (DB sweep).
        `registered` is that strategy's declared design (None when it is not
        registered or declares none); `applied` is the row's own horizon.
        Source/truncation use the one shared rule
        (`risk.config.hold_truncation`) the trade API rows use too."""
        from app.modules.risk.config import hold_truncation, registered_hold_seconds

        strategy = getattr(slot, "strategy", None) if slot is not None else None
        sid = getattr(strategy, "id", None) if strategy is not None else None
        if strategy is None:
            with contextlib.suppress(Exception):
                for tag in getattr(trade, "signal_tags", None) or []:
                    s = str(tag)
                    if s.startswith("strat:") and len(s) > 6:
                        sid = s[6:]
                        break
            if sid is None:
                sid = getattr(trade, "strategy_id", None) or None
            if sid is not None:
                reg_slot = (getattr(self, "slots", None) or {}).get(sid)
                if reg_slot is not None:
                    strategy = getattr(reg_slot, "strategy", None)
        try:
            applied = int(getattr(trade, "max_hold_seconds", 0) or 0)
        except (TypeError, ValueError):
            applied = 0
        applied_out = applied if applied > 0 else None
        registered = registered_hold_seconds(strategy) if strategy is not None else None
        timeframe = getattr(strategy, "timeframe", None) if strategy is not None else None
        source, truncated = hold_truncation(
            applied_out,
            registered,
            timeframe,
            honor_multi_day=StrategyOrchestrator._flag(
                self, "honor_registered_holds_multi_day"
            ),
        )
        return {
            "strategy_id": sid,
            "registered": registered,
            "applied": applied_out,
            "source": source,
            "truncated": truncated,
        }

    def _intraday_horizon_crosses_close(
        self, proposal: Any, plan: Any, *, now_et: datetime | None = None
    ) -> bool:
        """P.90 C9 — True when an INTRADAY strategy's sized plan would
        still be open at today's 16:00 ET close. Conservative fallbacks:
        an unknown strategy/timeframe is treated as multi-day-capable
        (gate does not fire), a clock failure lets the entry through
        (the EOD flatten is the backstop)."""
        slot = self.slots.get(getattr(proposal, "strategy_id", ""))
        if slot is None:
            return False
        timeframe = str(
            getattr(slot.strategy, "timeframe", "MULTI_DAY") or "MULTI_DAY"
        ).upper()
        if timeframe != "INTRADAY":
            return False
        mh = int(getattr(plan, "max_hold_seconds", 0) or 0)
        if mh <= 0:
            return False
        try:
            now = now_et or datetime.now(ZoneInfo("America/New_York"))
            close_et = now.replace(hour=16, minute=0, second=0, microsecond=0)
            if now >= close_et:
                return True
            return mh > (close_et - now).total_seconds()
        except Exception:
            return False

    async def _run_exit_management(self) -> None:
        """P.90 A5 — the always-on exit machinery, gated only by market
        hours (a close order into a closed market can't execute anyway):

          • in-session: the P.89 max-hold sweep + the end-of-day pass
            (cancel unfilled entries, flatten intraday positions at 15:55)
          • off-hours: a throttled scan that AUDITS any position whose
            horizon has lapsed while the market is closed, so the operator
            sees "close pending at the open" instead of silence.

        Runs before the paused/kill early-returns in `_tick` — pausing the
        engine stops ENTRIES, never exits.
        """
        in_session = self._is_rth() or not self.rth_only
        if in_session:
            try:
                await self._sweep_max_hold_from_db()
            except Exception as e:
                log.warning("orch.max_hold_sweep_loop_err", err=str(e))
            try:
                await self._eod_flatten_pass()
            except Exception as e:
                log.warning("orch.eod_flatten_err", err=str(e))
        else:
            try:
                await self._offhours_pending_scan()
            except Exception as e:
                log.warning("orch.offhours_scan_err", err=str(e))

    async def _eod_flatten_pass(self, *, now_et: datetime | None = None) -> None:
        """P.90 A5 — the 15:50–16:00 ET end-of-day pass (PAPER/LIVE; the
        DemoBroker self-flattens in DEMO):

          1. From 15:50: close any row still PENDING_FILL — with P.90's
             GTC entries an unfilled marketable-limit would otherwise rest
             for days and could fill long after the signal died. close()'s
             PENDING_FILL branch cancels the broker order + marks the row
             CANCELED/NEVER_FILLED.
          2. From 15:55 (`time_exit.FORCE_CLOSE_AT` — the module that had
             zero callers): force-flatten every OPEN row belonging to an
             INTRADAY strategy so nothing designed for hours ever holds
             overnight. MULTI_DAY / EVENT_DRIVEN rows keep their GTC
             protection and hold as designed.
        """
        if str(getattr(self.executor, "mode", "DEMO")).upper() == "DEMO":
            return
        try:
            now_et = now_et or datetime.now(ZoneInfo("America/New_York"))
        except Exception:
            return
        # P.90 C3 — key the EOD window off the broker's REAL close when a
        # fresh clock is available: an early close (13:00 ET) flattens at
        # 12:50–13:00, and a holiday (is_open False) does nothing. The
        # hardcoded 15:50–16:00 window is the fallback (and what pinned
        # tests exercise — they pass now_et with no clock set).
        flatten_now: bool | None = None
        clk = getattr(self, "_market_clock", None)
        if clk is not None and (
            time.monotonic() - getattr(self, "_market_clock_ts", 0.0)
        ) < 300.0:
            try:
                if not bool(clk.is_open) or clk.next_close is None:
                    return
                secs_to_close = (
                    clk.next_close - datetime.now(UTC)
                ).total_seconds()
                if not (0.0 < secs_to_close <= 600.0):
                    return
                flatten_now = secs_to_close <= 300.0
            except Exception:
                flatten_now = None  # fall through to the wall-clock window
        if flatten_now is None:
            if now_et.weekday() >= 5:
                return
            t = now_et.time()
            if not (t >= dtime(15, 50) and t < dtime(16, 0)):
                return
        trades_repo = getattr(self.executor, "trades", None)
        closer = getattr(self.executor, "close", None)
        if trades_repo is None or closer is None:
            return
        try:
            rows = await trades_repo.list_open()
        except Exception:
            return
        rows = StrategyOrchestrator._own_mode_rows(self, rows)
        from app.modules.risk.time_exit import is_force_close_window

        if flatten_now is None:
            flatten_now = is_force_close_window(now=now_et)
        for row in rows:
            try:
                tid = getattr(row, "id", None)
                if tid is None:
                    continue
                if getattr(row, "sm_state", None) == "PENDING_FILL":
                    ok = await closer(int(tid), reason="EOD_UNFILLED")
                    if ok is False:
                        await StrategyOrchestrator._note_eod_cancel_unconfirmed(
                            self, row, now_et, flatten_now=bool(flatten_now)
                        )
                    continue
                if (
                    flatten_now
                    and StrategyOrchestrator._strategy_timeframe_of(self, row)
                    == "INTRADAY"
                ):
                    await closer(int(tid), reason="TIME_FORCED_EOD")
            except Exception:
                log.warning("orch.eod_row_err", exc_info=True)

    def _strategy_timeframe_of(self, row: Any) -> str:
        """Resolve a trade row's owning strategy timeframe via its
        `strat:<id>` signal tag. Unknown → "MULTI_DAY" (conservative: an
        unattributable row is NOT force-flattened; the max-hold sweep +
        platform cap still bound it)."""
        try:
            tags = getattr(row, "signal_tags", None) or []
            for tag in tags:
                s = str(tag)
                if s.startswith("strat:"):
                    slot = self.slots.get(s[6:])
                    if slot is not None:
                        return str(
                            getattr(slot.strategy, "timeframe", "MULTI_DAY")
                            or "MULTI_DAY"
                        ).upper()
        except Exception:
            pass
        return "MULTI_DAY"

    async def _offhours_pending_scan(self) -> None:
        """P.90 A5 — while the market is closed, surface (don't attempt)
        any max-hold lapse: one `MAX_HOLD_PENDING_OPEN` audit per trade
        per session so the operator knows a close fires at 09:30. Scan is
        throttled to every 10 minutes (the tick loop runs 24/7)."""
        now_mono = time.monotonic()
        last = getattr(self, "_offhours_scan_mono", None)
        if last is not None and (now_mono - last) < 600.0:
            return
        self._offhours_scan_mono = now_mono
        trades_repo = getattr(self.executor, "trades", None)
        if trades_repo is None:
            return
        try:
            rows = await trades_repo.list_open()
        except Exception:
            return
        rows = StrategyOrchestrator._own_mode_rows(self, rows)
        seen = getattr(self, "_offhours_pending_audited", None)
        if seen is None:
            seen = {}
            with contextlib.suppress(Exception):
                self._offhours_pending_audited = seen
        for row in rows:
            try:
                mh = getattr(row, "max_hold_seconds", None)
                et = getattr(row, "entry_time", None)
                tid = getattr(row, "id", None)
                if not mh or et is None or tid is None:
                    continue
                et_naive = (
                    et.replace(tzinfo=None) if getattr(et, "tzinfo", None) else et
                )
                age = (
                    datetime.now(UTC).replace(tzinfo=None) - et_naive
                ).total_seconds()
                if age < float(mh):
                    continue
                if (now_mono - seen.get(int(tid), -1e12)) < 6 * 3600.0:
                    continue
                seen[int(tid)] = now_mono
                log.warning(
                    "orch.max_hold_pending_open",
                    trade_id=tid,
                    symbol=getattr(row, "symbol", None),
                    age_s=int(age),
                )
                _audit = getattr(self, "audit", None)
                if _audit is not None:
                    with contextlib.suppress(Exception):
                        await _audit.record(
                            action="MAX_HOLD_PENDING_OPEN",
                            user="system",
                            payload={
                                "trade_id": int(tid),
                                "symbol": getattr(row, "symbol", None),
                                "age_s": int(age),
                                "note": (
                                    "holding horizon lapsed while the market "
                                    "is closed — the close executes at the "
                                    "next open (09:30 ET)"
                                ),
                            },
                        )
            except Exception:
                log.warning("orch.offhours_row_err", exc_info=True)

    def _own_mode_rows(self, rows: Any) -> list[Any]:
        """P.99 review — only this executor's own book. The database is one
        file for every mode, so a row left OPEN across a mode switch must
        never be closed through another mode's broker: a DEMO row closed by
        the PAPER executor would sell real paper shares of that symbol, and a
        PAPER row closed by the LIVE executor would sell real money. A row
        with no source (older data, test doubles) is kept."""
        mode = str(getattr(self.executor, "mode", "") or "").upper()
        rows = list(rows or [])
        if not mode:
            return rows
        out: list[Any] = []
        for row in rows:
            src = getattr(row, "source", None)
            if src is None or str(src).upper() == mode:
                out.append(row)
        return out

    def _note_close_refusal(
        self, tid: int, *, phase: str | None = None
    ) -> float | None:
        """P.99 INC-1 — remember when trade ``tid``'s max-hold close was first
        refused. Returns the monotonic time of that earlier refusal on a
        repeat, or None when this refusal is the first.

        P.99 review — `phase` is the row's sm_state at the refusal. A refusal
        in a different phase than the remembered one starts over: an entry
        cancel the broker has not confirmed (PENDING_FILL) and a refused
        position close (ENTERED) are different events."""
        seen = getattr(self, "_close_fail_first_seen", None)
        if seen is None:
            seen = {}
            with contextlib.suppress(Exception):
                self._close_fail_first_seen = seen
        phases = getattr(self, "_close_fail_phase", None)
        if phases is None:
            phases = {}
            with contextlib.suppress(Exception):
                self._close_fail_phase = phases
        prior = seen.get(tid)
        if prior is not None and phases.get(tid) != phase:
            prior = None
        if prior is None:
            seen[tid] = time.monotonic()
            phases[tid] = phase
        return prior

    def _clear_close_refusal(self, tid: int) -> None:
        seen = getattr(self, "_close_fail_first_seen", None)
        if seen:
            seen.pop(tid, None)
        phases = getattr(self, "_close_fail_phase", None)
        if phases:
            phases.pop(tid, None)

    async def _note_eod_cancel_unconfirmed(
        self,
        row: Any,
        now_et: datetime,
        *,
        flatten_now: bool,
        alarm_after_s: float = 120.0,
    ) -> None:
        """P.99 review — an entry whose cancel the broker still has not
        confirmed near the close. close() now refuses rather than stamping a
        row without proof, so a GTC entry can be left working overnight and
        fill next session on a dead signal. Remember when the refusals began,
        and alarm once per trade per session if they are still going on in the
        final minutes (not on the first refusal, which normally clears on the
        next tick). Never raises."""
        try:
            tid = int(row.id)
            today = now_et.date()
            key = (tid, today)
            started_at = getattr(self, "_eod_cancel_first_refused", None)
            if started_at is None:
                started_at = {}
                with contextlib.suppress(Exception):
                    self._eod_cancel_first_refused = started_at
            for k in [k for k in started_at if k[1] != today]:
                started_at.pop(k, None)
            now_mono = time.monotonic()
            started = started_at.setdefault(key, now_mono)
            if not flatten_now or now_mono - started < alarm_after_s:
                return
            alarmed = getattr(self, "_eod_cancel_alarmed", None)
            if alarmed is None:
                alarmed = set()
                with contextlib.suppress(Exception):
                    self._eod_cancel_alarmed = alarmed
            if key in alarmed:
                return
            get = getattr(getattr(self.executor, "trades", None), "get", None)
            if get is not None:
                cur = await get(tid)
                if (
                    cur is None
                    or getattr(cur, "status", None) != "OPEN"
                    or getattr(cur, "sm_state", None) != "PENDING_FILL"
                ):
                    return  # it filled and was booked, or it finished
            alarmed.add(key)
            log.error(
                "orch.eod_entry_cancel_unconfirmed",
                trade_id=tid,
                symbol=getattr(row, "symbol", None),
            )
            audit = getattr(self, "audit", None)
            if audit is not None:
                with contextlib.suppress(Exception):
                    await audit.record(
                        action="TRADE_CLOSE_FAILED",
                        user="system",
                        payload={
                            "trade_id": tid,
                            "symbol": getattr(row, "symbol", None),
                            "reason": "EOD_UNFILLED",
                            "pending_entry": True,
                            "note": (
                                "the broker has not confirmed the entry "
                                "order's cancel before the close; a GTC entry "
                                "may still be working and can fill next "
                                "session. Check the order at the broker"
                            ),
                        },
                    )
        except Exception:
            log.warning("orch.eod_cancel_unconfirmed_err", exc_info=True)

    async def _sweep_max_hold_from_db(self) -> None:
        """P.89 — restart-proof max-hold enforcement.

        `slot.open_trade_ids` is in-memory and lost on every app restart
        (the 2h keep-alive relaunch), so a trade opened before a restart
        was NEVER enforced again — a QQQ position sat 3 days past its
        2h20m horizon this way. Sweep every DB-open trade each tick;
        `_enforce_max_hold` skips anything inside its horizon, so the
        steady-state cost is one indexed list_open() the tick already
        pays elsewhere.
        """
        if self.executor is None:
            return
        trades_repo = getattr(self.executor, "trades", None)
        if trades_repo is None:
            return
        try:
            rows = await trades_repo.list_open()
        except Exception:
            return
        rows = StrategyOrchestrator._own_mode_rows(self, rows)
        # P.99 INC-1 — forget the refusals of rows that are no longer OPEN, so
        # a later refusal of a re-opened row counts as a first one again.
        seen = getattr(self, "_close_fail_first_seen", None)
        if seen:
            open_ids: set[int] = set()
            for row in rows:
                with contextlib.suppress(Exception):
                    open_ids.add(int(row.id))
            phases = getattr(self, "_close_fail_phase", None) or {}
            for stale in [t for t in seen if t not in open_ids]:
                seen.pop(stale, None)
                phases.pop(stale, None)
        for row in rows:
            try:
                await StrategyOrchestrator._enforce_max_hold(self, None, row)
            except Exception:
                log.warning("orch.max_hold_sweep_err", exc_info=True)

    # ──────────────────────────── Proposal handling ────────────────────────────

    async def _handle_proposal(
        self, slot: StrategySlot, proposal: TradeProposal
    ) -> None:
        # P.41.E E9 — emit-rate watchdog. Counts every proposal attempt
        # (before dedupe / sizing / submit) so a buggy strategy that
        # spams nonsense can't bury the orchestrator. On breach the
        # watchdog calls orchestrator.disable() + audits.
        if self.emit_watchdog is not None:
            try:
                allowed = await self.emit_watchdog.allow(proposal.strategy_id)
            except Exception:
                allowed = True  # never let the watchdog itself break the loop
            if not allowed:
                return  # storm-disabled or in cool-off

        # P.61 — visual-only heartbeat (MOMENTUM_DEMO): a random-walk that
        # exists only to show motion in the BOT THINKING strip. It emits a
        # thought for liveness but NEVER places a real order. (The baseline
        # runner also excludes visual_only strategies — see lifespan.)
        if getattr(slot.strategy, "visual_only", False):
            self._think(
                f"{proposal.symbol} {proposal.side} — heartbeat only "
                f"(visual; no order placed)",
                strategy_id=proposal.strategy_id,
                kind="info",
                symbol=proposal.symbol,
            )
            return

        # P.91 — options rejection, ALL modes. No options routing exists
        # anywhere in the platform (the single submit path builds an equity
        # BracketRequest), so an options proposal — EARNINGS_SHORT_VOL's
        # credit spread, `extra={"options": True, "legs": [...]}` with
        # `symbol=<underlying>, side=SELL, SizeHint.fixed(contracts)` —
        # would have reached the equity path as a NAKED SHORT of
        # N=contracts SHARES of the underlying through an earnings print
        # (HITL-parked, submitted on approval). Refuse it here, BEFORE the
        # HITL park, so it can never be approved into a naked short.
        _extra = getattr(proposal, "extra", None) or {}
        if isinstance(_extra, dict) and (
            _extra.get("options") or _extra.get("legs")
        ):
            await self._audit_skip(proposal, reason="options_routing_unavailable")
            self._think(
                f"{proposal.symbol} {proposal.side} skipped — options "
                f"routing is not available (no options execution path; "
                f"refused before HITL so it can't become a naked equity short)",
                strategy_id=proposal.strategy_id,
                kind="skip",
                symbol=proposal.symbol,
            )
            return

        # P.91 — LIVE is LONG-ONLY (operator decision: no shorting on the
        # real account). A SELL proposal is a short ENTRY in this pipeline
        # (exits ride the bracket legs / executor.close, never a proposal),
        # so veto it with an audit row. `allow_shorts` lives on the shared
        # LiveCeilingConfig; None → still veto (fail toward long-only). The
        # registry ALSO disables `requires_shorting` strategies at boot in
        # LIVE (PAIRS' spread would otherwise become an unhedged naked
        # long); this per-proposal veto is the belt to that suspenders.
        if proposal.side == "SELL":
            _mode_live = (
                getattr(self.executor, "mode", "") or ""
            ).upper() == "LIVE"
            _cfg = getattr(self, "live_ceiling_config", None)
            _allow_shorts = bool(getattr(_cfg, "allow_shorts", False))
            if _mode_live and not _allow_shorts:
                if self.audit is not None:
                    try:
                        await self.audit.record(
                            action="LIVE_SHORT_VETOED",
                            user="system",
                            payload={
                                "strategy_id": proposal.strategy_id,
                                "symbol": proposal.symbol,
                                "side": proposal.side,
                                "confidence": float(proposal.confidence or 0.0),
                                "note": (
                                    "LIVE is long-only (allow_shorts=false in "
                                    "the LIVE limits) — SELL entry refused"
                                ),
                            },
                        )
                    except Exception as e:  # noqa: BLE001
                        log.warning("orch.live_short_veto_audit_err", err=str(e))
                self._think(
                    f"{proposal.symbol} SELL vetoed — LIVE is long-only "
                    f"(no shorting on the real account)",
                    strategy_id=proposal.strategy_id,
                    kind="skip",
                    symbol=proposal.symbol,
                )
                return

        # P.61 / P.76 — conviction gate. A LOCKED strategy risks $0 in the
        # primary book: it still emits (its thought was recorded in
        # _run_strategy_tick) and shadow-trades the baseline books, but places
        # no primary order until it (re)proves a positive edge. In P.76 most
        # strategies START unlocked; a strategy is LOCKED only if it's been
        # locked out for a poor record (or was never seeded). Placed BEFORE the
        # dedupe so a LOCKED proposal can't consume a (symbol,side) slot an
        # unlocked strategy needs. NOTE: the reason must keep the
        # "conviction_gate" prefix — the frontend humanizes on it.
        _cgate = getattr(self, "conviction_gate", None)
        if _cgate is not None and not _cgate.is_proven(proposal.strategy_id):
            await self._audit_skip(
                proposal,
                reason="conviction_gate: locked — $0 until it (re)proves an edge",
            )
            self._think(
                f"{proposal.symbol} {proposal.side} skipped — LOCKED "
                f"($0; shadow-trading only until it (re)proves an edge)",
                strategy_id=proposal.strategy_id,
                kind="skip",
                symbol=proposal.symbol,
            )
            return

        # 1. Stamp tenant_id (defensive — strategies may forget).
        if not proposal.tenant_id:
            proposal = TradeProposal(
                strategy_id=proposal.strategy_id,
                tenant_id=self.tenant_id,
                symbol=proposal.symbol,
                side=proposal.side,
                size_hint=proposal.size_hint,
                bracket=proposal.bracket,
                rationale=proposal.rationale,
                confidence=proposal.confidence,
                proposed_at=proposal.proposed_at,
                extra=proposal.extra,
            )

        # 2. Dedupe across strategies on (symbol, side) — highest confidence wins.
        key = (proposal.symbol, proposal.side)
        existing = self._symbol_proposal_dedupe.get(key)
        if existing is not None and existing.confidence >= proposal.confidence:
            # P.63.D — annotate the resolution with the contested symbol's
            # realized cost so the operator can see how expensive the symbol
            # both strategies wanted actually is to trade.
            cost = self._symbol_slippage_p50.get(proposal.symbol)
            cost_note = f"_cost{cost:.0f}bps" if cost is not None else ""
            await self._audit_skip(
                proposal,
                reason=(
                    f"superseded_by_{existing.strategy_id}"
                    f"_conf_{existing.confidence:.2f}{cost_note}"
                ),
            )
            return
        self._symbol_proposal_dedupe[key] = proposal

        # 2.5. T1.D HITL gate — when this strategy requires human approval,
        # park the proposal in `pending_review` instead of submitting.
        # The orchestrator's `_dispatch_approved_reviews` task picks up
        # APPROVED rows on subsequent ticks and re-enters this same path
        # bypassing the gate (via `_skip_hitl_for_review_id`).
        if (
            getattr(slot.strategy, "requires_hitl", False) is True
            and proposal.extra.get("_hitl_review_id") is None
        ):
            review_id = await self._park_for_hitl(slot, proposal)
            if review_id is not None:
                # P.51 — surface the park on the thinking strip.
                self._think(
                    f"{proposal.symbol} {proposal.side} parked for human "
                    f"review (HITL #{review_id})",
                    strategy_id=proposal.strategy_id,
                    kind="info",
                    symbol=proposal.symbol,
                )
                return  # parked; do not submit

        # 3. Translate SizeHint → qty using the platform's RiskSizer.
        ctx = await self._build_ctx()

        # P.60.A — open-symbol guard (Layer A). Never hold more than ONE
        # position per symbol across the shared book, regardless of which
        # strategy proposes it. The intra-tick dedupe (step 2) only blocks
        # same-(symbol,side) within a tick and is cleared every tick, so
        # across ticks (or different sides) multiple strategies could each
        # open a position on the same name — the mechanism that let three
        # momentum strategies stack META. This guard checks both the
        # already-open book AND symbols accepted earlier this same tick.
        # P.97 post-ship audit — fail CLOSED when the open-positions read
        # failed this tick: an empty dict from a failed read used to let a
        # second position stack on a symbol the book already holds.
        if not getattr(ctx, "book_read_ok", True):
            await self._audit_skip(proposal, reason="book_read_failed")
            self._think(
                f"{proposal.symbol} {proposal.side} skipped — the open-positions "
                "read failed this tick; entries stand aside (fail-closed)",
                strategy_id=proposal.strategy_id,
                kind="skip",
                symbol=proposal.symbol,
            )
            return
        # P.100 review C21 — also refuse a symbol whose broker order the book
        # cannot see yet (a persist failure, or a submit whose outcome is
        # unknown): a second entry there can double a real position.
        _untracked_syms: set[str] = set()
        _us = getattr(self.executor, "untracked_symbols", None)
        if callable(_us):
            with contextlib.suppress(Exception):
                _untracked_syms = set(_us())
        if (
            proposal.symbol in ctx.open_positions
            or proposal.symbol in self._pending_open_symbols
            or proposal.symbol in _untracked_syms
        ):
            await self._audit_skip(proposal, reason="symbol_already_open")
            self._think(
                f"{proposal.symbol} {proposal.side} skipped — already holding "
                f"a {proposal.symbol} position (one per symbol across the book)",
                strategy_id=proposal.strategy_id,
                kind="skip",
                symbol=proposal.symbol,
            )
            return

        # P.90 B10 — the 10-gate entry validator (`evaluate_entry_gates`) was
        # DEAD CODE with zero callers. Wire it for PAPER/LIVE with the inputs
        # the orchestrator can HONESTLY source at proposal time:
        #   • per-symbol cooldown (5 min between entry attempts — new; the
        #     churn/rate-limit class of protection nothing else provided),
        #   • concurrency cap (defense-in-depth AHEAD of the submit-time
        #     PAPER/LIVE ceilings — rejects with a clear audited reason
        #     instead of burning a sizing pass),
        #   • bracket sanity (stop >= $0.01 from entry).
        # Inputs with no honest data source here stay NEUTRAL, not faked:
        # sector map (none exists), earnings calendar (not threaded to the
        # orchestrator — noted follow-up), spread (per-strategy gates + the
        # P.70.B execution-time skip own it with per-strategy thresholds the
        # flat 8bps cap would break, e.g. SMALL_CAP's 25bps), correlation
        # (SmartSizer's kill), score (strategy-internal), daily loss (the
        # breaker). DEMO is exempt: its job is visible activity, and the
        # 5-min cooldown would strangle the heartbeat's 8s cadence.
        # P.90 B10 / P.100 C8 — the entry-gate pass (fails CLOSED in LIVE).
        # getattr: duck-typed test selves lack the method — the gate simply
        # doesn't fire for them, same as `_live_ramp_pct`.
        _gate_block = getattr(self, "_entry_gate_block", None)
        if _gate_block is not None and not await _gate_block(proposal, ctx):
            return

        # P.64.C — a zero-equity sizer guard was considered here but REVERTED:
        # `ctx.equity` is legitimately 0.0 on cold start / a transient broker
        # cache miss (`_refresh_account_cache` keeps the previous value, which
        # starts at 0), so rejecting on `equity <= 0` would silently halt ALL
        # trading. The oversizing risk it targeted is already covered downstream
        # (the LIVE `_live_ceilings_block` fails-safe on an equity read error +
        # the breaker), and the sizer's `max(equity, 1.0)` floor keeps the tick
        # alive. Left as-is to avoid a worse failure mode.

        # P.91 — LIVE ramp gate. A strategy whose LiveRampAllocator ramp has
        # not been started (or is pinned at 0) sizes to NOTHING in LIVE: its
        # `current_pct` is the sizer's base per-trade risk (see
        # _size_proposal), and 0 means "no live trades allowed yet". The
        # 4-week ramp had ZERO sizing consumers before this. Missing
        # allocator in LIVE → treated as not started (fail closed).
        # (getattr: duck-typed test selves lack the method — the gate
        # simply doesn't fire for them, same as _intraday_horizon_crosses_close.)
        _ramp_fn = getattr(self, "_live_ramp_pct", None)
        _live_pct = _ramp_fn(proposal.strategy_id) if _ramp_fn is not None else None
        if _live_pct is not None and _live_pct <= 0.0:
            await self._audit_skip(proposal, reason="live_ramp_not_started")
            self._think(
                f"{proposal.symbol} {proposal.side} skipped — LIVE ramp not "
                f"started for {proposal.strategy_id} (0% per-trade risk; "
                f"start it from the Go LIVE panel)",
                strategy_id=proposal.strategy_id,
                kind="skip",
                symbol=proposal.symbol,
            )
            return

        plan = await self._size_proposal(proposal, ctx)
        if plan is None:
            await self._audit_skip(proposal, reason="risk_sizer_rejected")
            return

        # P.90 C9 — platform gate: an INTRADAY strategy may not open a
        # position whose horizon crosses today's close (its day-TIF legs
        # would expire and the 15:55 EOD flatten would cut it anyway —
        # entering just to be force-closed minutes later is pure cost).
        # MULTI_DAY / EVENT_DRIVEN designs pass: their GTC legs protect
        # the overnight hold. (getattr: duck-typed test selves lack the
        # method — the gate simply doesn't fire for them.)
        _cross_gate = getattr(self, "_intraday_horizon_crosses_close", None)
        if _cross_gate is not None and _cross_gate(proposal, plan):
            await self._audit_skip(
                proposal, reason="intraday_horizon_crosses_close"
            )
            return

        # 4. Submit through executor.
        try:
            result = await self.executor.submit(
                plan,
                signal_score=proposal.confidence * 5.0,  # scale 0..1 → 0..5
                signal_tags=[
                    f"strat:{proposal.strategy_id}",
                    *proposal.extra.get("tags", []),
                ],
                # P.98 F — attribute to the OBSERVED regime when the gates
                # are measure-only (ctx.regime is None then).
                regime=ctx.regime or getattr(ctx, "regime_observed", None),
            )
        except Exception as e:
            log.exception(
                "orch.submit_err",
                strategy=proposal.strategy_id,
                symbol=proposal.symbol,
                err=str(e),
            )
            # P.98 A4 — a raising executor used to leave NO audit row (only a
            # log line), so the skip was invisible to the DecisionFeed and to
            # the per-reason counter. Audit the exception CLASS only.
            try:
                await self._audit_skip(
                    proposal,
                    reason=f"executor_exception:{type(e).__name__}",
                )
            except Exception as e2:  # noqa: BLE001
                log.warning("orch.audit_submit_err_failed", err=str(e2))
            return

        if result is None:
            # P.91 — the executor now records WHY it refused (seven-gate lock,
            # LIVE ceilings/PDT/venue/account, PAPER ceilings) so the audit +
            # DecisionFeed say `executor_blocked:<reasons>` instead of a bare
            # "executor returned None". Falls back to the old label when the
            # executor didn't set a reason (broker submit failure, wide-spread
            # skip, duck-typed test executors).
            _reasons = list(
                getattr(self.executor, "last_block_reasons", None) or []
            )
            if _reasons:
                _joined = ",".join(str(r) for r in _reasons)[:400]
                await self._audit_skip(
                    proposal, reason=f"executor_blocked:{_joined}"
                )
            else:
                await self._audit_skip(proposal, reason="executor_returned_none")
            return

        slot.open_trade_ids.add(result.trade_id)
        # P.60.A — mark the symbol pending-open so a later strategy this
        # same tick can't stack a second position before the fill lands.
        self._pending_open_symbols.add(proposal.symbol)
        # P.98 A1 — and its notional, so a later proposal THIS tick sizes
        # against the headroom that is actually left (ctx.open_positions was
        # read at tick start and cannot see this row yet).
        try:
            self._pending_open_notional = float(
                getattr(self, "_pending_open_notional", 0.0) or 0.0
            ) + abs(
                int(getattr(plan, "qty", 0) or 0)
                * float(getattr(plan, "entry_price", 0.0) or 0.0)
            )
        except (TypeError, ValueError):
            pass

        # P.51 — emit thought for the BOT THINKING surface.
        self._think(
            f"submitted {proposal.symbol} {proposal.side} "
            f"(trade #{result.trade_id}, conf {proposal.confidence:.2f})",
            strategy_id=proposal.strategy_id,
            kind="emit",
            symbol=proposal.symbol,
        )

        # P.14 F3 — persist cost-honest fields the migration 0008 added.
        # Without this, EdgeAttributionPanel + CostDragPanel always render
        # "—" because the columns stay NULL. We capture the snapshot the
        # SmartSizer just used so post-hoc analysis can decompose realized
        # P&L into edge vs friction vs cost-model error.
        try:
            cost_honest = self._cost_honest_snapshot(proposal, plan, ctx)
            if cost_honest:
                await self.executor.trades.update_fields(
                    result.trade_id, **cost_honest
                )
        except Exception as e:
            log.warning("orch.cost_honest_writeback_err", err=str(e))

        if self.audit is not None:
            try:
                await self.audit.record(
                    action="STRATEGY_TRADE_SUBMITTED",
                    user="system",
                    payload={
                        "strategy_id": proposal.strategy_id,
                        "tenant_id": proposal.tenant_id,
                        "symbol": proposal.symbol,
                        "side": proposal.side,
                        "trade_id": result.trade_id,
                        "alpaca_order_id": result.alpaca_order_id,
                        "rationale": proposal.rationale,
                        "confidence": proposal.confidence,
                        "extra": proposal.extra,
                        # P.98 — binding cap / qty / notional / hold-cap
                        # resolution / observed regime (never raises).
                        **self._submit_audit_extras(proposal, plan, ctx),
                    },
                )
            except Exception as e:
                log.warning("orch.audit_err", err=str(e))

        if self.broadcaster is not None:
            self.broadcaster.publish(
                "TRADES",
                {
                    "trade_id": result.trade_id,
                    "strategy_id": proposal.strategy_id,
                    "tenant_id": proposal.tenant_id,
                    "symbol": proposal.symbol,
                    "side": proposal.side,
                    "rationale": proposal.rationale,
                    "ts": datetime.now(UTC).isoformat(),
                },
            )

    async def _entry_gate_block(self, proposal, ctx) -> bool:
        """P.90 B10 + P.100 C8 — the entry-gate pass, extracted so the
        fail-closed path is directly testable.

        Returns True to proceed, False when the proposal was refused
        (already audited + narrated).
        """
        _mode = (getattr(self.executor, "mode", "") or "").upper()
        if _mode in ("PAPER", "LIVE"):
            try:
                from app.modules.risk.entry_gates import (
                    EntryGateInputs,
                    evaluate_entry_gates,
                )

                _last = self._entry_attempt_at.get(proposal.symbol)
                # P.90 review — bracket distance must be None-safe: the
                # momentum/calendar strategies ship ATR-only brackets
                # (stop_price=None), and `entry - None` raised TypeError
                # into the blanket except, silently disabling EVERY gate
                # for exactly the high-churn strategy class B10 targeted.
                # Absolute stop wins; else derive from ATR; else neutral
                # 1.0 (can't evaluate honestly yet — the sizer derives the
                # real stop next and P.58's bracket_guard enforces sides
                # at submit).
                # P.100 C8 — `_br.atr` does not EXIST on BracketSpec (the
                # multiples live there; the ATR itself comes from market
                # data). Reading it raised AttributeError straight into the
                # blanket except below — so for every ATR-only bracket the
                # P.90 review's own fix re-created the bug it described, and
                # the gates stayed silently disabled. Resolve the ATR from
                # the same place the sizer does.
                _br = proposal.bracket
                if _br.stop_price is not None:
                    _stop_dist = abs(_br.entry_price - _br.stop_price)
                else:
                    _atr = None
                    if getattr(ctx, "market_data", None) is not None:
                        with contextlib.suppress(Exception):
                            _atr = ctx.market_data.atr(proposal.symbol)
                    if (_atr or 0.0) > 0 and (_br.atr_stop_mult or 0.0) > 0:
                        _stop_dist = float(_atr) * float(_br.atr_stop_mult)
                    else:
                        _stop_dist = 1.0
                _gate_res = evaluate_entry_gates(EntryGateInputs(
                    symbol=proposal.symbol,
                    sector="UNKNOWN",
                    score=1.0,
                    min_score_required=0.0,
                    has_existing_open=False,  # the guard above enforced it
                    seconds_since_last_attempt=(
                        (time.monotonic() - _last) if _last is not None else 1e9
                    ),
                    # P.90 review — a symbol accepted earlier THIS tick is
                    # already an OPEN row (the executor persists at submit)
                    # AND in the pending set; summing the two double-counted
                    # it and blocked valid entries one short of the cap.
                    # Count distinct symbols instead.
                    open_position_count=len(
                        set(ctx.open_positions) | self._pending_open_symbols
                    ),
                    sector_open_position_count=0,
                    max_correlation_with_book=0.0,
                    starting_equity=0.0,
                    realized_pnl_today=0.0,
                    unrealized_pnl_today=0.0,
                    bracket_distance_dollars=_stop_dist,
                    quote_spread_bps=None,
                    earnings_within_window_h=None,
                ))
            except Exception as e:
                log.warning("orch.entry_gates_err", err=str(e))
                # P.100 C8 — FAIL CLOSED in LIVE. An exception here left the
                # verdict None and the proposal PROCEEDED: every entry gate
                # silently disabled, on the real-money path, by any error
                # anywhere in the block. PAPER/DEMO deliberately keep the
                # permissive behaviour — a gate bug there should degrade to
                # the pre-p50.1 posture, not silence the validation arena.
                if _mode == "LIVE":
                    await self._audit_skip(
                        proposal, reason=f"entry_gate_error:{type(e).__name__}"
                    )
                    _think = getattr(self, "_think", None)
                    if _think is not None:
                        _think(
                            f"{proposal.symbol} {proposal.side} refused — the "
                            f"entry gates could not be evaluated "
                            f"({type(e).__name__}); LIVE fails closed",
                            strategy_id=proposal.strategy_id,
                            kind="skip",
                            symbol=proposal.symbol,
                        )
                    return False
                _gate_res = None
            if _gate_res is not None and not _gate_res.passed:
                await self._audit_skip(
                    proposal, reason=f"entry_gate:{_gate_res.primary_reason}"
                )
                self._think(
                    f"{proposal.symbol} {proposal.side} blocked by entry gate: "
                    f"{', '.join(_gate_res.failed)}",
                    strategy_id=proposal.strategy_id,
                    kind="skip",
                    symbol=proposal.symbol,
                )
                return False
            # Stamp AFTER the gate genuinely passes so a gate-rejected
            # proposal does not restart the cooldown clock — and NOT on
            # the error path (P.90 review: an errored gate evaluation
            # must not start a cooldown that then penalizes OTHER
            # strategies on the same symbol).
            if _gate_res is not None:
                self._entry_attempt_at[proposal.symbol] = time.monotonic()
        return True

    async def _size_proposal(
        self, proposal: TradeProposal, ctx: PlatformCtx
    ) -> Any:
        """Translate the proposal's SizeHint + bracket into a sized OrderPlan
        the executor can submit. Reuses the existing RiskSizer.
        """

        atr = ctx.market_data.atr(proposal.symbol) if ctx.market_data else None

        # Resolve absolute stop/target if not provided.
        bracket = proposal.bracket
        if not bracket.has_absolute_levels():
            if atr is None or atr <= 0:
                return None
            stop_mult = bracket.atr_stop_mult or 2.0
            target_mult = bracket.atr_target_mult or 4.0
            if proposal.side == "BUY":
                stop = bracket.entry_price - stop_mult * atr
                target = bracket.entry_price + target_mult * atr
            else:
                stop = bracket.entry_price + stop_mult * atr
                target = bracket.entry_price - target_mult * atr
        else:
            stop = bracket.stop_price
            target = bracket.target_price

        # Apply the SizeHint via the existing RiskSizer.
        # When fixed_qty is set, we bypass the sizer (advanced).
        if proposal.size_hint.fixed_qty is not None:
            from app.modules.risk.config import classify_price_tier
            from app.modules.risk.sizing import OrderPlan

            qty = int(proposal.size_hint.fixed_qty)
            # P.90 review — this early-return previously bypassed EVERY
            # de-risk multiplier (P.61 sleeve, P.63.D micro-throttle,
            # P.90 B6 probation), so a seed-unlocked fixed-qty strategy
            # (EARNINGS_SHORT_VOL's option contracts) traded its full
            # designed size while every other strategy sat at 0.25x.
            # Apply the same levers to the fixed quantity: scale down
            # only (never up), floor to int, and reject at 0 — an
            # unproven strategy trading NOTHING is the conservative
            # reading of probation for indivisible contracts. The
            # P.70.A adaptive multiplier is deliberately not applied:
            # it is an edge-adaptation lever keyed to the equity
            # strategies' buckets, not a safety control.
            _fx_slot = self.slots.get(proposal.strategy_id)
            _fx_mult = 1.0
            if _fx_slot is not None:
                _fx_mult = _sleeve_risk_multiplier(
                    _fx_slot.strategy
                ) * _micro_throttle_multiplier(_fx_slot.strategy)
            _fx_gate = getattr(self, "conviction_gate", None)
            if _fx_gate is not None:
                try:
                    _fx_mult *= _fx_gate.risk_multiplier_for(
                        proposal.strategy_id
                    )
                except Exception as e:
                    log.warning("orch.probation_mult_err", err=str(e))
            if _fx_mult < 1.0:
                qty = int(qty * _fx_mult)
            # P.98 A1 — the notional caps trim a fixed qty too (scale-down
            # only): the EXPENSIVE-tier guardrail path used to hand the
            # executor 4-6x the PAPER cap and get rejected outright.
            _fx_binding = "fixed_qty"
            # P.98 review2 [C0] — trim at the price the plan STORES
            # (`round(entry, 2)` below): the executor ceilings multiply the
            # qty by that price, not by the raw proposal price.
            _fx_entry = round(float(bracket.entry_price or 0.0), 2)
            _fx_max_pos, _fx_headroom = self._notional_caps(
                proposal, ctx, plan_entry=_fx_entry
            )
            if _fx_entry > 0:
                from app.modules.risk.sizing import _fit_under_notional

                for _cap_name, _cap_val in (
                    ("position_value", _fx_max_pos),
                    ("exposure_headroom", _fx_headroom),
                ):
                    if _cap_val is None:
                        continue
                    _cap_qty = _fit_under_notional(qty, _fx_entry, _cap_val)
                    if _cap_qty < qty:
                        qty = _cap_qty
                        _fx_binding = f"fixed_qty:{_cap_name}"
            # P.100 C6 — and the LIVE ramp. The fixed-qty branch applied
            # every de-risk multiplier and both notional caps but never the
            # ramp PERCENTAGE, so in LIVE a fixed-quantity strategy sized
            # past the per-trade risk the ramp exists to impose. (The binary
            # ramp gate upstream still applies, so an unstarted ramp already
            # places nothing; this bounds a STARTED one.) Shrink-only.
            _fx_ramp = getattr(self, "_live_ramp_pct", None)
            _fx_pct = (
                _fx_ramp(proposal.strategy_id) if _fx_ramp is not None else None
            )
            if _fx_pct is not None and _fx_pct > 0 and qty > 0:
                _fx_equity = float(getattr(ctx, "equity", 0.0) or 0.0)
                _fx_dist = abs(_fx_entry - float(stop or 0.0))
                if _fx_equity > 0 and _fx_dist > 0:
                    from app.modules.risk.sizing import fit_under_risk

                    _risk_qty = fit_under_risk(
                        qty, _fx_dist, _fx_equity * float(_fx_pct)
                    )
                    if _risk_qty < qty:
                        qty = _risk_qty
                        _fx_binding = "fixed_qty:live_ramp_risk"
            if qty <= 0:
                log.info(
                    "orch.fixed_qty_derisked_to_zero",
                    strategy=proposal.strategy_id,
                    symbol=proposal.symbol,
                    mult=round(_fx_mult, 4),
                    binding=_fx_binding,
                )
                return None
            tier = classify_price_tier(bracket.entry_price)
            if proposal.side == "BUY":
                stop_limit = round(stop * (1.0 - 0.005), 2)
            else:
                stop_limit = round(stop * (1.0 + 0.005), 2)
            # P.98 C — per-plan platform hold ceiling (35 d for a MULTI_DAY
            # design when the operator's toggle is ON; 7 d otherwise).
            _fx_hold = self._resolve_hold(proposal, bracket)
            return OrderPlan(
                symbol=proposal.symbol,
                side=proposal.side,
                qty=qty,
                entry_price=round(bracket.entry_price, 2),
                stop_price=round(stop, 2),
                target_price=round(target, 2),
                stop_limit_price=stop_limit,
                max_hold_seconds=int(_fx_hold.applied_seconds or 0),
                price_tier=tier,
                atr_stop_mult=bracket.atr_stop_mult or 0.0,
                atr_target_mult=bracket.atr_target_mult or 0.0,
                hold_mult=1.0,
                binding_cap=_fx_binding,
            )

        # For fraction_equity / target_dollars, route through the
        # configured sizer. Per pivot plan §P.12.1 T1.A, the default
        # sizer is SmartSizer (vol-target + drawdown haircut + correlation
        # kill + cost-vs-edge gate); RiskSizer remains as a back-compat
        # fallback when settings.smart_sizer_enabled is False.
        equity = ctx.equity
        if proposal.size_hint.target_dollars is not None:
            # Target $-position → backsolve into per-trade-risk pct.
            # Approx: dollars / equity gives the fraction; risk per trade
            # is (entry-stop) * qty, where qty = dollars / entry.
            equity = max(equity, 1.0)
            risk_per_trade = (
                (proposal.size_hint.target_dollars / max(bracket.entry_price, 0.01))
                * abs(bracket.entry_price - stop)
            )
            risk_pct = max(0.0001, min(0.05, risk_per_trade / equity))
        else:
            risk_pct = float(proposal.size_hint.fraction_equity or 0.005)
        # P.98 A2 — the strategy's DESIGNED per-trade risk, captured BEFORE the
        # sleeve / probation / adaptive multipliers (SmartSizer applies those
        # itself via `risk_mult`, so the base must not carry them twice).
        designed_pct = float(risk_pct)

        # P.61 — make the sleeve-based risk controls actually bite. The sizer
        # historically IGNORED sleeve_pct entirely, so the DrawdownThrottle /
        # SleeveAllocator / LifecycleManager de-risking (all of which mutate
        # slot.strategy.sleeve_pct) was decorative — every strategy risked full
        # per-trade risk against the whole account. We scale risk by the sleeve
        # RELATIVE TO ITS BASE (the class default): at the base sleeve this is a
        # 1.0x no-op (the proven strategies keep their tuned sizing — we do NOT
        # shrink the only two that make money), and when the throttle cuts a
        # strategy's sleeve below base the position size shrinks proportionally.
        # Clamped to [0,1] so a reallocation ABOVE base never up-sizes beyond a
        # strategy's own per-trade risk (risk-control-first posture).
        slot = self.slots.get(proposal.strategy_id)
        # P.66 — the sleeve (P.61) × micro-throttle (P.63.D) de-risk multiplier,
        # computed ONCE and threaded explicitly to the sizer. We still fold it
        # into risk_pct (which drives the legacy RiskSizer fallback + the
        # SmartSizer cost-gate's estimated_qty), but it is ALSO passed as
        # `risk_mult` so the production SmartSizer actually shrinks the position
        # — historically SmartSizer sized off its fixed base_risk_per_trade_pct
        # and dropped risk_pct, making every sleeve-based de-risk decorative for
        # the real position SIZE. Default 1.0 = no-op (proven strategies keep
        # their tuned sizing).
        risk_mult = 1.0
        if slot is not None:
            risk_mult = _sleeve_risk_multiplier(slot.strategy) * _micro_throttle_multiplier(
                slot.strategy
            )
        # P.90 B6 — probation sizing: a seed-UNLOCKED strategy whose judged
        # record hasn't reached a demotable sample (n < 12) holds capital at
        # 0.25x until it earns (or loses) a real verdict. 1.0 for strategies
        # that genuinely cleared the graduation bar.
        gate = getattr(self, "conviction_gate", None)
        if gate is not None:
            try:
                risk_mult *= gate.risk_multiplier_for(proposal.strategy_id)
            except Exception as e:
                log.warning("orch.probation_mult_err", err=str(e))
        # P.70.A — fold in the learned adaptive context multiplier. It is a
        # strict no-op (1.0) until the learner has >=100 real closed trades, and
        # clamped to [0.5, 1.5] thereafter, so thin data can never swing live
        # sizing. Down-weights contexts (regime / hour / score / tag buckets)
        # that have lost money, up-weights those that have won — making the
        # bot's sizing actually adapt instead of staying static forever.
        learner = getattr(self, "adaptive_learner", None)
        if learner is not None:
            try:
                from datetime import datetime, timezone

                # Match the bucket keys to what becomes the trade's
                # signal_score / signal_tags / regime at submit (orchestrator
                # submit path: confidence*5, strat:+extra tags, ctx.regime), so
                # the multiplier QUERIES the same buckets on_trade_close ACCRUES.
                extra = getattr(proposal, "extra", None) or {}
                query_tags = [f"strat:{getattr(proposal, 'strategy_id', '?')}"]
                query_tags.extend(extra.get("tags", []) if isinstance(extra, dict) else [])
                risk_mult *= learner.safe_multiplier(
                    score=float(getattr(proposal, "confidence", None) or 0.0) * 5.0,
                    sector="UNKNOWN",
                    hour_minute=datetime.now(timezone.utc).strftime("%H:%M"),
                    # P.98 review2 [K3] — the ENFORCED regime only; an
                    # observed label never moves size (see the helper).
                    regime=_learner_regime_key(self, getattr(ctx, "regime", None)),
                    tags=query_tags,
                )
            except Exception as e:
                log.warning("orch.adaptive_mult_err", err=str(e))
        if slot is not None:
            risk_pct = risk_pct * risk_mult

        if atr is None or atr <= 0:
            atr = abs(bracket.entry_price - stop) / 2.0
        ring = ctx.market_data.rings.get(proposal.symbol) if ctx.market_data else None
        volumes = ring.volumes("5Min") if ring else []
        five_day_adv = (
            sum(volumes[-78 * 5 :]) / 5 if len(volumes) >= 78 * 5 else 1_000_000.0
        )

        # P.90 — thread the strategy's DESIGN through to the sizer. Before
        # this, RiskSizer discarded both the proposal's max_hold (replacing
        # it with the 90-140min intraday tier default — the "MULTI_DAY
        # strategies are 2-hour scalps" defect) and its absolute stop/target
        # (re-deriving 5-min-ATR levels clipped to ~1% tier caps). Tier
        # guardrails stay as clamps for INTRADAY strategies only; a
        # multi-day design keeps its wide catastrophe stop, and the sizer's
        # risk-based qty math then sizes AGAINST that wide stop.
        timeframe = "INTRADAY"
        if slot is not None:
            timeframe = str(
                getattr(slot.strategy, "timeframe", "INTRADAY") or "INTRADAY"
            ).upper()
        is_intraday = timeframe == "INTRADAY"
        has_levels = bracket.has_absolute_levels()

        # P.91 — LIVE ramp: the strategy's current week cap becomes the
        # sizer's BASE per-trade risk (SmartSizer.base_risk_pct_override; the
        # RiskSizer fallback takes min(risk_pct, cap)). None outside LIVE /
        # when the ramp is unset (the `<= 0` case never reaches here — the
        # _handle_proposal gate skipped it).
        _ramp_fn = getattr(self, "_live_ramp_pct", None)
        _ramp_pct = _ramp_fn(proposal.strategy_id) if _ramp_fn is not None else None
        base_override = _ramp_pct if (_ramp_pct is not None and _ramp_pct > 0) else None
        # P.98 A2 — honor the strategy's OWN SizeHint as a CUT-ONLY base.
        # SmartSizer sized every proposal at its configured base (1%) and
        # discarded the designed 0.5% (see the SizeHint.by_dollars memory:
        # the backsolved pct never reached the production path). The base
        # for this call becomes min(designed, LIVE ramp cap, sizer base) —
        # it can shrink a strategy to its design, never lift one above the
        # sizer's base. Guarded to the SmartSizer path; the legacy RiskSizer
        # fallback already sizes at risk_pct.
        if self._flag("honor_strategy_risk_pct"):
            try:
                from app.modules.risk.smart_sizer import SmartSizer as _SmartSizer

                if isinstance(self.sizer, _SmartSizer):
                    _sizer_base = float(
                        getattr(self.sizer, "base_risk_per_trade_pct", 0.0) or 0.0
                    )
                    _cands = [
                        c
                        for c in (designed_pct, base_override, _sizer_base)
                        if c is not None and c > 0
                    ]
                    if _cands:
                        base_override = min(_cands)
            except Exception as e:  # noqa: BLE001
                log.warning("orch.honor_risk_pct_err", err=str(e))
        if base_override is not None:
            risk_pct = min(risk_pct, base_override)

        # P.98 A1 / C / D — the notional caps, the per-plan hold ceiling and
        # the realized-record Kelly stats travel INTO the min-of-caps chain.
        _max_pos, _headroom = self._notional_caps(proposal, ctx)
        _hold = self._resolve_hold(proposal, bracket)
        # P.98 B1 — measured cost inputs for the cost-vs-edge gate.
        _ci = self._resolve_cost_inputs_for(
            proposal.symbol,
            bracket.entry_price,
            ctx,
            quote=await self._fresh_quote(proposal.symbol, ctx),
        )

        plan = await self._dispatch_sizer(
            proposal=proposal,
            bracket=bracket,
            stop=stop,
            atr=atr,
            risk_pct=risk_pct,
            risk_mult=risk_mult,
            equity=equity,
            five_day_adv=five_day_adv,
            ctx=ctx,
            stop_override=stop if has_levels else None,
            target_override=target if has_levels else None,
            max_hold_override=int(bracket.max_hold_seconds or 0) or None,
            apply_tier_guardrails=is_intraday or not has_levels,
            base_risk_pct_override=base_override,
            # P.100 C5 — the LIVE ramp ALSO binds as a ceiling after every
            # multiplier. `base_risk_pct_override` alone was a starting
            # point: vol_mult (clip 2.0 in LIVE) could double it.
            risk_pct_ceiling=_ramp_pct if (_ramp_pct or 0) > 0 else None,
            max_position_value=_max_pos,
            max_additional_notional=_headroom,
            max_hold_cap_seconds=_hold.cap_seconds,
            history=self._historical_stats_for(proposal.strategy_id),
            cost_inputs_resolved=_ci,
        )
        # P.98 review2 [C6] — carry the cost inputs the gate priced (WITH the
        # fresh quote) on the plan, so the persisted cost snapshot and the
        # submit audit record the measurement the decision used instead of
        # re-resolving without the quote (a wide book recorded as the cheap
        # default the gate never priced).
        if plan is not None and _ci is not None:
            with contextlib.suppress(Exception):
                plan.cost_inputs_resolved = _ci
        return plan

    def _live_ramp_pct(self, strategy_id: str) -> float | None:
        """P.91 — the LIVE ramp's per-trade risk pct for `strategy_id`.

        Returns None outside LIVE (no ramp semantics), 0.0 when LIVE and the
        ramp is missing/unstarted/pinned-zero (→ the caller skips), else the
        current week cap / override. Never raises."""
        try:
            mode = (getattr(self.executor, "mode", "") or "").upper()
        except Exception:
            mode = ""
        if mode != "LIVE":
            return None
        ramp = getattr(self, "live_ramp", None)
        if ramp is None:
            return 0.0
        try:
            return float(ramp.current_pct(strategy_id) or 0.0)
        except Exception as e:  # noqa: BLE001
            log.warning("orch.live_ramp_pct_err", strategy=strategy_id, err=str(e))
            return 0.0

    async def _dispatch_sizer(
        self,
        *,
        proposal: TradeProposal,
        bracket,
        stop: float,
        atr: float,
        risk_pct: float,
        equity: float,
        five_day_adv: float,
        ctx: PlatformCtx,
        risk_mult: float = 1.0,
        stop_override: float | None = None,
        target_override: float | None = None,
        max_hold_override: int | None = None,
        apply_tier_guardrails: bool = True,
        base_risk_pct_override: float | None = None,
        risk_pct_ceiling: float | None = None,
        max_position_value: float | None = None,
        max_additional_notional: float | None = None,
        max_hold_cap_seconds: int | None = None,
        history: Any = None,
        cost_inputs_resolved: Any = None,
    ) -> Any:
        """Dispatch to SmartSizer (preferred) or RiskSizer (back-compat).

        SmartSizer extends the 4-cap chain with vol-target + drawdown
        haircut + correlation kill + cost-vs-edge gate. Detected at
        runtime via class name so the orchestrator stays decoupled from
        which class is wired in lifespan.
        """
        from app.modules.risk.sizing import HistoricalStats, RiskSizer, SizerInputs
        from app.modules.risk.smart_sizer import SmartSizer

        if isinstance(self.sizer, SmartSizer):
            from app.modules.risk.cost_model import CostModelInputs
            from app.modules.risk.portfolio_state import (
                compute_book_correlation,
                compute_dd_from_peak,
                realized_vol_annualized,
            )
            from app.modules.risk.smart_sizer import SmartSizerInputs

            # Realized vol from candidate's recent closes (5-min bars).
            try:
                cand_closes = (
                    ctx.market_data.closes(proposal.symbol, timeframe="5Min")
                    if ctx.market_data
                    else []
                )
            except Exception:
                cand_closes = []
            realized_vol = realized_vol_annualized(cand_closes)

            # Drawdown from peak — read from the orchestrator's rolling
            # equity cache (P.14 F2). Empty list → no info → 0% DD,
            # which means no haircut applied.
            dd_pct = (
                compute_dd_from_peak(ctx.equity_history)
                if ctx.equity_history
                else 0.0
            )

            # Book correlation across currently-open trades. After P.14 F1,
            # ctx.open_positions is populated by _build_ctx from the trades
            # repo; we read closes per symbol from the MarketData ring
            # buffer.
            # P.60.A — Layer C: the correlation book is the union of
            # already-open positions AND symbols accepted earlier THIS
            # tick (_pending_open_symbols). Without the pending set, three
            # correlated mega-cap longs proposed in the same tick each saw
            # an empty book (none had filled yet) and all passed the
            # correlation_kill gate — the triple-down the audit found.
            book_symbols = set(ctx.open_positions) | self._pending_open_symbols
            book_closes: dict[str, list[float]] = {}
            if ctx.market_data is not None:
                for sym in book_symbols:
                    if sym == proposal.symbol:
                        continue
                    try:
                        closes = ctx.market_data.closes(sym, timeframe="5Min")
                    except Exception:
                        closes = []
                    if closes:
                        book_closes[sym] = closes
            book_corr = compute_book_correlation(
                candidate_closes=cand_closes,
                book_closes=book_closes,
            )

            # Cost-vs-edge inputs. Without a strategy-supplied edge
            # estimate, we infer one from the bracket's R:R using
            # confidence as a hit-rate proxy. SmartSizer skips the
            # cost-vs-edge gate when expected_edge_dollars <= 0.
            per_share_risk = abs(bracket.entry_price - stop)
            # P.90 review — `(target_price or 0.0) - entry` made the
            # target distance equal the FULL SHARE PRICE for ATR-relative
            # brackets (target_price=None on the momentum/calendar
            # strategies), inflating expected edge ~40-100x and turning
            # the cost-vs-edge gate decorative for exactly the high-churn
            # class it exists to filter. Prefer the absolute target,
            # else derive from ATR, else assume a conservative 1R.
            if bracket.target_price is not None:
                target_distance = abs(
                    bracket.target_price - bracket.entry_price
                )
            elif (bracket.atr_target_mult or 0.0) > 0 and atr > 0:
                target_distance = float(bracket.atr_target_mult) * atr
            else:
                target_distance = per_share_risk
            estimated_qty = max(1, int((risk_pct * equity) / max(per_share_risk, 0.01)))
            hit = max(0.05, min(0.95, proposal.confidence or 0.5))
            # P.98 A3 — per-share edge; SmartSizer prices it on the SIZED qty
            # so the cost gate compares EDGE and COST for the same order (the
            # legacy dollars below kept `estimated_qty`, ~half the sized qty).
            edge_per_share = hit * target_distance - (1.0 - hit) * per_share_risk
            expected_edge = edge_per_share * estimated_qty

            # P.91 — the CostModel's short-borrow / options-commission
            # layers were never switched on (is_short / is_options always
            # defaulted False, so a SELL entry's borrow cost never entered
            # the cost-vs-edge gate).
            _pextra = getattr(proposal, "extra", None) or {}
            cost_inputs = CostModelInputs(
                symbol=proposal.symbol,
                qty=estimated_qty,
                entry_price=bracket.entry_price,
                side=proposal.side,
                # P.98 B1 — MEASURED spread + ADV (quote → liquidity_ref →
                # conservative default), replacing the hardcoded 4.0 bps and
                # the ADV faked from a 1M-share ring fallback.
                spread_bps_p50_5min=(
                    cost_inputs_resolved.spread_bps
                    if cost_inputs_resolved is not None
                    else 4.0
                ),
                adv_5d_dollars=(
                    cost_inputs_resolved.adv_dollars
                    if cost_inputs_resolved is not None
                    else max(1.0, five_day_adv * bracket.entry_price)
                ),
                holding_days_estimate=max(
                    1, int(bracket.max_hold_seconds / 60 / 60 / 24)
                ),
                data_plan="BASIC",
                is_short=(proposal.side == "SELL"),
                is_options=bool(
                    isinstance(_pextra, dict) and _pextra.get("options")
                ),
            )

            return self.sizer.size(
                SmartSizerInputs(
                    symbol=proposal.symbol,
                    side=proposal.side,
                    entry_price=bracket.entry_price,
                    atr14=atr,
                    equity=equity,
                    five_day_adv_shares=five_day_adv,
                    # P.98 D — the strategy's realized record for the
                    # quarter-Kelly ceiling (empty → inactive, as before).
                    history=history if history is not None else HistoricalStats(),
                    realized_vol_20d_pct=realized_vol,
                    portfolio_dd_from_peak_pct=dd_pct,
                    correlation_with_book=book_corr,
                    cost_inputs=cost_inputs,
                    expected_edge_dollars=expected_edge,
                    # P.98 A3 — edge priced on the sized qty inside the gate.
                    expected_edge_per_share=edge_per_share,
                    risk_mult=risk_mult,
                    stop_price_override=stop_override,
                    target_price_override=target_override,
                    max_hold_seconds_override=max_hold_override,
                    apply_tier_guardrails=apply_tier_guardrails,
                    # P.91 — LIVE ramp week cap as the base per-trade risk.
                    base_risk_pct_override=base_risk_pct_override,
                    # P.100 C5 — ...and as a real ceiling after the
                    # multipliers, so nothing can lift the plan above it.
                    risk_pct_ceiling=risk_pct_ceiling,
                    # P.98 A1 — notional caps trim inside the chain.
                    max_position_value=max_position_value,
                    max_additional_notional=max_additional_notional,
                    # P.98 C — per-plan platform hold ceiling.
                    max_hold_cap_seconds=max_hold_cap_seconds,
                )
            )

        # Legacy fallback — fixed-fractional ad-hoc sizer.
        ad_hoc_sizer = RiskSizer(risk_per_trade_pct=risk_pct)
        return ad_hoc_sizer.size(
            SizerInputs(
                symbol=proposal.symbol,
                side=proposal.side,
                entry_price=bracket.entry_price,
                atr14=atr,
                equity=equity,
                five_day_adv_shares=five_day_adv,
                history=HistoricalStats(),
                stop_price_override=stop_override,
                target_price_override=target_override,
                max_hold_seconds_override=max_hold_override,
                apply_tier_guardrails=apply_tier_guardrails,
                # P.98 A1 / C — the caps + hold ceiling apply here too.
                max_position_value=max_position_value,
                max_additional_notional=max_additional_notional,
                max_hold_cap_seconds=max_hold_cap_seconds,
            )
        )

    # ──────────────────── P.98 sizing-chain helpers ────────────────────

    def _flag(self, name: str) -> bool:
        """Read a P.98 sizing flag; duck-typed test selves get the defaults."""
        flags = getattr(self, "sizing_flags", None) or {}
        return bool(flags.get(name, _DEFAULT_SIZING_FLAGS.get(name, True)))

    def _strategy_timeframe(self, strategy_id: str) -> str:
        slot = (getattr(self, "slots", None) or {}).get(strategy_id)
        if slot is None:
            return "INTRADAY"
        return str(
            getattr(slot.strategy, "timeframe", "INTRADAY") or "INTRADAY"
        ).upper()

    def _resolve_hold(self, proposal: TradeProposal, bracket: Any):
        """P.98 C — the registered hold → the applied hold under the per-plan
        platform cap (35 d for MULTI_DAY when the operator's toggle is ON,
        7 d otherwise). Returns a `risk.config.HoldResolution`."""
        from app.modules.risk.config import resolve_hold_cap

        try:
            reg = int(getattr(bracket, "max_hold_seconds", 0) or 0)
        except (TypeError, ValueError):
            reg = 0
        return resolve_hold_cap(
            reg or None,
            self._strategy_timeframe(proposal.strategy_id),
            honor_multi_day=self._flag("honor_registered_holds_multi_day"),
        )

    def _notional_caps(
        self,
        proposal: TradeProposal,
        ctx: PlatformCtx,
        *,
        plan_entry: float | None = None,
    ) -> tuple[float | None, float | None]:
        """P.98 A1 — `(max_position_value, max_additional_notional)` for this
        proposal, or `(None, None)` when no cap applies (DEMO, flag off,
        equity unknown — the executor ceilings then remain the only gate).

        PAPER mirrors `PaperExecutor._paper_ceilings_block` on equity less
        NOTIONAL_CAP_EQUITY_MARGIN (P.98 review 3): the per-position cap is
        PAPER_MAX_POSITION_VALUE_PCT × that equity, and the headroom is
        PAPER_MAX_EXPOSURE_RATIO × that equity minus the own book
        (open rows tagged with the executor's mode) minus the executor's
        untracked (persist-failed) notional minus the notional THIS
        orchestrator accepted earlier this tick (the executor reads
        persisted rows, which ctx.open_positions — read at tick start —
        cannot see yet). LIVE takes the operator's LiveCeilingConfig position
        cap (and max_qty_per_trade); the broker-position exposure check stays
        with the executor's LIVE gate. The executor ceilings stay as the
        backstop — if one fires after this, that is sizer/executor drift and
        the executor WARNs.
        """
        if not self._flag("notional_caps_enabled"):
            return (None, None)
        try:
            mode = str(getattr(self.executor, "mode", "") or "").upper()
        except Exception:  # noqa: BLE001
            return (None, None)
        try:
            equity = float(getattr(ctx, "equity", 0.0) or 0.0)
        except (TypeError, ValueError):
            return (None, None)
        if equity <= 0:
            return (None, None)
        # P.98 review 3 — price the caps on equity less a small staleness
        # margin. `ctx.equity` is the TICK-START account cache, while the
        # executor ceilings re-read the broker account at submit: a plan
        # trimmed to exactly the cap was rejected when equity dipped by a few
        # dollars in between ($85,000 → $84,990 refused an $8,500 order with
        # `cap:8499`). Shrink-only; the executor ceilings are unchanged.
        from app.modules.risk.config import NOTIONAL_CAP_EQUITY_MARGIN

        cap_equity = equity * (1.0 - NOTIONAL_CAP_EQUITY_MARGIN)
        try:
            entry = float(getattr(proposal.bracket, "entry_price", 0.0) or 0.0)
        except (TypeError, ValueError):
            entry = 0.0
        if mode == "PAPER":
            from app.modules.risk.config import (
                PAPER_MAX_EXPOSURE_RATIO,
                PAPER_MAX_POSITION_VALUE_PCT,
            )

            max_pos = PAPER_MAX_POSITION_VALUE_PCT * cap_equity
            own = 0.0
            for row in (getattr(ctx, "open_positions", None) or {}).values():
                if str(getattr(row, "source", "") or "").upper() != mode:
                    continue
                try:
                    own += abs(
                        int(getattr(row, "qty", 0) or 0)
                        * float(getattr(row, "entry_price", 0.0) or 0.0)
                    )
                except (TypeError, ValueError):
                    continue
            # Same-tick notional the tick-start book read cannot see. Two
            # sources track it and they OVERLAP: the executor's
            # `_live_pending_value` counts every submit this tick (including
            # an APPROVED HITL order dispatched before the strategies run),
            # while `_pending_open_notional` counts only the submits this
            # orchestrator made. Take the MAX — the sum would double-count a
            # strategy submit, and dropping either would understate.
            pending = 0.0
            for attr, obj in (
                ("_live_pending_value", self.executor),
                ("_pending_open_notional", self),
            ):
                v = getattr(obj, attr, 0.0)
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    pending = max(pending, float(v))
            # Orders the broker HAS but the book does not (a persist failure).
            # Disjoint from the rows; counted on top.
            v = getattr(self.executor, "_untracked_pending_value", 0.0)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                pending += float(v)
            headroom = PAPER_MAX_EXPOSURE_RATIO * cap_equity - own - pending
            return (max_pos, max(0.0, headroom))
        if mode == "LIVE":
            cfg = getattr(self, "live_ceiling_config", None)
            if cfg is None:
                return (None, None)
            try:
                max_pos = float(cfg.max_position_value(cap_equity))
            except Exception:  # noqa: BLE001
                return (None, None)
            try:
                max_qty = int(getattr(cfg, "max_qty_per_trade", 0) or 0)
            except (TypeError, ValueError):
                max_qty = 0
            # P.98 review2 [C0] — price `max_qty` at the entry the PLAN
            # carries (`plan_entry` from the fixed-qty path, else
            # `round_price`): the sizer divides this cap by that price, so a
            # raw $1.004 here vs a stored $1.00 there sized 1004 > max_qty.
            if plan_entry is not None and plan_entry > 0:
                px = float(plan_entry)
            elif entry > 0:
                from app.modules.risk.bracket_guard import round_price

                px = float(round_price(entry))
            else:
                px = 0.0
            if max_qty > 0 and px > 0:
                max_pos = min(max_pos, max_qty * px)
            return (max_pos, None)
        return (None, None)

    def _resolve_cost_inputs_for(
        self, symbol: str, entry_price: float, ctx: PlatformCtx, quote: Any = None
    ) -> Any:
        """P.98 B1 — measured (spread, ADV) for `symbol`, labelled by source.

        Replaces the two faked constants the live cost model was fed: a
        hardcoded 4.0 bps spread, and an ADV of `five_day_adv × entry` whose
        `five_day_adv` falls back to 1,000,000 SHARES on a thin ring (so an
        unknown $100 name looked like $100M ADV and earned the liquid-tier
        discount). Pure + never raises; `quote=None` simply means the caller
        had no fresh quote to offer (the sync snapshot path).
        """
        from app.modules.risk.cost_inputs import resolve_cost_inputs

        vols: list[float] | None = None
        closes: list[float] | None = None
        try:
            ring = ctx.market_data.rings.get(symbol) if ctx.market_data else None
            if ring is not None:
                vols = list(ring.volumes("5Min") or [])
                closes = list(ring.closes("5Min") or [])
        except Exception:  # noqa: BLE001 — a ring read must never break sizing
            vols, closes = None, None
        return resolve_cost_inputs(
            symbol,
            entry_price=entry_price,
            quote=quote,
            ring_volumes=vols,
            ring_closes=closes,
        )

    async def _fresh_quote(self, symbol: str, ctx: PlatformCtx) -> Any:
        """P.98 B1 — best-effort fresh quote for the cost inputs. Tolerates a
        missing / sync / raising `quote` (test doubles stub MarketData with a
        MagicMock); a failure just means "no measured spread"."""
        try:
            md = ctx.market_data
            if md is None:
                return None
            q = md.quote(symbol)
            if inspect.isawaitable(q):
                q = await q
            return q
        except Exception:  # noqa: BLE001
            return None

    def _historical_stats_for(self, strategy_id: str) -> Any:
        """P.98 D — `HistoricalStats` for the quarter-Kelly ceiling, built
        from the conviction evaluator's realized record. `last_pnls` is
        `list(primary) + list(baseline)` with `snapshot["n_primary"]` real
        fills; the primary slice is used alone once it clears the sizer's
        `kelly_min_trades`, else the combined series (R = avg_win/avg_loss is
        scale-invariant within a segment and quarter-Kelly absorbs the
        residual). Empty until the first conviction eval → the cap is
        inactive, exactly as before P.98."""
        from app.modules.risk.sizing import HistoricalStats

        if not self._flag("kelly_cap_enabled"):
            return HistoricalStats()
        gate = getattr(self, "conviction_gate", None)
        if gate is None:
            return HistoricalStats()
        try:
            series_all = [
                float(p)
                for p in (
                    (getattr(gate, "last_pnls", None) or {}).get(strategy_id) or []
                )
            ]
            snap = (getattr(gate, "snapshot", None) or {}).get(strategy_id) or {}
            n_primary = int(snap.get("n_primary") or 0)
        except Exception:  # noqa: BLE001
            return HistoricalStats()
        if not series_all:
            return HistoricalStats()
        try:
            min_n = int(getattr(self.sizer, "kelly_min_trades", 30) or 30)
        except (TypeError, ValueError):
            min_n = 30
        series = series_all[:n_primary] if (min_n > 0 and n_primary >= min_n) else series_all
        n = len(series)
        wins = [p for p in series if p > 0]
        losses = [-p for p in series if p < 0]
        return HistoricalStats(
            n_trades=n,
            win_rate=(len(wins) / n) if n else 0.0,
            avg_win=(sum(wins) / len(wins)) if wins else 0.0,
            avg_loss=(sum(losses) / len(losses)) if losses else 0.0,
        )

    def _plan_cost_inputs(self, plan: Any, ctx: PlatformCtx) -> Any:
        """P.98 review2 [C6] — the cost inputs the sizing path resolved WITH
        the fresh quote (carried on the plan), else the quote-less
        re-resolution (duck-typed plans, older plan objects). Only a real
        `ResolvedCostInputs` is trusted: a MagicMock plan's auto-attribute
        must never pass for a measurement."""
        from app.modules.risk.cost_inputs import ResolvedCostInputs

        ci = getattr(plan, "cost_inputs_resolved", None)
        if isinstance(ci, ResolvedCostInputs):
            return ci
        return self._resolve_cost_inputs_for(
            getattr(plan, "symbol", ""),
            float(getattr(plan, "entry_price", 0.0) or 0.0),
            ctx,
        )

    def _submit_audit_extras(
        self, proposal: TradeProposal, plan: Any, ctx: PlatformCtx
    ) -> dict[str, Any]:
        """P.98 — observability on STRATEGY_TRADE_SUBMITTED: which sizer cap
        bound (A1), the sized qty/notional, the hold-cap resolution (C —
        registered vs applied, its source, whether the cap truncated the
        design) and the observed vs enforced regime (F). Never raises."""
        out: dict[str, Any] = {}
        try:
            qty = int(getattr(plan, "qty", 0) or 0)
            entry = float(getattr(plan, "entry_price", 0.0) or 0.0)
            out["binding_cap"] = getattr(plan, "binding_cap", None)
            out["qty"] = qty
            out["notional"] = round(abs(qty * entry), 2)
        except Exception:  # noqa: BLE001
            pass
        try:
            hold = self._resolve_hold(proposal, proposal.bracket)
            applied = int(getattr(plan, "max_hold_seconds", 0) or 0)
            out["max_hold_seconds_registered"] = hold.registered_seconds
            out["max_hold_seconds_applied"] = applied or None
            out["hold_cap_seconds"] = hold.cap_seconds
            out["hold_cap_source"] = hold.source
            out["hold_truncated"] = bool(
                hold.registered_seconds
                and applied
                and applied < hold.registered_seconds
            )
        except Exception:  # noqa: BLE001
            pass
        try:
            out["regime_observed"] = getattr(ctx, "regime_observed", None)
            out["regime_enforced"] = getattr(ctx, "regime", None)
        except Exception:  # noqa: BLE001
            pass
        # P.98 B1 — WHERE the cost inputs came from ("quote" / the measured
        # liquidity reference / a conservative default). The VALUES feed the
        # persisted `cost_drag_bps`; these labels say whether that number was
        # measured or defaulted — the difference between a cost model and a
        # constant. Audit-only: they are not table columns.
        try:
            # P.98 review2 [C6] — the inputs the gate priced, not a
            # quote-less re-resolution.
            _ci = StrategyOrchestrator._plan_cost_inputs(self, plan, ctx)
            out["cost_spread_bps"] = round(_ci.spread_bps, 4)
            out["cost_spread_source"] = _ci.spread_source
            out["cost_adv_dollars"] = round(_ci.adv_dollars, 2)
            out["cost_adv_source"] = _ci.adv_source
        except Exception:  # noqa: BLE001
            pass
        return out

    async def _audit_skip(self, proposal: TradeProposal, *, reason: str) -> None:
        # P.51 — mirror every pipeline rejection into the thought trace
        # (the audit row is the durable record; the thought is the live
        # "what is it thinking" surface).
        self._think(
            f"{proposal.symbol} {proposal.side} proposal rejected: {reason}",
            strategy_id=proposal.strategy_id,
            kind="skip",
            symbol=proposal.symbol,
        )
        # P.98 A4 — per-reason skip counter since boot (surfaced on
        # /api/health/summary as `proposal_skips_since_boot`). Keyed by the
        # reason PREFIX so the buckets stay small; `executor_blocked:*`
        # keeps its second segment (paper_ceiling / wide_spread / …) because
        # that is exactly the split the operator needs to see.
        _sc = getattr(self, "skip_counts", None)
        if _sc is not None:
            try:
                _sc[_skip_bucket(reason)] += 1
            except Exception:  # noqa: BLE001
                pass
        if self.audit is None:
            return
        try:
            await self.audit.record(
                action="STRATEGY_PROPOSAL_SKIPPED",
                user="system",
                payload={
                    "strategy_id": proposal.strategy_id,
                    "tenant_id": proposal.tenant_id,
                    "symbol": proposal.symbol,
                    "side": proposal.side,
                    "reason": reason,
                    "confidence": proposal.confidence,
                    # P.101 C13 — one audit log spans DEMO/PAPER/LIVE; a
                    # skip row without its mode can't be attributed.
                    "mode": self._executor_mode() or None,
                },
            )
        except Exception as e:
            log.warning("orch.audit_skip_err", err=str(e))

    # ──────────────────────── P.51 thought helpers ────────────────────────

    def _think(
        self,
        text: str,
        *,
        strategy_id: str = "ENGINE",
        kind: str = "info",
        symbol: str | None = None,
    ) -> None:
        try:
            from app.modules.strategies.thought_trace import get_thought_trace

            get_thought_trace().record(strategy_id, kind, text, symbol=symbol)
        except Exception:
            pass

    def _think_engine_state(self, state: str | None) -> None:
        """Idle-state note for the BOT THINKING surface — answers "what
        is it thinking" even when the whole engine is paused/killed/
        asleep. Throttled: records on state CHANGE or once per 60s while
        the state persists. `state=None` means running (clears)."""
        try:
            import time as _t

            now = _t.monotonic()
            prev_state = getattr(self, "_engine_think_state", None)
            prev_ts = getattr(self, "_engine_think_ts", 0.0)
            if state is None:
                if prev_state is not None:
                    self._engine_think_state = None
                    self._think("engine running — strategies evaluating")
                return
            if state != prev_state or (now - prev_ts) >= 60.0:
                self._engine_think_state = state
                self._engine_think_ts = now
                self._think(state)
        except Exception:
            pass

    # ──────────────────────────── Fan-out to plugins ────────────────────────────

    async def fanout_fill(self, fill: Any) -> None:
        """Called by the executor when a fill arrives. Routes to the strategy
        that owns the trade."""
        trade = await self.executor.trades.get_by_alpaca_order_id(fill.order_id)
        if trade is None:
            return
        for slot in self.slots.values():
            if trade.id in slot.open_trade_ids:
                try:
                    await slot.strategy.on_fill(fill, await self._build_ctx())
                except Exception as e:
                    slot.error_count += 1
                    slot.last_error = f"on_fill: {e}"
                    log.warning(
                        "orch.on_fill_err",
                        strategy=slot.strategy.id,
                        err=str(e),
                    )
                return

    async def fanout_close(self, trade: Any) -> None:
        """Called when a trade closes. Routes to owning strategy + drops
        from open_trade_ids."""
        # P.70.A — feed the closed trade's realized outcome into the adaptive
        # learner (best-effort; never blocks the close path). Wired here, the
        # single central close fan-out, so EVERY closed trade accumulates.
        await self._adaptive_learn_from_close(trade)
        for slot in self.slots.values():
            if trade.id in slot.open_trade_ids:
                slot.open_trade_ids.discard(trade.id)
                try:
                    await slot.strategy.on_close(trade, await self._build_ctx())
                except Exception as e:
                    slot.error_count += 1
                    slot.last_error = f"on_close: {e}"
                    log.warning(
                        "orch.on_close_err",
                        strategy=slot.strategy.id,
                        err=str(e),
                    )
                return

    async def _adaptive_learn_from_close(self, trade: Any) -> None:
        """P.70.A — accumulate a closed trade into the AdaptiveLearner so the
        bot's context buckets (regime / hour-of-day / score / tags) learn from
        realized P&L instead of staying static forever. Best-effort: a learner
        bug can never break a trade close. ``per_factor_z={}`` because the
        per-factor breakdown is not persisted yet (the IC-tracker / factor
        auto-mute needs a separate breakdown-persistence change — see the P.70
        plan); the bucket WEIGHTS learn fully from the trade row alone."""
        learner = getattr(self, "adaptive_learner", None)
        if learner is None:
            return
        pnl = getattr(trade, "pnl", None)
        if pnl is None:
            return
        try:
            et = getattr(trade, "entry_time", None)
            hour_minute = et.strftime("%H:%M") if et is not None else "00:00"
            # P.98 review2 [K3] — accrue to the key the sizing query uses:
            # the trade's regime only while gates are ENFORCED; under
            # measure-only every close accrues to UNKNOWN (the row keeps its
            # observed label for attribution).
            regime = _learner_regime_key(
                self,
                getattr(trade, "regime", None)
                or getattr(trade, "regime_at_entry", None),
            )
            tags = list(getattr(trade, "signal_tags", None) or [])
            learner.on_trade_close(
                score=float(getattr(trade, "signal_score", None) or 0.0),
                sector="UNKNOWN",
                hour_minute=hour_minute,
                regime=regime,
                tags=tags,
                pnl=float(pnl),
                per_factor_z={},
                human_override=False,
            )
            await learner.persist()
        except Exception as e:
            log.warning("orch.adaptive_learn_err", err=str(e))

    # ──────────────────────────── Helpers ────────────────────────────

    def _cost_honest_snapshot(
        self, proposal: TradeProposal, plan: Any, ctx: PlatformCtx
    ) -> dict[str, Any]:
        """Build the cost-honest column snapshot for migration 0008's
        per-trade fields. Returns a dict suitable for trades_repo.update_fields.

        Per-trade columns populated:
          - expected_edge_dollars     (qty × R-expectation × confidence)
          - expected_costs_dollars    (CostModel slippage estimate)
          - cost_drag_bps             (bps of notional eaten by friction)
          - vol_target_mult           (SmartSizer's vol-multiplier the
                                       proposal sized at)
          - regime_at_entry           (ctx.regime snapshot at submit time)

        Best-effort: if anything is unavailable we return whatever subset
        we can populate; the migration columns are nullable so missing
        fields stay NULL.
        """
        try:
            from app.modules.risk.cost_model import CostModel, CostModelInputs
        except Exception:
            return {
                "regime_at_entry": ctx.regime
                or getattr(ctx, "regime_observed", None)
            }

        out: dict[str, Any] = {}
        # P.98 F — attribute to the observed regime under measure-only.
        _regime_stamp = ctx.regime or getattr(ctx, "regime_observed", None)
        if _regime_stamp:
            out["regime_at_entry"] = _regime_stamp
        if proposal.extra and "vol_mult" in proposal.extra:
            with contextlib.suppress(Exception):
                out["vol_target_mult"] = float(proposal.extra["vol_mult"])

        # Expected edge — use the same formula _dispatch_sizer used.
        try:
            entry = float(plan.entry_price)
            stop = float(plan.stop_price)
            target = float(plan.target_price)
            qty = int(plan.qty)
            per_share_risk = abs(entry - stop)
            target_distance = abs(target - entry)
            hit = max(0.05, min(0.95, proposal.confidence or 0.5))
            edge = (hit * target_distance - (1.0 - hit) * per_share_risk) * qty
            out["expected_edge_dollars"] = round(edge, 4)

            # CostModel estimate — same inputs as the sizer's gate.
            # P.98 review2 [C6] — the inputs the sizing path resolved WITH the
            # fresh quote (carried on the plan); a plan without them
            # re-resolves from the ring + the measured liquidity reference.
            # NOTE: only real TradeModel COLUMNS may enter `out` — the
            # caller splats it into `update_fields`, and one unknown key
            # would raise and the surrounding try/except would silently
            # drop the WHOLE cost-honest writeback (edge, costs,
            # cost_drag_bps, regime_at_entry) for every trade. The
            # resolved inputs' SOURCE labels are observability, not
            # columns, so they ride the submit audit payload instead
            # (see `_submit_audit_extras`).
            _ci_snap = StrategyOrchestrator._plan_cost_inputs(self, plan, ctx)
            _pextra = getattr(proposal, "extra", None) or {}
            cost_inputs = CostModelInputs(
                symbol=plan.symbol,
                qty=qty,
                entry_price=entry,
                side=plan.side,
                # P.98 B1 — the persisted `cost_drag_bps` read 12.0 on every
                # row because these two inputs were constants: a 4.0 bps
                # spread and an ADV faked as exactly 100x the order notional
                # (so impact was always 1% of ADV = 2 bps, for every symbol).
                spread_bps_p50_5min=_ci_snap.spread_bps,
                adv_5d_dollars=_ci_snap.adv_dollars,
                holding_days_estimate=max(
                    1, int(plan.max_hold_seconds / 60 / 60 / 24)
                ),
                data_plan="BASIC",
                # P.91 — mirror the sizer-gate flags.
                is_short=(str(plan.side).upper() == "SELL"),
                is_options=bool(
                    isinstance(_pextra, dict) and _pextra.get("options")
                ),
            )
            cost = CostModel().estimate(cost_inputs)
            out["expected_costs_dollars"] = round(
                cost.expected_total_cost_dollars, 4
            )
            out["cost_drag_bps"] = round(cost.expected_total_cost_bps, 4)
        except Exception:
            # Plan / proposal shape mismatch — keep what we have.
            pass

        return out

    # ──────────────────────────── T1.D HITL ────────────────────────────
    #
    # When a strategy declares requires_hitl=True, every proposal it emits
    # is parked in `pending_review` instead of being submitted. The
    # orchestrator polls for APPROVED rows on subsequent ticks and
    # re-dispatches them through the same proposal pipeline (with a marker
    # in `extra._hitl_review_id` so the gate doesn't loop infinitely).

    async def _park_for_hitl(
        self, slot: StrategySlot, proposal: TradeProposal
    ) -> int | None:
        """Persist the proposal in pending_review; return review_id."""
        if self.db is None:
            log.warning(
                "orch.hitl_park_no_db",
                strategy=slot.strategy.id,
                symbol=proposal.symbol,
            )
            return None
        from app.db.repos.pending_review_repo import PendingReviewRepo

        repo = PendingReviewRepo(self.db)
        try:
            review_id = await repo.create(
                tenant_id=proposal.tenant_id or self.tenant_id,
                strategy_id=proposal.strategy_id,
                symbol=proposal.symbol,
                side=proposal.side,
                proposal_json=_serialize_proposal(proposal),
                rationale=proposal.rationale,
                confidence=proposal.confidence,
                # P.101 B3 — stamp the mode the proposal was made in, so an
                # approval can never be dispatched into a different mode
                # (a PAPER proposal approved after a switch to LIVE).
                extra_json={
                    **dict(proposal.extra or {}),
                    "mode": self._executor_mode() or None,
                },
                window_seconds=int(
                    getattr(slot.strategy, "hitl_window_seconds", 900)
                ),
                proposed_at=proposal.proposed_at,
            )
        except Exception as e:
            log.warning(
                "orch.hitl_park_err",
                strategy=slot.strategy.id,
                err=str(e),
            )
            return None

        log.info(
            "orch.hitl_parked",
            strategy=slot.strategy.id,
            symbol=proposal.symbol,
            review_id=review_id,
        )
        if self.audit is not None:
            with contextlib.suppress(Exception):
                await self.audit.record(
                    action="HITL_REVIEW_REQUESTED",
                    user="system",
                    payload={
                        "review_id": review_id,
                        "strategy_id": proposal.strategy_id,
                        "tenant_id": proposal.tenant_id,
                        "symbol": proposal.symbol,
                        "side": proposal.side,
                        "rationale": proposal.rationale,
                        "confidence": proposal.confidence,
                        "mode": self._executor_mode() or None,
                    },
                )
        if self.broadcaster is not None:
            self.broadcaster.publish(
                "OVERRIDES",  # reuse existing topic; UI panels filter on event type
                {
                    "event": "HITL_REVIEW_REQUESTED",
                    "review_id": review_id,
                    "strategy_id": proposal.strategy_id,
                    "symbol": proposal.symbol,
                    "side": proposal.side,
                    "ts": datetime.now(UTC).isoformat(),
                },
            )
        return review_id

    def _executor_mode(self) -> str:
        """P.101 B3 — the executor's trading mode, upper-cased; "" when the
        executor carries no string mode (test doubles, dashboard-only)."""
        m = getattr(self.executor, "mode", None)
        return m.upper() if isinstance(m, str) else ""

    async def _dispatch_approved_reviews(self) -> int:
        """Pick up APPROVED rows from pending_review and re-dispatch
        through the normal proposal pipeline. Returns count dispatched."""
        if self.db is None:
            return 0
        from sqlalchemy import select

        from app.db.models import PendingReviewModel
        from app.db.repos.pending_review_repo import PendingReviewRepo

        repo = PendingReviewRepo(self.db)

        # Refresh equity cache so the re-dispatched proposal sees a non-zero
        # equity even when this method is invoked outside the tick loop
        # (e.g. integration tests that drive HITL approval directly). The
        # tick loop refreshes before calling us; this is idempotent.
        try:
            await self._refresh_account_cache()
        except Exception as e:
            # P.41.G G7 — surface refresh failures in default-INFO logs.
            log.warning("orch.hitl_dispatch_refresh_err", err=str(e))

        # Expire stale parks first so the operator's "approve" race vs
        # auto-expire still resolves cleanly.
        try:
            await repo.expire_stale()
        except Exception as e:
            # P.41.G G7 — same rationale: silent HITL bookkeeping
            # failures shouldn't hide behind .debug().
            log.warning("orch.hitl_expire_err", err=str(e))

        async with self.db.session() as s:
            r = await s.execute(
                select(PendingReviewModel).where(
                    PendingReviewModel.tenant_id == self.tenant_id,
                    PendingReviewModel.decision == "APPROVED",
                )
            )
            approved = list(r.scalars().all())
            log.debug(
                "orch.hitl_dispatch_query",
                found=len(approved),
                tenant=self.tenant_id,
            )

        dispatched = 0
        DISPATCH_MARKER = "[dispatched]"
        for row in approved:
            # Skip rows we've already dispatched — marker is appended to
            # `decided_reason` after a successful re-dispatch.
            if row.decided_reason and DISPATCH_MARKER in row.decided_reason:
                log.debug("orch.hitl_dispatch_skip_marker", review_id=int(row.id))
                continue
            slot = self.slots.get(row.strategy_id)
            if slot is None or not slot.enabled:
                log.debug(
                    "orch.hitl_dispatch_skip_slot",
                    review_id=int(row.id),
                    strategy=row.strategy_id,
                    has_slot=slot is not None,
                    enabled=getattr(slot, "enabled", None) if slot else None,
                )
                continue
            try:
                proposal = _deserialize_proposal(
                    row.proposal_json or {},
                    review_id=int(row.id),
                )
            except Exception as e:
                log.warning(
                    "orch.hitl_dispatch_decode_err",
                    review_id=int(row.id),
                    err=str(e),
                )
                continue

            # P.66 (A3) — enforce the review's decision window at DISPATCH
            # time. expire_stale() (above) only flips PENDING rows, so an
            # operator "approve" that lands after the window — or in the
            # inter-tick gap while the row was still PENDING-and-past-window —
            # would otherwise dispatch a stale trade decision. Flip such a row
            # to the terminal EXPIRED state and skip it.
            win = getattr(row, "decision_window_until", None)
            if win is not None and datetime.now(UTC).replace(tzinfo=None) > win:
                async with self.db.session() as s:
                    obj = await s.get(PendingReviewModel, int(row.id))
                    if obj is not None and obj.decision == "APPROVED":
                        obj.decision = "EXPIRED"
                        obj.decided_reason = (
                            (obj.decided_reason or "") + " [expired_after_window]"
                        ).strip()
                        await s.commit()
                self._think(
                    f"APPROVED {getattr(proposal, 'symbol', '?')} EXPIRED — "
                    f"approved after its review window; not submitted",
                    strategy_id=getattr(row, "strategy_id", "ENGINE"),
                    kind="skip",
                    symbol=getattr(proposal, "symbol", None),
                )
                continue

            # P.101 B3 — an approval dispatches only in the mode its proposal
            # was made in. An unstamped (pre-p50.1) row is refused in LIVE
            # (every such row is long past its 15-minute window anyway).
            _extra = row.extra_json if isinstance(row.extra_json, dict) else {}
            _stamped = str(_extra.get("mode") or "").upper()
            _current = self._executor_mode()
            _mismatch = (
                (_stamped and _current and _stamped != _current)
                or (not _stamped and _current == "LIVE")
            )
            if _mismatch:
                _tag = "[mode_mismatch]" if _stamped else "[mode_unstamped]"
                async with self.db.session() as s:
                    obj = await s.get(PendingReviewModel, int(row.id))
                    if obj is not None and obj.decision == "APPROVED":
                        obj.decision = "EXPIRED"
                        obj.decided_reason = (
                            (obj.decided_reason or "") + f" {_tag}"
                        ).strip()
                        await s.commit()
                log.warning(
                    "orch.hitl_dispatch_mode_refused",
                    review_id=int(row.id),
                    proposed_in=_stamped or None,
                    current=_current or None,
                )
                self._think(
                    f"APPROVED {getattr(proposal, 'symbol', '?')} NOT submitted — "
                    f"proposed in {_stamped or 'an unknown mode'}, engine is now {_current}",
                    strategy_id=getattr(row, "strategy_id", "ENGINE"),
                    kind="skip",
                    symbol=getattr(proposal, "symbol", None),
                )
                continue

            # Review round 2 — probe the book read BEFORE consuming the row:
            # `_handle_proposal` returns NORMALLY (audit-skip) when
            # `list_open()` fails, which would have silently eaten the
            # operator's approval (marked [dispatched], never submitted,
            # never retried, still shown APPROVED). Leave the row APPROVED
            # for the next tick instead — bounded by its decision window,
            # enforced above.
            trades_repo = getattr(self.executor, "trades", None)
            if trades_repo is not None:
                try:
                    await trades_repo.list_open()
                except Exception as e:  # noqa: BLE001 — transient DB read
                    log.warning(
                        "orch.hitl_dispatch_deferred_book_read",
                        review_id=int(row.id),
                        err=str(e),
                    )
                    self._think(
                        f"APPROVED {getattr(proposal, 'symbol', '?')} deferred "
                        f"— book read failed; retrying next tick",
                        strategy_id=getattr(row, "strategy_id", "ENGINE"),
                        kind="skip",
                        symbol=getattr(proposal, "symbol", None),
                    )
                    continue

            # P.101 review 9 — the same for the executor's saved guards
            # (review 8 G2). While they cannot be read, submit() refuses every
            # PAPER/LIVE entry (entry_guard:guards_unread) and
            # `_handle_proposal` returns normally, so the approval was
            # consumed just like the book-read skip above. Re-read them first
            # and leave the row APPROVED while the read still fails. DEMO and
            # store-less executors have no guard key; nothing is deferred.
            _hydrate = getattr(self.executor, "hydrate_guards", None)
            if callable(_hydrate):
                try:
                    _res = _hydrate()
                    if inspect.isawaitable(_res):
                        await _res
                except Exception as e:  # noqa: BLE001 — judged by the flag below
                    log.warning(
                        "orch.hitl_dispatch_guard_read_err",
                        review_id=int(row.id),
                        err=str(e),
                    )
                _gkey = getattr(self.executor, "_guards_key", None)
                if (
                    getattr(self.executor, "_guards_loaded", True) is False
                    and callable(_gkey)
                    and _gkey() is not None
                ):
                    log.warning(
                        "orch.hitl_dispatch_deferred_guards_unread",
                        review_id=int(row.id),
                    )
                    self._think(
                        f"APPROVED {getattr(proposal, 'symbol', '?')} deferred "
                        f"— saved executor guards unreadable; retrying next tick",
                        strategy_id=getattr(row, "strategy_id", "ENGINE"),
                        kind="skip",
                        symbol=getattr(proposal, "symbol", None),
                    )
                    continue

            # Mark consumed BEFORE dispatch so a slow / failed dispatch
            # doesn't re-fire next tick.
            async with self.db.session() as s:
                obj = await s.get(PendingReviewModel, int(row.id))
                if obj is None or obj.decision != "APPROVED":
                    continue
                obj.decided_reason = (
                    (obj.decided_reason or "") + " " + DISPATCH_MARKER
                ).strip()
                await s.commit()

            # Pop the dedupe entry left by the original park so re-dispatch
            # is not blocked as "superseded by self" (same confidence).
            self._symbol_proposal_dedupe.pop(
                (proposal.symbol, proposal.side), None
            )

            try:
                await self._handle_proposal(slot, proposal)
                dispatched += 1
            except Exception as e:
                log.warning(
                    "orch.hitl_dispatch_err",
                    review_id=int(row.id),
                    err=str(e),
                )
                # P.64.C — the review was already marked consumed (above) to
                # prevent a double-submit, so a dispatch failure silently loses
                # the operator's APPROVED trade. Audit it (+ surface in LIVE
                # DECISIONS) so the lost approval is visible.
                if self.audit is not None:
                    try:
                        await self.audit.record(
                            action="HITL_DISPATCH_FAILED",
                            user="system",
                            payload={
                                "review_id": int(row.id),
                                "strategy_id": getattr(row, "strategy_id", None),
                                "symbol": getattr(proposal, "symbol", None),
                                "side": getattr(proposal, "side", None),
                                "error": str(e)[:200],
                            },
                        )
                    except Exception:
                        log.warning("orch.hitl_dispatch_audit_err", exc_info=True)
                self._think(
                    f"APPROVED {getattr(proposal, 'symbol', '?')} dispatch FAILED "
                    f"— trade not submitted ({str(e)[:80]})",
                    strategy_id=getattr(row, "strategy_id", "ENGINE"),
                    kind="skip",
                    symbol=getattr(proposal, "symbol", None),
                )
                # P.66 (A2) — the row was marked [dispatched] before submit to
                # prevent a double-fire; a dispatch failure would otherwise leave
                # it APPROVED + [dispatched] forever — skipped every tick AND
                # misleadingly shown as APPROVED in the review pane. Close it out
                # to the terminal EXPIRED state with the failure reason (the
                # HITL_DISPATCH_FAILED audit above carries the full detail), so a
                # lost approval is a visible terminal state, not a silent zombie.
                try:
                    async with self.db.session() as s:
                        obj = await s.get(PendingReviewModel, int(row.id))
                        if obj is not None and obj.decision == "APPROVED":
                            obj.decision = "EXPIRED"
                            obj.decided_reason = (
                                (obj.decided_reason or "")
                                + f" [dispatch_failed:{str(e)[:80]}]"
                            ).strip()
                            await s.commit()
                except Exception:
                    log.warning("orch.hitl_dispatch_finalize_err", exc_info=True)
        return dispatched

    def _build_capability_ctx(self) -> PlatformCtx:
        """Lightweight synchronous ctx for `register()` capability checks.
        Equity / open_positions / equity_history are intentionally empty —
        register() only consumes `ctx.has(...)` which depends on the wired
        clients, not on runtime state.
        """
        return PlatformCtx(
            tenant_id=self.tenant_id,
            now=datetime.now(UTC),
            equity=0.0,
            open_positions={},
            regime=None,
            market_data=self.md,
            anthropic=self.anthropic,
            finnhub=self.finnhub,
            edgar=self.edgar,
            event_router=self.event_router,
            db=self.db,
            audit_logger=self.audit,
            engine_state_repo=self.engine_state_repo,
        )

    @staticmethod
    def _index_open_rows(rows: Any, mode: Any) -> dict[str, Any]:
        """P.98 review 3 — the tick's `open_positions`: one row per symbol,
        and another source's row never hides THIS book's own row.

        `list_open()` returns OPEN rows from every source. Keyed by symbol
        alone, a RECONCILED row from another install (or a stale row from
        another mode) on a symbol this book also holds could overwrite the
        own row; the own-book filters downstream (`_notional_caps`) then
        dropped it, the headroom read higher than the book really was, and
        the executor refused the order with `exposure:`. With no own row for a
        symbol the behaviour is unchanged (the last row read is kept)."""
        own = str(mode or "").upper()
        out: dict[str, Any] = {}
        for row in rows or ():
            sym = getattr(row, "symbol", None)
            if sym is None:
                continue
            prev = out.get(sym)
            if (
                prev is not None
                and own
                and str(getattr(prev, "source", "") or "").upper() == own
                and str(getattr(row, "source", "") or "").upper() != own
            ):
                continue
            out[sym] = row
        return out

    async def _build_ctx(self) -> PlatformCtx:
        """Build a fresh `PlatformCtx` for this tick.

        P.14 F1+F2: populates `open_positions` from the trades repo and
        `equity_history` from the orchestrator's rolling cache so
        `SmartSizer`'s correlation_with_book + drawdown_haircut fire
        with real data at runtime (not the empty-dict fictions they
        used to consume).
        """
        # Open positions: read live from trades repo so SmartSizer's
        # correlation kill sees current book.
        open_positions: dict[str, Any] = {}
        book_read_ok = True
        if self.executor is not None and getattr(self.executor, "trades", None):
            try:
                rows = await self.executor.trades.list_open()
                open_positions = StrategyOrchestrator._index_open_rows(
                    rows, getattr(self.executor, "mode", None)
                )
            except Exception:
                # Repo failure shouldn't kill the tick; fall back to empty
                # (degrades to no-correlation-kill, same as before fix).
                # P.97 post-ship audit — but flag it: an empty book and a
                # FAILED read are different facts (entries fail CLOSED).
                book_read_ok = False
                log.warning("orch.open_positions_load_err", exc_info=True)

        # Equity: prefer the cached snapshot from the broker; fall back to
        # MarketData's last_equity hint or 0 if unavailable.
        equity = self._cached_equity
        if equity <= 0:
            try:
                if self.md is not None and hasattr(self.md, "_last_equity"):
                    equity = float(self.md._last_equity or 0.0)
            except Exception:
                pass

        # P.98 F — the detector loop's reading is ALWAYS observed; it is
        # ENFORCED (i.e. the registered regime whitelists/blacklists fire)
        # only when the operator flips `regime_enforce_gates` (measure-only
        # first, Sep 9 2026). Before P.98 nothing ever wrote the history, so
        # `regime` was None in production either way.
        regime_observed = (
            self.regime_history.current
            if self.regime_history is not None
            else None
        )
        regime = (
            regime_observed
            if getattr(self, "regime_enforce_gates", False)
            else None
        )
        return PlatformCtx(
            tenant_id=self.tenant_id,
            now=datetime.now(UTC),
            equity=equity,
            open_positions=open_positions,
            regime=regime,
            regime_observed=regime_observed,
            market_data=self.md,
            anthropic=self.anthropic,
            finnhub=self.finnhub,
            edgar=self.edgar,
            event_router=self.event_router,
            db=self.db,
            audit_logger=self.audit,
            engine_state_repo=self.engine_state_repo,
            book_read_ok=book_read_ok,
            equity_history=list(self._equity_history),
        )

    async def _refresh_account_cache(self) -> None:
        """Pull latest equity from the broker and append to the rolling
        history. Called once per tick (cheap — broker has cached value)."""
        if self.executor is None or getattr(self.executor, "alpaca", None) is None:
            return
        try:
            account = await self.executor.alpaca.get_account()
            self._cached_equity = float(account.equity)
            self._equity_history.append(self._cached_equity)
            # P.91 — LIVE broker-read stall RECOVERY: if a stall was audited
            # CRITICAL, close the episode loudly so the badge/alert clears.
            if self._acct_fail_since is not None:
                if self._acct_stalled_audited and self.audit is not None:
                    try:
                        await self.audit.record(
                            action="LIVE_BROKER_READ_RECOVERED",
                            user="system",
                            payload={
                                "stalled_for_s": round(
                                    time.monotonic() - self._acct_fail_since, 1
                                ),
                                "equity": self._cached_equity,
                            },
                        )
                    except Exception as e:  # noqa: BLE001
                        log.warning("orch.broker_recovered_audit_err", err=str(e))
                self._acct_fail_since = None
                self._acct_stalled_audited = False
        except Exception:
            # Broker hiccup — keep the previous cache. Don't crash the tick.
            log.debug("orch.account_cache_refresh_err", exc_info=True)
            # P.91 — in LIVE a PERSISTENT failure (>10 min) is CRITICAL:
            # sizing/margin/PDT all read the live account, and every LIVE
            # submit fails safe on the same read — the bot is silently
            # dark. Audit ONCE per episode (LIVE_BROKER_READ_STALLED); the
            # recovery above closes it. PAPER/DEMO keep the P.77.0 fallback.
            try:
                _mode = (getattr(self.executor, "mode", "") or "").upper()
            except Exception:
                _mode = ""
            if _mode == "LIVE":
                now_m = time.monotonic()
                if self._acct_fail_since is None:
                    self._acct_fail_since = now_m
                elif (
                    not self._acct_stalled_audited
                    and now_m - self._acct_fail_since > LIVE_BROKER_STALL_S
                ):
                    self._acct_stalled_audited = True
                    log.error(
                        "orch.live_broker_read_stalled",
                        stalled_for_s=round(now_m - self._acct_fail_since, 1),
                    )
                    if self.audit is not None:
                        try:
                            await self.audit.record(
                                action="LIVE_BROKER_READ_STALLED",
                                user="system",
                                payload={
                                    "stalled_for_s": round(
                                        now_m - self._acct_fail_since, 1
                                    ),
                                    "note": (
                                        "live account unreadable for >10 min "
                                        "— every LIVE order fails safe; "
                                        "check Alpaca / network"
                                    ),
                                },
                            )
                        except Exception as e:  # noqa: BLE001
                            log.warning("orch.broker_stalled_audit_err", err=str(e))
            # P.77.0 — but a PERSISTENT failure from boot leaves the cache at
            # its 0.0 initial value, which zeroes fraction-of-equity sizing
            # and silently stalls every strategy. Fill the void (and ONLY the
            # void — never override a real cached value) from the last
            # persisted account-equity snapshot. DEMO/PAPER only: the wiring
            # layer passes equity_curve_repo=None in LIVE.
            if self._cached_equity <= 0 and self.equity_curve_repo is not None:
                try:
                    # P.91 Batch 5 review — scope to this engine's mode so a
                    # DEMO row can never seed PAPER sizing (one DB file
                    # serves all three modes).
                    # The orchestrator has no `mode` of its own — the
                    # EXECUTOR carries it (the same source every other mode
                    # check in this file uses). Tolerant of a repo double
                    # that predates the kwarg.
                    _m = (getattr(self.executor, "mode", "") or "").upper() or None
                    try:
                        latest = await self.equity_curve_repo.latest_account_equity(
                            mode=_m
                        )
                    except TypeError:
                        latest = await self.equity_curve_repo.latest_account_equity()
                except Exception:
                    latest = None
                if latest is not None and float(latest[0]) > 0:
                    self._cached_equity = float(latest[0])
                    self._equity_history.append(self._cached_equity)
                    if not self._equity_fallback_logged:
                        self._equity_fallback_logged = True
                        log.warning(
                            "orch.equity_fallback_last_known",
                            equity=self._cached_equity,
                            as_of=str(latest[1]),
                            note=(
                                "broker account read failing — sizing from "
                                "the last persisted equity snapshot until "
                                "the broker recovers"
                            ),
                        )

    @staticmethod
    def _is_rth_wallclock() -> bool:
        """The hardcoded weekday 9:30–16:00 ET check — the FALLBACK when no
        fresh broker clock is available. Knows nothing about holidays or
        early closes (P.90 C3)."""
        now_et = datetime.now(UTC).astimezone(ET)
        if now_et.weekday() >= 5:
            return False
        t = now_et.time()
        return RTH_OPEN <= t <= RTH_CLOSE

    def _is_rth(self) -> bool:
        """P.90 C3 — prefer the broker's REAL market clock (holiday +
        early-close aware; refreshed each tick, trusted for 5 min) over the
        hardcoded wall-clock check, which trades all day on holidays and
        keeps going 3 hours past a 13:00 early close."""
        clk = getattr(self, "_market_clock", None)
        ts = getattr(self, "_market_clock_ts", 0.0)
        if clk is not None and (time.monotonic() - ts) < 300.0:
            try:
                return bool(clk.is_open)
            except Exception:
                pass
        return self._is_rth_wallclock()

    async def _refresh_market_clock(self) -> None:
        """P.90 C3 — refresh the broker market clock (~60s cache; consulted
        by `_is_rth` + the EOD pass within the same tick). Best-effort: a
        broker without clock support (DemoBroker, test doubles) or an API
        error simply leaves the wall-clock fallback in charge."""
        if (
            self._market_clock is not None
            and (time.monotonic() - self._market_clock_ts) < 60.0
        ):
            return
        getter = getattr(
            getattr(self.executor, "alpaca", None), "get_clock", None
        )
        if getter is None:
            return
        try:
            clk = await getter()
        except Exception as e:
            log.warning("orch.market_clock_err", err=str(e))
            return
        if clk is not None:
            self._market_clock = clk
            self._market_clock_ts = time.monotonic()
            # P.90 review — thread the REAL next close to the executor so
            # its day-vs-GTC TIF chooser stops hardcoding 16:00 ET: on an
            # early-close day (13:00) a hold crossing the real close was
            # classified intraday, its day-TIF legs died at 13:00, and
            # the position rode the holiday gap naked (the LUNR class).
            try:
                self.executor.next_close_utc = getattr(
                    clk, "next_close", None
                )
            except Exception:
                pass
