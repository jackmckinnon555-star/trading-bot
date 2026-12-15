"""SECTOR_PAIR_RELVALUE_BT — R-003 of the P.84 weekly research cadence.
P.95 research round. **BACKTEST-ONLY.**

Pre-registered in `docs/RESEARCH_LOG.md` on 2026-07-21, BEFORE any run.
The constants below ARE that registration; they were never adjusted after
seeing a result. Verbatim spec:

    Economic rationale: extends the roster's ONE strategy with a strong
      real profit record across eras (PAIRS_STAT_ARB) to cheaper, more
      liquid instruments.
    Universe: fixed pairs (XLK/XLC, XLE/XLB, XLF/XLI, XLP/XLU, XLV/XLY)
      — economically linked sectors, pre-listed, never re-picked.
    Entry: weekly close z-score of the log-ratio (26-week window) beyond
      +/-2.0 -> long the laggard / (long-only book: skip short leg,
      documented) with a 4-week max hold.
    Exit: z crosses 0, OR 4-week time exit, OR catastrophe stop
      -2.5 x weekly ATR.
    Expected turnover: ~10-20 round-trips/year across all pairs.
    Harness: daily replay, 10-year window (ETF daily bars).

SPEC READINGS CHOSEN (recorded in the log):

  R1. "weekly close" -> ISO-week last close (`weekly_bars.to_weekly`),
      and an entry may fire ONLY on a Friday session on which BOTH legs
      printed a bar. Friday-holiday weeks contribute history but can
      never produce an entry — fewer trades than the looser reading.
  R2. z-score = (r - mean(r[-26:])) / SAMPLE stdev(r[-26:]) where
      r = ln(P_a / P_b), the current week included in the window.
      The sample (n-1) deviation is larger than the population one, so
      |z| is smaller and FEWER entries clear the +/-2.0 threshold.
  R3. "long the laggard" -> z <= -2.0 means the ratio is unusually LOW,
      so leg A is the laggard and A is bought; z >= +2.0 buys leg B.
      The short leg is skipped (registered: long-only book).
  R4. "z crosses 0" — the long-only bracket engine has no signal exit, so
      the registered z=0 exit is rendered as a static take-profit on the
      long leg: the price at which z would be 0 if the OTHER leg were
      unchanged from its entry close, i.e. P_a* = P_b * exp(mean) when
      long A, and P_b* = P_a * exp(-mean) when long B. This is an
      approximation, and it is the ONE reading here that is not strictly
      conservative: dropping a registered exit rule would have been a
      larger deviation than approximating it. The approximation is not
      systematically flattering — if the counterpart leg falls the true
      crossing happens EARLIER than this level (the exit is missed and
      the trade rides to the time exit); if it rises the level is reached
      before the true crossing. It is symmetric, not biased.
  R5. "catastrophe stop -2.5 x weekly ATR" -> ATR(14) computed on the
      long leg's WEEKLY bars (14 weekly true ranges).
  R6. A pair is skipped entirely when EITHER leg is already on the book,
      so the strategy can never end up long both legs of a relative-value
      pair. Fewer trades than a per-symbol guard.
  R7. Costs: the sector ETFs are deliberately LEFT OUT of
      `risk/liquidity_ref.py`, so the replay charges them the caller's
      conservative default (3.0 bps spread, $100M ADV) rather than the
      ~1 bp the spec's rationale cites. Adding them to the reference
      table after the fact would have lowered the measured cost drag.

Timeframe = MULTI_DAY. Deliberately NOT registered in
`registry._build_suite`; the runtime id carries a `_BT` suffix distinct
from every live strategy id so its backtest can never join to (or
pollute) a live track record.
"""
from __future__ import annotations

import math
import statistics
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import time as dtime
from zoneinfo import ZoneInfo

import structlog

from app.modules.strategies.base import (
    BracketSpec,
    PlatformCtx,
    SizeHint,
    StrategyBase,
    TradeProposal,
)
from app.modules.strategies.weekly_bars import to_weekly, weekly_atr

log = structlog.get_logger("strategy.sector_pair_relvalue")

ET = ZoneInfo("America/New_York")

FRIDAY = 4

# Pre-listed, never re-picked (the spec's whole point — no pair mining).
REGISTERED_PAIRS: tuple[tuple[str, str], ...] = (
    ("XLK", "XLC"),
    ("XLE", "XLB"),
    ("XLF", "XLI"),
    ("XLP", "XLU"),
    ("XLV", "XLY"),
)


# ───────────────────────── pure signal math ─────────────────────────


