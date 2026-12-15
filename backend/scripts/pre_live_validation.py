"""30-day paper-trading validation harness.

Per plan Step 53, this nightly job verifies the prior 30 days of paper
trading meet thresholds before live deployment is allowed:

  - Confidence Tier ≥ TIER_2_DEVELOPING
  - Profit Factor ≥ 0.95
  - Avg slippage ≤ 10 bps
  - All factors with positive IC OR muted
  - Optimizer rejection counter ≤ 5
  - No critical alerts in last 7 days

Returns 0 if all pass; 1 with specific failures otherwise. Wire into CI as a
gate-before-live-deploy step.
"""
from __future__ import annotations
import asyncio
import statistics
import sys
from datetime import datetime, timedelta, timezone

import structlog
from sqlalchemy import select

from app.config import Settings
from app.db.models import (
    BotLogModel,
    EngineStateModel,
    FactorIcSnapshotModel,
    OptimizerRunModel,
    SlippageModel,
    TradeModel,
)
from app.db.session import Database


log = structlog.get_logger("scripts.pre_live")


CHECKS = {
    "confidence_tier": "Confidence Tier ≥ TIER_2_DEVELOPING",
    "profit_factor": "Profit Factor ≥ 0.95",
    "avg_slippage": "Avg slippage ≤ 10 bps over last 30 days",
    "factor_ic": "Every active factor has positive rolling IC OR is muted",
    "rejection_counter": "Optimizer consecutive_rejections ≤ 5",
    "critical_alerts": "No CRITICAL bot_logs entries in last 7 days",
    # P.G — joint multi-strategy paper Sharpe check.
    "joint_paper_sharpe": "≥4 strategies show net 30-day Sharpe ≥ 0.5 (joint book)",
}


def _joint_sharpe_by_strategy(
    pnls_by_strategy: dict[str, list[float]],
    *,
    min_sharpe: float = 0.5,
    min_strategies: int = 4,
    min_trades_per_strategy: int = 10,
) -> tuple[bool, dict[str, float], list[str]]:
    """Compute per-strategy Sharpe and return whether the joint book
    passes the multi-strategy gate.

    Returns:
      (ok, per_strategy_sharpe, reasons_failed)
    """
    per: dict[str, float] = {}
    reasons: list[str] = []
    qualifying: list[str] = []
    for sid, pnls in pnls_by_strategy.items():
        if len(pnls) < min_trades_per_strategy:
            per[sid] = 0.0
            continue
        m = statistics.mean(pnls)
        sd = statistics.pstdev(pnls)
        if sd <= 0:
            per[sid] = 0.0
            continue
        # Annualize daily-pnls (assume each pnl is one trade) by trades/year.
        # Rough proxy: scale sharpe by sqrt(252 / 30days * trades/30 ≈ trades).
        # Simpler: just per-trade Sharpe; the gate uses 0.5 as a cross-strategy
        # consistency check, not an absolute equity-curve Sharpe.
        sharpe = m / sd
        per[sid] = sharpe
        if sharpe >= min_sharpe:
            qualifying.append(sid)
    if len(qualifying) < min_strategies:
        reasons.append(
            f"only {len(qualifying)}/{len(pnls_by_strategy)} strategies "
            f"have per-trade Sharpe ≥ {min_sharpe} "
            f"(need ≥ {min_strategies})"
        )
    return (len(qualifying) >= min_strategies, per, reasons)


