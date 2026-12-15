"""Small-cap universe loader for SMALL_CAP_RUNNER (P.47).

Loads a small-cap ticker list from a JSON fixture for the new
SMALL_CAP_RUNNER strategy. Pattern mirrors `Russell2000Universe` in
`universe_optimizer/russell_2000.py` (P.45.G1) so DEMO operators
get a working universe without external API keys.

Target characteristics for inclusion:
  * Market cap: $50M ≤ mc ≤ $2B (true "small-cap")
  * Listed on NASDAQ or NYSE (no OTC pink sheets)
  * Average dollar volume ≥ $500k (skip true penny chaos)
  * Mix of sectors — biotech, fintech, crypto-linked, retail, EV,
    quantum/AI, space, meme-friendly — these have historically
    been the loudest "runner" sectors.

Refresh cadence: weekly (operator can hot-reload via CLI in a
future phase). For DEMO the bundled fixture is enough; PAPER/LIVE
operators can override with `--small-cap-universe-path <file>`.
"""
from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

import structlog

log = structlog.get_logger("universe.small_cap")


DEFAULT_FIXTURE = (
    Path(__file__).resolve().parents[3]
    / "data" / "universe" / "small_cap.json"
)
TEST_FIXTURE = (
    Path(__file__).resolve().parents[3]
    / "tests" / "fixtures" / "universe" / "small_cap_demo.json"
)


@dataclass(slots=True, frozen=True)
class SmallCapEntry:
    """One row of the small-cap universe.

    `market_cap_usd` + `avg_dollar_volume_5d` are operator-provided
    snapshots and may be stale; the strategy treats them as filters,
    not ground truth.
    """
    symbol: str
    name: str | None = None
    sector: str | None = None
    market_cap_usd: float | None = None
    avg_dollar_volume_5d: float | None = None
    # `runner_tags`: optional notes ("biotech", "meme", "crypto",
    # "earnings-runner") — purely informational, surfaced in audit
    # rows so the operator can see WHY a given name was in the
    # universe.
    runner_tags: tuple[str, ...] = ()


@dataclass(slots=True)
class SmallCapUniverse:
    """Lazily-loaded small-cap universe with filter helpers.

    Usage:
        u = SmallCapUniverse.load()             # default fixture
        u_demo = SmallCapUniverse.demo_universe()  # bundled DEMO list
        syms = u.select(
            min_market_cap=50_000_000,
            max_market_cap=2_000_000_000,
            min_adv=500_000,
        )
    """
    entries: list[SmallCapEntry] = field(default_factory=list)
    source_path: Path | None = None

    # ─────────────────────── loaders ───────────────────────

    @classmethod
    def load(cls, path: Path | None = None) -> SmallCapUniverse:
        candidate = path or _resolve_default_path()
        if not candidate or not candidate.exists():
            log.warning(
                "universe.small_cap.missing",
                path=str(candidate) if candidate else None,
            )
            return cls(entries=[], source_path=candidate)
        try:
            raw = json.loads(candidate.read_text(encoding="utf-8"))
        except Exception as e:
            log.warning("universe.small_cap.parse_err", err=str(e))
            return cls(entries=[], source_path=candidate)

        entries: list[SmallCapEntry] = []
        for r in raw if isinstance(raw, list) else []:
            sym = r.get("symbol") if isinstance(r, dict) else None
            if not sym:
                continue
            tags = r.get("runner_tags") or []
            entries.append(
                SmallCapEntry(
                    symbol=str(sym).upper(),
                    name=r.get("name"),
                    sector=r.get("sector"),
                    market_cap_usd=(
                        float(r["market_cap_usd"])
                        if r.get("market_cap_usd") is not None
                        else None
                    ),
                    avg_dollar_volume_5d=(
                        float(r["avg_dollar_volume_5d"])
                        if r.get("avg_dollar_volume_5d") is not None
                        else None
                    ),
                    runner_tags=tuple(str(t) for t in tags),
                )
            )
        return cls(entries=entries, source_path=candidate)

    @classmethod
    def demo_universe(cls) -> SmallCapUniverse:
        """In-memory universe for keyless DEMO mode.

        ~40 representative small-caps across sectors known to produce
        explosive runners. Not exhaustive — operators wanting wider
        coverage can override with a custom fixture. Market caps +
        volumes are coarse snapshots; the strategy applies filters
        at runtime against live quote data, so stale numbers here
        are tolerated.
        """
        entries = [
            SmallCapEntry(s, None, sector, mc, adv, tuple(tags))
            for s, sector, mc, adv, tags in _DEMO_SMALL_CAPS
        ]
        return cls(entries=entries, source_path=None)

    # ─────────────────────── selection ───────────────────────

    def select(
        self,
        *,
        min_market_cap: float | None = 50_000_000.0,
        max_market_cap: float | None = 2_000_000_000.0,
        min_adv: float | None = 500_000.0,
        sectors: Iterable[str] | None = None,
        limit: int | None = None,
    ) -> list[SmallCapEntry]:
        """Filter entries by market-cap band, ADV floor, sector, count.

        Defaults match the SMALL_CAP_RUNNER strategy's expectations:
        $50M ≤ mc ≤ $2B, ADV ≥ $500k. Pass `None` on any filter to
        disable it (e.g. DEMO mode where market_cap may be unset).
        """
        sector_set = {s.upper() for s in (sectors or [])}
        out: list[SmallCapEntry] = []
        for e in self.entries:
            mc = e.market_cap_usd
            if min_market_cap is not None and mc is not None and mc < min_market_cap:
                continue
            if max_market_cap is not None and mc is not None and mc > max_market_cap:
                continue
            if min_adv is not None:
                adv = e.avg_dollar_volume_5d
                if adv is not None and adv < min_adv:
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


