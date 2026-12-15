"""scripts/hydrate_bars.py — prime the parquet bar cache for backtests.

Per pivot plan §P.12.1 T1.B. Fetches historical 5-min bars for the
specified symbols + window via the existing `BarFetcher` and writes them
to `data/backtest/bars/<SYMBOL>/<YYYY-MM>.parquet`. Once primed,
`scripts/backtest.py --bar-source real` reads from the cache without
network access.

Requires Alpaca credentials in env or keychain. Without them this CLI
warns and exits non-zero — backtest.py still runs in synthetic mode.

Usage:
    # 24 months of common ETFs + a couple liquid mega-caps:
    python -m scripts.hydrate_bars \\
        --symbols SPY,QQQ,AAPL,MSFT,NVDA \\
        --months 24

    # One month of just one symbol (smoke test):
    python -m scripts.hydrate_bars --symbols AAPL --months 1
"""
from __future__ import annotations
import argparse
import asyncio
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _resolve_alpaca_credentials() -> tuple[str | None, str | None, bool]:
    """Return (api_key, secret, paper). Pulls from env first, then keychain.

    Returns (None, None, True) when no credentials are available.
    """
    api = os.environ.get("ALPACA_KEY") or os.environ.get("APCA_API_KEY_ID")
    sec = os.environ.get("ALPACA_SECRET") or os.environ.get("APCA_API_SECRET_KEY")
    paper = os.environ.get("ALPACA_PAPER", "1") not in {"0", "false", "False"}
    if api and sec:
        return api, sec, paper
    # Try keychain (single-tenant default). P.91 — the paper slot is the
    # data key for this script; the retired `alpaca_paper` flag is gone
    # (bars come from the data API, which is venue-independent anyway).
    try:
        from app.modules import secrets as keychain
        api = keychain.get("default", "alpaca_key")
        sec = keychain.get("default", "alpaca_secret")
        paper = True
    except Exception:
        return None, None, True
    return api, sec, paper


async def _hydrate(
    *, symbols: list[str], months: int, end: datetime,
) -> dict[str, int]:
    """Fetch + cache `months` months of bars per symbol up to `end`."""
    api, sec, paper = _resolve_alpaca_credentials()
    if not api or not sec:
        print(
            "ERROR: no Alpaca credentials in env or keychain. "
            "Set ALPACA_KEY + ALPACA_SECRET or run the onboarding wizard.",
            file=sys.stderr,
        )
        return {}

    from app.modules.market_data.alpaca_client import AlpacaClient
    from app.modules.simulator.bar_fetcher import BarFetcher

    alpaca = AlpacaClient(api_key=api, secret_key=sec, paper=paper)
    fetcher = BarFetcher(alpaca=alpaca)

    # ~30 days per month is fine for cache priming.
    start = end - timedelta(days=30 * months + 5)
    print(
        f"  Fetching {len(symbols)} symbols × {months} months "
        f"[{start.date().isoformat()} → {end.date().isoformat()}]"
    )
    out = await fetcher.fetch_many(symbols, start=start, end=end)
    counts = {sym: len(bars) for sym, bars in out.items()}
    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scripts.hydrate_bars")
    parser.add_argument(
        "--symbols",
        required=True,
        help="Comma-separated symbol list, e.g. AAPL,SPY,QQQ",
    )
    parser.add_argument(
        "--months",
        type=int,
        default=24,
        help="Months of history to fetch ending today (default 24).",
    )
    args = parser.parse_args(argv)
    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    if not symbols:
        print("ERROR: --symbols cannot be empty", file=sys.stderr)
        return 2

    end = datetime.now(timezone.utc).replace(microsecond=0)
    counts = asyncio.run(_hydrate(symbols=symbols, months=args.months, end=end))
    if not counts:
        return 1

    print()
    print("  Cache primed:")
    print("  -------------")
    total = 0
    for sym in symbols:
        n = counts.get(sym, 0)
        total += n
        marker = "OK  " if n > 0 else "MISS"
        print(f"    [{marker}]  {sym:<8}  {n:>8} bars")
    print()
    print(f"  Total bars cached: {total:,}")
    print(f"  Cache root:        {ROOT / 'data' / 'backtest' / 'bars'}")
    print()
    return 0 if total > 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
