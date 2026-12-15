"""LlmEventStrategy — the moat strategy.

Per pivot plan §P.1.1 + §P.C session 2. Drains EDGAR + Finnhub events
from the EventRouter, sends each through Claude Haiku 4.5 with a
cached system prompt for thesis extraction, parses the strict JSON
response, and emits one `TradeProposal` per actionable thesis.

`requires_hitl=True` — every proposal lands in `pending_review` for
operator approval first 30 days of live (per pivot plan §P.C.7). The
HITL queue T1.D shipped is the receiving end. Once the operator
toggles `requires_hitl=False` (after manual review of 100 theses),
proposals flow through to the executor automatically.

LLM cost-tracking: cumulative spend is published in `health()` as
`cumulative_input_tokens` / `cumulative_output_tokens` and a coarse
`estimated_spend_usd`. The pivot plan caps spend at $250/30d (0.5% of
$50k); a future runtime gate (P.G+) wires this into PromotionGate's
auto-disable path.

Risk + kill switch (per spec):
  - When ctx.anthropic is unavailable → strategy emits 0 proposals
    silently. No errors propagate to the orchestrator.
  - When parser rejects a response → audit `LLM_THESIS_REJECTED` with
    the raw text + error. PASS is NOT a rejection; it's a no-op.
  - Thesis confidence < `min_confidence` (default 0.55) → audit-log
    `LLM_THESIS_BELOW_THRESHOLD` and skip.
"""
from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import structlog

from app.modules.market_data.events import Event, Filing, NewsEvent
from app.modules.strategies.base import (
    BracketSpec,
    PlatformCtx,
    SizeHint,
    StrategyBase,
    TradeProposal,
)
from app.modules.strategies.llm.parser import (
    Thesis,
    parse_thesis_response,
)
from app.modules.strategies.llm.prompts import (
    THESIS_V1,
    build_user_prompt,
    system_prompt,
)

log = structlog.get_logger("strategy.llm_event")

#: P.101 — the governor feature this strategy spends under.
LLM_FEATURE = "llm_event_strategy"


# ─────────────────────────── cost tracking ───────────────────────────


# P.72 — pricing derives from the SINGLE source of truth in
# AnthropicClient.PRICING_USD_PER_M_TOKENS (anthropic_client.py). These were
# previously duplicated literals; a price update there silently diverged from
# the strategy's cost tracker. Names kept for the call sites below.
from app.modules.market_data.anthropic_client import (  # noqa: E402
    PRICING_USD_PER_M_TOKENS as _PRICING,
)

HAIKU_INPUT_USD_PER_1M = _PRICING["input"]
HAIKU_OUTPUT_USD_PER_1M = _PRICING["output"]
HAIKU_CACHE_HIT_USD_PER_1M = _PRICING["cache_read"]
HAIKU_CACHE_WRITE_USD_PER_1M = _PRICING["cache_write_5m"]  # 5-min ephemeral


@dataclass(slots=True)
class LlmCostTracker:
    """Best-effort cumulative token + USD accounting for the strategy.

    Uses anthropic-side usage fields exposed by `AnthropicClient.synthesize`'s
    structlog line, but the strategy doesn't have direct access to that
    output — instead `record(input, output, cache_read, cache_write)` is
    called explicitly by the strategy after each successful synthesize.
    Cache hit tokens are charged at 0.1× rate; cache write tokens at 1.25×.
    """
    cumulative_input_tokens: int = 0
    cumulative_output_tokens: int = 0
    cumulative_cache_read_tokens: int = 0
    cumulative_cache_write_tokens: int = 0
    call_count: int = 0
    rejected_count: int = 0

    def record(
        self,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cache_read_tokens: int = 0,
        cache_write_tokens: int = 0,
    ) -> None:
        self.cumulative_input_tokens += max(0, input_tokens)
        self.cumulative_output_tokens += max(0, output_tokens)
        self.cumulative_cache_read_tokens += max(0, cache_read_tokens)
        self.cumulative_cache_write_tokens += max(0, cache_write_tokens)
        self.call_count += 1

    def reject(self) -> None:
        self.rejected_count += 1

    @property
    def estimated_spend_usd(self) -> float:
        return (
            self.cumulative_input_tokens * (HAIKU_INPUT_USD_PER_1M / 1e6)
            + self.cumulative_output_tokens * (HAIKU_OUTPUT_USD_PER_1M / 1e6)
            + self.cumulative_cache_read_tokens * (HAIKU_CACHE_HIT_USD_PER_1M / 1e6)
            + self.cumulative_cache_write_tokens * (HAIKU_CACHE_WRITE_USD_PER_1M / 1e6)
        )

    def snapshot(self) -> dict[str, Any]:
        return {
            "calls": self.call_count,
            "rejected": self.rejected_count,
            "input_tokens": self.cumulative_input_tokens,
            "output_tokens": self.cumulative_output_tokens,
            "cache_read_tokens": self.cumulative_cache_read_tokens,
            "cache_write_tokens": self.cumulative_cache_write_tokens,
            "estimated_spend_usd": round(self.estimated_spend_usd, 4),
            # P.101 — this local counter never sees the API's token usage, so
            # it reads ~0; the real per-feature spend is the governor's record.
            "estimated_spend_note": (
                "local token counter only - real spend is recorded per feature "
                "by the LLM cost governor (see the LLM cost chip)"
            ),
        }


