"""P.91 Batch 4 — REAL inputs for the LIVE PromotionGate.

Before this module `registry.register_all_strategies` fed the PromotionGate
HARDCODED nulls (`paper_start_date=None, paper_trades_count=0, …`), so in
LIVE every scored strategy was disabled at boot with reasons that had
nothing to do with its record, and nothing on the enable path could ever
tell the operator how close a strategy actually was.

`build_promotion_inputs()` reads the strategy's REAL paper record and its
genuine backtest result and packs them into `StrategyPromotionInputs`:

  * PAPER trades only — `trades.source == "PAPER" AND status == "CLOSED"`
    carrying the `strat:<ID>` signal tag (the exact filter
    `TrackRecordWriter._load_groups` uses, plus the source scope). DEMO,
    BASELINE (virtual books) and LIVE rows never count. Trades from before
    `strat:` stamping existed do not count either — that is HONEST: the gate
    judges only what can be attributed.
  * `paper_start_date` = earliest PAPER entry (tz-aware UTC — the gate
    subtracts it from an aware `now`);
  * `paper_trades_count` = closed PAPER round trips (all-time);
  * `realized_sharpe` = the per-trade formula the track record uses
    (mean(pnl)/pstdev(pnl), n>=5, NOT annualized) over the same rows;
  * `realized_slippage_bps_p50` = median |slippage_bps| over the same rows;
  * `backtest_sharpe` = the most-recent GENUINE (non-synthetic) result from
    `load_backtest_records(dir)` — a `synthetic*` bar_source never counts;
  * `backtest_slippage_bps_estimate` = None (the results JSON records no
    per-trade slippage estimate — leaving it None means the slippage-ratio
    criterion honestly does not apply rather than inventing a number);
  * `breaker_fires_in_window` = `risk_breaches` rows in the trailing window
    that are account-wide (strategy_id NULL) OR tagged to this strategy.

Every input is derived from persisted evidence — nothing is estimated,
inferred, or defaulted upward. A missing source (no repo, no dir, DB error)
yields the CONSERVATIVE value (None / 0) so the gate can only get stricter.

`record_summary()` is the same evidence shaped for the readiness surface:
n, first/last PAPER trade dates, total P&L, plus the backtest's own
verdict/DSR — surfaced verbatim, never re-labelled. The PromotionGate
verdict is a PAPER-CONSISTENCY gate (30 days / 30 trades / realized ≥ 0.5×
backtest / backtest ≥ 0.5). It is NOT an edge claim; nothing here calls a
strategy "proven".
"""
from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import structlog
from sqlalchemy import select

from app.db.models import TradeModel
from app.modules.strategies.promotion_gate import StrategyPromotionInputs
from app.modules.strategies.track_record_writer import (
    BacktestRecord,
    load_backtest_records,
)

log = structlog.get_logger("strategies.promotion_inputs")

BREAKER_WINDOW_DAYS = 30
MIN_TRADES_FOR_SHARPE = 5
# P.91 Batch 4 review R3 — the harness's own floor for an annualized Sharpe
# (`scripts/backtest.py::_annualize_sharpe` returns 0.0 below 5 daily obs).
# We return None instead so criterion 4 abstains rather than reading 0.0 as
# a real measurement.
MIN_DAILY_OBS_FOR_ANNUALIZE = 5
# P.91 Batch 4 review R5 — sentinel for "the breaker history could not be
# read". Distinct from 0 (genuinely clean) so the gate can fail CLOSED.
BREAKER_FIRES_UNKNOWN = -1
# P.91 Batch 4 review R4 — a PAPER record whose last exit is older than this
# is STALE: "30 paper days" must mean 30 RECENT days, not a year-old sample.
PAPER_RECENCY_MAX_AGE_DAYS = 45.0


