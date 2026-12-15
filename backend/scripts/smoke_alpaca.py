"""Smoke test for AlpacaClient.

Per Step 11 acceptance: connects to Alpaca paper, prints account equity,
submits and cancels a test bracket, exits cleanly.

Usage:
    cd backend && uv run python scripts/smoke_alpaca.py

Exit codes:
    0 — all checks passed
    1 — environment misconfiguration
    2 — Alpaca call failed
"""
from __future__ import annotations
import asyncio
import os
import sys

from app.modules.market_data.alpaca_client import AlpacaClient
from app.modules.market_data.models import BracketRequest


async def main() -> int:
    api_key = os.getenv("ALPACA_KEY") or os.getenv("ALPACA_API_KEY")
    secret = os.getenv("ALPACA_SECRET") or os.getenv("ALPACA_SECRET_KEY")
    if not api_key or not secret:
        print("ERROR: ALPACA_KEY/ALPACA_SECRET env vars required.", file=sys.stderr)
        return 1

    client = AlpacaClient(api_key=api_key, secret_key=secret, paper=True, data_feed="iex")

    # 1. Account
    try:
        acct = await client.get_account()
    except Exception as e:
        print(f"ERROR: get_account failed: {e}", file=sys.stderr)
        return 2
    print(
        f"[OK] account equity=${acct.equity:,.2f} cash=${acct.cash:,.2f} "
        f"buying_power=${acct.buying_power:,.2f}"
    )

    # 2. Submit a small bracket on AAPL with absurdly distant target/stop
    quote = await client.get_quote("AAPL")
    if quote is None:
        print("WARN: AAPL quote unavailable; skipping bracket smoke.")
        return 0
    mid = quote.mid or quote.ask or quote.bid
    if mid <= 0:
        print("WARN: AAPL mid=0; skipping bracket smoke.")
        return 0

    req = BracketRequest(
        symbol="AAPL",
        side="BUY",
        qty=1,
        entry_type="market",
        limit_price=None,
        take_profit_price=round(mid * 1.20, 2),  # +20% TP — won't hit
        stop_price=round(mid * 0.80, 2),         # -20% SL — won't hit
        stop_limit_price=round(mid * 0.795, 2),
    )
    try:
        order = await client.submit_bracket(req)
        print(f"[OK] bracket submitted: order_id={order.id} client_order_id={order.client_order_id}")
    except Exception as e:
        print(f"ERROR: submit_bracket failed: {e}", file=sys.stderr)
        return 2

    # 3. Cancel everything we just opened (idempotent)
    try:
        canceled = await client.cancel_all_orders()
        print(f"[OK] cancel_all_orders: {canceled}")
    except Exception as e:
        print(f"ERROR: cancel_all_orders failed: {e}", file=sys.stderr)
        return 2

    # 4. Health snapshot
    health = await client.health()
    print(f"[OK] health: {health}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