# ─────────────────────────── strategy ───────────────────────────


@dataclass(slots=True, frozen=True)
class LlmEventConfig:
    """Tunable behavior of LlmEventStrategy."""
    sleeve_pct: float = 0.20
    base_risk_per_trade_pct: float = 0.005
    min_confidence: float = 0.55
    max_events_per_tick: int = 12
    prompt_version: str = THESIS_V1
    hitl_window_seconds: int = 900   # 15 min default approval window


class LlmEventStrategy(StrategyBase):
    id = "LLM_EVENT"
    sleeve_pct = 0.20
    timeframe = "EVENT_DRIVEN"
    requires = ["anthropic", "event_router"]

    # T1.D HITL gate — every LLM-generated thesis lands in pending_review
    # for operator approval. Per pivot plan §P.C.7 this stays True for
    # the first 30 days of live; after manual review of 100 theses the
    # operator may flip to False via config.
    requires_hitl: bool = True
    hitl_window_seconds: int = 900

    def __init__(self, *, config: LlmEventConfig | None = None) -> None:
        super().__init__()
        self.config = config or LlmEventConfig()
        self.sleeve_pct = self.config.sleeve_pct
        self.hitl_window_seconds = self.config.hitl_window_seconds
        self.cost = LlmCostTracker()

    # ─────────────────────── lifecycle ───────────────────────

    async def warmup(self, ctx: PlatformCtx) -> None:
        # Nothing to subscribe — the EventRouter is shared infrastructure.
        if ctx.anthropic is None or not ctx.has("anthropic"):
            log.warning("llm_event.warmup_no_anthropic")
        if not ctx.has("event_router"):
            log.warning("llm_event.warmup_no_event_router")

    # ─────────────────────── event-driven emit ───────────────────────

    async def emit_proposals(
        self, ctx: PlatformCtx
    ) -> AsyncIterator[TradeProposal]:
        # P.51 — thought trace: t MUST stay a local (both engines tick
        # this same instance); the finally records the per-tick summary.
        t = self.begin_tick_thoughts()
        try:
            if not ctx.has("anthropic") or not ctx.has("event_router"):
                t.block("no Anthropic key — event analysis offline")
                return

            # Drain whatever's pending without blocking the tick loop.
            try:
                events = await ctx.event_router.drain_available(
                    max_items=self.config.max_events_per_tick
                )
            except Exception as e:
                log.warning("llm_event.drain_err", err=str(e))
                t.block(f"event drain error: {e}")
                return

            if not events:
                t.block("no new events in queue")
                return

            for event in events:
                t.scanned()
                t.note(_describe_event(event))
                proposal = await self._handle_event(event, ctx, t)
                if proposal is not None:
                    self.last_emit_at = ctx.now
                    self.n_emitted += 1
                    t.emit(
                        proposal.symbol,
                        f"{proposal.symbol} {proposal.side} — thesis conf "
                        f"{proposal.confidence:.2f}: "
                        f"{(proposal.rationale or '')[:120]}",
                    )
                    yield proposal
        finally:
            self.end_tick_thoughts(t)

    # ─────────────────────── event → proposal pipeline ───────────────────────

    async def _handle_event(
        self, event: Event, ctx: PlatformCtx, t: Any
    ) -> TradeProposal | None:
        # `t` is the per-tick TickThoughts passed down from emit_proposals
        # (P.51 — it must stay an explicit param, never instance state).
        symbol = _resolve_symbol(event)
        if not symbol:
            t.skip(
                None,
                "no_symbol",
                "no ticker resolved from "
                f"{getattr(event, 'kind', 'unknown')} event — skipped",
            )
            await self._audit(
                ctx,
                action="LLM_THESIS_SKIPPED",
                payload={
                    "reason": "no_symbol",
                    "event_kind": getattr(event, "kind", "unknown"),
                },
            )
            return None

        # P.101 — the model is asked for ABSOLUTE entry/stop/target levels.
        # When a data layer is wired but holds no price for this symbol (an
        # 8-K filer outside the polled universe), it would have to guess them.
        # Skip before spending a call.
        ticker_ctx = self._ticker_context(symbol, ctx)
        if ctx.market_data is not None and "last_close" not in ticker_ctx:
            t.skip(symbol, "no_price_context",
                   f"{symbol} has no recent price in the data feed — not analysed")
            await self._audit(
                ctx,
                action="LLM_THESIS_SKIPPED",
                payload={
                    "reason": "no_price_context",
                    "symbol": symbol,
                    "event_kind": getattr(event, "kind", "unknown"),
                },
            )
            return None

        # P.101 — enforce this strategy's LLM budget BEFORE the call. The
        # daily governor loop only ever checked the global cap, so the
        # `llm_event_strategy` sub-cap was never enforced.
        budget_block = await self._budget_block(ctx)
        if budget_block is not None:
            t.skip(symbol, "llm_budget", f"{symbol} not analysed — {budget_block}")
            await self._audit(
                ctx,
                action="LLM_THESIS_SKIPPED",
                payload={
                    "reason": "governor_cap",
                    "detail": budget_block,
                    "symbol": symbol,
                    "event_kind": getattr(event, "kind", "unknown"),
                },
            )
            return None

        # Build prompts.
        sys_p = system_prompt(self.config.prompt_version)
        user_p = build_user_prompt(
            event,
            ticker_context=ticker_ctx,
        )

        # Synthesize.
        try:
            raw = await ctx.anthropic.synthesize(
                system_prompt=sys_p,
                user_prompt=user_p,
                use_cache=True,
                feature=LLM_FEATURE,
            )
        except Exception as e:
            log.warning("llm_event.synthesize_err", err=str(e))
            self.cost.reject()
            return None

        if raw is None:
            # AnthropicClient already logged the underlying failure.
            return None

        # Parse strictly.
        result = parse_thesis_response(raw)
        if not result.ok:
            self.cost.reject()
            t.skip(
                symbol,
                "parse",
                f"{symbol} LLM reply failed strict parse: {result.error}",
            )
            await self._audit(
                ctx,
                action="LLM_THESIS_REJECTED",
                payload={
                    "symbol": symbol,
                    "event_kind": getattr(event, "kind", "unknown"),
                    "error": result.error,
                    # Truncate raw response so audit JSON stays small.
                    "raw_excerpt": (result.raw_response or "")[:500],
                    "prompt_version": self.config.prompt_version,
                },
            )
            return None

        thesis = result.thesis
        assert thesis is not None  # guaranteed by ParseResult.ok

        # Best-effort call counting (health() shows activity). Real spend is
        # recorded per feature by AnthropicClient's cost recorder from the
        # API's own usage numbers.
        #
        # P.101 — the old `_persist_daily_spend` wrote ONE flat number (always
        # 0: this counter never sees token usage) into today's slot of
        # `llm_spend_daily`, replacing the per-feature dict the recorder
        # builds — wiping every feature's spend for the day.
        self.cost.record()

        if thesis.direction == "PASS":
            reason = (thesis.thesis or "").strip()
            reason = reason.splitlines()[0][:120] if reason else ""
            t.skip(
                symbol,
                "thesis_pass",
                f"{symbol} thesis: PASS — {reason}"
                if reason
                else f"{symbol} thesis: PASS",
            )
            await self._audit(
                ctx,
                action="LLM_THESIS_PASS",
                payload={
                    "symbol": symbol,
                    "event_kind": getattr(event, "kind", "unknown"),
                    "confidence": thesis.confidence,
                    "thesis": thesis.thesis,
                    "prompt_version": self.config.prompt_version,
                },
            )
            return None

        if thesis.confidence < self.config.min_confidence:
            t.skip(
                symbol,
                "confidence",
                f"{symbol} thesis conf {thesis.confidence:.2f} < "
                f"{self.config.min_confidence:.2f} threshold",
            )
            await self._audit(
                ctx,
                action="LLM_THESIS_BELOW_THRESHOLD",
                payload={
                    "symbol": symbol,
                    "confidence": thesis.confidence,
                    "min_confidence": self.config.min_confidence,
                    "thesis": thesis.thesis,
                },
            )
            return None

        # Convert to TradeProposal (with HITL gate kicking in at the
        # orchestrator since requires_hitl=True).
        return self._thesis_to_proposal(symbol, thesis, event, ctx)

    # ─────────────────────── helpers ───────────────────────

    def _thesis_to_proposal(
        self,
        symbol: str,
        thesis: Thesis,
        event: Event,
        ctx: PlatformCtx,
    ) -> TradeProposal:
        # P.47 — small-cap catalyst amplifier. When the event's
        # headline matches a "runner" catalyst class (M&A, FDA,
        # CONTRACT, SHORT_SQUEEZE) AND the stock is in the small-cap
        # universe, bump the thesis confidence by 1.3× (capped at
        # 0.95) AND tighten the hold-time window. Otherwise behave
        # exactly as before.
        from app.modules.strategies.llm_event_catalyst_classifier import (
            amplify_confidence,
            classify_catalyst,
        )
        from app.modules.strategies.small_cap_universe import (
            SmallCapUniverse,
        )

        catalyst = classify_catalyst(
            headline=getattr(event, "title", None)
            or getattr(event, "headline", None)
            or "",
            filing_kind=getattr(event, "kind", None),
        )
        # Cheap small-cap check — reuses the bundled DEMO universe by
        # default; PAPER/LIVE operators can override the universe via
        # the strategy's config (future phase). Treats "symbol in
        # universe" as the small-cap signal; coarse but matches the
        # operator's intent.
        try:
            small_cap_symbols = SmallCapUniverse.demo_universe().symbols
        except Exception:
            small_cap_symbols = []
        is_small_cap = symbol.upper() in {s.upper() for s in small_cap_symbols}

        amplified_confidence = amplify_confidence(
            float(thesis.confidence),
            is_runner_catalyst=catalyst.is_runner_catalyst,
            is_small_cap=is_small_cap,
        )
        amplified = (
            amplified_confidence > float(thesis.confidence) + 1e-9
        )

        # Small-cap runner catalysts decay fast — tighten max hold
        # from 4h to 1h so the position rides the news momentum
        # while it's fresh.
        max_hold = (
            60 * 60 * 1  # 1h
            if amplified
            else 60 * 60 * 4  # 4h default
        )

        bracket = BracketSpec(
            entry_price=float(thesis.entry or 0.0),
            stop_price=float(thesis.stop or 0.0),
            target_price=float(thesis.target or 0.0),
            max_hold_seconds=max_hold,
            stop_limit_offset_bps=50.0,
        )
        rationale = thesis.thesis
        if amplified:
            rationale = (
                f"[{catalyst.type} small-cap amplifier ×1.3] "
                f"{rationale}"
            )
        return TradeProposal(
            strategy_id=self.id,
            tenant_id=ctx.tenant_id,
            symbol=symbol,
            side=thesis.direction,  # type: ignore[arg-type]  # BUY/SELL only here
            size_hint=SizeHint.by_equity_pct(self.config.base_risk_per_trade_pct),
            bracket=bracket,
            rationale=rationale,
            confidence=amplified_confidence,
            proposed_at=ctx.now,
            extra={
                "event_kind": getattr(event, "kind", "unknown"),
                "prompt_version": self.config.prompt_version,
                "risk_factors": list(thesis.risk_factors),
                "thesis_text": thesis.thesis,
                # P.47 — catalyst amplifier metadata.
                "catalyst_type": catalyst.type,
                "catalyst_keywords": list(catalyst.matched_keywords),
                "is_small_cap": is_small_cap,
                "amplifier_applied": amplified,
                "base_confidence": float(thesis.confidence),
                **_event_extras(event),
            },
        )

    def _ticker_context(self, symbol: str, ctx: PlatformCtx) -> dict[str, Any]:
        out: dict[str, Any] = {"symbol": symbol}
        if ctx.regime:
            out["regime"] = ctx.regime
        md = ctx.market_data
        if md is not None:
            try:
                last_bar = md.last_bar(symbol)
                if last_bar is not None:
                    out["last_close"] = float(last_bar.close)
                    out["last_volume"] = int(last_bar.volume)
            except Exception:
                pass
            try:
                atr = md.atr(symbol)
                if atr is not None and atr > 0:
                    out["atr14"] = float(atr)
            except Exception:
                pass
        return out

    async def _budget_block(self, ctx: PlatformCtx) -> str | None:
        """P.101 — the governor's verdict for this feature, or None to proceed.

        Reads `llm_spend_daily` through `ctx.db` (cached 60 s). No store wired
        (unit tests) → proceed. A store that is wired but unreadable fails
        CLOSED: an unmeasurable budget is not an unlimited one."""
        db = ctx.db
        if db is None:
            return None
        import time as _time

        now_m = _time.monotonic()
        cached = getattr(self, "_spend_cache", None)
        spend: Any
        if cached is not None and now_m - cached[0] < 60.0:
            spend = cached[1]
        else:
            try:
                from app.db.repos.engine_state_repo import EngineStateRepo

                spend = await EngineStateRepo(db).get("llm_spend_daily")
            except Exception as e:  # noqa: BLE001
                log.warning("llm_event.spend_read_err", err=str(e))
                return "LLM spend record unreadable — analysis paused"
            self._spend_cache = (now_m, spend)
        try:
            from app.modules.strategies.llm_cost_governor import LlmCostGovernor

            decision = LlmCostGovernor().decide(
                daily_spend=spend if isinstance(spend, dict) else {},
                as_of=ctx.now.date(),
                feature=LLM_FEATURE,
            )
        except Exception as e:  # noqa: BLE001
            log.warning("llm_event.governor_err", err=str(e))
            return "LLM budget check failed — analysis paused"
        if decision.action == "DISABLE":
            return decision.reason or "LLM budget cap reached"
        return None

    async def _audit(
        self, ctx: PlatformCtx, *, action: str, payload: dict[str, Any]
    ) -> None:
        if ctx.audit_logger is None:
            return
        try:
            await ctx.audit_logger.record(
                action=action, user="system", payload=payload
            )
        except Exception as e:
            log.warning("llm_event.audit_err", action=action, err=str(e))

    def health(self) -> dict[str, Any]:
        base = super().health()
        return {
            **base,
            "cost": self.cost.snapshot(),
            "requires_hitl": self.requires_hitl,
            "min_confidence": self.config.min_confidence,
            "prompt_version": self.config.prompt_version,
        }


