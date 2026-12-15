"""LLM_EVENT small-cap catalyst classifier (P.47).

A small, pure-function helper that classifies an incoming news
headline + filing kind into one of N canonical "catalyst types."
LLM_EVENT uses this to:

  1. Amplify confidence by 1.3× (capped at 0.95) when the catalyst
     type is the "strong-runner" class (M&A, FDA, CONTRACT,
     SHORT_SQUEEZE) AND the stock is in the small-cap universe.
  2. Tighten the entry window from the default 2 hours down to 30
     minutes — small-cap catalyst alpha decays fast.

Keeping this OUT of llm_event.py so the classifier is independently
unit-testable + tweakable without touching the LLM pipeline. The
function is keyword-based (no Claude needed for the classification
itself — only for the thesis extraction downstream).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

CatalystType = Literal[
    "M&A",            # acquisition / merger
    "FDA",            # drug approval, trial milestone
    "CONTRACT",       # major contract, partnership win
    "PIVOT",          # reverse split, name change, business pivot
    "SHORT_SQUEEZE",  # high SI + positive news
    "EARNINGS_BEAT",  # earnings surprise
    "MGMT_CHANGE",    # CEO change, board shakeup
    "OTHER",          # default — no specific catalyst class
]


# Catalyst classes that historically drive the LARGEST small-cap
# spikes. Confidence amplifier kicks in for these.
RUNNER_CATALYSTS: frozenset[CatalystType] = frozenset({
    "M&A", "FDA", "CONTRACT", "SHORT_SQUEEZE",
})


# Keyword → catalyst type map. Order matters — the classifier
# returns the FIRST match (so more specific keywords go before
# generic ones). All comparisons are case-insensitive.
_KEYWORD_MAP: list[tuple[CatalystType, tuple[str, ...]]] = [
    (
        "M&A",
        (
            "acquires", "acquired by", "acquisition", "to acquire",
            "merger", "to merge", "definitive agreement",
            "all-cash transaction", "buyout", "tender offer",
            "going private", "strategic alternatives",
        ),
    ),
    (
        "FDA",
        (
            "fda approval", "fda approves", "fda accepts",
            "fda grants", "phase 3", "phase iii", "phase 2",
            "phase ii", "topline results", "primary endpoint",
            "breakthrough designation", "orphan drug",
            "new drug application", "nda accepted", "pdufa",
            "biologics license", "510(k) clearance",
        ),
    ),
    (
        "CONTRACT",
        (
            "awarded contract", "contract award", "wins contract",
            "signed agreement with", "strategic partnership",
            "joint venture", "master service agreement",
            "supply agreement", "licensing agreement",
            "select", "selected as", "exclusive distributor",
            "government contract",
        ),
    ),
    (
        "SHORT_SQUEEZE",
        (
            "short squeeze", "short interest", "gamma squeeze",
            "high short interest", "shorts capitulate",
        ),
    ),
    (
        "EARNINGS_BEAT",
        (
            "beats estimates", "tops estimates", "raises guidance",
            "raised outlook", "record revenue", "record quarter",
            "exceeds expectations", "above consensus",
            "earnings beat", "raised forecast",
        ),
    ),
    (
        "PIVOT",
        (
            "reverse stock split", "name change", "rebranding",
            "spin-off", "spinoff", "to spin off", "pivot to",
            "strategic pivot", "discontinues",
        ),
    ),
    (
        "MGMT_CHANGE",
        (
            "appoints ceo", "new ceo", "steps down as ceo",
            "resigns as", "interim ceo", "announces departure",
            "board reorganization",
        ),
    ),
]


@dataclass(slots=True, frozen=True)
class CatalystResult:
    """Result of `classify_catalyst()`.

    `is_runner_catalyst` is the convenience flag for downstream
    amplifier logic — True for M&A/FDA/CONTRACT/SHORT_SQUEEZE.
    """
    type: CatalystType
    matched_keywords: tuple[str, ...]

    @property
    def is_runner_catalyst(self) -> bool:
        return self.type in RUNNER_CATALYSTS


def classify_catalyst(
    headline: str | None,
    filing_kind: str | None = None,
) -> CatalystResult:
    """Classify a news/filing event into a catalyst type.

    `headline` is the news headline or filing-summary text.
    `filing_kind` is the SEC form (e.g. "8-K", "S-1", "DEFA14A").
    Most 8-K item codes are not in headlines so we treat the
    filing_kind as an additional signal — `8-K item 2.01` (asset
    acquisition) → strongly biases toward M&A.

    Returns a CatalystResult with the matched type and the
    triggering keywords (for audit + debugging).
    """
    text = (headline or "").lower().strip()

    # First, special-case 8-K item codes when present in the
    # filing_kind string (some clients pass "8-K item 2.01"):
    fk = (filing_kind or "").lower().strip()
    if "8-k item 1.01" in fk or "8-k item 2.01" in fk:
        # Material Definitive Agreement / Completion of Acquisition
        return CatalystResult(type="M&A", matched_keywords=(fk,))
    if "8-k item 5.02" in fk:
        # Departure / appointment of officers.
        return CatalystResult(type="MGMT_CHANGE", matched_keywords=(fk,))

    if not text:
        return CatalystResult(type="OTHER", matched_keywords=())

    for cat_type, keywords in _KEYWORD_MAP:
        matched = tuple(k for k in keywords if k in text)
        if matched:
            return CatalystResult(type=cat_type, matched_keywords=matched)

    return CatalystResult(type="OTHER", matched_keywords=())


def amplify_confidence(
    base_confidence: float,
    *,
    is_runner_catalyst: bool,
    is_small_cap: bool,
    cap: float = 0.95,
    factor: float = 1.3,
) -> float:
    """Apply the small-cap catalyst confidence amplifier.

    When `is_runner_catalyst AND is_small_cap`, multiply base
    confidence by `factor` (default 1.3). Clip to `cap` (default
    0.95 — we never claim near-certainty).

    Else return the base confidence unchanged.
    """
    if not (is_runner_catalyst and is_small_cap):
        return max(0.0, min(1.0, base_confidence))
    amplified = base_confidence * factor
    return max(0.0, min(cap, amplified))


__all__ = [
    "CatalystType",
    "RUNNER_CATALYSTS",
    "CatalystResult",
    "classify_catalyst",
    "amplify_confidence",
]