def aligned_weekly_closes(
    bars_a, bars_b
) -> tuple[list[float], list[float]]:
    """ISO-week closes for both legs, restricted to weeks BOTH legs
    printed, chronological."""
    wa = {(w.iso_year, w.iso_week): w.close for w in to_weekly(bars_a)}
    wb = {(w.iso_year, w.iso_week): w.close for w in to_weekly(bars_b)}
    keys = sorted(set(wa) & set(wb))
    return [wa[k] for k in keys], [wb[k] for k in keys]


def log_ratio_series(
    closes_a: list[float], closes_b: list[float]
) -> list[float]:
    """ln(P_a / P_b) for each aligned week. Non-positive prices abort."""
    out: list[float] = []
    for a, b in zip(closes_a, closes_b, strict=True):
        if a <= 0 or b <= 0:
            return []
        out.append(math.log(a / b))
    return out


def zscore(series: list[float], window: int) -> tuple[float, float] | None:
    """(z, mean) of the LAST value against the trailing ``window`` values
    (current included), using the SAMPLE standard deviation (reading R2).
    None when the window is short or degenerate."""
    if window < 2 or len(series) < window:
        return None
    w = series[-window:]
    mean = statistics.fmean(w)
    sd = statistics.stdev(w)
    if sd <= 0:
        return None
    return (w[-1] - mean) / sd, mean


def laggard_leg(z: float, threshold: float) -> str | None:
    """Reading R3 — which leg to buy. 'A' when z <= -threshold, 'B' when
    z >= +threshold, None inside the band."""
    if z <= -threshold:
        return "A"
    if z >= threshold:
        return "B"
    return None


def implied_zero_target(
    *, leg: str, price_a: float, price_b: float, mean: float
) -> float | None:
    """Reading R4 — the long leg's price at which z would be 0 with the
    counterpart frozen at its entry close."""
    if price_a <= 0 or price_b <= 0:
        return None
    if leg == "A":
        return price_b * math.exp(mean)
    if leg == "B":
        return price_a * math.exp(-mean)
    return None


# ───────────────────────── config ─────────────────────────


@dataclass(slots=True)
class SectorPairRelValueConfig:
    z_window: int = 26               # 26 weekly observations
    z_entry: float = 2.0             # |z| beyond 2.0
    hold_days: int = 20              # 4-week max hold, in trading days
    atr_period: int = 14             # WEEKLY ATR
    atr_stop_mult: float = 2.5       # registered catastrophe stop
    base_risk_per_trade_pct: float = 0.005
    emit_after_et: dtime = dtime(10, 0)
    emit_until_et: dtime = dtime(15, 55)
    regime_blacklist: tuple[str, ...] = ("CRASH",)
    pairs: tuple[tuple[str, str], ...] = REGISTERED_PAIRS


# ───────────────────────── strategy ─────────────────────────


