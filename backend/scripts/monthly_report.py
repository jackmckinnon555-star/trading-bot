"""scripts/monthly_report.py — operator's month-end review tool.

Per pivot plan §P.11.19. Reads `trades` + `strategy_track_record` for a
given month and prints:

  - Per-strategy realized P&L vs backtest expected (% deviation)
  - Realized slippage vs CostModel estimate
  - Trade count vs expected
  - Rolling Sharpe / IC per strategy
  - Top 5 winners + top 5 losers with per-trade rationale
  - Cost drag breakdown
  - Recommendations from PromotionGate + EdgeDecayMonitor

Usage:
    python -m scripts.monthly_report --month 2026-04
    python -m scripts.monthly_report --week                      # last 7 days
    python -m scripts.monthly_report --day 2026-05-28             # 24h window
    python -m scripts.monthly_report --month 2026-04 --tenant default

Output is human-readable; JSON dump optional via --json-out.
"""
from __future__ import annotations
import argparse
import asyncio
import json
import statistics
import sys
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.modules.strategies.edge_decay_monitor import (
    EdgeDecayInputs,
    EdgeDecayMonitor,
)


# ─────────────────────────── data structures ───────────────────────────


@dataclass(slots=True)
class StrategyRow:
    strategy_id: str
    n_trades: int
    realized_pnl: float
    win_rate: float
    realized_sharpe_30: float
    backtest_sharpe: float | None
    realized_slippage_bps_p50: float | None
    decay_level: str
    decay_reasons: list[str] = field(default_factory=list)


@dataclass(slots=True)
class MonthlyReport:
    tenant_id: str
    window_start: str
    window_end: str
    total_trades: int
    total_pnl: float
    per_strategy: list[StrategyRow]
    top_winners: list[dict[str, Any]] = field(default_factory=list)
    top_losers: list[dict[str, Any]] = field(default_factory=list)
    # Daily-routine extensions (2026-05-29). Empty dict/list when the
    # underlying collector hasn't fired in the window — agent brief renders
    # "None" rather than "data missing" so an idle window reads cleanly.
    execution_quality: dict[str, Any] = field(default_factory=dict)
    risk_breaches: list[dict[str, Any]] = field(default_factory=list)
    missed_signals: list[dict[str, Any]] = field(default_factory=list)
    parameter_changes: list[dict[str, Any]] = field(default_factory=list)
    market_context: dict[str, Any] = field(default_factory=dict)
    outlook: dict[str, Any] = field(default_factory=dict)
    trades: list[dict[str, Any]] = field(default_factory=list)
    collector_status: dict[str, str] = field(default_factory=dict)


# ─────────────────────────── async DB queries ───────────────────────────


