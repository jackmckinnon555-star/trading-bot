"""Strategy plugin interface — the core abstraction of the multi-strategy
trading platform (per pivot plan §P.2.1, §P.2.2).

Every strategy is a self-contained plugin that emits `TradeProposal` events.
The platform owns broker, risk, audit, sizing, and ML feedback uniformly.
A strategy plugin should know NOTHING about Alpaca, the database, or the
WebSocket broadcaster — it talks to those services exclusively via
`PlatformCtx`.

This decoupling is what makes the platform:
  - Testable (mock PlatformCtx; no broker/DB needed for unit tests).
  - Tenant-safe (PlatformCtx carries `tenant_id`; strategies can't leak).
  - Hot-pluggable (add a new strategy by writing one file).
  - SaaS-monetizable (each plugin's track record is a sellable artifact).

Per-strategy capabilities a strategy declares via metadata:
  - `id`              stable identifier (used as IC key, audit subject, sleeve key)
  - `sleeve_pct`      default fraction of total equity (allocator may override)
  - `timeframe`       INTRADAY / EVENT_DRIVEN / MULTI_DAY (orchestrator
                       schedules emit_proposals accordingly)
  - `requires`        list of capability strings (e.g. "alpaca", "anthropic",
                       "options_chain", "edgar"); orchestrator skips when missing
"""
from __future__ import annotations

import contextlib
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import (
    Any,
    Literal,
    Protocol,
    runtime_checkable,
)

Side = Literal["BUY", "SELL"]
Timeframe = Literal["INTRADAY", "EVENT_DRIVEN", "MULTI_DAY"]


# ──────────────────────────── Sizing hint ────────────────────────────
#
# Strategies do NOT compute share quantities. They emit a SizeHint that
# the platform's RiskHarness translates into a final qty using the
# operator's per-tenant equity, daily-risk caps, ADV liquidity, and
# correlation cap. This is what makes the platform CAPITAL-AGNOSTIC: a
# `fraction_equity=0.005` proposal yields 5 shares at $5k equity and
# 5,000 shares at $5M equity from the same code path.


@dataclass(slots=True, frozen=True)
class SizeHint:
    """One of the three fields must be set; the others must be None.

    `fraction_equity`     fraction of total equity at risk (e.g. 0.005 = 0.5%)
    `target_dollars`      a fixed-dollar position (rare; for fixed-grid plays)
    `fixed_qty`           caller computed exact qty (advanced; bypasses sizer)
    """
    fraction_equity: float | None = None
    target_dollars: float | None = None
    fixed_qty: int | None = None

    def __post_init__(self) -> None:
        n_set = sum(
            1 for v in (self.fraction_equity, self.target_dollars, self.fixed_qty)
            if v is not None
        )
        if n_set != 1:
            raise ValueError(
                "SizeHint requires exactly one of "
                "fraction_equity / target_dollars / fixed_qty"
            )

    @classmethod
    def by_equity_pct(cls, pct: float) -> SizeHint:
        return cls(fraction_equity=pct)

    @classmethod
    def by_dollars(cls, dollars: float) -> SizeHint:
        return cls(target_dollars=dollars)

    @classmethod
    def fixed(cls, qty: int) -> SizeHint:
        return cls(fixed_qty=qty)


# ──────────────────────────── Bracket spec ────────────────────────────


@dataclass(slots=True, frozen=True)
class BracketSpec:
    """Stop / target / max_hold expressed by the strategy.

    Either provide absolute prices OR ATR multiples. The platform's
    RiskHarness applies tier guardrails on top, so even if a strategy
    asks for an aggressive stop, the per-tier hard caps still bind.
    """
    entry_price: float                       # entry signal price
    stop_price: float | None = None          # absolute stop level
    target_price: float | None = None        # absolute take-profit level
    atr_stop_mult: float | None = None       # alternative: ATR-based
    atr_target_mult: float | None = None
    max_hold_seconds: int = 60 * 60          # default 1h
    stop_limit_offset_bps: float = 50.0      # 50bps gap-fill protection

    def has_absolute_levels(self) -> bool:
        return self.stop_price is not None and self.target_price is not None