@dataclass(slots=True)
class PaperRecord:
    """The attributable PAPER record for one strategy (closed round trips)."""

    strategy_id: str
    n: int = 0
    first_entry: datetime | None = None   # tz-aware UTC
    last_exit: datetime | None = None     # tz-aware UTC
    total_pnl: float = 0.0
    pnls: list[float] = field(default_factory=list)
    slippage_bps: list[float] = field(default_factory=list)
    # P.91 Batch 4 review R3 — (exit ISO date, pnl) so the realized side can
    # be bucketed by day and annualized with the harness's own formula.
    daily_pnl: list[tuple[str, float]] = field(default_factory=list)

    @property
    def realized_sharpe(self) -> float | None:
        """Per-trade Sharpe (mean/pstdev), n>=5 — the track-record formula."""
        if len(self.pnls) < MIN_TRADES_FOR_SHARPE:
            return None
        sd = statistics.pstdev(self.pnls)
        if sd <= 0:
            return None
        return round(statistics.mean(self.pnls) / sd, 4)

    @property
    def realized_sharpe_annualized(self) -> float | None:
        """P.91 Batch 4 review R3 — the realized record on the SAME basis as
        `backtest_sharpe`, so criterion 4 compares like with like.

        `backtest_sharpe` is the harness's `sharpe_net_annualized` =
        `(mean/pstdev of DAILY returns) x sqrt(252)`
        (`scripts/backtest.py::_annualize_sharpe`, fed by
        `_build_daily_returns`, which buckets per-trade P&L by exit DATE and
        keeps only days that traded). This mirrors that exactly: bucket the
        realized P&L by exit date, then apply the same formula.

        Deliberately NOT `per_trade x sqrt(trades_per_year)`: at the gate's
        own 30-trade / 30-day minimum that multiplier is estimated from a
        few weeks and would inflate a lucky month into an apparent edge —
        and this module promises nothing is estimated or inferred upward.
        Sharpe is invariant to a constant capital denominator, so the daily
        P&L series can be used directly (no capital lookup, no assumption).

        None when fewer than `MIN_DAILY_OBS_FOR_ANNUALIZE` trading days are
        observed — criterion 4 then abstains honestly instead of guessing."""
        if not self.daily_pnl:
            return None
        by_day: dict[str, float] = {}
        for day, pnl in self.daily_pnl:
            by_day[day] = by_day.get(day, 0.0) + pnl
        series = [by_day[d] for d in sorted(by_day)]
        if len(series) < MIN_DAILY_OBS_FOR_ANNUALIZE:
            return None
        sd = statistics.pstdev(series)
        if sd <= 0:
            return None
        return round((statistics.mean(series) / sd) * math.sqrt(252.0), 4)

    @property
    def realized_slippage_bps_p50(self) -> float | None:
        if not self.slippage_bps:
            return None
        s = sorted(self.slippage_bps)
        return round(_percentile(s, 50), 2)


def _percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    k = (len(sorted_values) - 1) * pct / 100.0
    lo = int(k)
    hi = min(lo + 1, len(sorted_values) - 1)
    frac = k - lo
    return sorted_values[lo] * (1.0 - frac) + sorted_values[hi] * frac


