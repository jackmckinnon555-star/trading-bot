"""P.80.D — repair CANCELED/NEVER_FILLED trades that genuinely FILLED.

Before P.80, the Reconciler's `sm_state == "PENDING_FILL"` stamp trusted the
DB over the broker: when the trade-updates stream died (shared paper
account — one consumer per account) an entry fill was never processed, and
once the bracket's stop/target leg closed the position the reconciler
erased the whole round-trip as CANCELED/NEVER_FILLED with pnl=None. Over
July 15-17 2026 that wiped five REAL round-trips (net +$525.27) from the
operator's books.

This script restores those rows from the BROKER'S ORDER HISTORY (the same
`list_orders(nested=True)` record the fixed reconciler now reads): the real
entry fill price, the real filled child-leg exit, the real pnl, and an
honest `TARGET_REPAIRED` / `STOP_REPAIRED` reason (the `_REPAIRED` suffix
follows the `_EST`/`_BACKFILL_EST` honesty convention). A row whose order
genuinely never filled is left CANCELED untouched.

DRY-RUN by default — prints what it would change. Pass `--confirm` to
WRITE. This mutates the live trades table, so run it only with operator
authorization.

Deliberately NO audit-file writes: the hash-chained audit JSONL assumes a
single writer (the running app); a second process appending would break the
operator's chain (the July-2 entry-38 lesson). The evidence is printed
instead.

    python -m scripts.repair_never_filled              # dry run
    python -m scripts.repair_never_filled --confirm    # apply
"""
from __future__ import annotations

import argparse
import asyncio

import structlog

log = structlog.get_logger("scripts.repair_never_filled")


def _parse() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Repair filled-but-erased NEVER_FILLED trades from broker order history."
    )
    p.add_argument("--confirm", action="store_true", help="Actually write (else dry run).")
    p.add_argument("--tenant", default="default")
    return p.parse_args()


def _resolve_credentials(settings) -> tuple[str, str] | None:
    """User's own Alpaca key when set, else the built-in shared paper key
    (mirrors the app's PAPER trading-credential precedence)."""
    key = (getattr(settings, "alpaca_key", "") or "").strip()
    sec = (getattr(settings, "alpaca_secret", "") or "").strip()
    if key and sec:
        return key, sec
    try:
        from app.defaults.builtin_data import builtin_data_credentials

        bkey, bsec = builtin_data_credentials()
        if bkey and bsec:
            return bkey, bsec
    except Exception as e:  # pragma: no cover - defensive
        log.warning("repair.builtin_creds_err", err=str(e))
    return None


async def _amain(args: argparse.Namespace) -> int:
    from sqlalchemy import select, update

    from app.config import Settings
    from app.db.models import TradeModel
    from app.db.session import Database
    from app.modules.executor.reconciler import Reconciler
    from app.modules.market_data.alpaca_client import AlpacaClient

    settings = Settings()
    creds = _resolve_credentials(settings)
    if creds is None:
        print("No Alpaca credentials resolvable (user key or built-in) — aborting.")
        return 1

    db = await Database.connect(settings.database_url)
    await db.run_pragmas()

    async with db.session() as s:
        rows = (
            await s.execute(
                select(TradeModel).where(
                    TradeModel.status == "CANCELED",
                    TradeModel.reason == "NEVER_FILLED",
                    # Real-broker books only — DEMO fills synchronously and
                    # never reaches the erased-round-trip state.
                    TradeModel.source.in_(("PAPER", "LIVE")),
                    TradeModel.alpaca_order_id.isnot(None),
                )
            )
        ).scalars().all()

    print(f"Found {len(rows)} CANCELED/NEVER_FILLED PAPER/LIVE rows with an order id.")
    if not rows:
        return 0

    alpaca = AlpacaClient(api_key=creds[0], secret_key=creds[1], paper=True)
    orders = await alpaca.list_orders(status="all", limit=200)
    by_id = {str(o.id): o for o in orders}
    print(f"Broker order window: {len(orders)} orders.\n")

    repaired = 0
    total_pnl = 0.0
    for t in rows:
        own = by_id.get(str(t.alpaca_order_id))
        if own is None:
            print(f"  SKIP    #{t.id} {t.symbol}: order {t.alpaca_order_id} "
                  f"not in the broker window — unverifiable")
            continue
        if own.status not in {"filled", "closed"} or not own.filled_avg_price:
            print(f"  CONFIRM #{t.id} {t.symbol}: broker status "
                  f"'{own.status}', no fill — genuinely never filled, left CANCELED")
            continue
        entry_px = float(own.filled_avg_price)
        hit = Reconciler._filled_exit_leg(
            own, entry_px=entry_px, is_buy=(t.side or "").upper() == "BUY"
        )
        if hit is None:
            print(f"  SKIP    #{t.id} {t.symbol}: entry filled @ {entry_px} but "
                  f"no filled exit leg — needs manual review")
            continue
        leg, kind = hit
        exit_px = float(leg.filled_avg_price)
        qty = int(t.qty or 0)
        sign = 1.0 if (t.side or "").upper() == "BUY" else -1.0
        pnl = round((exit_px - entry_px) * qty * sign, 2)
        denom = entry_px * qty
        pnl_pct = (pnl / denom) if denom else 0.0
        reason = f"{kind}_REPAIRED"
        exit_time = Reconciler._naive_utc(getattr(leg, "filled_at", None))
        print(
            f"  REPAIR  #{t.id} {t.symbol} {t.side} qty={qty} "
            f"entry={entry_px} exit={exit_px} -> pnl={pnl:+.2f} ({reason})"
        )
        total_pnl += pnl
        if args.confirm:
            async with db.session() as s:
                await s.execute(
                    update(TradeModel)
                    .where(TradeModel.id == t.id)
                    .values(
                        entry_price=entry_px,
                        exit_price=exit_px,
                        exit_time=exit_time,
                        pnl=pnl,
                        pnl_pct=pnl_pct,
                        reason=reason,
                        status="CLOSED",
                        sm_state="CLOSED",
                    )
                )
                await s.commit()
        repaired += 1

    verb = "WROTE" if args.confirm else "WOULD REPAIR (dry run — pass --confirm to apply)"
    print(f"\n{verb}: {repaired} / {len(rows)} rows; restored net pnl {total_pnl:+.2f}.")
    return 0


def main() -> int:
    return asyncio.run(_amain(_parse()))


if __name__ == "__main__":
    raise SystemExit(main())