# ──────────────────────────── TradeProposal ────────────────────────────


@dataclass(slots=True)
class TradeProposal:
    """Emitted by a strategy. Routed through risk harness → executor.

    `confidence` (0..1) influences sleeve weighting AND, when two strategies
    propose conflicting trades on the same symbol+side, the higher-confidence
    proposal wins (per pivot plan §P.8 decision #2 default).

    `extra` carries strategy-specific payload (LLM thesis text, pair info,
    earnings event, etc.) and is persisted to the trade row for audit.
    """
    strategy_id: str
    tenant_id: str
    symbol: str
    side: Side
    size_hint: SizeHint
    bracket: BracketSpec
    rationale: str                              # human/auditable explanation
    confidence: float                           # 0..1
    proposed_at: datetime = field(
        default_factory=lambda: datetime.now(UTC)
    )
    extra: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not (0.0 <= self.confidence <= 1.0):
            raise ValueError(f"confidence must be in [0,1], got {self.confidence}")
        if self.side not in {"BUY", "SELL"}:
            raise ValueError(f"side must be BUY or SELL, got {self.side!r}")


# ──────────────────────────── PlatformCtx ────────────────────────────
#
# Read-only handle into the platform's services. Strategies read market
# data and current state through this; they DO NOT call methods on the
# broker, executor, or DB directly. The orchestrator constructs a fresh
# PlatformCtx for each emit_proposals() call so strategies always see
# the latest state.


@dataclass(slots=True)
class PlatformCtx:
    tenant_id: str
    now: datetime
    equity: float
    open_positions: dict[str, Any]              # symbol → position snapshot
    regime: str | None
    market_data: Any                            # MarketData facade
    anthropic: Any                              # AnthropicClient (may be None)
    finnhub: Any                                # FinnhubClient (may be None)

    # Optional services (populated when present in app.state)
    edgar: Any = None
    db: Any = None
    audit_logger: Any = None
    event_router: Any = None  # P.C.S1 — fan-in queue for EDGAR + news
    engine_state_repo: Any = None  # P.28.A1.5 — strategies refresh tuned params here

    # P.14 F1/F2 — populated by orchestrator._build_ctx so SmartSizer's
    # correlation_with_book + drawdown_haircut have real data at runtime.
    # Both default to empty so legacy / mocked tests continue to work.
    equity_history: list[float] = field(default_factory=list)

    # P.97 post-ship audit — False when the open-positions read FAILED this
    # tick (an empty dict was indistinguishable from a failed read, so a
    # transient repo error let PAIRS clear a REAL position's frozen frame
    # and let the entry guards fail OPEN). Consumers stand aside for a tick.
    book_read_ok: bool = True

    # P.98 F — the regime the detector loop OBSERVED this tick, ALWAYS set
    # when the loop runs. `regime` (above) is the ENFORCED regime the
    # registered whitelists/blacklists key off: the orchestrator stamps it
    # only when `regime_enforce_gates` is on (operator decision Sep 9 2026:
    # measure-only first). Submit stamps and cost snapshots read
    # `regime or regime_observed` so attribution accrues either way while
    # the gates stay inert. The adaptive learner keys on the ENFORCED
    # `regime` only (P.98 review2 K3): an observed label never moves size.
    regime_observed: str | None = None

    # ── Helpers ──
    def has(self, capability: str) -> bool:
        """True when the named capability is wired in this context."""
        if capability == "alpaca":
            return self.market_data is not None and getattr(self.market_data, "alpaca", None) is not None
        if capability == "anthropic":
            return self.anthropic is not None and getattr(self.anthropic, "available", False)
        if capability == "finnhub":
            # P.77.B4 — presence AND enabled-ness. Lifespan ALWAYS constructs
            # a FinnhubClient (keyless → `enabled=False`, every fetch returns
            # None), so an object-presence check let EARNINGS_SHORT_VOL
            # register keyless and sit as silent dead weight. Gating on
            # `enabled` routes it into report.skipped with the plain
            # "needs Finnhub key" reason instead (the operator's choice:
            # blocked-visible, not hidden). Doubles without the property
            # default to True (presence alone), preserving old behavior.
            return self.finnhub is not None and bool(
                getattr(self.finnhub, "enabled", True)
            )
        if capability == "edgar":
            return self.edgar is not None
        if capability == "event_router":
            return self.event_router is not None
        if capability == "options_chain":
            # T1.E — `MarketData` exposes `alpaca` (or DemoBroker) which
            # publishes `supports_options=True` when the options surface
            # is wired. Strategies declaring `requires=["options_chain"]`
            # gate on this.
            md = self.market_data
            if md is None:
                return False
            broker = getattr(md, "alpaca", None) or md
            return bool(getattr(broker, "supports_options", False))
        return False


