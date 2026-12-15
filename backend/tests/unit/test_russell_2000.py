"""Russell 2000 universe loader tests (P.E.3)."""
from __future__ import annotations
from pathlib import Path


from app.modules.universe_optimizer.russell_2000 import (
    Russell2000Universe,
    UniverseEntry,
    candidate_pairs,
)


def _fixture_path() -> Path:
    return (
        Path(__file__).resolve().parents[1]
        / "fixtures" / "universe" / "russell_2000_subset.json"
    )


# ─────────────────────────── load ───────────────────────────


def test_load_default_fixture_returns_entries():
    u = Russell2000Universe.load(_fixture_path())
    assert len(u) > 0
    assert all(isinstance(e, UniverseEntry) for e in u.entries)
    assert all(e.symbol == e.symbol.upper() for e in u.entries)


def test_load_missing_path_returns_empty(tmp_path):
    u = Russell2000Universe.load(tmp_path / "does-not-exist.json")
    assert len(u) == 0


def test_load_malformed_returns_empty(tmp_path):
    p = tmp_path / "bad.json"
    p.write_text("not json at all")
    u = Russell2000Universe.load(p)
    assert len(u) == 0


# ─────────────────────────── select ───────────────────────────


def test_select_filters_by_min_adv():
    u = Russell2000Universe.load(_fixture_path())
    big = u.select(min_adv=100_000_000)
    assert all(
        (e.adv_5d_dollars or 0) >= 100_000_000 for e in big
    )


def test_select_filters_by_max_adv_excludes_top_100():
    """Pivot plan §P.13.6 — pairs lives BELOW the institutional ~$10M
    ADV threshold. Default max_adv=$10M filters out mega-caps."""
    u = Russell2000Universe.load(_fixture_path())
    small = u.select(max_adv=10_000_000)
    assert all((e.adv_5d_dollars or 0) <= 10_000_000 for e in small)
    # AAPL/MSFT/NVDA should be filtered out.
    syms = {e.symbol for e in small}
    assert "AAPL" not in syms
    assert "NVDA" not in syms


def test_select_filters_by_sector():
    u = Russell2000Universe.load(_fixture_path())
    healthcare = u.select(sectors=["Healthcare"])
    assert healthcare and all(
        e.sector == "Healthcare" for e in healthcare
    )


def test_select_respects_limit():
    u = Russell2000Universe.load(_fixture_path())
    capped = u.select(limit=3)
    assert len(capped) == 3


# ─────────────────────────── candidate_pairs ───────────────────────────


def test_candidate_pairs_within_sector_only():
    u = Russell2000Universe.load(_fixture_path())
    healthcare = u.select(sectors=["Healthcare"])
    pairs = candidate_pairs(healthcare, sector_match=True)
    # All pairs share sector.
    assert pairs
    for a, b in pairs:
        assert a.sector == b.sector


def test_candidate_pairs_caps_at_max():
    u = Russell2000Universe.load(_fixture_path())
    pairs = candidate_pairs(u.entries, sector_match=False, max_pairs=10)
    assert len(pairs) <= 10


def test_candidate_pairs_no_self_pair():
    u = Russell2000Universe.load(_fixture_path())
    pairs = candidate_pairs(u.entries[:5], sector_match=False)
    for a, b in pairs:
        assert a.symbol != b.symbol


# ─────────────────────────── symbols property ───────────────────────────


def test_symbols_property_returns_all_symbols():
    u = Russell2000Universe.load(_fixture_path())
    assert len(u.symbols) == len(u.entries)
    assert all(isinstance(s, str) for s in u.symbols)
