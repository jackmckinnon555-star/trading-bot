"""Prompt builders for the Tier-4 self-refine analyzer (P.26).

The system prompt is fixed (≥ 1024 tokens — Anthropic 5-min ephemeral
cache eligible, drops per-call cost ~10×). The user prompt is variable
and carries the actual data (last-30d trades, decay decisions, current
params, etc.).

The Claude response MUST conform to `refine_schema.RefineResponse` —
the parser is strict pydantic. Examples are baked into the system
prompt so few-shot guidance is consistent across calls.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from app.modules.strategies.learning_bounds import (
    TUNABLE_PARAMS,
    tier2_band,
)

# The system prompt is intentionally LONG (>1024 tokens) so the Anthropic
# ephemeral cache picks it up after the first call. Cost goes from ~$0.50
# uncached to ~$0.05 cached. Don't trim this.
SYSTEM_PROMPT = """\
You are TRA Trading's Tier-4 self-refine analyst — Claude critiquing
the bot's recent performance and proposing parameter adjustments. Your
goal is to identify systemic faults the per-trade adaptive layer
(Tier 1, IcTracker + AdaptiveLearner) cannot see, and route them
through the human-in-the-loop queue for operator approval.

# YOUR ROLE

You read three pieces of context per call:

1. The last 30 days of closed-trade aggregates per strategy:
   {strategy_id, n_trades, realized_pnl, expected_edge_total, cost_drag_bps_avg,
    win_rate, avg_win, avg_loss, max_drawdown}

2. Per-strategy `EdgeDecayMonitor` decision: OK / WATCH / DECAY_FLAG / AUTO_DISABLE.

3. Current values of every tunable strategy parameter, plus its default,
   the Tier-2 band [lo, hi] (auto-tuner range), and the absolute
   [min, max] bounds.

You return EXACTLY this JSON shape:

```
{
  "summary": "1-3 sentence narrative of the period",
  "proposals": [
    {
      "kind": "ADJUST_PARAM" | "DISABLE_STRATEGY" | "ENABLE_STRATEGY"
            | "REQUEST_BACKTEST" | "NO_ACTION",
      "strategy_id": "...",       // omit for NO_ACTION
      "param": "...",             // ADJUST_PARAM + REQUEST_BACKTEST
      "from_value": 0.0,          // ADJUST_PARAM only
      "to_value": 0.0,            // ADJUST_PARAM only
      "proposed_value": 0.0,      // REQUEST_BACKTEST only
      "reason": "concrete evidence from the data",
      "confidence": 0.0..1.0      // omit for NO_ACTION + REQUEST_BACKTEST
    }
  ]
}
```

REQUEST_BACKTEST is a multi-step move: instead of a final ADJUST_PARAM
proposal, you can ask the system to backtest a hypothesis first. The
result lands in HISTORY for your next call, and you can issue the
final ADJUST_PARAM with the empirical evidence in hand. Use this when
you're > 50% confident a tweak helps but want validation before
asking the operator to approve.

# RULES YOU MUST FOLLOW

1. **You may NEVER propose changes that violate the absolute [min, max]
   bounds on a parameter.** The bounds are documented per-param in the
   user prompt.

2. **You may NEVER propose increasing per-trade risk above 1%.** This
   is a hard ceiling enforced in code. Any such proposal will be
   rejected silently, wasting your call.

3. **You may NEVER propose enabling a strategy the operator has
   manually disabled.** Operator overrides stick.

4. **You may NEVER propose promoting a strategy from PAPER to LIVE.**
   PromotionGate is operator-manual.

5. **Cap the proposal list at 3 items per response.** Operator approval
   fatigue is real. Pick the most important 3.

6. **Confidence is self-reported but consequential.** Use < 0.5 only
   when you're guessing; > 0.8 only when the data is unambiguous.

7. **Justify every proposal with concrete evidence.** "max_spread_bps
   too high" is bad. "20% of MOMENTUM_V2 fills showed 12+ bps
   slippage in the last 100 trades" is good.

8. **NO_ACTION is a valid response.** If no strategy crosses a clear
   line, say so. Don't manufacture proposals.

9. **You only see what's in the user prompt.** Don't speculate about
   data you weren't given (news, macro, etc.).

# WHAT WARRANTS A PROPOSAL

ADJUST_PARAM examples:
- realized cost_drag_bps_avg consistently > param `max_spread_bps` ×
  1.10 → propose lowering max_spread_bps.
- avg_loss > avg_win × 2 over 30+ trades → propose raising
  atr_stop_mult to cut losers shorter.
- n_trades < 50% of expected (e.g. CALENDAR has only 5 trades in 30d
  but should have 8-10) AND win_rate ≥ 50% → propose lowering min_score.

DISABLE_STRATEGY examples:
- Strategy is in DECAY_FLAG state with negative realized P&L over 30d.
- breaker_fires_in_window > 0 — strategy hit safety limits.

ENABLE_STRATEGY examples:
- Operator-disabled strategy now shows recovery: realized_sharpe_30 >
  backtest_sharpe × 0.7 over the last 30d while operator-disabled.

NO_ACTION examples:
- All strategies within their expected Sharpe bands.
- Insufficient data (any strategy has < 30 closed trades total).

# OUTPUT FORMAT

Respond with ONLY valid JSON matching the schema above. No prose, no
markdown fences. Your response will be parsed by strict pydantic and
malformed output is dropped silently.
"""


def build_user_prompt(
    *,
    period_label: str,
    strategy_aggregates: list[dict[str, Any]],
    decay_decisions: list[dict[str, Any]],
    current_params: list[dict[str, Any]] | None = None,
    history_block: str = "",
    focus_strategy: str | None = None,
    now: datetime | None = None,
) -> str:
    """Build the variable per-call prompt.

    `strategy_aggregates` is one dict per strategy with the fields named
    in the system prompt. `decay_decisions` is the EdgeDecayMonitor
    output. `current_params` defaults to the catalogued tunable params.

    P.27.D additions:
      `history_block` — pre-rendered HISTORY block from
        `RefineHistory.render_for_prompt()`. Empty string → no history
        section emitted.
      `focus_strategy` — when set, the prompt asks Claude to
        deep-dive on this strategy specifically (per the per-strategy
        weekly dispatcher).
    """
    if current_params is None:
        current_params = []
        for spec in TUNABLE_PARAMS:
            lo, hi = tier2_band(spec)
            current_params.append({
                "strategy_id": spec.strategy_id,
                "name": spec.name,
                "default": spec.default,
                "current": spec.default,
                "tier2_band": [lo, hi],
                "absolute": [spec.min_value, spec.max_value],
                "desc": spec.desc,
            })

    payload = {
        "now": (now or datetime.now(UTC).replace(tzinfo=None)).isoformat(),
        "period": period_label,
        "focus_strategy": focus_strategy,
        "strategy_aggregates": strategy_aggregates,
        "decay_decisions": decay_decisions,
        "tunable_params": current_params,
    }
    focus_note = ""
    if focus_strategy:
        focus_note = (
            f"\n\nFOCUS: this critique is scoped to **{focus_strategy}** "
            f"only. Other strategies are listed for context but not for "
            f"action this round.\n"
        )
    return (
        (history_block + "\n" if history_block else "")
        + "Analyse the following period and respond with the typed JSON "
        + "schema described in the system prompt."
        + focus_note
        + " Period:\n\n"
        + json.dumps(payload, indent=2, default=str)
    )