# ──────────────────────────── Strategy Protocol ────────────────────────────
#
# A Protocol (PEP 544) — strategies don't need to inherit. They just need
# the right shape. This keeps plugins genuinely decoupled from the platform.


# P.60.A — strategy ids whose P&L is cosmetic / non-edge and must be
# excluded from every scored aggregate. DB-driven aggregators (which see
# only a `strategy_id` string, not the instance) filter on this set;
# instance-aware code can read `strategy.counts_toward_pnl` directly.
NON_SCORED_STRATEGY_IDS: frozenset[str] = frozenset({"MOMENTUM_DEMO", "HELLO_WORLD"})


def is_scored_strategy(strategy_id: str | None) -> bool:
    """True when a strategy's realized P&L should count toward expectancy /
    sleeve / promotion aggregates. False for the DEMO heartbeat + smoke stub."""
    return bool(strategy_id) and strategy_id not in NON_SCORED_STRATEGY_IDS


@runtime_checkable
class Strategy(Protocol):
    id: str                                # stable identifier
    sleeve_pct: float                      # default fraction of equity
    timeframe: Timeframe
    requires: list[str]                    # capability strings
    counts_toward_pnl: bool                # P.60.A — exclude cosmetic P&L

    # T1.D — HITL gate. When True, the orchestrator parks every proposal
    # this strategy emits in `pending_review` instead of submitting it
    # to the executor. Operator approves / rejects via UI; expired parks
    # auto-flip to EXPIRED after `hitl_window_seconds`. Default OFF so
    # existing strategies keep their auto-submit behavior unchanged.
    requires_hitl: bool
    hitl_window_seconds: int

    async def warmup(self, ctx: PlatformCtx) -> None:
        """Called once when the strategy is registered with the orchestrator
        and the platform is ready. Use to backfill caches, validate config,
        register news subscriptions, etc."""
        ...

    async def emit_proposals(self, ctx: PlatformCtx) -> AsyncIterator[TradeProposal]:
        """Async iterator of TradeProposal events.

        For INTRADAY strategies the orchestrator polls this every tick and
        consumes whatever proposals are emitted. For EVENT_DRIVEN strategies
        the iterator may yield indefinitely (the orchestrator runs it as a
        background task)."""
        ...

    async def on_fill(self, fill: Any, ctx: PlatformCtx) -> None:
        """Called when one of THIS strategy's proposals fills."""
        ...

    async def on_close(self, trade: Any, ctx: PlatformCtx) -> None:
        """Called when one of THIS strategy's positions closes (any reason)."""
        ...

    async def on_intraday_tick(self, trade: Any, ctx: PlatformCtx) -> None:
        """Called per tick on each OPEN trade owned by this strategy.

        Use to implement adverse-drift stop tightening, trailing logic,
        partial-profit scaling, time-based regime checks etc. Default
        no-op for strategies that don't need per-tick per-trade hooks.
        """
        ...

    async def refresh_params(self, ctx: PlatformCtx) -> None:
        """P.28.A1.5 — re-read Tier-2 / Tier-4 tuned overrides from
        engine_state and apply to internal config. Called per-tick by
        the orchestrator BEFORE emit_proposals so tunes take effect
        within ~5s instead of waiting for process restart.

        Implementations should be cheap (TTL-cached) since this fires
        every tick. Default no-op preserves strategies that don't
        consume TUNABLE_PARAMS overrides.
        """
        ...

    def health(self) -> dict[str, Any]:
        """Self-reported health snapshot (last_emit_at, n_open, errors_24h)."""
        ...


