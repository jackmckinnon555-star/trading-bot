"""TrackRecordWriter — nightly per-strategy snapshot job.

Per pivot plan §P.11.7. Computes Sharpe / Sortino / PF / MaxDD / IC /
slippage percentiles / cost-drag from the last N days of closed trades
GROUPED BY strategy_id, and writes one `strategy_track_record` row per
strategy.

Without this, the P.11 cost-honest UI layer (`EdgeAttributionPanel`,
`CostDragPanel`) renders as "—" forever — which is exactly the bug
class P.14 audited.

Strategy_id is parsed from the `strat:<id>` tag in `trades.signal_tags`.
Trades without the tag are bucketed under "UNATTRIBUTED" (legacy
MomentumStrategy era) and excluded from the per-strategy snapshot.

The job is intentionally pure — given (db, now), it returns a list of
snapshot dicts AND optionally inserts them. Tests pass `dry_run=True`
to verify the math without persisting.
"""
from __future__ import annotations

import contextlib
import json
import math
import statistics
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import structlog
from sqlalchemy import select

from app.db.models import TradeModel
from app.db.repos.strategy_repo import StrategyRepo
from app.modules.strategies.base import is_scored_strategy

log = structlog.get_logger("strategy.track_record_writer")


@dataclass(slots=True)
class StrategySnapshot:
    """One per-strategy aggregation. Mirrors `strategy_track_record` cols."""
    tenant_id: str
    strategy_id: str
    snapshot_at: datetime
    n_trades: int = 0
    wins: int = 0
    losses: int = 0
    win_rate: float | None = None
    total_pnl: float | None = None
    realized_pnl: float | None = None
    sharpe: float | None = None
    sortino: float | None = None
    profit_factor: float | None = None
    max_drawdown_pct: float | None = None
    rolling_30d_pnl: float | None = None
    realized_slippage_bps_p50: float | None = None
    realized_slippage_bps_p95: float | None = None
    cost_drag_bps_avg: float | None = None
    expected_vs_realized_sharpe_ratio: float | None = None
    backtest_sharpe: float | None = None
    # P.98 B3 — {"turnover": {...}, "realized_cost": {...},
    # "pnl_by_regime": {...}} computed by `compute_turnover_cost_stats`;
    # stored in the (previously unused) `metadata_json` column. None at n=0.
    metadata_json: dict[str, Any] | None = None

    def to_repo_kwargs(self) -> dict[str, Any]:
        return {
            "tenant_id": self.tenant_id,
            "strategy_id": self.strategy_id,
            "snapshot_at": self.snapshot_at,
            "n_trades": self.n_trades,
            "wins": self.wins,
            "losses": self.losses,
            "win_rate": self.win_rate,
            "total_pnl": self.total_pnl,
            "realized_pnl": self.realized_pnl,
            "sharpe": self.sharpe,
            "sortino": self.sortino,
            "profit_factor": self.profit_factor,
            "max_drawdown_pct": self.max_drawdown_pct,
            "rolling_30d_pnl": self.rolling_30d_pnl,
            "realized_slippage_bps_p50": self.realized_slippage_bps_p50,
            "realized_slippage_bps_p95": self.realized_slippage_bps_p95,
            "cost_drag_bps_avg": self.cost_drag_bps_avg,
            "expected_vs_realized_sharpe_ratio": self.expected_vs_realized_sharpe_ratio,
            "backtest_sharpe": self.backtest_sharpe,
            "metadata_json": self.metadata_json,
        }


