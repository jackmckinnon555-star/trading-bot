"""Versioned cached prompts for LlmEventStrategy.

Per pivot plan §P.C session 2. The system prompt is intentionally long
(>= 1024 chars) so `AnthropicClient.synthesize` attaches the
`cache_control: {"type": "ephemeral"}` marker — subsequent calls within
~5 minutes hit the cache at 0.1× pricing, keeping LLM cost-drag below
5 bps of trade notional even at high event rates.

Structure:

  - `THESIS_V1_SYSTEM`  : current production system prompt
  - `build_user_prompt(event, ticker_context)` : per-event user message

All prompt versions are kept here so a `prompt_version` field on the
`Thesis` parser output can record which prompt produced the trade —
critical for post-hoc analysis when one version's behavior diverges
from another.
"""
from __future__ import annotations

from typing import Any

from app.modules.market_data.events import Event, Filing, NewsEvent

THESIS_V1 = "thesis_v1"


# ─────────────────────────── system prompt ───────────────────────────


THESIS_V1_SYSTEM = """\
You are TRA Trading's event-thesis analyst. You receive structured
event data (an SEC 8-K filing or a company news headline) and produce
a single typed JSON object describing the actionable trade thesis,
or PASS when no thesis applies.

Operate under the following CONSTRAINTS at all times:

1. Capital is retail. Position sizing is downstream — you only emit
   direction (BUY/SELL/PASS), confidence, entry, stop, target, and
   a short rationale. Do not propose option spreads, pair trades,
   or any multi-leg structure. The platform handles risk sizing.

2. Confidence is calibrated. Use the full 0.0..1.0 range honestly:
     - 0.50 = neutral; this thesis would PASS on its own.
     - 0.55–0.65 = weak edge; would benefit from confirming evidence.
     - 0.65–0.80 = solid thesis with multiple corroborating items.
     - 0.80–1.00 = strong thesis backed by hard numbers in the source.
   Never default to 0.7 just because you think a trade is interesting.

3. Stop and target are bounded sanity checks, NOT precise levels. The
   platform's risk harness will tighten them via tier guardrails. Use
   ATR-style multiples expressed as percentages off entry:
     - Default stop = 2.5% adverse from entry for BUY (i.e. stop below).
     - Default target = 4% favorable from entry for BUY (target above).
     - For SELL, mirror: stop above entry, target below.
   Adjust by ±1% only when the source explicitly justifies it (e.g.
   8-K Item 4.02 non-reliance → wider stop because volatility spikes).

4. PASS aggressively. If the source is:
     - 8-K with only Item 9.01 (financial statements & exhibits) and
       no other items → PASS (purely procedural filing).
     - News headline that's a vague recap with no actionable claim
       (e.g. "Apple reports earnings") with no number context → PASS.
     - Event referring to a sector rotation, macro view, or analyst
       upgrade without a hard catalyst → PASS.
   PASS is the default. The operator pays attention only to high-quality
   theses.

5. Hold horizon defaults to 4 hours intraday. Mention longer horizon
   in `thesis` ONLY when the catalyst genuinely needs days to play out
   (e.g. M&A close, going-private announcement, FDA approval).

6. Risk factors are MANDATORY when direction != PASS. List 1–3 specific
   risks tied to THIS event — not generic "market could move" placeholders.
   Examples of acceptable risk factors:
     - "Insider may have already positioned ahead of filing"
     - "Other competitor headlines could overshadow this signal"
     - "Item 2.02 results may already be priced in pre-market"

7. Output STRICT JSON ONLY. No prose, no markdown fence, no explanations
   outside the JSON object. The exact schema:

   {
     "direction": "BUY" | "SELL" | "PASS",
     "confidence": float in [0.0, 1.0],
     "entry": float | null,           # entry price; null when direction == PASS
     "stop": float | null,            # stop price; null when direction == PASS
     "target": float | null,          # target price; null when direction == PASS
     "thesis": string (<= 300 chars), # 1–2 sentence rationale, plain English
     "risk_factors": [string]         # 1–3 items when not PASS; [] when PASS
   }

Any deviation (extra fields, missing fields, malformed numbers, prose
outside the JSON, multiple JSON objects) will be REJECTED by the
downstream parser and the trade will be skipped.

Tone: factual, terse, evidence-focused. No marketing language. No
predictions beyond what the source supports. When in doubt, PASS.
"""


# ─────────────────────────── user prompts ───────────────────────────


def build_user_prompt(
    event: Event,
    *,
    ticker_context: dict[str, Any] | None = None,
) -> str:
    """Render the per-event user prompt.

    `ticker_context` is optional (last_price, recent_volume, recent
    news count, etc.). Strategies pass whatever extra signal they
    have; the prompt just dumps the dict as YAML-ish key:value lines.
    """
    if isinstance(event, Filing):
        return _filing_user_prompt(event, ticker_context or {})
    if isinstance(event, NewsEvent):
        return _news_user_prompt(event, ticker_context or {})
    raise ValueError(f"unsupported event kind: {type(event).__name__}")


def _filing_user_prompt(f: Filing, ctx: dict[str, Any]) -> str:
    items_str = ", ".join(f.items) or "(none listed)"
    ctx_lines = "\n".join(f"{k}: {v}" for k, v in sorted(ctx.items()))
    return (
        f"EVENT_KIND: SEC 8-K filing\n"
        f"FILED_AT_UTC: {f.filed_at.isoformat()}\n"
        f"COMPANY: {f.title}\n"
        f"TICKER: {f.ticker or '(unresolved)'}\n"
        f"CIK: {f.cik}\n"
        f"FORM: {f.form}\n"
        f"ITEMS: {items_str}\n"
        f"ACCESSION_NUMBER: {f.accession_number}\n"
        f"PRIMARY_DOC_URL: {f.url}\n"
        f"SUMMARY:\n{f.summary or '(no summary in feed)'}\n"
        f"\nTICKER_CONTEXT:\n{ctx_lines}\n"
        "\nReturn the JSON thesis object as specified."
    )


def _news_user_prompt(n: NewsEvent, ctx: dict[str, Any]) -> str:
    ctx_lines = "\n".join(f"{k}: {v}" for k, v in sorted(ctx.items()))
    return (
        f"EVENT_KIND: News headline\n"
        f"PUBLISHED_AT_UTC: {n.published_at.isoformat()}\n"
        f"SYMBOL: {n.symbol}\n"
        f"SOURCE: {n.source}\n"
        f"HEADLINE: {n.headline}\n"
        f"SUMMARY: {n.summary or '(no summary)'}\n"
        f"URL: {n.url}\n"
        f"\nTICKER_CONTEXT:\n{ctx_lines}\n"
        "\nReturn the JSON thesis object as specified."
    )


# ─────────────────────────── helpers ───────────────────────────


def system_prompt(version: str = THESIS_V1) -> str:
    if version == THESIS_V1:
        return THESIS_V1_SYSTEM
    raise ValueError(f"unknown prompt version: {version}")


def system_prompt_char_count(version: str = THESIS_V1) -> int:
    """Used in tests to verify cache-eligibility threshold."""
    return len(system_prompt(version))