async def _gather_report(
    db_url: str,
    *,
    tenant_id: str,
    window_start: date,
    window_end: date,
    include_trades: bool = False,
) -> MonthlyReport:
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy import select

    from app.db.models import (
        OptimizerParamsHistoryModel,
        RiskBreachModel,
        SignalModel,
        StrategyTrackRecordModel,
        TradeModel,
    )

    engine = create_async_engine(db_url, echo=False)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False)

    monitor = EdgeDecayMonitor()
    per_strategy: list[StrategyRow] = []
    top_winners: list[dict[str, Any]] = []
    top_losers: list[dict[str, Any]] = []
    total_trades = 0
    total_pnl = 0.0

    async with SessionLocal() as s:
        # Pull all closed trades in window.
        win_start_dt = datetime.combine(window_start, datetime.min.time())
        win_end_dt = datetime.combine(window_end, datetime.max.time())
        result = await s.execute(
            select(TradeModel).where(
                TradeModel.exit_time >= win_start_dt,
                TradeModel.exit_time <= win_end_dt,
                TradeModel.status == "CLOSED",
            )
        )
        trades = list(result.scalars().all())
        total_trades = len(trades)

        # Group by strategy_id (parsed from signal_tags).
        groups: dict[str, list[TradeModel]] = {}
        for t in trades:
            tags = t.signal_tags or []
            sid = next(
                (tag.split(":", 1)[1] for tag in tags if tag.startswith("strat:")),
                "UNATTRIBUTED",
            )
            groups.setdefault(sid, []).append(t)
            total_pnl += float(t.pnl or 0.0)

        # Pull latest track record per strategy for backtest baseline.
        tr_result = await s.execute(
            select(StrategyTrackRecordModel).where(
                StrategyTrackRecordModel.tenant_id == tenant_id
            )
        )
        tr_rows = list(tr_result.scalars().all())
        latest_tr: dict[str, StrategyTrackRecordModel] = {}
        for row in tr_rows:
            cur = latest_tr.get(row.strategy_id)
            if cur is None or (row.snapshot_at or datetime.min) > (
                cur.snapshot_at or datetime.min
            ):
                latest_tr[row.strategy_id] = row

        for sid, group in sorted(groups.items()):
            wins = sum(1 for t in group if (t.pnl or 0) > 0)
            pnl_pcts = [
                (float(t.pnl_pct or 0.0)) for t in group if t.pnl_pct is not None
            ]
            win_rate = wins / len(group) if group else 0.0
            sharpe = (
                statistics.mean(pnl_pcts)
                / statistics.pstdev(pnl_pcts)
                if len(pnl_pcts) >= 5 and statistics.pstdev(pnl_pcts) > 0
                else 0.0
            )
            tr = latest_tr.get(sid)
            backtest = float(tr.backtest_sharpe) if tr and tr.backtest_sharpe else None

            decay = monitor.evaluate(
                EdgeDecayInputs(
                    strategy_id=sid,
                    realized_sharpe_30=sharpe,
                    realized_sharpe_100=sharpe,
                    backtest_sharpe=backtest,
                    first_decay_flag_at=None,
                    n_trades_30d=len(group),
                )
            )

            per_strategy.append(
                StrategyRow(
                    strategy_id=sid,
                    n_trades=len(group),
                    realized_pnl=round(sum(float(t.pnl or 0.0) for t in group), 2),
                    win_rate=round(win_rate, 4),
                    realized_sharpe_30=round(sharpe, 3),
                    backtest_sharpe=backtest,
                    realized_slippage_bps_p50=(
                        round(
                            statistics.median(
                                [float(t.slippage_bps) for t in group if t.slippage_bps]
                            ),
                            2,
                        )
                        if any(t.slippage_bps for t in group)
                        else None
                    ),
                    decay_level=decay.level,
                    decay_reasons=decay.reasons,
                )
            )

        # Top winners + losers
        ranked = sorted(trades, key=lambda t: float(t.pnl or 0.0), reverse=True)
        top_winners = [_render_trade(t) for t in ranked[:5]]
        top_losers = [_render_trade(t) for t in ranked[-5:][::-1]]

        # ─── Daily-routine extensions (2026-05-29) ───
        # Each block is best-effort: an empty result means "no events in
        # window" and renders as "None" in the brief, not a failure.
        risk_breach_rows = await s.execute(
            select(RiskBreachModel)
            .where(
                RiskBreachModel.tenant_id == tenant_id,
                RiskBreachModel.breach_ts >= win_start_dt,
                RiskBreachModel.breach_ts <= win_end_dt,
            )
            .order_by(RiskBreachModel.breach_ts.desc())
        )
        risk_breaches = [
            {
                "breach_type": r.breach_type,
                "tier": r.tier,
                "ts": r.breach_ts.isoformat() if r.breach_ts else None,
                "limit_value": r.limit_value,
                "current_value": r.current_value,
                "action_taken": r.action_taken,
                "strategy_id": r.strategy_id,
            }
            for r in risk_breach_rows.scalars().all()
        ]

        # Parameter changes — applied_at within window.
        param_rows = await s.execute(
            select(OptimizerParamsHistoryModel)
            .where(
                OptimizerParamsHistoryModel.applied_at >= win_start_dt,
                OptimizerParamsHistoryModel.applied_at <= win_end_dt,
            )
            .order_by(OptimizerParamsHistoryModel.applied_at.desc())
        )
        parameter_changes = [
            {
                "applied_at": p.applied_at.isoformat() if p.applied_at else None,
                "source": p.source,
                "atr_stop_mult": p.atr_stop_mult,
                "atr_target_mult": p.atr_target_mult,
                "max_hold_mult": p.max_hold_mult,
                "min_score": p.min_score,
            }
            for p in param_rows.scalars().all()
        ]

        # Missed signals — rejection_reason populated, grouped by reason.
        rejected_rows = await s.execute(
            select(SignalModel).where(
                SignalModel.ts >= win_start_dt,
                SignalModel.ts <= win_end_dt,
                SignalModel.rejection_reason.isnot(None),
            )
        )
        rejected = list(rejected_rows.scalars().all())
        rejection_counts: dict[str, int] = {}
        for r in rejected:
            key = r.rejection_reason or "unknown"
            rejection_counts[key] = rejection_counts.get(key, 0) + 1
        missed_signals = [
            {"reason": k, "count": v}
            for k, v in sorted(rejection_counts.items(), key=lambda kv: -kv[1])
        ]

        # Execution quality — slippage stats from existing trade fields.
        # Fill rates + order latency are deferred to B2/B6 (collector
        # pending). When trades exist we still report what we have.
        slippages = [
            float(t.slippage_bps)
            for t in trades
            if t.slippage_bps is not None
        ]
        execution_quality: dict[str, Any] = {
            "slippage_bps_p50": (
                round(statistics.median(slippages), 2) if slippages else None
            ),
            "slippage_bps_p95": (
                round(_percentile(slippages, 0.95), 2) if slippages else None
            ),
            "trades_with_slippage_data": len(slippages),
            "fill_rate": None,
            "submit_latency_ms_p50": None,
            "fill_latency_ms_p50": None,
            "_note": "fill_rate + latency populated once B2/B6 collectors land",
        }

        # Per-trade detail (daily mode only — keeps weekly/monthly small).
        trades_detail: list[dict[str, Any]] = []
        if include_trades:
            trades_detail = [_render_trade_full(t) for t in trades]

    await engine.dispose()
    return MonthlyReport(
        tenant_id=tenant_id,
        window_start=window_start.isoformat(),
        window_end=window_end.isoformat(),
        total_trades=total_trades,
        total_pnl=round(total_pnl, 2),
        per_strategy=per_strategy,
        top_winners=top_winners,
        top_losers=top_losers,
        execution_quality=execution_quality,
        risk_breaches=risk_breaches,
        missed_signals=missed_signals,
        parameter_changes=parameter_changes,
        market_context={
            "_status": "collector_pending_b5",
            "_note": "VIX / SPY / breadth snapshot not yet persisted",
        },
        outlook={
            "_status": "collector_pending_b7",
            "_note": "Open-positions EOD snapshot not yet persisted",
        },
        trades=trades_detail,
        collector_status={
            "b1_risk_breaches": "live",
            "b2_order_latency": "pending",
            "b3_missed_signals": "live_partial",
            "b4_parameter_changes": "live_passive",
            "b5_market_context": "pending",
            "b6_fill_rates": "pending",
            "b7_outlook": "pending",
        },
    )