class TrackRecordWriter:
    """Stateless. Construct once, call `run(...)` from lifespan's daily cron."""

    def __init__(
        self,
        db,
        *,
        tenant_id: str = "default",
        lookback_days: int = 30,
        backtest_results_dir: Path | None = None,
    ) -> None:
        self.db = db
        self.tenant_id = tenant_id
        self.lookback_days = lookback_days
        self.backtest_results_dir = backtest_results_dir

    # ─────────────────────── public entry ───────────────────────

    async def run(
        self,
        *,
        now: datetime | None = None,
        dry_run: bool = False,
    ) -> list[StrategySnapshot]:
        now = now or datetime.now(UTC)
        cutoff = now - timedelta(days=self.lookback_days)

        # Pull trades + group by strategy_id (parsed from signal_tags).
        groups = await self._load_groups(cutoff_dt=cutoff)
        backtest_lookup = self._load_backtest_sharpes()

        snapshots: list[StrategySnapshot] = []
        for sid, trades in groups.items():
            snap = self._compute_snapshot(
                tenant_id=self.tenant_id,
                strategy_id=sid,
                trades=trades,
                snapshot_at=now,
                backtest_sharpe=backtest_lookup.get(sid),
            )
            snapshots.append(snap)

        if not dry_run:
            repo = StrategyRepo(self.db)
            for snap in snapshots:
                try:
                    await repo.insert_snapshot(**snap.to_repo_kwargs())
                except Exception as e:
                    log.warning(
                        "track_record_writer.insert_err",
                        strategy=snap.strategy_id,
                        err=str(e),
                    )
        log.info(
            "track_record_writer.run_complete",
            n_strategies=len(snapshots),
            dry_run=dry_run,
        )
        return snapshots

    # ─────────────────────── grouping ───────────────────────

    async def _load_groups(
        self, *, cutoff_dt: datetime
    ) -> dict[str, list[Any]]:
        groups: dict[str, list[Any]] = {}
        async with self.db.session() as s:
            r = await s.execute(
                select(TradeModel).where(
                    TradeModel.exit_time >= cutoff_dt,
                    TradeModel.status == "CLOSED",
                )
            )
            for trade in r.scalars().all():
                sid = self._strategy_id_from_tags(trade.signal_tags)
                # P.60.A — exclude un-tagged legacy trades AND non-scored
                # strategies (MOMENTUM_DEMO heartbeat / HELLO_WORLD). Their
                # synthetic P&L must never pollute the scored track record that
                # /api/strategies + the sleeve/promotion aggregates read.
                if sid is None or not is_scored_strategy(sid):
                    continue
                groups.setdefault(sid, []).append(trade)
        return groups

    @staticmethod
    def _strategy_id_from_tags(tags: list | None) -> str | None:
        if not tags or not isinstance(tags, list):
            return None
        for t in tags:
            if isinstance(t, str) and t.startswith("strat:"):
                return t.split(":", 1)[1]
        return None

    # ─────────────────────── snapshot computation ───────────────────────

    def _compute_snapshot(
        self,
        *,
        tenant_id: str,
        strategy_id: str,
        trades: list[Any],
        snapshot_at: datetime,
        backtest_sharpe: float | None,
    ) -> StrategySnapshot:
        snap = StrategySnapshot(
            tenant_id=tenant_id,
            strategy_id=strategy_id,
            snapshot_at=snapshot_at,
            n_trades=len(trades),
            backtest_sharpe=backtest_sharpe,
        )
        if not trades:
            return snap

        pnls = [
            float(t.pnl)
            for t in trades
            if t.pnl is not None
        ]
        wins = [p for p in pnls if p > 0]
        losses = [p for p in pnls if p < 0]
        snap.wins = len(wins)
        snap.losses = len(losses)
        if pnls:
            snap.win_rate = round(len(wins) / len(pnls), 4)
            snap.total_pnl = round(sum(pnls), 2)
            snap.realized_pnl = snap.total_pnl
            snap.rolling_30d_pnl = snap.total_pnl

        if len(pnls) >= 5:
            mean_pnl = statistics.mean(pnls)
            sd = statistics.pstdev(pnls)
            if sd > 0:
                snap.sharpe = round(mean_pnl / sd, 4)
                downside = [p for p in pnls if p < 0]
                if downside:
                    sd_dn = statistics.pstdev(downside)
                    if sd_dn > 0:
                        snap.sortino = round(mean_pnl / sd_dn, 4)

        # Profit factor.
        gross_wins = sum(wins)
        gross_losses = abs(sum(losses))
        if gross_losses > 0:
            snap.profit_factor = round(gross_wins / gross_losses, 4)
        elif gross_wins > 0:
            snap.profit_factor = 999.0

        # Max drawdown (% of starting equity proxy: cumulative pnl vs peak).
        cum = 0.0
        peak = 0.0
        max_dd = 0.0
        for p in pnls:
            cum += p
            peak = max(peak, cum)
            dd = cum - peak
            if dd < max_dd:
                max_dd = dd
        if peak > 0:
            snap.max_drawdown_pct = round(abs(max_dd) / peak * 100.0, 4)

        # Realized slippage percentiles.
        slips = [
            abs(float(t.slippage_bps))
            for t in trades
            if t.slippage_bps is not None
        ]
        if slips:
            slips.sort()
            snap.realized_slippage_bps_p50 = round(_percentile(slips, 50), 2)
            snap.realized_slippage_bps_p95 = round(_percentile(slips, 95), 2)

        # Cost drag avg (bps) — pulled from per-trade cost_drag_bps when
        # populated by the orchestrator's writeback (P.14 F3).
        drags = [
            float(t.cost_drag_bps)
            for t in trades
            if getattr(t, "cost_drag_bps", None) is not None
        ]
        if drags:
            snap.cost_drag_bps_avg = round(sum(drags) / len(drags), 4)

        # P.98 B3 — turnover + realized cost + P&L by entry regime, stored
        # in the (until now unused) `metadata_json` column. Pure function
        # of the closed trades in the window; a failure here must never
        # cost the operator the rest of the snapshot.
        try:
            snap.metadata_json = compute_turnover_cost_stats(
                trades, now=snapshot_at, window_days=self.lookback_days
            )
        except Exception as e:
            log.warning(
                "track_record_writer.metadata_err",
                strategy=strategy_id,
                err=str(e),
            )
            snap.metadata_json = None

        # Realized vs backtest Sharpe ratio.
        if (
            snap.sharpe is not None
            and backtest_sharpe is not None
            and backtest_sharpe > 0
        ):
            snap.expected_vs_realized_sharpe_ratio = round(
                snap.sharpe / backtest_sharpe, 4
            )

        return snap

    # ─────────────────────── backtest sharpe lookup ───────────────────────

    def _load_backtest_sharpes(self) -> dict[str, float]:
        """Read most-recent backtest results JSON per strategy and return
        their net-Sharpe values. Best-effort — missing/malformed JSON is
        silently skipped. P.91 Batch 4 — delegates to the module-level
        `load_backtest_records()` so the LIVE promotion-inputs builder can
        share the exact same join + synthetic-source discipline."""
        # P.100 B5 — a fixture-derived Sharpe is dropped, not stored.
        return {
            sid: v
            for sid, v in load_backtest_sharpes(self.backtest_results_dir).items()
            if v is not None
        }


