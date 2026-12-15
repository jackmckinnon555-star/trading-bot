"""Tests for P.47 LLM_EVENT small-cap catalyst classifier."""
from __future__ import annotations


from app.modules.strategies.llm_event_catalyst_classifier import (
    RUNNER_CATALYSTS,
    amplify_confidence,
    classify_catalyst,
)


# ────────────────────── classify_catalyst ──────────────────────


def test_ma_acquisition_announcement():
    r = classify_catalyst("XYZ Inc to acquire ABC for $1.2B all-cash")
    assert r.type == "M&A"
    assert r.is_runner_catalyst is True


def test_fda_approval():
    r = classify_catalyst("Company X receives FDA approval for new drug")
    assert r.type == "FDA"
    assert r.is_runner_catalyst is True


def test_fda_phase_3_topline():
    r = classify_catalyst("Topline Phase 3 results meet primary endpoint")
    assert r.type == "FDA"


def test_contract_win():
    r = classify_catalyst("Company X awarded contract by US Government")
    assert r.type == "CONTRACT"
    assert r.is_runner_catalyst is True


def test_short_squeeze_signal():
    r = classify_catalyst("Heavy short interest squeezes stock 40%")
    assert r.type == "SHORT_SQUEEZE"
    assert r.is_runner_catalyst is True


def test_earnings_beat_not_runner():
    """Earnings beat is a catalyst but NOT in the 'runner' class —
    it can still be traded, just without the confidence amplifier."""
    r = classify_catalyst("Q3 earnings beats estimates by 25%")
    assert r.type == "EARNINGS_BEAT"
    assert r.is_runner_catalyst is False


def test_management_change():
    r = classify_catalyst("CEO steps down as ceo amid board reorganization")
    assert r.type == "MGMT_CHANGE"


def test_pivot_reverse_split():
    r = classify_catalyst("Board approves reverse stock split")
    assert r.type == "PIVOT"


def test_other_when_no_keyword_matches():
    r = classify_catalyst("Company hosts shareholder meeting next month")
    assert r.type == "OTHER"
    assert r.is_runner_catalyst is False


def test_empty_headline_returns_other():
    assert classify_catalyst("").type == "OTHER"
    assert classify_catalyst(None).type == "OTHER"


def test_8k_item_201_classified_as_ma():
    """SEC 8-K Item 2.01 (Completion of Acquisition) — recognized
    even when the headline is generic."""
    r = classify_catalyst("Q3 routine filing", filing_kind="8-K Item 2.01")
    assert r.type == "M&A"


# ────────────────────── amplify_confidence ──────────────────────


def test_amplifier_skipped_for_non_runner():
    """Earnings beat on a small-cap should NOT amplify — only the
    runner-class catalysts get the boost."""
    out = amplify_confidence(0.60, is_runner_catalyst=False, is_small_cap=True)
    assert abs(out - 0.60) < 1e-9


def test_amplifier_skipped_for_large_cap():
    """M&A on a large-cap — no amplifier (small-cap movements >>
    large-cap on catalysts; large-caps already efficiently priced)."""
    out = amplify_confidence(0.60, is_runner_catalyst=True, is_small_cap=False)
    assert abs(out - 0.60) < 1e-9


def test_amplifier_applies_for_runner_smallcap():
    """The intended case: 1.3× boost."""
    out = amplify_confidence(0.60, is_runner_catalyst=True, is_small_cap=True)
    assert abs(out - 0.78) < 1e-9


def test_amplifier_caps_at_095():
    """Even a high base × 1.3 caps at 0.95 — we never claim certainty."""
    out = amplify_confidence(0.80, is_runner_catalyst=True, is_small_cap=True)
    # 0.80 × 1.3 = 1.04 → cap at 0.95.
    assert out == 0.95


def test_amplifier_clips_to_unit_interval():
    """Base confidence outside [0,1] gets clipped on the non-amplifier
    path so the caller never sees garbage."""
    assert amplify_confidence(-0.5, is_runner_catalyst=False, is_small_cap=False) == 0.0
    assert amplify_confidence(1.5, is_runner_catalyst=False, is_small_cap=False) == 1.0


# ────────────────────── invariants ──────────────────────


def test_runner_catalyst_set_membership():
    """The four 'runner' catalysts. Future contributors adding to this
    set should know it widens the amplifier blast radius."""
    assert RUNNER_CATALYSTS == frozenset(
        {"M&A", "FDA", "CONTRACT", "SHORT_SQUEEZE"}
    )
