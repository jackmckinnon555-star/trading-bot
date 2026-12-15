"""Tests for P.47 SmallCapUniverse loader."""
from __future__ import annotations

from pathlib import Path

from app.modules.strategies.small_cap_universe import (
    SmallCapEntry,
    SmallCapUniverse,
)


def test_demo_universe_returns_nonempty():
    """DEMO operators need a working universe without external keys.
    P.45.G1 pattern — bundled in-memory list."""
    u = SmallCapUniverse.demo_universe()
    assert len(u) >= 30
    # P.55 — INNO (the operator-mentioned ticker that inspired the
    # strategy) is itself delisted; RGTI replaced it as the canonical
    # runner exemplar. The 9 delisted names must stay OUT (they had
    # no daily bars from any source → permanent prior_close skips).
    assert "RGTI" in u.symbols  # quantum runner exemplar
    assert "MARA" in u.symbols  # crypto runner exemplar
    assert "IONQ" in u.symbols  # quantum/AI exemplar
    delisted = {"BITF", "FFIE", "HEAR", "INNO", "IRBT", "MULN",
                "PROG", "SDC", "WISH"}
    assert not (delisted & set(u.symbols))


def test_demo_universe_all_entries_have_sector():
    u = SmallCapUniverse.demo_universe()
    for e in u.entries:
        assert e.sector is not None
        assert len(e.sector) > 0


def test_load_from_fixture_file(tmp_path):
    """Round-trip load → in-memory list."""
    fixture = tmp_path / "universe.json"
    fixture.write_text(
        '[{"symbol": "FOO", "sector": "TECH", "market_cap_usd": 100000000,'
        ' "avg_dollar_volume_5d": 1000000, "runner_tags": ["test"]}]'
    )
    u = SmallCapUniverse.load(fixture)
    assert len(u) == 1
    assert u.entries[0].symbol == "FOO"
    assert u.entries[0].runner_tags == ("test",)


def test_load_missing_file_returns_empty():
    """Missing fixture must not crash — returns empty universe."""
    u = SmallCapUniverse.load(Path("/nonexistent/path.json"))
    assert len(u) == 0


def test_select_filters_by_market_cap():
    entries = [
        SmallCapEntry("TINY", market_cap_usd=10_000_000),
        SmallCapEntry("OK", market_cap_usd=500_000_000),
        SmallCapEntry("HUGE", market_cap_usd=5_000_000_000),
    ]
    u = SmallCapUniverse(entries=entries)
    out = u.select(
        min_market_cap=50_000_000,
        max_market_cap=2_000_000_000,
        min_adv=None,
    )
    assert {e.symbol for e in out} == {"OK"}


def test_select_filters_by_sector():
    entries = [
        SmallCapEntry("A", sector="BIOTECH", market_cap_usd=100e6),
        SmallCapEntry("B", sector="CRYPTO", market_cap_usd=100e6),
    ]
    u = SmallCapUniverse(entries=entries)
    out = u.select(
        sectors=["BIOTECH"],
        min_market_cap=None,
        max_market_cap=None,
        min_adv=None,
    )
    assert [e.symbol for e in out] == ["A"]


def test_select_respects_limit():
    entries = [SmallCapEntry(f"S{i}", market_cap_usd=100e6) for i in range(10)]
    u = SmallCapUniverse(entries=entries)
    out = u.select(limit=3, min_adv=None)
    assert len(out) == 3