@dataclass(slots=True)
class BacktestRecord:
    """The most-recent GENUINE (non-synthetic) backtest result for one
    runtime strategy id — the honest inputs the LIVE PromotionGate + the
    readiness surface read. `verdict`/`dsr` are surfaced verbatim from the
    results JSON (never re-derived here)."""

    strategy_id: str
    sharpe_net: float
    finished_at: datetime | None = None
    dsr: float | None = None
    verdict: str | None = None
    bar_source: str | None = None
    n_trades: int | None = None
    path: str | None = None

    @property
    def is_fixture(self) -> bool:
        """P.100 B5 — True when this result was measured on a SYNTHESIZED
        instrument rather than the market.

        PAIRS_STAT_ARB's stored Sharpe of 34.864 came from
        `gen_pairs_fixture.py` — a seeded geometric random walk plus an
        Ornstein-Uhlenbeck spread, n=16, 100% win rate, 0% drawdown. Only
        synthetic BAR SOURCES were excluded, so a constructed pair that
        reverts by construction counted as a real baseline: criterion 4
        then demanded a realized annualized Sharpe of 17.43 (unreachable
        by any strategy), and the readiness panel displayed EDGE_DETECTED
        for it. The record stays VISIBLE and labelled; it just stops being
        evidence."""
        return (self.bar_source or "").strip().lower() in _FIXTURE_BAR_SOURCES

    def as_dict(self) -> dict[str, Any]:
        return {
            "strategy_id": self.strategy_id,
            "sharpe_net": self.sharpe_net,
            "is_fixture": self.is_fixture,
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
            "dsr": self.dsr,
            "verdict": self.verdict,
            "bar_source": self.bar_source,
            "n_trades": self.n_trades,
        }


# P.100 B5 — bar sources that are SYNTHESIZED instruments, not market data.
# Distinct from the `synthetic*` prefix (which is skipped outright): these
# records stay visible so the panel can label them, but they never feed
# `backtest_sharpe`.
from app.modules.strategies.bar_replay import (  # noqa: E402
    FIXTURE_BAR_SOURCES as _FIXTURE_BAR_SOURCES,
)


