"""Strict thesis parser tests — 5+ well-formed and 5+ malformed cases.

Per pivot plan §P.C.S2 acceptance.
"""
from __future__ import annotations
import json


from app.modules.strategies.llm.parser import (
    parse_thesis_response,
)


# ─────────────────────────── well-formed (5) ───────────────────────────


def _buy_payload() -> dict:
    return {
        "direction": "BUY",
        "confidence": 0.72,
        "entry": 195.40,
        "stop": 191.49,
        "target": 203.22,
        "thesis": "8-K Item 2.02 reports 18% YoY revenue growth, 12% above consensus.",
        "risk_factors": [
            "Pre-market may already price in the beat",
            "Sector rotation into defensives could blunt follow-through",
        ],
    }


def test_well_formed_buy():
    raw = json.dumps(_buy_payload())
    r = parse_thesis_response(raw)
    assert r.ok
    assert r.thesis.direction == "BUY"
    assert r.thesis.confidence == 0.72
    assert len(r.thesis.risk_factors) == 2


def test_well_formed_sell_with_inverted_bracket():
    payload = {
        "direction": "SELL",
        "confidence": 0.68,
        "entry": 100.0,
        "stop": 102.5,
        "target": 96.0,
        "thesis": "Item 4.02 non-reliance disclosure; restated financials due.",
        "risk_factors": ["Short squeeze risk if covering accelerates"],
    }
    r = parse_thesis_response(json.dumps(payload))
    assert r.ok
    assert r.thesis.direction == "SELL"
    assert r.thesis.target < r.thesis.entry < r.thesis.stop


def test_well_formed_pass_allows_null_levels():
    payload = {
        "direction": "PASS",
        "confidence": 0.50,
        "entry": None,
        "stop": None,
        "target": None,
        "thesis": "Filing only contains Item 9.01; procedural with no thesis.",
        "risk_factors": [],
    }
    r = parse_thesis_response(json.dumps(payload))
    assert r.ok
    assert r.thesis.direction == "PASS"
    assert r.thesis.entry is None


def test_well_formed_lowercase_direction_normalized():
    payload = _buy_payload()
    payload["direction"] = "buy"
    r = parse_thesis_response(json.dumps(payload))
    assert r.ok
    assert r.thesis.direction == "BUY"


def test_well_formed_with_markdown_fence():
    """LLMs occasionally wrap JSON in a ```json fence even when told not to.
    The parser should strip the fence."""
    body = "```json\n" + json.dumps(_buy_payload()) + "\n```"
    r = parse_thesis_response(body)
    assert r.ok


def test_well_formed_with_leading_prose_extracts_first_object():
    """Some preamble then JSON — extract the first {...} block."""
    body = "Here is the thesis:\n" + json.dumps(_buy_payload())
    r = parse_thesis_response(body)
    assert r.ok


# ─────────────────────────── malformed (5+) ───────────────────────────


def test_malformed_no_json_object():
    r = parse_thesis_response("this is just prose with no JSON")
    assert not r.ok
    assert r.error == "no_json_object_found"


def test_malformed_invalid_direction_value():
    payload = _buy_payload()
    payload["direction"] = "MAYBE"
    r = parse_thesis_response(json.dumps(payload))
    assert not r.ok
    assert "direction" in r.error.lower()


def test_malformed_confidence_out_of_range():
    payload = _buy_payload()
    payload["confidence"] = 1.5
    r = parse_thesis_response(json.dumps(payload))
    assert not r.ok
    assert "confidence" in r.error.lower()


def test_malformed_buy_with_inverted_bracket():
    payload = _buy_payload()
    payload["stop"] = 200.0   # stop > entry → BUY inversion
    r = parse_thesis_response(json.dumps(payload))
    assert not r.ok
    assert "stop < entry < target" in r.error.lower() or "buy" in r.error.lower()


def test_malformed_buy_missing_risk_factors():
    payload = _buy_payload()
    payload["risk_factors"] = []
    r = parse_thesis_response(json.dumps(payload))
    assert not r.ok
    assert "risk_factors" in r.error.lower()


def test_malformed_thesis_too_long():
    payload = _buy_payload()
    payload["thesis"] = "x" * 400
    r = parse_thesis_response(json.dumps(payload))
    assert not r.ok
    assert "thesis" in r.error.lower()


def test_malformed_buy_missing_entry_when_required():
    payload = _buy_payload()
    payload["entry"] = None
    r = parse_thesis_response(json.dumps(payload))
    assert not r.ok


def test_malformed_negative_price():
    payload = _buy_payload()
    payload["entry"] = -5.0
    r = parse_thesis_response(json.dumps(payload))
    assert not r.ok


def test_malformed_multiple_json_objects():
    body = json.dumps(_buy_payload()) + "\n" + json.dumps(_buy_payload())
    r = parse_thesis_response(body)
    assert not r.ok
    assert r.error == "multiple_json_objects"


def test_malformed_invalid_json_syntax():
    r = parse_thesis_response('{"direction": "BUY", "confidence": 0.7,}')
    assert not r.ok
    assert "json_decode" in r.error


def test_malformed_empty_response():
    assert not parse_thesis_response(None).ok
    assert not parse_thesis_response("").ok
    assert not parse_thesis_response("   \n").ok


# ─────────────────────────── ParseResult invariant ───────────────────────────


def test_parse_result_invariant_one_or_other():
    """`thesis` and `error` are mutually exclusive — exactly one is set."""
    ok = parse_thesis_response(json.dumps(_buy_payload()))
    assert ok.ok and ok.thesis is not None and ok.error is None
    bad = parse_thesis_response("nope")
    assert (not bad.ok) and bad.thesis is None and bad.error is not None


def test_parse_result_preserves_raw_response():
    """raw_response must round-trip so the audit log can capture what
    the model actually emitted (truncated by the strategy, not the parser)."""
    raw = "garbage"
    r = parse_thesis_response(raw)
    assert r.raw_response == raw