# ─────────────────────────── module helpers ───────────────────────────


def _safe_iso_date(s: str):
    """Return `date.fromisoformat(s)` or None on failure."""
    from datetime import date as _date
    try:
        return _date.fromisoformat(s)
    except (TypeError, ValueError):
        return None


def _describe_event(event: Event) -> str:
    """One-line P.51 thought-trace description of an inbound event,
    e.g. ``analyzing 8-K: ACME Corp acquisition headline…``."""
    kind = getattr(event, "form", None) or getattr(event, "kind", "event")
    headline = (
        getattr(event, "title", None)
        or getattr(event, "headline", None)
        or ""
    ).strip()
    if len(headline) > 80:
        headline = headline[:80] + "…"
    if headline:
        return f"analyzing {kind}: {headline}"
    return f"analyzing {kind} event"


def _resolve_symbol(event: Event) -> str | None:
    if isinstance(event, NewsEvent):
        return event.symbol.upper() if event.symbol else None
    if isinstance(event, Filing):
        return event.ticker.upper() if event.ticker else None
    return None


def _event_extras(event: Event) -> dict[str, Any]:
    if isinstance(event, Filing):
        return {
            "filing_form": event.form,
            "filing_items": list(event.items),
            "filing_accession": event.accession_number,
            "filing_url": event.url,
        }
    if isinstance(event, NewsEvent):
        return {
            "news_source": event.source,
            "news_event_id": event.event_id,
            "news_url": event.url,
        }
    return {}
