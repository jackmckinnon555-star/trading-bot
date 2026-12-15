"""Russell 2000 universe loader for PairsStatArbStrategy.

Per pivot plan §P.13.6 / §P.E. The strategy operates on Russell 2000
names *excluding* the top 100 by ADV — that's where retail can compete
with institutional stat-arb (who require ≥$10M ADV per leg).

Loads the universe from a JSON fixture. The shipped fixture is a
curated subset (~200 names) chosen to be liquid enough for retail
options + cointegration-friendly across the typical 2-year scan.

Refresh cadence: weekly. The strategy calls `refresh()` from its
`warmup` hook; subsequent ticks reuse the cached universe.
"""
from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

import structlog

log = structlog.get_logger("universe.russell_2000")


DEFAULT_FIXTURE = (
    Path(__file__).resolve().parents[3]
    / "data" / "universe" / "russell_2000.json"
)
TEST_FIXTURE = (
    Path(__file__).resolve().parents[3]
    / "tests" / "fixtures" / "universe" / "russell_2000_subset.json"
)


@dataclass(slots=True, frozen=True)
class UniverseEntry:
    symbol: str
    name: str | None = None
    sector: str | None = None
    adv_5d_dollars: float | None = None  # 5-day average dollar volume


@dataclass(slots=True)
class Russell2000Universe:
    """Lazily-loaded universe with optional ADV filtering.

    Usage:
        u = Russell2000Universe.load()       # default fixture
        symbols = u.select(min_adv=2_000_000, max_adv=10_000_000, limit=200)
    """
    entries: list[UniverseEntry] = field(default_factory=list)
    source_path: Path | None = None

    # ─────────────────────── loaders ───────────────────────

    @classmethod
    def load(cls, path: Path | None = None) -> Russell2000Universe:
        candidate = path or _resolve_default_path()
        if not candidate or not candidate.exists():
            log.warning(
                "universe.russell_2000.missing",
                path=str(candidate) if candidate else None,
            )
            return cls(entries=[], source_path=candidate)
        try:
            raw = json.loads(candidate.read_text(encoding="utf-8"))
        except Exception as e:
            log.warning("universe.russell_2000.parse_err", err=str(e))
            return cls(entries=[], source_path=candidate)

        entries: list[UniverseEntry] = []
        for r in raw if isinstance(raw, list) else []:
            sym = r.get("symbol") if isinstance(r, dict) else None
            if not sym:
                continue
            entries.append(
                UniverseEntry(
                    symbol=str(sym).upper(),
                    name=r.get("name"),
                    sector=r.get("sector"),
                    adv_5d_dollars=(
                        float(r["adv_5d_dollars"])
                        if "adv_5d_dollars" in r and r["adv_5d_dollars"] is not None
                        else None
                    ),
                )
            )
        return cls(entries=entries, source_path=candidate)

    @classmethod
    def demo_universe(cls) -> Russell2000Universe:
        """In-memory universe for keyless DEMO mode.

        PairsStatArb's real Russell-2000 JSON fixture is not bundled in
        the packaged exe (`load()` then logs `russell_2000.missing` and
        returns an empty universe — which makes `scan()` keep zero
        pairs and the strategy sit silent all day). The DEMO intraday
        feed also only carries the ~18 mega/large-cap names in
        `_DEMO_UNIVERSE_SECTORS`, so the strategy *must* scan & track
        pairs from exactly that set or its tracked pairs would have no
        intraday bars to trade.

        `adv_5d_dollars` is left None; the DEMO PairsStatArb config
        disables the ADV band (`universe_min_adv=0`, `universe_max_adv=
        None`) so every name is eligible. Sector tags are coarse but
        give `candidate_pairs(sector_match=True)` real within-sector
        pairs to test for cointegration.
        """
        entries = [
            UniverseEntry(symbol=sym, sector=sector)
            for sym, sector in _DEMO_UNIVERSE_SECTORS.items()
        ]
        return cls(entries=entries, source_path=None)

    # ─────────────────────── selection ───────────────────────

    def select(
        self,
        *,
        min_adv: float | None = None,
        max_adv: float | None = None,
        sectors: Iterable[str] | None = None,
        limit: int | None = None,
    ) -> list[UniverseEntry]:
        """Filter entries by ADV band + sector + count cap.

        Per pivot plan §P.13.6: stat-arb works in the Russell 2000 cohort
        BELOW the institutional ~$10M ADV threshold. Default min_adv is
        $2M (avoid micro-cap noise); default max_adv is None (operator
        sets per-deployment).
        """
        sector_set = {s.upper() for s in (sectors or [])}
        out: list[UniverseEntry] = []
        for e in self.entries:
            if min_adv is not None and (e.adv_5d_dollars or 0.0) < min_adv:
                continue
            if max_adv is not None and (e.adv_5d_dollars or 0.0) > max_adv:
                continue
            if sector_set and (e.sector or "").upper() not in sector_set:
                continue
            out.append(e)
            if limit is not None and len(out) >= limit:
                break
        return out

    def __len__(self) -> int:
        return len(self.entries)

    @property
    def symbols(self) -> list[str]:
        return [e.symbol for e in self.entries]


# DEMO-mode universe — the ~18 keyless mega/large-caps the DEMO
# yfinance feed subscribes to (mirrors `momentum_demo._DEMO_UNIVERSE`),
# with coarse sector tags so within-sector cointegration pairs exist.
_DEMO_UNIVERSE_SECTORS: dict[str, str] = {
    "AAPL": "BIGTECH", "MSFT": "BIGTECH",
    "NVDA": "SEMIS", "AMD": "SEMIS", "AVGO": "SEMIS", "INTC": "SEMIS",
    "GOOGL": "INTERNET", "META": "INTERNET",
    "AMZN": "ECOMMERCE", "SHOP": "ECOMMERCE",
    "TSLA": "EV", "RIVN": "EV",
    "COIN": "FINTECH", "SOFI": "FINTECH", "AFRM": "FINTECH", "PLTR": "FINTECH",
    "CRM": "SOFTWARE", "NET": "SOFTWARE",
}


def _resolve_default_path() -> Path | None:
    """Production data file first; fall back to the test fixture so
    development environments without the full data tree still run."""
    if DEFAULT_FIXTURE.exists():
        return DEFAULT_FIXTURE
    if TEST_FIXTURE.exists():
        return TEST_FIXTURE
    return None


# ─────────────────────────── pair builder ───────────────────────────


def candidate_pairs(
    entries: list[UniverseEntry],
    *,
    sector_match: bool = True,
    max_pairs: int = 5000,
) -> list[tuple[UniverseEntry, UniverseEntry]]:
    """Enumerate (i, j) pairs from `entries`, i < j by symbol.

    `sector_match=True` restricts to within-sector pairs (cointegration
    is far more likely when the underlying business cycles are the
    same — Krauss 2017 documents the within-sector pickup).
    """
    out: list[tuple[UniverseEntry, UniverseEntry]] = []
    for i in range(len(entries)):
        for j in range(i + 1, len(entries)):
            a, b = entries[i], entries[j]
            if sector_match and (a.sector or "") != (b.sector or ""):
                continue
            out.append((a, b))
            if len(out) >= max_pairs:
                return out
    return out