class SectorPairRelValueStrategy(StrategyBase):
    id = "SECTOR_PAIR_RELVALUE_BT"
    sleeve_pct = 0.06
    timeframe = "MULTI_DAY"
    requires = ["alpaca"]
    requires_hitl: bool = False
    hitl_window_seconds: int = 900

    def __init__(
        self,
        *,
        config: SectorPairRelValueConfig | None = None,
    ) -> None:
        super().__init__()
        self.config = config or SectorPairRelValueConfig()
        self.universe: list[str] = [
            s for pair in self.config.pairs for s in pair
        ]

    async def warmup(self, ctx: PlatformCtx) -> None:
        log.debug("sector_pair.warmup", pairs=len(self.config.pairs))

    async def refresh_params(self, ctx: PlatformCtx) -> None:
        # Backtest-only: no live tuning surface.
        return None

    def _daily_bars_needed(self) -> int:
        cfg = self.config
        weeks = max(cfg.z_window, cfg.atr_period + 1) + 4
        return weeks * 5 + 20

    async def emit_proposals(
        self, ctx: PlatformCtx
    ) -> AsyncIterator[TradeProposal]:
        cfg = self.config
        t = self.begin_tick_thoughts()
        try:
            if not cfg.pairs:
                t.block("no pairs configured")
                return
            if ctx.regime is not None and ctx.regime in cfg.regime_blacklist:
                t.block(f"regime {ctx.regime} blacklisted")
                return

            now_et = ctx.now.astimezone(ET)
            today = now_et.date()
            if today.weekday() != FRIDAY:
                t.block("not a Friday — R-003 trades the weekly close only")
                return
            if not (cfg.emit_after_et <= now_et.time() <= cfg.emit_until_et):
                t.block("outside the entry window")
                return

            held = set(getattr(ctx, "open_positions", None) or {})
            need = self._daily_bars_needed()

            for sym_a, sym_b in cfg.pairs:
                t.scanned()
                pair_name = f"{sym_a}/{sym_b}"
                # Reading R6 — never long both legs of a pair.
                if sym_a in held or sym_b in held:
                    t.skip(
                        sym_a, "already_open",
                        f"{pair_name} already has an open leg",
                    )
                    continue

                bars_a = ctx.market_data.daily_bars_cached(sym_a, need)
                bars_b = ctx.market_data.daily_bars_cached(sym_b, need)
                if not bars_a or not bars_b:
                    t.skip(sym_a, "history", f"{pair_name} no bars")
                    continue
                # Reading R1 — both legs must have printed today's Friday bar.
                if (
                    bars_a[-1].ts.date() != today
                    or bars_b[-1].ts.date() != today
                ):
                    t.skip(sym_a, "stale_bar", f"{pair_name} missing {today}")
                    continue

                closes_a, closes_b = aligned_weekly_closes(bars_a, bars_b)
                if len(closes_a) < cfg.z_window:
                    t.skip(
                        sym_a, "history",
                        f"{pair_name} only {len(closes_a)} aligned weeks "
                        f"(<{cfg.z_window})",
                    )
                    continue
                ratios = log_ratio_series(closes_a, closes_b)
                zs = zscore(ratios, cfg.z_window) if ratios else None
                if zs is None:
                    t.skip(sym_a, "degenerate", f"{pair_name} no usable z")
                    continue
                z, mean = zs

                leg = laggard_leg(z, cfg.z_entry)
                if leg is None:
                    t.skip(
                        sym_a, "no_signal",
                        f"{pair_name} z={z:+.2f} inside +/-{cfg.z_entry:.1f}",
                    )
                    continue

                long_sym = sym_a if leg == "A" else sym_b
                long_bars = bars_a if leg == "A" else bars_b
                price_a = float(bars_a[-1].close)
                price_b = float(bars_b[-1].close)
                entry = price_a if leg == "A" else price_b

                watr = weekly_atr(to_weekly(long_bars), cfg.atr_period)
                if watr is None or watr <= 0 or entry <= 0:
                    t.skip(
                        long_sym, "atr",
                        f"{pair_name} no usable weekly ATR for {long_sym}",
                    )
                    continue

                target = implied_zero_target(
                    leg=leg, price_a=price_a, price_b=price_b, mean=mean
                )
                stop = entry - cfg.atr_stop_mult * watr
                if (
                    target is None
                    or target <= entry
                    or stop <= 0
                    or stop >= entry
                ):
                    t.skip(
                        long_sym, "degenerate",
                        f"{pair_name} degenerate bracket",
                    )
                    continue

                self.last_emit_at = ctx.now
                self.n_emitted += 1
                t.emit(
                    long_sym,
                    f"{long_sym} BUY — {pair_name} laggard, z={z:+.2f}, "
                    f"target at implied z=0 {target:.2f}",
                )
                yield TradeProposal(
                    strategy_id=self.id,
                    tenant_id=ctx.tenant_id,
                    symbol=long_sym,
                    side="BUY",
                    size_hint=SizeHint.by_equity_pct(
                        cfg.base_risk_per_trade_pct
                    ),
                    bracket=BracketSpec(
                        entry_price=entry,
                        stop_price=round(stop, 4),
                        target_price=round(target, 4),
                        max_hold_seconds=cfg.hold_days * 86400,
                        stop_limit_offset_bps=50.0,
                    ),
                    rationale=(
                        f"sectorpair BUY {long_sym} pair={pair_name} "
                        f"z={z:+.3f} mean_logratio={mean:.5f} "
                        f"entry={entry:.2f} stop={stop:.2f} "
                        f"target={target:.2f} weekly_atr={watr:.2f}"
                    ),
                    confidence=0.55,
                    proposed_at=ctx.now,
                    extra={
                        "pair": pair_name,
                        "long_leg": leg,
                        "z": z,
                        "mean_log_ratio": mean,
                        "weekly_atr": watr,
                        "aligned_weeks": len(closes_a),
                        "entry_day": today.isoformat(),
                    },
                )
        finally:
            self.end_tick_thoughts(t)

    def health(self) -> dict[str, object]:
        return {
            "id": self.id,
            "last_emit_at": (
                self.last_emit_at.isoformat() if self.last_emit_at else None
            ),
            "n_emitted": self.n_emitted,
            "n_open": self.n_open,
            "errors_24h": self.errors_24h,
            "tracked_symbols": len(self.universe),
        }
