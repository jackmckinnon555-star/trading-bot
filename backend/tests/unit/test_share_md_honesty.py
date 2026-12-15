"""P.95 A7 — SHARE.md is a shipped artifact and must obey the honesty rules.

`SHARE.md` is installed as the operator README for anyone the app is given
to. It is the one document whose job is to persuade a reader to connect a
real brokerage account, which makes it the LAST place invented performance
numbers belong.

The pre-real-money audit found it carrying:
  * a per-strategy Sharpe table with five invented ranges, headed "cited
    Sharpe ranges, net of costs", with no `n` on any figure — while every
    one of those strategies' real-bar backtest verdicts is NO_EDGE or
    INSUFFICIENT_SAMPLE;
  * "Realistic 4-strategy book on $50k: ~$5-10k/yr (10-20% annualized)" —
    a forward return projection with no basis in any artifact on disk;
  * Earnings Short Vol listed as part of the shipped lineup, when
    `requires_options_routing=True` means it can never trade in any mode;
  * "all six lock checks" to connect, when only FIVE are connect gates;
  * a claim that two strategies had "earned" the conviction gate — the
    conviction gate is not an edge test, so the shipped README contradicted
    the shipped code's own honesty note.

These tests pin the CLASS of defect, not the individual sentences, so a
future edit that reintroduces any of them fails here.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

SHARE = Path(__file__).resolve().parents[3] / "SHARE.md"


@pytest.fixture(scope="module")
def text() -> str:
    assert SHARE.is_file(), f"SHARE.md not found at {SHARE}"
    return SHARE.read_text(encoding="utf-8")


def _squash(s: str) -> str:
    """Collapse all whitespace so a markdown-wrapped quote compares equal
    to the single-line constant it came from."""
    return " ".join(s.split())


def _unquote(s: str) -> str:
    """Strip the markdown blockquote marker from the START of each line.

    Must not be done with `lstrip("> ")` — the honesty note itself
    contains `>=`, and a character-set strip eats the `>` of the
    operator.
    """
    return "\n".join(re.sub(r"^\s*>\s?", "", ln) for ln in s.splitlines())


def _body_lines(text: str) -> list[str]:
    """Lines outside fenced code blocks."""
    out, fenced = [], False
    for ln in text.splitlines():
        if ln.lstrip().startswith("```"):
            fenced = not fenced
            continue
        if not fenced:
            out.append(ln)
    return out


def test_no_forward_return_projection(text: str):
    """The single most dangerous line in the repository was a promised
    annual return. No number, large or small, belongs here."""
    patterns = [
        r"\d+\s*[-–]\s*\d+\s*%\s*annualiz",
        r"annualized\)",
        r"\$\s*\d+\s*[-–]\s*\d+\s*k\s*/\s*yr",
        r"/yr\b",
        r"per\s+year",
        r"[Rr]ealistic\s+.*book\s+on\s+\$",
    ]
    for pat in patterns:
        hits = [ln for ln in _body_lines(text) if re.search(pat, ln)]
        assert not hits, (
            f"SHARE.md carries a forward return projection matching {pat!r}: "
            f"{hits}"
        )


def test_no_sharpe_claim_without_an_n(text: str):
    """The honesty mandate is unconditional: every Sharpe travels with the
    sample it was measured on.

    Checks BOTH shapes — a prose line quoting a Sharpe, and a markdown
    table whose HEADER says "Sharpe" while the bare numbers live in the
    rows. The original defect was the second shape, which a naive
    per-line scan misses entirely.
    """
    from app.modules.executor.live_readiness import _HONESTY_NOTE

    # The canonical honesty note DEFINES the paper-consistency gate in
    # terms of a Sharpe ratio ("realized Sharpe >= 0.5x backtest"). That is
    # a description of a threshold, not a performance claim, and the whole
    # point of quoting it verbatim is that it cannot be reworded — so a
    # rule that forbids it would be self-contradictory.
    note_words = set(_squash(_HONESTY_NOTE).split())

    in_sharpe_table = False
    for ln in _body_lines(text):
        stripped = ln.strip()
        if stripped.startswith(">") and set(
            _squash(_unquote(stripped)).split()
        ) <= note_words:
            continue
        is_row = stripped.startswith("|")
        if is_row and re.search(r"\bSharpe\b", ln, re.I):
            in_sharpe_table = True
            continue
        if in_sharpe_table:
            if not is_row:
                in_sharpe_table = False
            elif not set(stripped) <= set("|-: "):  # skip the separator row
                assert re.search(r"\bn\s*=\s*\d", ln), (
                    f"row of a Sharpe table with no n=: {stripped!r}"
                )
            continue
        if re.search(r"\bSharpe\b", ln, re.I) and re.search(r"\d\.\d", ln):
            assert re.search(r"\bn\s*=\s*\d", ln), (
                f"Sharpe claim with no n= in SHARE.md: {stripped!r}"
            )


def test_connect_gate_count_matches_the_code(text: str):
    """This is the test that would have caught six-vs-five.

    Five gates are required to CONNECT; the sixth ("armed for today") is
    order-time. `connect_ready` and `orders_ready` exist precisely because
    they differ.
    """
    from app.modules.executor.live_trading_lock import REQUIRED_FOR_CONNECT

    expected = len(REQUIRED_FOR_CONNECT)
    words = {
        "one": 1, "two": 2, "three": 3, "four": 4,
        "five": 5, "six": 6, "seven": 7,
    }
    claims: list[tuple[str, int]] = []
    for ln in _body_lines(text):
        for m in re.finditer(
            r"\b(all\s+)?(\w+|\d+)[- ](?:lock[- ])?check", ln, re.I
        ):
            tok = m.group(2).lower()
            n = words.get(tok, int(tok) if tok.isdigit() else None)
            if n is not None:
                claims.append((ln.strip(), n))
        for m in re.finditer(r"\b(?:all\s+)?(\w+|\d+)\s+lock\s+checks", ln, re.I):
            tok = m.group(1).lower()
            n = words.get(tok, int(tok) if tok.isdigit() else None)
            if n is not None:
                claims.append((ln.strip(), n))

    for line, n in claims:
        assert n == expected, (
            f"SHARE.md claims {n} connect gates but REQUIRED_FOR_CONNECT has "
            f"{expected}: {line!r}"
        )


def test_honesty_note_matches_the_code_verbatim(text: str):
    """Quote the API's own honesty note rather than paraphrasing it, so
    README and code cannot drift apart.

    Compared with whitespace squashed, since markdown wraps the quote
    across lines with `> ` prefixes.
    """
    from app.modules.executor.live_readiness import _HONESTY_NOTE

    core = "NOT a claim that a strategy has an edge"
    assert core in _HONESTY_NOTE, "the code's honesty note changed shape"
    flat = _squash(_unquote(text))
    assert _squash(_HONESTY_NOTE) in flat, (
        "SHARE.md should carry the code's own honesty note verbatim so the "
        "two cannot drift"
    )


def test_no_untradeable_strategy_is_listed_as_shipped(text: str):
    """EARNINGS_SHORT_VOL requires options routing, which exists in NO
    mode — listing it as part of the lineup is a promise the app cannot
    keep."""
    for ln in _body_lines(text):
        if re.search(r"earnings\s+short\s+vol", ln, re.I):
            assert re.search(
                r"not\s+tradeable|cannot\s+trade|never\s+trades|options\s+routing",
                ln,
                re.I,
            ), (
                "Earnings Short Vol is listed without noting it can never "
                f"trade: {ln.strip()!r}"
            )


def test_states_that_no_strategy_has_a_demonstrated_edge(text: str):
    """The affirmative claim the reader most needs before wiring up a
    brokerage account."""
    assert re.search(r"no\s+strategy\s+has\b", text, re.I), (
        "SHARE.md must state plainly that no strategy has demonstrated an "
        "edge on real bars"
    )