# ──────────────────────────── Base class for convenience ────────────────────────────
#
# Concrete strategies CAN inherit StrategyBase to get sensible defaults
# for warmup/on_fill/on_close/health. They MUST implement emit_proposals.


class _NullTickThoughts:
    """P.51 — no-op stand-in so strategies can call t.block()/t.skip()/…
    unconditionally even if the thought trace failed to construct."""

    def __getattr__(self, _name: str) -> Any:
        def _noop(*_a: Any, **_kw: Any) -> None:
            return None

        return _noop


class StrategyBase:
    """Concrete strategies inherit this for convenience defaults."""

    id: str = "BASE"
    sleeve_pct: float = 0.20
    timeframe: Timeframe = "INTRADAY"
    requires: list[str] = []

    # P.60.A — non-edge strategies (the MOMENTUM_DEMO visual heartbeat,
    # the HELLO_WORLD smoke stub) set this False so their synthetic /
    # cosmetic P&L is EXCLUDED from every scored aggregate: sleeve
    # reallocation, PromotionGate inputs, and the daily/baseline expectancy
    # reports. Without it, MOMENTUM_DEMO's ~-$4k of deliberately-random
    # paper P&L polluted the metrics and the operator's perception. Real
    # edge strategies leave this True. See `is_scored_strategy()`.
    counts_toward_pnl: bool = True

    # P.97 A4 — which engine this INSTANCE serves: "" = the primary
    # orchestrator (unchanged behavior), "baseline" = the parallel
    # validation-book runner. The two engines used to tick the SAME
    # strategy objects; the baseline reached emit_proposals earlier each
    # tick and burned the shared one-shot state (_emitted_month,
    # _fired_events, the persisted last_rebalance key) for the REAL
    # book — why TURN_OF_MONTH stamped its month yet had zero real rows.
    # Instances are separate now, and persisted per-strategy state keys
    # are namespaced by this scope so the engines cannot collide.
    engine_scope: str = ""

    # P.61 — a "visual only" strategy emits proposals/thoughts for UI liveness
    # but NEVER places a real OR baseline order. Set True only by the
    # MOMENTUM_DEMO random-walk heartbeat, which by construction cannot have an
    # edge and was the single biggest bleeder (-$4k). The orchestrator skips its
    # submit and the baseline runner excludes it. Real strategies leave False.
    visual_only: bool = False

    # P.91 — structural execution requirements the platform may not meet:
    #   requires_options_routing — the design trades OPTIONS (multi-leg
    #     spreads). No options execution path exists in the platform, so
    #     the registry keeps such a strategy DISABLED (all modes) and the
    #     orchestrator refuses its proposals before HITL — otherwise its
    #     `symbol=<underlying>, side=SELL, fixed(contracts)` proposal would
    #     reach the equity path as a NAKED SHORT of N shares.
    #   requires_shorting — the design's edge depends on SELL entries (a
    #     hedged spread's short leg). LIVE is long-only by operator decision;
    #     such a strategy is disabled in LIVE while `allow_shorts` is False
    #     (a per-proposal veto alone would leave an unhedged naked long).
    requires_options_routing: bool = False
    requires_shorting: bool = False

    # HITL gate defaults — strategies that need operator approval
    # (LlmEventStrategy in P.C) override these.
    requires_hitl: bool = False
    hitl_window_seconds: int = 900   # 15 min default park window

    def __init__(self) -> None:
        self.last_emit_at: datetime | None = None
        self.n_emitted: int = 0
        self.n_open: int = 0
        self.errors_24h: int = 0

    async def warmup(self, ctx: PlatformCtx) -> None:
        return None

    async def emit_proposals(
        self, ctx: PlatformCtx
    ) -> AsyncIterator[TradeProposal]:
        # Concrete subclasses override; this default is just to satisfy the
        # protocol shape with an empty stream.
        if False:
            yield  # pragma: no cover — keeps this an async generator

    async def on_fill(self, fill: Any, ctx: PlatformCtx) -> None:
        return None

    async def on_close(self, trade: Any, ctx: PlatformCtx) -> None:
        return None

    async def on_intraday_tick(self, trade: Any, ctx: PlatformCtx) -> None:
        # Default no-op — concrete strategies may implement adverse-drift
        # tightening, trailing logic, partial profit scaling here. The
        # orchestrator calls this once per tick on each of this strategy's
        # currently-open trades.
        return None

    async def refresh_params(self, ctx: PlatformCtx) -> None:
        # P.28.A1.5 default — no-op. Concrete strategies that consume
        # TUNABLE_PARAMS overrides override this to call
        # `_apply_tuned_overrides_if_changed(ctx)` from the helper below.
        return None

    # ─────────────── P.51 thought-trace helpers ───────────────
    # The dashboard's "BOT THINKING" surface. Strategies wrap their
    # emit_proposals body:
    #
    #     t = self.begin_tick_thoughts()
    #     try:
    #         ... t.block(...) / t.skip(sym, gate, text) / t.emit(...)
    #     finally:
    #         self.end_tick_thoughts(t)   # records the tick summary
    #
    # The TickThoughts object MUST stay a local variable (never on
    # `self`) — the primary orchestrator and the BaselineRunner tick
    # the same strategy instance, possibly concurrently. All helpers
    # swallow exceptions: telemetry must never break a trading tick.

    def think(
        self, text: str, *, kind: str = "info", symbol: str | None = None
    ) -> None:
        try:
            from app.modules.strategies.thought_trace import get_thought_trace

            get_thought_trace().record(self.id, kind, text, symbol=symbol)
        except Exception:
            pass

    def begin_tick_thoughts(self) -> Any:
        try:
            from app.modules.strategies.thought_trace import (
                TickThoughts,
                get_thought_trace,
            )

            return TickThoughts(get_thought_trace(), self.id)
        except Exception:
            return _NullTickThoughts()

    def end_tick_thoughts(self, t: Any) -> None:
        try:
            if t is not None:
                t.finish()
        except Exception:
            pass

    # ─────────────── P.28.A1.5 hot-reload helper ───────────────
    # Strategies that opt-in to live tuning store the cached state below
    # and call `_apply_tuned_overrides_if_changed` from `refresh_params`.

    _tuned_params_cache_ts: datetime | None = None
    _tuned_params_cache: dict[str, Any] | None = None

    @staticmethod
    def _refresh_ttl_seconds() -> int:
        try:
            return int(os.environ.get("TRA_TUNED_PARAMS_REFRESH_S", "30"))
        except Exception:
            return 30

    async def _apply_tuned_overrides_if_changed(
        self,
        ctx: PlatformCtx,
        *,
        config: Any,
        coercions: dict[str, Callable[[Any], Any]] | None = None,
    ) -> list[str]:
        """Read `engine_state.strategy_<id>_tuned_params`, apply any
        keys that map to attributes on `config`, and return the list of
        applied keys. TTL-caches the engine_state read to avoid hammering
        the DB on every tick. Emits a `STRATEGY_TUNED_PARAMS_APPLIED`
        audit row only when at least one value actually changed.

        - `config` — the strategy's mutable config dataclass
        - `coercions` — optional `{param_name: type_fn}` to coerce values
          (defaults to using the existing attribute's type)
        - Keys ending in `_prior` are revert-backups, never applied
        """
        now = datetime.now(UTC)
        ttl = self._refresh_ttl_seconds()
        if (
            self._tuned_params_cache_ts is not None
            and (now - self._tuned_params_cache_ts).total_seconds() < ttl
        ):
            return []
        self._tuned_params_cache_ts = now

        repo = getattr(ctx, "engine_state_repo", None)
        if repo is None:
            return []
        try:
            overrides = await repo.get(f"strategy_{self.id}_tuned_params")
        except Exception:
            return []
        overrides = overrides if isinstance(overrides, dict) else {}
        # Drop _prior backup keys before comparison.
        overrides_active = {
            k: v for k, v in overrides.items() if not k.endswith("_prior")
        }
        if overrides_active == (self._tuned_params_cache or {}):
            return []

        applied: list[str] = []
        coercions = coercions or {}
        for k, v in overrides_active.items():
            if not hasattr(config, k):
                continue
            old = getattr(config, k)
            try:
                if k in coercions:
                    new_val = coercions[k](v)
                elif old is not None:
                    new_val = type(old)(v)
                else:
                    new_val = v
            except Exception:
                continue
            if new_val != old:
                setattr(config, k, new_val)
                applied.append(k)

        self._tuned_params_cache = dict(overrides_active)

        # Audit row only when something actually changed.
        if applied:
            audit = getattr(ctx, "audit_logger", None)
            if audit is not None:
                with contextlib.suppress(Exception):
                    await audit.record(
                        action="STRATEGY_TUNED_PARAMS_APPLIED",
                        user="orchestrator",
                        payload={
                            "strategy_id": self.id,
                            "applied": sorted(applied),
                            "values": {
                                k: getattr(config, k) for k in applied
                            },
                        },
                    )
        return applied

    # ── P.62 — monthly-rebalance persistence ──
    # Monthly strategies (CROSS_ASSET_DUAL_MOM, LOW_VOL_FACTOR) keep
    # `_last_rebalance` (year, month) in memory; a mid-month restart would reset
    # it and re-emit a rotation. These persist it to engine_state so it survives
    # a restart. No-op when there's no repo (backtests), so behavior is unchanged
    # there.
    def _state_key_suffix(self) -> str:
        """P.97 A4 — per-engine namespacing of persisted strategy state.
        The primary engine keeps the historical unsuffixed keys (live
        state migrates untouched); baseline instances persist under
        `..._baseline` so the two engines can never burn each other's
        one-shot budgets."""
        scope = getattr(self, "engine_scope", "") or ""
        return f"_{scope}" if scope else ""

    async def _load_last_rebalance(self, ctx) -> tuple[int, int] | None:
        repo = getattr(ctx, "engine_state_repo", None)
        if repo is None:
            return None
        try:
            v = await repo.get(
                f"strategy_{self.id}_last_rebalance{self._state_key_suffix()}"
            )
        except Exception:
            return None
        # JSON round-trips a tuple as a list.
        if isinstance(v, (list, tuple)) and len(v) == 2:
            try:
                return (int(v[0]), int(v[1]))
            except (TypeError, ValueError):
                return None
        return None

    async def _persist_last_rebalance(self, ctx, ym: tuple[int, int]) -> None:
        repo = getattr(ctx, "engine_state_repo", None)
        if repo is None:
            return
        try:
            await repo.set(
                f"strategy_{self.id}_last_rebalance{self._state_key_suffix()}",
                [int(ym[0]), int(ym[1])],
            )
        except Exception:
            pass

    def health(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "last_emit_at": (
                self.last_emit_at.isoformat() if self.last_emit_at else None
            ),
            "n_emitted": self.n_emitted,
            "n_open": self.n_open,
            "errors_24h": self.errors_24h,
        }


# ──────────────────────────── Type aliases ────────────────────────────

ProposalSink = Callable[[TradeProposal], Awaitable[None]]