def _render_trade(t: Any) -> dict[str, Any]:
    return {
        "id": int(t.id),
        "symbol": t.symbol,
        "side": t.side,
        "entry_time": (t.entry_time.isoformat() if t.entry_time else None),
        "exit_time": (t.exit_time.isoformat() if t.exit_time else None),
        "pnl": float(t.pnl or 0.0),
        "pnl_pct": float(t.pnl_pct or 0.0),
        "reason": t.reason,
    }


def _render_trade_full(t: Any) -> dict[str, Any]:
    """Extended per-trade detail for daily mode's appendix table."""
    base = _render_trade(t)
    base.update(
        {
            "qty": int(t.qty) if t.qty is not None else None,
            "entry_price": float(t.entry_price) if t.entry_price is not None else None,
            "exit_price": float(t.exit_price) if t.exit_price is not None else None,
            "slippage_bps": float(t.slippage_bps) if t.slippage_bps is not None else None,
            "strategy_id": next(
                (
                    tag.split(":", 1)[1]
                    for tag in (t.signal_tags or [])
                    if tag.startswith("strat:")
                ),
                None,
            ),
            "regime": t.regime,
            "status": t.status,
        }
    )
    return base


def _percentile(values: list[float], pct: float) -> float:
    """Nearest-rank percentile. pct in [0, 1]."""
    if not values:
        return 0.0
    s = sorted(values)
    idx = max(0, min(len(s) - 1, int(round(pct * (len(s) - 1)))))
    return s[idx]