def load_backtest_sharpes(results_dir: Path | None) -> dict[str, float | None]:
    """The per-strategy `backtest_sharpe` the LIVE PromotionGate reads.

    P.100 B5 — a fixture-derived record contributes None, not its number."""
    return {
        sid: (None if rec.is_fixture else rec.sharpe_net)
        for sid, rec in load_backtest_records(results_dir).items()
    }


def load_backtest_records(results_dir: Path | None) -> dict[str, BacktestRecord]:
    """Read every `*-results.json` under `results_dir` and keep the
    MOST-RECENT genuine record per runtime strategy id.

    Rules (unchanged from the P.62/P.79 method this was lifted from):
      * join key = `strategy_id` (runtime id, P.62) falling back to `strategy`
        (the CLI class name) for old JSONs;
      * `sharpe_net_annualized` must be present;
      * `bar_source` starting with "synthetic" is SKIPPED (P.79 R2 — a
        parametric-assumption Sharpe is never surfaced as real);
      * `"superseded": true` is SKIPPED (P.98 B3 — a result the research
        ledger has explicitly retired must never feed the track record or
        the LIVE promotion inputs, however recent its `finished_at`);
      * `finished_at` is normalized to NAIVE before the newest-wins compare
        (P.62.E5).
    Best-effort — a missing dir or a malformed file yields nothing for it.
    """
    if results_dir is None:
        return {}
    try:
        if not results_dir.exists():
            return {}
    except Exception:  # noqa: BLE001
        return {}
    out: dict[str, tuple[datetime, BacktestRecord]] = {}
    for p in results_dir.glob("*-results.json"):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        # P.98 B3 — retired results are invisible to every consumer.
        superseded = data.get("superseded")
        if superseded is True or (
            isinstance(superseded, str) and superseded.strip().lower() == "true"
        ):
            continue
        sid = data.get("strategy_id") or data.get("strategy")
        sharpe = data.get("sharpe_net_annualized")
        finished = data.get("finished_at")
        if not sid or sharpe is None:
            continue
        bar_source = data.get("bar_source")
        if isinstance(bar_source, str) and bar_source.startswith("synthetic"):
            continue
        # A final "real" label is pre-P.72: a parametric ledger, not a replay.
        if isinstance(bar_source, str) and bar_source.strip().lower() == "real":
            continue
        try:
            ts = datetime.fromisoformat(finished) if finished else datetime.min
        except (ValueError, TypeError):
            ts = datetime.min
        if ts.tzinfo is not None:
            ts = ts.replace(tzinfo=None)
        try:
            sharpe_f = float(sharpe)
        except (TypeError, ValueError):
            continue
        dsr_raw = data.get("dsr")
        n_raw = data.get("n_trades")
        rec = BacktestRecord(
            strategy_id=str(sid),
            sharpe_net=sharpe_f,
            finished_at=None if ts == datetime.min else ts,
            dsr=float(dsr_raw) if isinstance(dsr_raw, (int, float)) else None,
            verdict=str(data.get("verdict")) if data.get("verdict") is not None else None,
            bar_source=str(bar_source) if bar_source is not None else None,
            n_trades=int(n_raw) if isinstance(n_raw, (int, float)) else None,
            path=str(p),
        )
        cur = out.get(str(sid))
        if cur is None or cur[0] < ts:
            out[str(sid)] = (ts, rec)
    return {sid: v[1] for sid, v in out.items()}


# ─────────────────────── P.98 B3 — turnover + realized cost ───────────────────────

_DAYS_PER_MONTH = 30.4375
_TRAILING_DAYS = 30
TURNOVER_NOTE = (
    "one_sided_monthly_turnover_pct = ((entry+exit notional)/2 traded in the "
    "trailing 30 d) / (time-weighted average deployed notional over the same "
    "30 d). A single-name time-exit strategy is 100% per hold-month BY "
    "CONSTRUCTION (one entry + one exit per hold), so read this against the "
    "strategy's designed cadence, not against zero."
)


def _as_utc(ts: Any) -> datetime | None:
    if not isinstance(ts, datetime):
        return None
    return ts if ts.tzinfo is not None else ts.replace(tzinfo=UTC)