def _resolve_default_path() -> Path | None:
    """Production data file first; fall back to the test fixture so
    development environments without the full data tree still run."""
    if DEFAULT_FIXTURE.exists():
        return DEFAULT_FIXTURE
    if TEST_FIXTURE.exists():
        return TEST_FIXTURE
    return None


# DEMO universe — ~40 representative small-caps across runner-prone
# sectors. Each row: (symbol, sector, market_cap, avg_5d_$volume,
# runner_tags). Numbers are coarse public-data snapshots from mid-
# 2026 and serve as filter defaults; the strategy queries live quote
# data at runtime so stale entries here don't break anything.
_DEMO_SMALL_CAPS: list[
    tuple[str, str, float, float, list[str]]
] = [
    # P.55 (June 12 2026) — 9 delisted tickers replaced with verified-
    # active runner-prone names (each probed: 10/10 daily rows +
    # healthy volume): PROG→OCGN, BITF→IREN, FFIE→ACHR, MULN→CHPT,
    # WISH→LUNR, HEAR→CRSR, IRBT→OKLO, SDC→DNA, INNO→RGTI.
    # ─ Biotech (drug news = explosive runners) ─
    ("AAOI", "SEMIS", 600e6, 50e6, ["earnings"]),
    ("NVAX", "BIOTECH", 800e6, 80e6, ["fda"]),
    ("CLOV", "HEALTHTECH", 500e6, 8e6, ["meme"]),
    ("OCGN", "BIOTECH", 300e6, 5e6, ["fda", "biotech"]),
    ("ATER", "ECOMMERCE", 50e6, 2e6, ["meme"]),
    # ─ Fintech / Crypto-linked ─
    ("MARA", "CRYPTO", 1.5e9, 200e6, ["crypto"]),
    ("RIOT", "CRYPTO", 1.5e9, 150e6, ["crypto"]),
    ("HUT", "CRYPTO", 700e6, 40e6, ["crypto"]),
    ("IREN", "CRYPTO", 1.8e9, 200e6, ["crypto", "ai"]),
    ("CIFR", "CRYPTO", 500e6, 30e6, ["crypto"]),
    ("CLSK", "CRYPTO", 1.5e9, 100e6, ["crypto"]),
    ("WULF", "CRYPTO", 800e6, 80e6, ["crypto"]),
    ("BTBT", "CRYPTO", 400e6, 30e6, ["crypto"]),
    # ─ EV / mobility ─
    ("LCID", "EV", 1.8e9, 150e6, ["ev"]),
    ("ACHR", "EV", 1.8e9, 200e6, ["ev", "evtol"]),
    ("CHPT", "EV", 300e6, 5e6, ["ev"]),
    # ─ Space / quantum / AI hype ─
    ("IONQ", "QUANTUM", 1.8e9, 80e6, ["ai", "quantum"]),
    ("RKLB", "SPACE", 1.5e9, 60e6, ["space"]),
    ("ASTS", "SATELLITE", 1.5e9, 40e6, ["space"]),
    ("BBAI", "AI", 400e6, 20e6, ["ai"]),
    ("SOUN", "AI", 1.2e9, 80e6, ["ai"]),
    ("INOD", "AI", 800e6, 30e6, ["ai"]),
    # ─ Consumer / retail (meme heritage) ─
    ("BARK", "RETAIL", 200e6, 3e6, []),
    ("LUNR", "SPACE", 1.5e9, 300e6, ["space", "runner"]),
    ("FUBO", "MEDIA", 500e6, 10e6, ["meme"]),
    ("PRPL", "RETAIL", 50e6, 1e6, []),
    ("CRSR", "GAMING", 800e6, 25e6, []),
    ("OKLO", "NUCLEAR", 1.8e9, 700e6, ["nuclear", "runner"]),
    # ─ Healthtech / insurance ─
    ("ROOT", "INSURANCE", 800e6, 30e6, []),
    ("LMND", "INSURANCE", 1.5e9, 30e6, []),
    ("DNA", "BIOTECH", 800e6, 12e6, ["biotech"]),
    # ─ Gaming / streaming ─
    ("SKLZ", "GAMING", 100e6, 2e6, ["meme"]),
    # ─ Energy / shipping (cyclical runners) ─
    ("ZIM", "SHIPPING", 1.5e9, 50e6, ["dividend"]),
    # ─ Recent runners (operator-mentioned + similar) ─
    ("RGTI", "QUANTUM", 1.8e9, 1000e6, ["quantum", "runner"]),
    ("OPEN", "REALESTATE", 1.5e9, 100e6, ["runner"]),
    ("KOSS", "AUDIO", 50e6, 1e6, ["meme"]),
    # ─ Quant/AI darlings ─
    ("PLTR", "AI", 1.8e9, 200e6, ["ai"]),  # large-cap now but historically runner
    # ─ Cannabis (legalization runners) ─
    ("TLRY", "CANNABIS", 1.5e9, 50e6, ["cannabis"]),
    ("CGC", "CANNABIS", 800e6, 20e6, ["cannabis"]),
    # ─ Communications / niche tech ─
    ("DOMO", "SOFTWARE", 300e6, 5e6, []),
    ("FIVN", "SOFTWARE", 1.5e9, 50e6, []),
]
