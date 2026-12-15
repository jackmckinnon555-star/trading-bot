"""P.89 — repair phantom-close rows against broker truth.

The phantom-close bug: `paper.close()` used to persist status=CLOSED
with an estimated mark even when the broker close order was never
created — leaving a live, unmanaged position behind a "closed" book
row. This script finds CLOSED PAPER/LIVE rows whose exit was recorded
without a matching broker SELL fill, and — when a real SELL fill for
that symbol/qty EXISTS after the row's entry (e.g. the operator later
flattened it) — rewrites the row's exit to the REAL fill
(price/time/pnl, reason suffixed `_REPAIRED`, the P.80 convention).

Rows whose position was never actually sold are reported (the
reconciler's Direction-3 re-adoption handles those at runtime).

Dry-run by default; ``--confirm`` writes. Reads the broker via the
same client the app uses (paper account; no orders placed).

Usage:
    python -m scripts.repair_orphan_closes \
        --db "C:/.../trading.db" [--days 30] [--confirm]
"""
from __future__ import annotations

import argparse
import asyncio
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any


def _naive(dt: Any) -> datetime | None:
    if not isinstance(dt, datetime):
        return None
    return dt.replace(tzinfo=None) if dt.tzinfo is not None else dt


async def _fetch_sells(symbols: set[str]) -> list[dict[str, Any]]:
    from app.config import Settings
    from app.defaults.builtin_data import builtin_data_credentials
    from app.modules.market_data.alpaca_client import AlpacaClient

    s = Settings()
    key, sec = (s.alpaca_key or None), (s.alpaca_secret or None)
    if not key or not sec:
        key, sec = builtin_data_credentials()
    c = AlpacaClient(api_key=key, secret_key=sec, paper=True)
    orders = await c.list_orders(status="all", limit=500)
    out = []
    for o in orders:
        if (
            getattr(o, "symbol", None) in symbols
            and "sell" in str(getattr(o, "side", "")).lower()
            and str(getattr(o, "status", "")) in ("filled", "closed")
            and getattr(o, "filled_avg_price", None)
            and getattr(o, "filled_at", None) is not None
        ):
            out.append({
                "symbol": o.symbol,
                "qty": int(float(getattr(o, "qty", 0) or 0)),
                "price": float(o.filled_avg_price),
                "filled_at": _naive(o.filled_at),
            })
    return out


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Repair CLOSED rows whose exit never executed at the "
        "broker, using the broker's real sell fills."
    )
    ap.add_argument("--db", required=True, help="Path to trading.db")
    ap.add_argument("--days", type=int, default=30,
                    help="Only look at rows entered in the last N days.")
    ap.add_argument("--confirm", action="store_true",
                    help="Write the repairs (default: dry-run).")
    args = ap.parse_args()

    db_path = Path(args.db)
    if not db_path.is_file():
        print(f"DB not found: {db_path}", file=sys.stderr)
        return 2

    cutoff = (datetime.utcnow() - timedelta(days=args.days)).isoformat(" ")
    ro = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    rows = ro.execute(
        "SELECT id, symbol, qty, entry_price, entry_time, reason, pnl "
        "FROM trades WHERE status='CLOSED' AND source IN ('PAPER','LIVE') "
        "AND entry_time >= ? AND reason NOT LIKE '%_REPAIRED' "
        "AND reason NOT LIKE '%NEVER_FILLED%'",
        (cutoff,),
    ).fetchall()
    ro.close()
    if not rows:
        print("no candidate CLOSED rows in window")
        return 0

    symbols = {r[1] for r in rows}
    sells = asyncio.run(_fetch_sells(symbols))
    print(f"{len(rows)} candidate row(s); {len(sells)} broker sell fill(s)")

    repairs: list[tuple] = []
    for tid, sym, qty, entry_px, entry_time, reason, pnl in rows:
        entry_dt = datetime.fromisoformat(str(entry_time))
        # The FIRST real sell fill for this symbol/qty after entry is the
        # genuine exit. No match → either the recorded close was real
        # (its own sell is in the window and matches) or the position is
        # a still-live orphan (runtime Direction-3 handles it).
        matches = sorted(
            (s for s in sells
             if s["symbol"] == sym and s["qty"] == int(qty)
             and s["filled_at"] and s["filled_at"] > entry_dt),
            key=lambda s: s["filled_at"],
        )
        if not matches:
            # No TOP-LEVEL sell — bracket child-leg exits are nested
            # under the parent order and invisible here, so this is
            # normal for TARGET/STOP closes. A genuinely-orphaned
            # position (broker still holds it) is handled at runtime by
            # the reconciler's Direction-3 re-adoption.
            print(f"  row {tid} {sym}: no top-level sell in window "
                  f"(bracket-leg exit or still-live orphan) — no action")
            continue
        m = matches[0]
        real_pnl = round((m["price"] - float(entry_px)) * int(qty), 2)
        if pnl is not None and abs(real_pnl - float(pnl)) < 0.01:
            continue  # row already matches broker truth
        repairs.append((
            tid, sym, m["price"], m["filled_at"].isoformat(" "),
            real_pnl,
            round(m["price"] / float(entry_px) - 1, 6),
            f"{reason}_REPAIRED" if reason else "REPAIRED",
        ))
        print(f"  row {tid} {sym}: exit -> {m['price']} @ "
              f"{m['filled_at']}  pnl {real_pnl:+.2f} "
              f"(was {pnl})")

    if not repairs:
        print("nothing to repair")
        return 0
    if not args.confirm:
        print(f"dry-run: {len(repairs)} row(s) WOULD be repaired "
              f"(pass --confirm to write)")
        return 0

    db = sqlite3.connect(str(db_path), timeout=30)
    db.execute("PRAGMA busy_timeout=30000")
    for tid, _sym, xp, xt, p, ppct, reason in repairs:
        db.execute(
            "UPDATE trades SET exit_price=?, exit_time=?, pnl=?, "
            "pnl_pct=?, reason=? WHERE id=?",
            (xp, xt, p, ppct, reason, tid),
        )
    db.commit()
    db.close()
    print(f"WROTE {len(repairs)} repair(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