def compute_turnover_cost_stats(
    trades: list[Any], *, now: datetime, window_days: int
) -> dict[str, Any] | None:
    """Per-strategy turnover + realized cost + P&L-by-regime from the
    strategy's CLOSED trades in the writer's lookback window.

    Every figure is a direct aggregate of persisted trade rows — nothing is
    modelled or assumed. Returns None when there are no trades (never an
    invented zero). Definitions (all documented in the returned dict too):

      turnover
        round_trips_per_month   n_closed x 30.4375 / window_days
        avg_hold_days           mean(exit_time - entry_time) in days
        traded_notional_30d     sum |qty*entry| + |qty*exit| for trades closed
                                in the trailing 30 d (None if none closed)
        avg_deployed_notional   time-weighted proxy: sum |qty*entry| x (days
                                the hold overlapped the trailing 30 d) / 30
        one_sided_monthly_turnover_pct
                                (traded_notional_30d / 2) / avg_deployed x 100
        note                    TURNOVER_NOTE (the 100%-per-hold-month caveat)

      realized_cost
        realized_slippage_bps_round_trip_p50
                                p50 of |realized_slippage_bps_round_trip|
                                (read via getattr — the column is being added
                                by P.98 B2 and may be absent); falls back to
                                p50 of |slippage_bps| — `slippage_source`
                                says which ("round_trip" / "one_way_slippage_bps").
        realized_cost_pct_of_gross
                                sum per-trade cost $ / sum positive pnl x 100,
                                where per-trade cost $ = round-trip bps x entry
                                notional / 1e4 when present, else cost_drag_bps
                                x entry notional / 1e4 when present, else 0.
                                None when no trade carried a cost source or
                                gross positive pnl is 0. `cost_source` labels
                                the source ("round_trip_bps" / "cost_drag_bps" /
                                "mixed" / "none") with per-source counts.

      pnl_by_regime             {regime_at_entry or "UNKNOWN": {n, pnl}}
    """
    trades = [t for t in (trades or []) if t is not None]
    if not trades:
        return None
    now_utc = _as_utc(now) or datetime.now(UTC)
    trailing_start = now_utc - timedelta(days=_TRAILING_DAYS)
    window_days_f = float(max(int(window_days or 0), 1))

    hold_days: list[float] = []
    traded_notional_30d = 0.0
    deployed_dollar_days = 0.0
    n_30d = 0
    gross_positive = 0.0
    cost_dollars = 0.0
    cost_src_counts = {"round_trip_bps": 0, "cost_drag_bps": 0, "none": 0}
    rt_slips: list[float] = []
    one_way_slips: list[float] = []
    regime_n: dict[str, int] = {}
    regime_pnl: dict[str, float] = {}

    for t in trades:
        try:
            qty = abs(float(getattr(t, "qty", 0) or 0))
            entry_px = float(getattr(t, "entry_price", 0) or 0)
        except (TypeError, ValueError):
            qty, entry_px = 0.0, 0.0
        exit_px_raw = getattr(t, "exit_price", None)
        try:
            exit_px = float(exit_px_raw) if exit_px_raw is not None else None
        except (TypeError, ValueError):
            exit_px = None
        entry_notional = abs(qty * entry_px)
        exit_notional = abs(qty * exit_px) if exit_px is not None else 0.0
        entry_ts = _as_utc(getattr(t, "entry_time", None))
        exit_ts = _as_utc(getattr(t, "exit_time", None))

        if entry_ts is not None and exit_ts is not None and exit_ts >= entry_ts:
            hold_days.append((exit_ts - entry_ts).total_seconds() / 86_400.0)

        if exit_ts is not None and exit_ts >= trailing_start:
            n_30d += 1
            traded_notional_30d += entry_notional + exit_notional
            if entry_ts is not None:
                start = max(entry_ts, trailing_start)
                end = min(exit_ts, now_utc)
                overlap_days = max((end - start).total_seconds() / 86_400.0, 0.0)
                deployed_dollar_days += entry_notional * overlap_days

        pnl_raw = getattr(t, "pnl", None)
        try:
            pnl_f = float(pnl_raw) if pnl_raw is not None else None
        except (TypeError, ValueError):
            pnl_f = None
        if pnl_f is not None and pnl_f > 0:
            gross_positive += pnl_f

        # Round-trip slippage is B2's new column — tolerate its absence.
        rt_raw = getattr(t, "realized_slippage_bps_round_trip", None)
        ow_raw = getattr(t, "slippage_bps", None)
        rt = None
        if rt_raw is not None:
            try:
                rt = abs(float(rt_raw))
                rt_slips.append(rt)
            except (TypeError, ValueError):
                rt = None
        if ow_raw is not None:
            with contextlib.suppress(TypeError, ValueError):
                one_way_slips.append(abs(float(ow_raw)))

        drag_raw = getattr(t, "cost_drag_bps", None)
        if rt is not None:
            cost_dollars += rt * entry_notional / 1e4
            cost_src_counts["round_trip_bps"] += 1
        elif drag_raw is not None:
            try:
                cost_dollars += abs(float(drag_raw)) * entry_notional / 1e4
                cost_src_counts["cost_drag_bps"] += 1
            except (TypeError, ValueError):
                cost_src_counts["none"] += 1
        else:
            cost_src_counts["none"] += 1

        regime = getattr(t, "regime_at_entry", None) or "UNKNOWN"
        key = str(regime)
        regime_n[key] = regime_n.get(key, 0) + 1
        if pnl_f is not None:
            regime_pnl[key] = regime_pnl.get(key, 0.0) + pnl_f

    avg_deployed = (
        deployed_dollar_days / float(_TRAILING_DAYS)
        if deployed_dollar_days > 0
        else None
    )
    one_sided: float | None = None
    if avg_deployed is not None and avg_deployed > 0:
        one_sided = round((traded_notional_30d / 2.0) / avg_deployed * 100.0, 2)

    turnover: dict[str, Any] = {
        "n_closed": len(trades),
        "window_days": int(window_days_f),
        "round_trips_per_month": round(
            len(trades) * _DAYS_PER_MONTH / window_days_f, 2
        ),
        "avg_hold_days": (
            round(statistics.mean(hold_days), 3) if hold_days else None
        ),
        "n_closed_30d": n_30d,
        "traded_notional_30d": (
            round(traded_notional_30d, 2) if n_30d > 0 else None
        ),
        "avg_deployed_notional": (
            round(avg_deployed, 2) if avg_deployed is not None else None
        ),
        "one_sided_monthly_turnover_pct": one_sided,
        "note": TURNOVER_NOTE,
    }

    if rt_slips:
        slip_p50: float | None = round(_percentile(sorted(rt_slips), 50), 2)
        slip_source: str | None = "round_trip"
    elif one_way_slips:
        slip_p50 = round(_percentile(sorted(one_way_slips), 50), 2)
        slip_source = "one_way_slippage_bps"
    else:
        slip_p50 = None
        slip_source = None

    n_rt = cost_src_counts["round_trip_bps"]
    n_drag = cost_src_counts["cost_drag_bps"]
    if n_rt and n_drag:
        cost_source = "mixed"
    elif n_rt:
        cost_source = "round_trip_bps"
    elif n_drag:
        cost_source = "cost_drag_bps"
    else:
        cost_source = "none"

    realized_cost: dict[str, Any] = {
        "realized_slippage_bps_round_trip_p50": slip_p50,
        "slippage_source": slip_source,
        "realized_cost_dollars": (
            round(cost_dollars, 2) if cost_source != "none" else None
        ),
        "gross_positive_pnl": round(gross_positive, 2),
        "realized_cost_pct_of_gross": (
            round(cost_dollars / gross_positive * 100.0, 2)
            if cost_source != "none" and gross_positive > 0
            else None
        ),
        "cost_source": cost_source,
        "cost_source_counts": dict(cost_src_counts),
    }

    pnl_by_regime = {
        k: {"n": regime_n[k], "pnl": round(regime_pnl.get(k, 0.0), 2)}
        for k in sorted(regime_n)
    }

    return {
        "schema": "p98.b3.turnover_cost.v1",
        "computed_at": now_utc.isoformat(),
        "turnover": turnover,
        "realized_cost": realized_cost,
        "pnl_by_regime": pnl_by_regime,
    }


def _percentile(sorted_values: list[float], pct: float) -> float:
    """Linear-interpolation percentile on a pre-sorted list."""
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    k = (len(sorted_values) - 1) * (pct / 100.0)
    lo = math.floor(k)
    hi = math.ceil(k)
    if lo == hi:
        return sorted_values[int(k)]
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (k - lo)