def _aware_utc(dt: datetime | None) -> datetime | None:
    """Trades store NAIVE UTC; the gate subtracts from an AWARE `now`.
    Normalize so `PromotionGate._paper_days` can never raise TypeError."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _strategy_id_from_tags(tags: Any) -> str | None:
    if not isinstance(tags, list):
        return None
    for t in tags:
        if isinstance(t, str) and t.startswith("strat:"):
            return t.split(":", 1)[1] or None
    return None


async def load_paper_records(
    db: Any,
    *,
    strategy_ids: list[str] | set[str] | None = None,
    source: str = "PAPER",
) -> dict[str, PaperRecord]:
    """ONE query: every CLOSED trade with the given `source`, grouped by the
    `strat:<ID>` signal tag. `strategy_ids` (when given) pre-creates empty
    records so callers get a row for every registered strategy."""
    out: dict[str, PaperRecord] = {}
    for sid in strategy_ids or []:
        out[str(sid)] = PaperRecord(strategy_id=str(sid))
    if db is None:
        return out
    try:
        async with db.session() as s:
            res = await s.execute(
                select(TradeModel).where(
                    TradeModel.status == "CLOSED",
                    TradeModel.source == source,
                )
            )
            rows = list(res.scalars().all())
    except Exception as e:  # noqa: BLE001 — conservative: no record
        log.warning("promotion_inputs.paper_query_err", err=str(e))
        return out
    for t in rows:
        sid = _strategy_id_from_tags(getattr(t, "signal_tags", None))
        if sid is None:
            continue
        if strategy_ids is not None and sid not in out:
            continue
        rec = out.setdefault(sid, PaperRecord(strategy_id=sid))
        rec.n += 1
        entry = _aware_utc(getattr(t, "entry_time", None))
        exit_ = _aware_utc(getattr(t, "exit_time", None))
        if entry is not None and (rec.first_entry is None or entry < rec.first_entry):
            rec.first_entry = entry
        if exit_ is not None and (rec.last_exit is None or exit_ > rec.last_exit):
            rec.last_exit = exit_
        pnl = getattr(t, "pnl", None)
        if pnl is not None:
            try:
                rec.pnls.append(float(pnl))
                rec.total_pnl += float(pnl)
                # P.91 Batch 4 review R3 — keep (exit date, pnl) so the
                # realized side can be annualized from a DAILY series with
                # the harness's own formula (parity with backtest_sharpe).
                if exit_ is not None:
                    rec.daily_pnl.append((exit_.date().isoformat(), float(pnl)))
            except (TypeError, ValueError):
                pass
        slip = getattr(t, "slippage_bps", None)
        if slip is not None:
            try:
                rec.slippage_bps.append(abs(float(slip)))
            except (TypeError, ValueError):
                pass
    return out


async def count_breaker_fires(
    risk_breaches_repo: Any,
    *,
    strategy_id: str,
    now: datetime,
    window_days: int = BREAKER_WINDOW_DAYS,
    tenant_id: str = "default",
) -> int:
    """Breaker fires that count AGAINST this strategy: account-wide rows
    (strategy_id NULL — the daily-loss breaker) plus rows tagged to it.

    P.91 Batch 4 review R5 — FAILS CLOSED. A missing repo or a query error
    used to return 0, i.e. "no breaker fired", which silently SATISFIED the
    no-breaker-fires criterion on a real-money promotion. An unreadable
    breaker history is not evidence of a clean one: return a sentinel count
    that the gate treats as a failure (the reason string says the history
    could not be read, so the operator sees WHY rather than a false pass)."""
    if risk_breaches_repo is None:
        return BREAKER_FIRES_UNKNOWN
    try:
        rows = await risk_breaches_repo.range(
            tenant_id=tenant_id,
            window_start=now - timedelta(days=window_days),
            window_end=now,
        )
    except Exception as e:  # noqa: BLE001 — fail CLOSED (review R5)
        log.warning("promotion_inputs.breaches_query_err", err=str(e))
        return BREAKER_FIRES_UNKNOWN
    n = 0
    for r in rows or []:
        rs = getattr(r, "strategy_id", None)
        if rs is None or str(rs) == str(strategy_id):
            n += 1
    return n


async def build_promotion_inputs(
    db: Any,
    *,
    strategy_id: str,
    mode: str | None,
    backtest_results_dir: Path | None,
    risk_breaches_repo: Any = None,
    now: datetime | None = None,
    tenant_id: str = "default",
    _paper: PaperRecord | None = None,
    _backtests: dict[str, BacktestRecord] | None = None,
) -> StrategyPromotionInputs:
    """Real inputs for ONE strategy. `_paper`/`_backtests` let the batch
    builder share its single query + JSON scan."""
    now = now or datetime.now(UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    paper = _paper
    if paper is None:
        recs = await load_paper_records(db, strategy_ids=[strategy_id])
        paper = recs.get(strategy_id) or PaperRecord(strategy_id=strategy_id)
    bts = _backtests if _backtests is not None else load_backtest_records(backtest_results_dir)
    bt = bts.get(strategy_id)
    fires = await count_breaker_fires(
        risk_breaches_repo, strategy_id=strategy_id, now=now, tenant_id=tenant_id
    )
    return StrategyPromotionInputs(
        strategy_id=strategy_id,
        paper_start_date=paper.first_entry,
        paper_trades_count=int(paper.n),
        realized_sharpe=paper.realized_sharpe,
        realized_sharpe_annualized=paper.realized_sharpe_annualized,
        realized_slippage_bps_p50=paper.realized_slippage_bps_p50,
        # P.100 B5 — a FIXTURE-derived result (a seeded RNG instrument,
        # not the market) is not a baseline. The record stays visible to
        # the readiness panel; it just contributes no number here.
        backtest_sharpe=(
            None if bt is None or bt.is_fixture else bt.sharpe_net
        ),
        backtest_slippage_bps_estimate=None,
        breaker_fires_in_window=fires,
        paper_last_exit=paper.last_exit,
        now=now,
        mode=(mode or "").upper() or None,
    )


async def build_all_promotion_inputs(
    db: Any,
    *,
    strategy_ids: list[str] | set[str],
    mode: str | None,
    backtest_results_dir: Path | None,
    risk_breaches_repo: Any = None,
    now: datetime | None = None,
    tenant_id: str = "default",
) -> dict[str, StrategyPromotionInputs]:
    """Inputs for MANY strategies with ONE trades query + ONE JSON scan
    (the boot / soft_restart path). Never raises — a failing source
    degrades to the conservative empty record for that strategy."""
    now = now or datetime.now(UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    ids = [str(s) for s in strategy_ids]
    papers = await load_paper_records(db, strategy_ids=ids)
    bts = load_backtest_records(backtest_results_dir)
    out: dict[str, StrategyPromotionInputs] = {}
    for sid in ids:
        try:
            out[sid] = await build_promotion_inputs(
                db,
                strategy_id=sid,
                mode=mode,
                backtest_results_dir=backtest_results_dir,
                risk_breaches_repo=risk_breaches_repo,
                now=now,
                tenant_id=tenant_id,
                _paper=papers.get(sid) or PaperRecord(strategy_id=sid),
                _backtests=bts,
            )
        except Exception as e:  # noqa: BLE001
            log.warning("promotion_inputs.build_err", strategy_id=sid, err=str(e))
            out[sid] = StrategyPromotionInputs(
                strategy_id=sid,
                paper_start_date=None,
                paper_trades_count=0,
                realized_sharpe=None,
                realized_slippage_bps_p50=None,
                backtest_sharpe=None,
                backtest_slippage_bps_estimate=None,
                breaker_fires_in_window=0,
                now=now,
                mode=(mode or "").upper() or None,
            )
    return out


def record_summary(
    paper: PaperRecord | None,
    backtest: BacktestRecord | None,
) -> dict[str, Any]:
    """The evidence behind a verdict, shaped for the readiness surface.
    Every number carries its `n`; the backtest verdict/DSR are quoted
    verbatim from the results JSON (never re-derived here)."""
    p = paper or PaperRecord(strategy_id="")
    return {
        "paper": {
            "n": int(p.n),
            "first_entry": p.first_entry.isoformat() if p.first_entry else None,
            "last_exit": p.last_exit.isoformat() if p.last_exit else None,
            "total_pnl": round(float(p.total_pnl), 2),
            "realized_sharpe_per_trade": p.realized_sharpe,
            "realized_slippage_bps_p50": p.realized_slippage_bps_p50,
        },
        "backtest": backtest.as_dict() if backtest is not None else None,
    }
