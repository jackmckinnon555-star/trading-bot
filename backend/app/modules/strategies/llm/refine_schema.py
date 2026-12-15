"""Strict-JSON schema for Tier-4 self-refine output (P.26).

Claude's response to the periodic critique is parsed via this pydantic
model in `extra="ignore"` mode (so unknown fields don't break the
parser). Malformed responses log + fall through to NO_ACTION rather
than emit spurious proposals.

Three proposal kinds:

  * ADJUST_PARAM — within or beyond Tier-2 band; the analyzer ALWAYS
    routes to HITL regardless of band, since Tier 4's whole point is
    operator approval before applying.
  * DISABLE_STRATEGY — propose disabling a strategy that has decayed
    or whose audit pattern shows persistent failures.
  * ENABLE_STRATEGY — propose re-enabling a previously decayed strategy
    that now shows recovery.
  * NO_ACTION — explicit "everything within tolerance" signal.

Confidence is 0..1 self-reported by Claude. Operator UI sorts proposals
descending so high-confidence ones surface first.
"""
from __future__ import annotations

from typing import Literal, Union

from pydantic import BaseModel, ConfigDict, Field


class AdjustParamProposal(BaseModel):
    """Propose changing a strategy parameter."""

    model_config = ConfigDict(extra="ignore")

    kind: Literal["ADJUST_PARAM"]
    strategy_id: str = Field(..., min_length=1, max_length=64)
    param: str = Field(..., min_length=1, max_length=64)
    from_value: float
    to_value: float
    reason: str = Field(..., min_length=1, max_length=500)
    confidence: float = Field(..., ge=0.0, le=1.0)


class DisableStrategyProposal(BaseModel):
    model_config = ConfigDict(extra="ignore")

    kind: Literal["DISABLE_STRATEGY"]
    strategy_id: str = Field(..., min_length=1, max_length=64)
    reason: str = Field(..., min_length=1, max_length=500)
    confidence: float = Field(..., ge=0.0, le=1.0)


class EnableStrategyProposal(BaseModel):
    model_config = ConfigDict(extra="ignore")

    kind: Literal["ENABLE_STRATEGY"]
    strategy_id: str = Field(..., min_length=1, max_length=64)
    reason: str = Field(..., min_length=1, max_length=500)
    confidence: float = Field(..., ge=0.0, le=1.0)


class NoActionProposal(BaseModel):
    model_config = ConfigDict(extra="ignore")

    kind: Literal["NO_ACTION"]
    reason: str = Field(..., min_length=1, max_length=500)


class RequestBacktestProposal(BaseModel):
    """P.27.D — Tier 4 multi-step reasoning. Instead of finalizing a
    proposal, Claude can ask for a Tier-5 backtest first: 'before I
    propose, please backtest MOMENTUM_V2.max_spread_bps at 7.0 over
    the last 60 days.' The analyzer runs the validator inline and
    feeds the result to Claude via history on the next call.

    Doesn't go to HITL — it's a meta-action handled by the analyzer
    + Tier 5.
    """

    model_config = ConfigDict(extra="ignore")

    kind: Literal["REQUEST_BACKTEST"]
    strategy_id: str = Field(..., min_length=1, max_length=64)
    param: str = Field(..., min_length=1, max_length=64)
    proposed_value: float
    reason: str = Field(..., min_length=1, max_length=500)


Proposal = Union[
    AdjustParamProposal,
    DisableStrategyProposal,
    EnableStrategyProposal,
    NoActionProposal,
    RequestBacktestProposal,
]


class RefineResponse(BaseModel):
    """Top-level Claude output. `summary` is a 1-3 sentence narrative;
    `proposals` is the typed action list."""

    model_config = ConfigDict(extra="ignore")

    summary: str = Field(..., min_length=1, max_length=2000)
    proposals: list[Proposal] = Field(default_factory=list, max_length=10)
