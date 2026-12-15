"""Anthropic Haiku 4.5 client with prompt caching.

Per plan §2.3:
  - Base input  $1.00 / 1M tok
  - Output      $5.00 / 1M tok
  - 5-min cache write  1.25× base
  - 1-hour cache write 2.00× base
  - Cache hit          0.10× base
  - Batch API discount 50% off both input and output

For the daily report (Step 37) we use the 5-min ephemeral cache on the
500-token system prompt. After the first call, subsequent reports run at
~$0.0006 instead of ~$0.0056.

P.27.A: every `synthesize()` call now accepts an optional `feature`
arg + `cost_recorder` callback so per-feature spend lands in
`engine_state.llm_spend_daily` automatically.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import date as _date
from typing import Any

import structlog

log = structlog.get_logger("md.anthropic")

MODEL = "claude-haiku-4-5-20251001"
DEFAULT_MAX_TOKENS = 800
# P.101 — the MODEL's minimum cacheable prompt, in TOKENS. Claude Haiku 4.5
# caches nothing shorter than 4,096 tokens. This used to be 1024 compared
# against the prompt's CHARACTER count (and called an "SDK requirement"), so
# the marker was attached to prompts ~4x too short to ever be cached.
MODEL_MIN_CACHEABLE_TOKENS = 4096
SYSTEM_PROMPT_CACHE_BREAKPOINT_MIN_TOKENS = MODEL_MIN_CACHEABLE_TOKENS
# Conservative characters-per-token estimate used only to decide whether the
# cache marker is worth attaching (an over-estimate of tokens merely attaches
# a harmless marker; it never changes what is sent or billed).
CHARS_PER_TOKEN_ESTIMATE = 3.5


def estimate_tokens(text: str) -> int:
    """Rough token count for cache-eligibility decisions (labelled estimate)."""
    import math

    return int(math.ceil(len(text or "") / CHARS_PER_TOKEN_ESTIMATE))


def prompt_is_cacheable(text: str) -> bool:
    return estimate_tokens(text) >= MODEL_MIN_CACHEABLE_TOKENS


# Anthropic Haiku 4.5 pricing per million tokens (P.27.A — copy of §2.3
# for runtime use). When models change these need updating; tests that
# pin the calculator catch any drift.
PRICING_USD_PER_M_TOKENS: dict[str, float] = {
    "input": 1.00,
    "output": 5.00,
    "cache_write_5m": 1.25,
    "cache_read": 0.10,
}


def estimate_call_cost_usd(usage: Any) -> float:
    """Cost of a single Anthropic call in USD given the `usage` object
    Anthropic returns. Pure-functional so tests can drive it."""
    if usage is None:
        return 0.0
    inp = float(getattr(usage, "input_tokens", 0) or 0)
    out = float(getattr(usage, "output_tokens", 0) or 0)
    cache_w = float(getattr(usage, "cache_creation_input_tokens", 0) or 0)
    cache_r = float(getattr(usage, "cache_read_input_tokens", 0) or 0)
    p = PRICING_USD_PER_M_TOKENS
    return round(
        (inp * p["input"] / 1_000_000)
        + (out * p["output"] / 1_000_000)
        + (cache_w * p["cache_write_5m"] / 1_000_000)
        + (cache_r * p["cache_read"] / 1_000_000),
        6,
    )


CostRecorder = Callable[[str, float, _date], Awaitable[None]]
"""Async callback signature: `(feature, usd, date) -> None`.

