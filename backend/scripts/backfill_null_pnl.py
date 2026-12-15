"""P.71 — backfill P&L on CLOSED primary trades that recorded `pnl = NULL`.

The recurring "trades close with NULL pnl" bug (paper.close / reconciler
orphan-close leaving pnl NULL when no exit price could be resolved) leaves the
trade log unable to explain account movement. Going forward, P.71 fixes the
close path to record an estimated `_EST` mark instead of NULL. This script
repairs the EXISTING NULL-pnl CLOSED rows by estimating each exit from the
symbol's historical daily close on/after the exit date (keyless yfinance) and
computing `pnl = (exit_est − entry) * qty * sign`, stamping the reason with a
`_BACKFILL_EST` suffix so the estimate is honestly distinguishable from a real
fill.

DRY-RUN by default — prints what it would change. Pass `--confirm` to WRITE.
This mutates the live trades table, so run it only with operator authorization.

    python -m scripts.backfill_null_pnl              # dry run
    python -m scripts.backfill_null_pnl --confirm     # apply
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import timedelta

import structlog

log = structlog.get_logger("scripts.backfill_null_pnl")


def _parse() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Backfill NULL pnl on CLOSED trades.")
    p.add_argument("--confirm", action="store_true", help="Actually write (else dry run).")
    p.add_argument("--tenant", default="default")
    return p.parse_args()


def _hist_close(symbol: str, day) -> float | None:
    """First available daily close on/after `day` (yfinance, keyless)."""
    try:
        import yfinance as yf

        end = (day + timedelta(days=6)).isoformat()
        df = yf.Ticker(symbol).history(
            start=day.isoformat(), end=end, interval="1d", auto_adjust=False
        )
        if df is None or df.empty:
            return None
        return float(df["Close"].iloc[0])
    except Exception as e:  # pragma: no cover - network/vendor edge
        log.warning("backfill.hist_close_err", symbol=symbol, err=str(e))
        return None


async def _amain(args: argparse.Namespace) -> int:
    from sqlalchemy import select, update

    from app.config import Settings
    from app.db.models import TradeModel
    from app.db.session import Database

    settings = Settings()
    db = await Database.connect(settings.database_url)
    await db.run_pragmas()

    async with db.session() as s:
        rows = (
            await s.execute(
                select(TradeModel).where(
                    TradeModel.status == "CLOSED",
                    TradeModel.pnl.is_(None),
                    TradeModel.entry_price.isnot(None),
                    # P.71 — real-broker books only. DEMO trades fill
                    # synchronously (handle_fill computes pnl at close), so they
                    # never reach the CLOSED-with-NULL-pnl state this repairs;
                    # scoping to PAPER/LIVE makes that explicit so a --confirm
                    # run can never rewrite a simulated DEMO row.
                    TradeModel.source.in_(("PAPER", "LIVE")),
                )
            )
        ).scalars().all()

    print(f"Found {len(rows)} CLOSED trades with NULL pnl (entry_price present).")
    fixed = 0
    for t in rows:
        exit_day = (t.exit_time or t.entry_time)
        if exit_day is None:
            continue
        est = _hist_close(t.symbol, exit_day.date())
        if est is None or est <= 0:
            print(f"  SKIP  #{t.id} {t.symbol}: no historical close resolvable")
            continue
        entry_px = float(t.entry_price or 0.0)
        qty = int(t.qty or 0)
        sign = 1.0 if t.side == "BUY" else -1.0
        pnl = round((est - entry_px) * qty * sign, 2)
        denom = entry_px * qty
        pnl_pct = (pnl / denom) if denom else 0.0
        reason = f"{t.reason or 'CLOSED'}_BACKFILL_EST"
        print(
            f"  FIX   #{t.id} {t.symbol} {t.side} qty={qty} "
            f"entry={entry_px} exit_est={est} -> pnl={pnl} ({reason})"
        )
        if args.confirm:
            async with db.session() as s:
                await s.execute(
                    update(TradeModel)
                    .where(TradeModel.id == t.id)
                    .values(
                        pnl=pnl, pnl_pct=pnl_pct, exit_price=est, reason=reason
                    )
                )
                await s.commit()
        fixed += 1

    verb = "WROTE" if args.confirm else "WOULD FIX (dry run — pass --confirm to apply)"
    print(f"\n{verb}: {fixed} / {len(rows)} rows.")
    return 0


def main() -> int:
    return asyncio.run(_amain(_parse()))


if __name__ == "__main__":
    raise SystemExit(main())