# ─────────────────────────── CLI ───────────────────────────


def _resolve_window(args) -> tuple[date, date]:
    if getattr(args, "day", None):
        d = date.fromisoformat(args.day)
        return d, d
    if args.week:
        end = date.today()
        start = end - timedelta(days=7)
        return start, end
    if args.month:
        y, m = args.month.split("-")
        start = date(int(y), int(m), 1)
        if start.month == 12:
            end = date(start.year + 1, 1, 1) - timedelta(days=1)
        else:
            end = date(start.year, start.month + 1, 1) - timedelta(days=1)
        return start, end
    end = date.today()
    return end - timedelta(days=30), end


def _print_report(rep: MonthlyReport) -> None:
    print()
    print(f"  Tenant:          {rep.tenant_id}")
    print(f"  Window:          {rep.window_start} to {rep.window_end}")
    print(f"  Trades closed:   {rep.total_trades}")
    print(f"  Total realized:  ${rep.total_pnl:,.2f}")
    print()
    print("  Per-strategy summary:")
    print("  ----------------------")
    for r in rep.per_strategy:
        print(
            f"    {r.strategy_id:<32}  "
            f"n={r.n_trades:>4}  "
            f"pnl=${r.realized_pnl:>10,.2f}  "
            f"win={r.win_rate:>6.1%}  "
            f"sharpe30={r.realized_sharpe_30:>6.2f}  "
            f"decay={r.decay_level}"
        )
        if r.decay_reasons:
            for reason in r.decay_reasons:
                print(f"      - {reason}")
    print()
    print("  Top 5 winners:")
    for w in rep.top_winners:
        print(f"    [{w['id']:>5}]  {w['symbol']:<6}  ${w['pnl']:>8,.2f}  ({w['pnl_pct']:.2%})  {w['reason']}")
    print()
    print("  Top 5 losers:")
    for l in rep.top_losers:
        print(f"    [{l['id']:>5}]  {l['symbol']:<6}  ${l['pnl']:>8,.2f}  ({l['pnl_pct']:.2%})  {l['reason']}")
    print()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scripts.monthly_report")
    parser.add_argument("--month", help="YYYY-MM (e.g. 2026-04)")
    parser.add_argument("--week", action="store_true", help="last 7 days")
    parser.add_argument(
        "--day",
        default=None,
        help="YYYY-MM-DD (24h window for that calendar date, UTC)",
    )
    parser.add_argument("--tenant", default="default")
    parser.add_argument(
        "--db-url",
        default=None,
        help="Override DATABASE_URL (default: read from app.config / app.paths)",
    )
    parser.add_argument(
        "--json-out",
        type=Path,
        default=None,
        help="Optional path to write the report as JSON.",
    )
    parser.add_argument(
        "--include-trades",
        action="store_true",
        help="Include full per-trade detail in JSON (daily mode default).",
    )
    args = parser.parse_args(argv)

    start, end = _resolve_window(args)
    # Daily windows default to including per-trade detail so the daily
    # brief has a trade-log appendix without an extra CLI flag.
    if getattr(args, "day", None) and not args.include_trades:
        args.include_trades = True

    if args.db_url:
        db_url = args.db_url
    else:
        from app import paths
        db_url = paths.database_url()

    rep = asyncio.run(
        _gather_report(
            db_url,
            tenant_id=args.tenant,
            window_start=start,
            window_end=end,
            include_trades=bool(args.include_trades),
        )
    )
    _print_report(rep)
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps(asdict(rep), indent=2, default=str), encoding="utf-8"
        )
        print(f"  JSON written to {args.json_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