async def run() -> int:
    settings = Settings()
    db = await Database.connect(settings.database_url)
    failures: list[tuple[str, str]] = []
    successes: list[str] = []

    cutoff_30d = datetime.now(timezone.utc) - timedelta(days=30)
    cutoff_7d = datetime.now(timezone.utc) - timedelta(days=7)

    async with db.session() as s:
        # ── Confidence tier ──
        tier_row = (
            await s.execute(
                select(EngineStateModel).where(EngineStateModel.key == "tier")
            )
        ).scalar_one_or_none()
        tier = "TIER_1_LEARNING"
        if tier_row and isinstance(tier_row.value_json, dict):
            tier = str(tier_row.value_json.get("tier", "TIER_1_LEARNING"))
        if tier in {"TIER_2_DEVELOPING", "TIER_3_CONFIDENT", "FULL"}:
            successes.append(f"confidence_tier={tier}")
        else:
            failures.append(("confidence_tier", f"current tier={tier}"))

        # ── Profit factor (last 30d closed trades) ──
        r = await s.execute(
            select(TradeModel.pnl).where(
                TradeModel.entry_time >= cutoff_30d,
                TradeModel.status == "CLOSED",
                TradeModel.pnl.isnot(None),
            )
        )
        pnls = [float(p) for (p,) in r.all() if p is not None]
        wins = sum(p for p in pnls if p > 0)
        losses = abs(sum(p for p in pnls if p < 0))
        pf = (wins / losses) if losses > 0 else (float("inf") if wins > 0 else 0.0)
        if pf >= 0.95:
            successes.append(f"profit_factor={pf:.2f}")
        else:
            failures.append(("profit_factor", f"PF={pf:.2f} (need ≥ 0.95) over n={len(pnls)} trades"))

        # ── Avg slippage ──
        r = await s.execute(
            select(SlippageModel.slippage_bps).where(SlippageModel.ts >= cutoff_30d)
        )
        slips = [abs(float(b)) for (b,) in r.all() if b is not None]
        avg_slip = statistics.mean(slips) if slips else 0.0
        if avg_slip <= 10.0:
            successes.append(f"avg_slippage={avg_slip:.1f}bps")
        else:
            failures.append(("avg_slippage", f"{avg_slip:.1f}bps > 10 bps"))

        # ── Factor IC ──
        r = await s.execute(
            select(FactorIcSnapshotModel.factor_id, FactorIcSnapshotModel.rolling_ic, FactorIcSnapshotModel.muted)
            .where(FactorIcSnapshotModel.ts >= cutoff_7d)
        )
        latest_per_factor: dict[str, tuple[float, int]] = {}
        for fid, ic, muted in r.all():
            latest_per_factor[fid] = (float(ic) if ic is not None else 0.0, int(muted or 0))
        bad_factors = [
            f for f, (ic, muted) in latest_per_factor.items() if ic <= 0 and muted == 0
        ]
        if not bad_factors:
            successes.append(f"factor_ic={len(latest_per_factor)}_ok")
        else:
            failures.append(("factor_ic", f"non-positive non-muted: {bad_factors}"))

        # ── Rejection counter ──
        r = await s.execute(
            select(OptimizerRunModel.rejection_index)
            .order_by(OptimizerRunModel.started_at.desc())
            .limit(1)
        )
        last_idx = r.scalar_one_or_none()
        if last_idx is None or last_idx <= 5:
            successes.append(f"rejection_index={last_idx or 0}")
        else:
            failures.append(("rejection_counter", f"index={last_idx} > 5"))

        # ── Critical alerts in last 7 days ──
        r = await s.execute(
            select(BotLogModel.id).where(
                BotLogModel.ts >= cutoff_7d,
                BotLogModel.level == "CRITICAL",
            )
        )
        critical_ids = [int(i) for (i,) in r.all()]
        if not critical_ids:
            successes.append("critical_alerts=0")
        else:
            failures.append(("critical_alerts", f"{len(critical_ids)} entries"))

        # ── P.G — joint per-strategy Sharpe check ──
        # Group last-30d PnLs by strategy_id (extracted from `strat:<id>`
        # tag in `signal_tags`). Skip the check entirely when no trades
        # have a strat tag (legacy MomentumStrategy era).
        r = await s.execute(
            select(TradeModel.signal_tags, TradeModel.pnl).where(
                TradeModel.entry_time >= cutoff_30d,
                TradeModel.status == "CLOSED",
                TradeModel.pnl.isnot(None),
            )
        )
        pnls_by_strategy: dict[str, list[float]] = {}
        for tags, pnl in r.all():
            if not tags or pnl is None:
                continue
            sid = next(
                (t.split(":", 1)[1] for t in tags if isinstance(t, str) and t.startswith("strat:")),
                None,
            )
            if sid is None:
                continue
            pnls_by_strategy.setdefault(sid, []).append(float(pnl))
        if not pnls_by_strategy:
            # No strategy-tagged trades — can't enforce the gate but
            # don't fail validation either; logged for transparency.
            successes.append("joint_paper_sharpe=skipped_no_strategy_tags")
        else:
            ok_joint, per_strat, reasons = _joint_sharpe_by_strategy(pnls_by_strategy)
            if ok_joint:
                successes.append(
                    "joint_paper_sharpe=" + ", ".join(
                        f"{s}={v:.2f}" for s, v in sorted(per_strat.items())
                    )
                )
            else:
                failures.append(
                    ("joint_paper_sharpe", "; ".join(reasons))
                )

    await db.close()

    print("=" * 72)
    print(" 30-DAY PAPER VALIDATION HARNESS")
    print("=" * 72)
    for s_msg in successes:
        print(f"  [PASS] {s_msg}")
    for fid, msg in failures:
        label = CHECKS.get(fid, fid)
        print(f"  [FAIL] {label} → {msg}")
    print("=" * 72)
    if failures:
        print(f" FAILED — {len(failures)} of {len(CHECKS)} checks did not meet threshold")
        return 1
    print(" ALL CHECKS PASSED — bot is eligible for live consideration")
    print(" (Operator must STILL complete the 50-point human checklist in OPERATIONS.md)")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(run()))