The lifespan wires this to a closure that calls
`LlmCostGovernor.append_daily_spend(...)` and persists via
`engine_state_repo.set("llm_spend_daily", ...)`. Tests pass a list-
appender for assertion.
"""


class AnthropicClient:
    def __init__(
        self,
        api_key: str | None,
        *,
        cost_recorder: CostRecorder | None = None,
    ) -> None:
        self._api_key = api_key
        self._cost_recorder = cost_recorder
        try:
            import anthropic  # type: ignore[import-not-found]
            self._anthropic = anthropic
            self._client = (
                anthropic.AsyncAnthropic(api_key=api_key) if api_key else None
            )
            self._available = bool(api_key)
        except ImportError:  # pragma: no cover
            log.warning("anthropic.unavailable_pkg")
            self._anthropic = None
            self._client = None
            self._available = False

    @property
    def available(self) -> bool:
        return self._available and self._client is not None

    def set_cost_recorder(self, recorder: CostRecorder | None) -> None:
        """Lifespan calls this after EngineStateRepo + governor are
        wired (avoids a circular bootstrap)."""
        self._cost_recorder = recorder

    async def synthesize(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        temperature: float = 0.3,
        use_cache: bool = True,
        feature: str | None = None,
    ) -> str | None:
        """Return the model's text response, or None on failure.

        When `use_cache` is True AND the system prompt is large enough to
        benefit, we attach a `cache_control: {"type": "ephemeral"}` marker
        to the system block so subsequent calls within ~5 minutes hit the
        cache at 0.1× pricing.
        """
        if not self.available or self._client is None:
            return None

        system_blocks: list[dict[str, Any]]
        if use_cache and prompt_is_cacheable(system_prompt):
            system_blocks = [
                {
                    "type": "text",
                    "text": system_prompt,
                    "cache_control": {"type": "ephemeral"},
                }
            ]
        else:
            system_blocks = [{"type": "text", "text": system_prompt}]

        try:
            resp = await self._client.messages.create(
                model=MODEL,
                max_tokens=max_tokens,
                temperature=temperature,
                system=system_blocks,
                messages=[{"role": "user", "content": user_prompt}],
            )
        except Exception as e:
            log.warning("anthropic.call_err", err=str(e))
            return None

        # Log token usage for cost tracking.
        usage = getattr(resp, "usage", None)
        if usage is not None:
            cost_usd = estimate_call_cost_usd(usage)
            log.info(
                "anthropic.usage",
                input_tokens=getattr(usage, "input_tokens", 0),
                output_tokens=getattr(usage, "output_tokens", 0),
                cache_creation=getattr(usage, "cache_creation_input_tokens", 0),
                cache_read=getattr(usage, "cache_read_input_tokens", 0),
                cost_usd=cost_usd,
                feature=feature,
            )
            # P.27.A — record per-feature spend if a recorder is wired.
            if self._cost_recorder is not None and cost_usd > 0:
                try:
                    feat = feature or "unspecified"
                    await self._cost_recorder(feat, cost_usd, _date.today())
                except Exception as e:
                    log.warning(
                        "anthropic.cost_recorder_err", err=str(e)
                    )

        # Concatenate text blocks.
        try:
            chunks = []
            for blk in resp.content:
                t = getattr(blk, "text", None)
                if t:
                    chunks.append(t)
            return "".join(chunks)
        except Exception as e:
            log.warning("anthropic.parse_err", err=str(e))
            return None

    async def messages_create_with_tools(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        max_tokens: int = 4096,
        temperature: float = 0.2,
        use_cache: bool = True,
        feature: str | None = None,
    ) -> Any | None:
        """P.41.A — tool-use API path.

        Returns the raw Anthropic Message response (with `.content` list
        of mixed text + tool_use blocks, `.stop_reason`, `.usage`),
        or None on failure. The agent loop walks `.content` to dispatch
        tool calls; we don't concatenate to text here because tool
        blocks carry structured input the loop must re-emit verbatim.

        Cost accounting + the cache_control marker on the system prompt
        mirror `synthesize()`. Feature is recorded so the governor's
        per-feature cap applies.
        """
        if not self.available or self._client is None:
            return None

        if use_cache and prompt_is_cacheable(system_prompt):
            system_blocks: list[dict[str, Any]] = [
                {
                    "type": "text",
                    "text": system_prompt,
                    "cache_control": {"type": "ephemeral"},
                }
            ]
        else:
            system_blocks = [{"type": "text", "text": system_prompt}]

        try:
            resp = await self._client.messages.create(
                model=MODEL,
                max_tokens=max_tokens,
                temperature=temperature,
                system=system_blocks,
                tools=tools,
                messages=messages,
            )
        except Exception as e:
            log.warning("anthropic.tool_call_err", err=str(e))
            return None

        usage = getattr(resp, "usage", None)
        if usage is not None:
            cost_usd = estimate_call_cost_usd(usage)
            log.info(
                "anthropic.usage",
                input_tokens=getattr(usage, "input_tokens", 0),
                output_tokens=getattr(usage, "output_tokens", 0),
                cache_creation=getattr(usage, "cache_creation_input_tokens", 0),
                cache_read=getattr(usage, "cache_read_input_tokens", 0),
                cost_usd=cost_usd,
                feature=feature,
                with_tools=True,
            )
            if self._cost_recorder is not None and cost_usd > 0:
                try:
                    feat = feature or "unspecified"
                    await self._cost_recorder(feat, cost_usd, _date.today())
                except Exception as e:
                    log.warning("anthropic.cost_recorder_err", err=str(e))

        return resp

    async def health(self) -> dict[str, Any]:
        if not self.available:
            return {"status": "DISABLED"}
        try:
            await asyncio.wait_for(
                self.synthesize(
                    system_prompt="Reply with a single word.",
                    user_prompt="ping",
                    max_tokens=8,
                    use_cache=False,
                ),
                timeout=5.0,
            )
            return {"status": "OK"}
        except Exception as e:
            return {"status": "DOWN", "err": str(e)}
