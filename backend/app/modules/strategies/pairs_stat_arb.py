"""PairsStatArbStrategy — Russell 2000 cointegration + Kalman hedge.

Per pivot plan §P.1.1 + §P.13.6 / §P.E. Process:

  1. Weekly scan: for each within-sector pair (i, j) in the configured
     universe, run an Engle-Granger cointegration test on log-prices.
     Keep the top N pairs by p-value with `p < 0.05`.
  2. Per-tick: read latest closes for each tracked pair. Run the
     pair's Kalman filter to update β + spread + z-score.
  3. Entry: open the trade when |z| > entry_z (default 2.0).
       z > +2 → SHORT y, LONG x (β-hedged).
       z < -2 → LONG y, SHORT x.
  4. Exit: close when z crosses zero, OR after `hold_timeout_days`
     CALENDAR days (default 10; measured wall-clock — the platform
     bracket max-hold is wall-clock too, so a weekend counts).

Risk + kill switch (per pivot plan §P.13.6):
  - Disable in `RISK_OFF` regime — relationships break.
  - 3 consecutive losing pair trades → auto-disable the strategy.

Capability: `requires=["alpaca"]`. The strategy does not need anthropic
or finnhub. Universe loads from fixture / data dir at warmup.

The strategy is INTENTIONALLY simple compared to institutional pairs
trading — no rolling cointegration re-fit per tick (Krauss 2017's
finding: weekly re-fit captures most of the edge; per-tick re-fit
overfits to noise). The Kalman filter handles the WITHIN-pair drift;
the weekly scan handles BETWEEN-pair regime shifts.
"""
from __future__ import annotations

import contextlib
import math
import statistics
from collections import deque
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import structlog

from app.modules.signals.factors.cointegration import (
    CointResult,
    engle_granger_test,
    is_cointegrated,
)
from app.modules.signals.factors.kalman_hedge import KalmanHedge
from app.modules.strategies.base import (
    BracketSpec,
    PlatformCtx,
    SizeHint,
    StrategyBase,
    TradeProposal,
)
from app.modules.universe_optimizer.russell_2000 import (
    Russell2000Universe,
    UniverseEntry,
    candidate_pairs,
)

log = structlog.get_logger("strategy.pairs_stat_arb")


def estimate_half_life_bars(spread: list[float]) -> float:
    """P.70.C — the OU / AR(1) mean-reversion half-life of a spread series,
    in bars. The half-life is the natural time-scale of a pair's reversion —
    an OBSERVED property of the spread, not a tuned constant. Estimated by an
    OLS AR(1) fit on the de-meaned spread (``s_t = φ·s_{t-1} + ε``) →
    ``half_life = -ln(2) / ln(φ)``. Returns 0.0 when the fit is degenerate or
    the spread is not mean-reverting (``φ`` outside ``(0, 1)``)."""
    n = len(spread)
    if n < 10:
        return 0.0
    mean = sum(spread) / n
    dem = [s - mean for s in spread]
    lag = dem[:-1]
    cur = dem[1:]
    denom = sum(v * v for v in lag)
    if denom <= 0.0:
        return 0.0
    phi = sum(a * b for a, b in zip(lag, cur, strict=False)) / denom
    if phi <= 0.0 or phi >= 1.0:
        return 0.0  # not mean-reverting (or a unit root) → no usable half-life
    return -math.log(2.0) / math.log(phi)


# ─────────────────────────── config ───────────────────────────


@dataclass(slots=True)
class PairsStatArbConfig:
    """P.28.A.2: unfrozen so refresh_params(ctx) can hot-reload Tier-2
    overrides. Two registry-aligned aliases added: `zscore_entry` mirrors
    `entry_z`; `max_hold_days` mirrors `hold_timeout_days`. The strategy
    reads the alias forms, so Tier-2 writes via the registry name flow
    through.
    """

    sleeve_pct: float = 0.10
    risk_per_trade_pct: float = 0.005
    # Cointegration scan
    universe_min_adv: float = 2_000_000.0
    universe_max_adv: float | None = 10_000_000.0  # exclude top-100-by-ADV
    sector_match: bool = True
    pvalue_threshold: float = 0.05
    max_pairs_kept: int = 15
    scan_lookback_bars: int = 250    # ~1 trading year of daily bars
    # Trading
    entry_z: float = 2.0
    exit_z: float = 0.0              # close when spread crosses zero
    hold_timeout_days: int = 10
    # P.28.A.2 — registry-aligned aliases. These take precedence over
    # the legacy `entry_z` / `hold_timeout_days` fields when set
    # (default = same value, so existing behavior unchanged).
    zscore_entry: float = 2.0
    max_hold_days: int = 10
    # Risk gates
    regime_blacklist: tuple[str, ...] = ("RISK_OFF",)
    # P.60.D — 3 → 5. PAIRS is the highest-WR proven edge (68%); even a 68%
    # strategy hits 3-loser streaks by chance (~3% of the time), so an
    # auto-disable at 3 was too trigger-happy and silenced a working book.
    # 5 consecutive losers is a much stronger "regime broke" signal.
    consecutive_loser_kill: int = 5
    # ── P.70.C — structural-break eviction + half-life-aware hold ──
    # A tracked pair whose spread variance inflates sharply vs its scan-time
    # baseline (the cointegration relationship has de-coupled) or whose |z| is
    # pathologically large is flagged BROKEN and takes no NEW entries until the
    # next weekly scan rebuilds the tracked set. These are NOT entry-tuning
    # knobs — they evict structurally-broken pairs (Krauss 2017's between-pair
    # regime-shift problem) rather than change when a sound pair enters.
    structural_break_var_mult: float = 4.0   # spread_var > 4× baseline → BROKEN
    structural_break_z: float = 6.0          # |z| > 6σ → clearly de-cointegrated
    # P.97 A1 — the live z-score's rolling window, in BARS. This is the
    # replay's own `z_window = 60` (scripts/backtest.py pairs path)
    # brought to the live path so both compute the same statistic FORM:
    # pstdev of the last 60 PRE-update spreads, hedge frozen while a
    # position is open. Stated honestly: the window is 60 of whatever
    # bars each path trades on — the live path's 5-minute bars vs the
    # replay fixture's daily closes — so the TIMESCALE differs; parity
    # is in the statistic's construction, not the sampling period (the
    # pairs replay is pipeline-fixture evidence only, per P.77.B2). It
    # is a property of the fixed statistic, not an entry-tuning knob —
    # the entry threshold (`zscore_entry`) is untouched.
    z_window_bars: int = 60
    # The OU half-life is the pair's natural reversion time-scale (an OBSERVED
    # property). At entry the bracket's max-hold is tightened to ~2× half-life
    # but never beyond the existing `hold_timeout_days` cap (risk-reducing only)
    # and never below `min_hold_days`. A fast pair exits sooner if it hasn't
    # reverted; a slow pair keeps the existing cap.
    half_life_exit_mult: float = 2.0
    min_hold_days: int = 2


# ─────────────────────────── tracked pair ───────────────────────────


@dataclass(slots=True)
class TrackedPair:
    """In-memory state for a cointegrated pair under management."""
    y_symbol: str            # dependent (the leg we trade in primary direction)
    x_symbol: str            # independent (the hedge leg)
    p_value: float
    hedge_ratio_seed: float  # OLS β at scan time; Kalman seed
    kf: KalmanHedge
    last_z: float = 0.0
    open_position: bool = False
    open_z_at_entry: float = 0.0
    open_direction: str = "FLAT"   # "LONG_Y" / "SHORT_Y" / "FLAT"
    opened_at: datetime | None = None
    # P.70.C — scan-time baseline spread variance (for the structural-break
    # detector), the estimated OU half-life in days (for the entry hold), and
    # the BROKEN flag (a de-cointegrated pair takes no new entries).
    scan_spread_var: float = 0.0
    half_life_days: float = 0.0
    broken: bool = False
    # ── P.97 A1 — the live z fix ──
    # Rolling window of PRE-update spreads (the replay's statistic); the
    # Kalman's lifetime-Welford variance was the wrong denominator (it
    # measures the POST-update residual, which the 5-second tick cadence
    # drove to ~0 — z was structurally pinned at -0.00 and entries were
    # unreachable). `last_bar_key` gates the filter to genuine NEW bars.
    spread_win: deque = field(default_factory=lambda: deque(maxlen=60))
    # P.97 post-ship audit — the FROZEN-frame z the exit decision uses
    # (the thought trace used to print the rolling-frame `last_z` here).
    last_zx: float = 0.0
    last_bar_key: tuple | None = None
    last_win_mean: float = 0.0
    last_win_sd: float = 0.0
    # The FROZEN entry frame (replay parity): mean/sigma captured at entry;
    # the in-position revert/exit is scored against these, never against a
    # frame that keeps drifting under the position.
    entry_mean: float = 0.0
    entry_sigma: float = 0.0


# ─────────────────────────── strategy ───────────────────────────


class PairsStatArbStrategy(StrategyBase):
    id = "PAIRS_STAT_ARB"
    sleeve_pct = 0.10
    timeframe = "MULTI_DAY"
    requires = ["alpaca"]
    # P.91 — the pair's y-leg is a SHORT (half of a hedged spread). LIVE is
    # long-only by operator decision, so the registry keeps this strategy
    # DISABLED in LIVE while `allow_shorts` is False: a per-proposal SELL
    # veto alone would turn the spread into an unhedged naked long.
    requires_shorting: bool = True
    requires_hitl: bool = False
    hitl_window_seconds: int = 900

    def __init__(
        self,
        *,
        config: PairsStatArbConfig | None = None,
        universe: Russell2000Universe | None = None,
    ) -> None:
        super().__init__()
        self.config = config or PairsStatArbConfig()
        self.sleeve_pct = self.config.sleeve_pct
        self.universe = universe or Russell2000Universe.load()

        self._tracked: dict[tuple[str, str], TrackedPair] = {}
        self._consecutive_losers: int = 0
        self._auto_disabled: bool = False
        self._last_scan_at: datetime | None = None

    # ─────────────────────── scan ───────────────────────

    def scan(
        self,
        *,
        closes_by_symbol: dict[str, list[float]],
        as_of: datetime | None = None,
    ) -> list[TrackedPair]:
        """Re-scan the universe for cointegrated pairs.

        `closes_by_symbol` must contain at least `scan_lookback_bars`
        observations for each symbol. Returns the list of TrackedPair
        objects kept.
        """
        cfg = self.config
        entries = self.universe.select(
            min_adv=cfg.universe_min_adv,
            max_adv=cfg.universe_max_adv,
        )
        # Restrict to symbols we actually have data for.
        entries = [e for e in entries if e.symbol in closes_by_symbol]
        pairs = candidate_pairs(entries, sector_match=cfg.sector_match)

        scored: list[tuple[CointResult, float, UniverseEntry, UniverseEntry]] = []
        for a, b in pairs:
            ya = closes_by_symbol[a.symbol]
            xb = closes_by_symbol[b.symbol]
            if len(ya) < cfg.scan_lookback_bars or len(xb) < cfg.scan_lookback_bars:
                continue
            ya = ya[-cfg.scan_lookback_bars :]
            xb = xb[-cfg.scan_lookback_bars :]
            res = engle_granger_test(ya, xb)
            if is_cointegrated(res, threshold=cfg.pvalue_threshold):
                # P.70.C — estimate the pair's mean-reversion half-life from the
                # in-sample EG residual spread, so selection + the hold horizon
                # can prefer faster-reverting (more tradeable) pairs.
                spread_series = [
                    yi - res.hedge_ratio * xi
                    for xi, yi in zip(xb, ya, strict=False)
                ]
                hl = estimate_half_life_bars(spread_series)
                scored.append((res, hl, a, b))

        # P.70.C — rank by cointegration strength AND reversion speed, not
        # p-value alone: a pair whose half-life is a large fraction of the
        # lookback window barely reverts inside a tradeable horizon, so it's
        # penalized. half_life=0 (no usable estimate) is treated as the slowest.
        def _rank_key(item: tuple[CointResult, float, Any, Any]) -> float:
            res, hl, _a, _b = item
            hl_frac = min(1.0, hl / cfg.scan_lookback_bars) if hl > 0 else 1.0
            return res.p_value * (1.0 + hl_frac)

        scored.sort(key=_rank_key)
        kept = scored[: cfg.max_pairs_kept]

        new_tracked: dict[tuple[str, str], TrackedPair] = {}
        for res, hl, a, b in kept:
            y_hist = closes_by_symbol[a.symbol][-cfg.scan_lookback_bars :]
            x_hist = closes_by_symbol[b.symbol][-cfg.scan_lookback_bars :]
            kf = KalmanHedge.bootstrap_from_ols(y_hist, x_hist)
            tp = TrackedPair(
                y_symbol=a.symbol,
                x_symbol=b.symbol,
                p_value=res.p_value,
                hedge_ratio_seed=res.hedge_ratio,
                kf=kf,
                # The bootstrap's spread_var IS the in-sample residual variance
                # — the baseline the structural-break detector compares against.
                scan_spread_var=kf.spread_var,
                half_life_days=hl,
                # P.97 A1 — the rolling z window is sized by config so the
                # `len >= window` full-window check can actually be met.
                spread_win=deque(
                    maxlen=int(getattr(cfg, "z_window_bars", 60) or 60)
                ),
            )
            new_tracked[(a.symbol, b.symbol)] = tp

        # P.97 review [1] — CARRY pairs with an OPEN position across the
        # re-scan. The weekly loop now fires while positions can be
        # live; replacing their TrackedPair would zero the frozen entry
        # frame + open_position and let a duplicate entry stack on a
        # pair whose real position is still on the book. The carried
        # object (its Kalman, frozen frame, and bookkeeping) survives
        # verbatim; it rejoins the normal scan universe once closed.
        for key, tp in self._tracked.items():
            if tp.open_position:
                new_tracked[key] = tp

        self._tracked = new_tracked
        self._last_scan_at = as_of or datetime.now(UTC)
        log.info(
            "pairs_stat_arb.scan_complete",
            kept=len(new_tracked),
            considered=len(pairs),
        )
        return list(new_tracked.values())

    # ─────────────────────── lifecycle ───────────────────────

    async def refresh_params(self, ctx: PlatformCtx) -> None:
        """P.28.A1.5 + A.2 — hot-reload Tier-2 overrides into config.

        Operator can tune `zscore_entry` / `max_hold_days` (registry
        names); strategy reads via getattr-with-fallback so legacy
        `entry_z` / `hold_timeout_days` continue to work.
        """
        await self._apply_tuned_overrides_if_changed(ctx, config=self.config)

    async def warmup(self, ctx: PlatformCtx) -> None:
        if not self.universe.entries:
            log.warning("pairs_stat_arb.warmup_no_universe")

    # ─────────────────────── emit ───────────────────────

    async def emit_proposals(
        self, ctx: PlatformCtx
    ) -> AsyncIterator[TradeProposal]:
        cfg = self.config
        # P.51 — thought trace: t MUST stay a local (the P.51 discipline;
        # since P.97 A4 each engine ticks its OWN instance, but the
        # local-var rule stands — a stored TickThoughts would still leak
        # across overlapping ticks); the finally records the summary.
        t = self.begin_tick_thoughts()
        try:
            if self._auto_disabled:
                t.block(
                    f"auto-disabled after {self._consecutive_losers} "
                    "consecutive losing trades"
                )
                return
            if ctx.regime in cfg.regime_blacklist:
                t.block(
                    f"regime {ctx.regime} blacklisted "
                    f"({', '.join(cfg.regime_blacklist)})"
                )
                return
            if not self._tracked:
                t.block("no cointegrated pairs tracked — scan pending")
                return

            md = ctx.market_data
            if md is None:
                t.block("market data unavailable")
                return

            best_abs_z: float | None = None
            for tp in self._tracked.values():
                pair = f"{tp.y_symbol}/{tp.x_symbol}"
                t.scanned(1)
                try:
                    y_close, y_ts = self._latest_close_ts(md, tp.y_symbol)
                    x_close, x_ts = self._latest_close_ts(md, tp.x_symbol)
                except Exception as e:
                    log.debug(
                        "pairs_stat_arb.bar_err",
                        pair=(tp.y_symbol, tp.x_symbol),
                        err=str(e),
                    )
                    t.skip_quiet(pair, "no_data")
                    continue
                if y_close is None or x_close is None:
                    t.skip_quiet(pair, "no_data")
                    continue

                # P.97 A1 — the live z fix, mirroring the replay's fixed
                # statistic (scripts/backtest.py pairs path) exactly:
                #
                #   1. The Kalman steps only on a genuine NEW bar. The 5s
                #      tick used to feed the SAME 5-minute bar ~60× (×2
                #      engines), so the filter fitted the last bar exactly
                #      and the innovation — the z numerator — collapsed to
                #      ~0. Entries were structurally unreachable ("best z
                #      -0.00" all session; nothing entered since Jul 6).
                #   2. z = (pre-update spread − window mean) / window pstdev
                #      over the last `z_window_bars` pre-update spreads —
                #      NOT the Kalman's lifetime-Welford variance, which
                #      measures the POST-update residual (the wrong
                #      denominator P.70 fixed in the replay only).
                #   3. The hedge is FROZEN while a position is open: a real
                #      pairs trade puts the β-hedge on at entry and holds
                #      it; re-fitting β under the position lets the filter
                #      absorb the very divergence the trade is exposed to.
                # P.97 review [2] — a pair-bar exists only when BOTH legs
                # carry the SAME 5-min bucket timestamp (the replay joins
                # legs on aligned closes). Keying on the raw tuple let a
                # staggered arrival (y's 10:00 bar landing one tick before
                # x's) append a MIXED-timestamp spread and step the Kalman
                # on it, then append again when the other leg caught up —
                # and a stalled leg produced phantom pair-bars forever.
                # P.97 post-ship audit — the BOOK is the source of truth for
                # re-arming: the strategy's own `open_position` flag flips on
                # its frozen-frame revert / hold-timeout while the BRACKET
                # position is routinely still open, which used to unfreeze the
                # hedge under a live position and let `_check_entry` re-arm
                # (the validation book could even stack the y leg).
                _open_syms = getattr(ctx, "open_positions", None) or {}
                _book_ok = bool(getattr(ctx, "book_read_ok", True))
                if not _book_ok:
                    # P.97 post-ship follow-up review — a FAILED book read is
                    # not an empty book. Stand aside for the whole tick: no
                    # Kalman step, no re-arm, no exit scoring. `last_bar_key`
                    # is left untouched so this bar is scored on the next tick
                    # once the read recovers. (The primary orchestrator still
                    # calls emit on a failed-read tick; only the PROPOSAL was
                    # being dropped downstream — after the strategy had
                    # already stepped the hedge and re-armed a fake frame.)
                    t.skip_quiet(pair, "book_read_failed")
                    continue
                book_holds = tp.y_symbol in _open_syms
                new_bar = (
                    y_ts is not None
                    and x_ts is not None
                    and y_ts == x_ts
                    and (y_ts, x_ts) != tp.last_bar_key
                )
                if new_bar:
                    tp.last_bar_key = (y_ts, x_ts)
                    if not tp.spread_win:
                        self._seed_spread_window(tp, md)
                    spread_pre = tp.kf.spread(y_close, x_close)
                    win = int(getattr(cfg, "z_window_bars", 60) or 60)
                    # A deque capped below the config window could never
                    # satisfy the full-window check — clamp to whichever
                    # is smaller so z always becomes computable.
                    if tp.spread_win.maxlen:
                        win = min(win, tp.spread_win.maxlen)
                    if len(tp.spread_win) >= win:
                        # P.97 review [4] — the statistic spans exactly the
                        # configured window, never the deque's whole
                        # contents (a hot-tuned smaller window would
                        # otherwise silently widen back to maxlen).
                        vals = list(tp.spread_win)[-win:]
                        w_mean = statistics.fmean(vals)
                        w_sd = statistics.pstdev(vals)
                        tp.last_win_mean, tp.last_win_sd = w_mean, w_sd
                        tp.last_z = (
                            (spread_pre - w_mean) / w_sd if w_sd > 0 else 0.0
                        )
                    else:
                        tp.last_win_mean = tp.last_win_sd = 0.0
                        tp.last_z = 0.0
                    tp.spread_win.append(spread_pre)
                    if not (tp.open_position or book_holds):
                        tp.kf.update(y_close, x_close)

                # P.70.C — structural-break eviction. A pair whose spread
                # variance has inflated sharply vs its scan-time baseline (the
                # cointegration relationship has de-coupled) or whose |z| is
                # pathologically large is flagged BROKEN and takes no NEW
                # entries until the next weekly scan rebuilds _tracked. An OPEN
                # position on a broken pair falls through to the exit
                # bookkeeping below and is left to its bracket stop (the
                # strategy doesn't emit close orders).
                if not tp.broken:
                    var_inflated = (
                        tp.scan_spread_var > 0.0
                        and tp.kf.spread_var
                        > cfg.structural_break_var_mult * tp.scan_spread_var
                    )
                    if var_inflated or abs(tp.last_z) > cfg.structural_break_z:
                        tp.broken = True
                        log.warning(
                            "pairs_stat_arb.pair_broken",
                            pair=pair,
                            z=round(tp.last_z, 3),
                            spread_var=tp.kf.spread_var,
                            scan_spread_var=tp.scan_spread_var,
                        )
                if tp.broken and not tp.open_position:
                    t.skip_quiet(pair, "structural_break")
                    continue

                # P.97 review [3] — reconcile the phantom-open state.
                # `open_position` is set when a proposal is EMITTED; a
                # downstream veto / never-filled order / bracket stop-out
                # would otherwise leave it True indefinitely under the
                # frozen frame (no entries, no Kalman updates). If the
                # real book holds neither leg well after the emit, the
                # position is gone (or never existed): unfreeze. The
                # 10-minute grace covers the emit→fill window.
                if tp.open_position:
                    open_syms = getattr(ctx, "open_positions", None) or {}
                    try:
                        age_s = (
                            (ctx.now - tp.opened_at).total_seconds()
                            if tp.opened_at is not None
                            else 0.0
                        )
                    except Exception:
                        age_s = 0.0
                    if (
                        _book_ok
                        and age_s > 600
                        and tp.y_symbol not in open_syms
                        and tp.x_symbol not in open_syms
                    ):
                        log.info(
                            "pairs_stat_arb.phantom_open_cleared",
                            pair=pair,
                            age_s=int(age_s),
                        )
                        tp.open_position = False
                        t.note(
                            f"{pair} book shows no position — cleared "
                            "stale open flag (bracket closed it or the "
                            "entry never filled)",
                            symbol=tp.y_symbol,
                        )

                # Exit checks first.
                if tp.open_position:
                    exit_proposal = self._check_exit(
                        tp, ctx, y_close, x_close, aligned=new_bar
                    )
                    if exit_proposal is not None:
                        t.emit(
                            tp.y_symbol,
                            f"{pair} EXIT leg — z_entry-frame={tp.last_zx:+.2f} "
                            f"(entered at z={tp.open_z_at_entry:+.2f})",
                        )
                        yield exit_proposal
                    elif tp.open_position:
                        t.note(
                            f"holding {pair} ({tp.open_direction}) — "
                            f"z_entry-frame={tp.last_zx:+.2f} (rolling "
                            f"z={tp.last_z:+.2f}), waiting for revert",
                            symbol=tp.y_symbol,
                        )
                    else:
                        t.note(
                            f"{pair} marked closed — z_entry-frame="
                            f"{tp.last_zx:+.2f} (reverted or hold-timeout); "
                            "bracket handles the exit",
                            symbol=tp.y_symbol,
                        )
                    continue

                # Entry checks.
                if book_holds:
                    # P.97 post-ship audit — never re-arm while the book still
                    # holds the y leg (the bracket owns that exit).
                    t.skip_quiet(pair, "book_holds_y_leg")
                    continue
                entry_proposal = self._check_entry(tp, ctx, y_close, x_close)
                if entry_proposal is not None:
                    self.last_emit_at = ctx.now
                    self.n_emitted += 1
                    t.emit(
                        tp.y_symbol,
                        f"{pair} ENTER {tp.open_direction} — "
                        f"z={tp.open_z_at_entry:+.2f}, "
                        f"{entry_proposal.side} {tp.y_symbol}",
                    )
                    yield entry_proposal
                else:
                    # _check_entry exposes everything needed for the
                    # skip at the call site: tp.last_z is set above and
                    # the threshold is config-derived.
                    z = tp.last_z
                    z_threshold = getattr(cfg, "zscore_entry", cfg.entry_z)
                    if abs(z) < z_threshold:
                        t.skip(
                            pair,
                            "zscore",
                            f"{pair} z={z:+.2f} inside "
                            f"±{z_threshold:.1f} entry band",
                        )
                        if best_abs_z is None or abs(z) > best_abs_z:
                            best_abs_z = abs(z)
                            t.best(
                                "z",
                                f"{z:+.2f} (need ±{z_threshold:.1f})",
                            )
                    else:
                        # |z| cleared the band but _check_entry still
                        # returned None — degenerate spread stdev.
                        t.skip(
                            pair,
                            "spread_stdev",
                            f"{pair} z={z:+.2f} beyond ±{z_threshold:.1f} "
                            "but spread stdev unusable — no proposal",
                        )
        finally:
            self.end_tick_thoughts(t)

    # ─────────────────────── trade callbacks ───────────────────────

    async def on_close(self, trade: Any, ctx: PlatformCtx) -> None:
        """Track consecutive losers for auto-disable."""
        await super().on_close(trade, ctx)
        try:
            pnl = float(getattr(trade, "pnl", 0.0) or 0.0)
        except Exception:
            return
        if pnl < 0:
            self._consecutive_losers += 1
        else:
            self._consecutive_losers = 0

        if (
            self._consecutive_losers >= self.config.consecutive_loser_kill
            and not self._auto_disabled
        ):
            self._auto_disabled = True
            log.warning(
                "pairs_stat_arb.auto_disabled",
                consecutive_losers=self._consecutive_losers,
            )
            if ctx.audit_logger is not None:
                with contextlib.suppress(Exception):
                    await ctx.audit_logger.record(
                        action="STRATEGY_AUTO_DISABLED",
                        user="system",
                        payload={
                            "strategy_id": self.id,
                            "reason": (
                                f"{self._consecutive_losers}_consecutive_losers"
                            ),
                        },
                    )

    # ─────────────────────── helpers ───────────────────────

    def _check_entry(
        self,
        tp: TrackedPair,
        ctx: PlatformCtx,
        y_close: float,
        x_close: float,
    ) -> TradeProposal | None:
        cfg = self.config
        z = tp.last_z
        # P.28.A.2 — prefer registry-aligned `zscore_entry`; fall back
        # to legacy `entry_z` for back-compat.
        z_threshold = getattr(cfg, "zscore_entry", cfg.entry_z)
        if abs(z) < z_threshold:
            return None
        # P.97 A1 — replay parity: no entry on a degenerate window stdev
        # (the replay's `w_sd > 0` guard).
        if tp.last_win_sd <= 0:
            return None

        if z > 0:
            # spread is high → y is rich relative to x → SHORT y, LONG x
            primary_side = "SELL"
            tp.open_direction = "SHORT_Y"
        else:
            primary_side = "BUY"
            tp.open_direction = "LONG_Y"

        tp.open_position = True
        tp.open_z_at_entry = z
        # Follow-up review — the frozen-frame z equals the rolling z at entry
        # by construction; without this the "holding … z_entry-frame" trace
        # printed the PREVIOUS trade's exit z until the next aligned bar.
        tp.last_zx = z
        tp.opened_at = ctx.now
        # P.97 A1 — capture the FROZEN entry frame (replay parity). The
        # in-position revert exit is scored against these, and the hedge
        # itself is frozen while the position is open.
        tp.entry_mean = tp.last_win_mean
        tp.entry_sigma = tp.last_win_sd

        # Use simple bracket sized via the existing risk path. Bracket
        # levels are derived from the spread's stdev so the per-trade-risk
        # budget binds via the legacy sizer. We only emit the y-leg here;
        # the x-leg hedge is part of the strategy's bookkeeping (executed
        # as a paired order in P.E.5+ when broker supports MLEG equities;
        # for now the strategy is documented as "y-leg only" to keep the
        # platform's existing bracket pipeline working).
        # P.97 A1 — bracket geometry uses the SAME stdev the z uses (the
        # rolling window of pre-update 5-min spreads). The Kalman's
        # lifetime-Welford stdev was both the wrong residual (post-update)
        # and the wrong scale (bootstrapped on daily bars, then decayed by
        # thousands of near-zero 5-second updates).
        spread_stdev = tp.last_win_sd
        # Convert spread stdev → entry/stop on y. Stop-side accepts ~3σ
        # of further drift before exiting; target = z=0 (mean reversion).
        if spread_stdev <= 0:
            return None
        atr_proxy = max(0.001, spread_stdev / max(y_close, 0.01))
        if primary_side == "BUY":
            stop_price = y_close * (1.0 - 3.0 * atr_proxy)
            target_price = y_close * (1.0 + abs(z) * atr_proxy)
        else:
            stop_price = y_close * (1.0 + 3.0 * atr_proxy)
            target_price = y_close * (1.0 - abs(z) * atr_proxy)

        # P.70.C — half-life-aware hold horizon. The bracket's max-hold is
        # tightened toward ~2× the pair's OBSERVED OU half-life, but never
        # beyond the existing `max_hold_days` cap (risk-reducing only) and never
        # below `min_hold_days`. A fast-reverting pair exits sooner if it hasn't
        # reverted (the cointegration is then suspect); a slow pair keeps the
        # existing cap. Falls back to the cap when the half-life is unknown.
        cap_days = int(getattr(cfg, "max_hold_days", cfg.hold_timeout_days))
        if tp.half_life_days > 0:
            hl_hold = round(cfg.half_life_exit_mult * tp.half_life_days)
            hold_days = max(cfg.min_hold_days, min(cap_days, int(hl_hold)))
        else:
            hold_days = cap_days

        rationale = (
            f"pairs stat-arb {tp.y_symbol}/{tp.x_symbol} "
            f"z={z:.2f} β={tp.kf.beta:.3f} "
            f"p={tp.p_value:.4f} half-life≈{tp.half_life_days:.1f}d; "
            f"expect mean-reversion to z=0"
        )
        return TradeProposal(
            strategy_id=self.id,
            tenant_id=ctx.tenant_id,
            symbol=tp.y_symbol,
            side=primary_side,
            size_hint=SizeHint.by_equity_pct(self.config.risk_per_trade_pct),
            bracket=BracketSpec(
                entry_price=y_close,
                stop_price=round(stop_price, 4),
                target_price=round(target_price, 4),
                max_hold_seconds=hold_days * 24 * 3600,
            ),
            rationale=rationale,
            confidence=min(1.0, abs(z) / 4.0),
            proposed_at=ctx.now,
            extra={
                "pair_y": tp.y_symbol,
                "pair_x": tp.x_symbol,
                "z_at_entry": z,
                "hedge_ratio": tp.kf.beta,
                "spread_stdev": spread_stdev,
                "p_value": tp.p_value,
                "is_pair_leg": True,
            },
        )

    def _check_exit(
        self,
        tp: TrackedPair,
        ctx: PlatformCtx,
        y_close: float,
        x_close: float,
        aligned: bool = True,
    ) -> TradeProposal | None:
        """If z crosses zero or hold-timeout exceeded, mark the
        position closed in our state. We don't emit a separate close
        proposal — the bracket on the entry order handles target/stop
        exits via the executor. This method is reserved for future
        explicit close-leg orders when the platform learns multi-leg
        equity submissions."""
        cfg = self.config
        # P.28.A.2 — prefer registry-aligned `max_hold_days`.
        hold_days = getattr(cfg, "max_hold_days", cfg.hold_timeout_days)
        if tp.opened_at is not None:
            elapsed_days = (ctx.now - tp.opened_at).days
            if elapsed_days >= hold_days:
                tp.open_position = False
                tp.open_direction = "FLAT"
        # P.97 A1 — mean reversion scored in the FROZEN entry frame
        # (replay parity: `z_x = (spread_pre − mean_entry) / sigma_entry`).
        # The old check compared `last_z`, whose frame kept drifting under
        # the position — with the pre-fix pinned-at-zero z it also marked
        # any position closed on the very next tick.
        if not aligned:
            # P.97 post-ship audit — score the revert ONLY on an aligned
            # pair-bar (replay parity); a mixed-timestamp spread during the
            # staggered-arrival window could spuriously mark the position
            # closed. The hold-timeout branch above stays per-tick.
            return None
        if tp.entry_sigma > 0:
            spread_pre = tp.kf.spread(y_close, x_close)  # β frozen in-position
            z_x = (spread_pre - tp.entry_mean) / tp.entry_sigma
        else:
            z_x = tp.last_z
        tp.last_zx = z_x
        if (tp.open_z_at_entry > 0 and z_x <= cfg.exit_z) or (
            tp.open_z_at_entry < 0 and z_x >= -cfg.exit_z
        ):
            tp.open_position = False
            tp.open_direction = "FLAT"
        return None

    @staticmethod
    def _latest_close(md: Any, symbol: str) -> float | None:
        try:
            bar = md.last_bar(symbol)
        except Exception:
            return None
        if bar is None:
            return None
        v = getattr(bar, "close", None)
        try:
            return float(v) if v is not None else None
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _latest_close_ts(md: Any, symbol: str) -> tuple[float | None, Any]:
        """P.97 A1 — latest completed bar's (close, ts). The ts is what
        gates the Kalman to genuine NEW bars (the 5s tick re-serves the
        same 5-min bar ~60×)."""
        try:
            bar = md.last_bar(symbol)
        except Exception:
            return None, None
        if bar is None:
            return None, None
        v = getattr(bar, "close", None)
        try:
            close = float(v) if v is not None else None
        except (TypeError, ValueError):
            close = None
        return close, getattr(bar, "ts", None)

    def _seed_spread_window(self, tp: TrackedPair, md: Any) -> None:
        """P.97 A1 — warm the rolling z window from the intraday ring so a
        restart doesn't cost ~5 hours of new bars before z is computable.

        Spreads are computed under the CURRENT (β, α) for the whole seed —
        a single frozen frame, which is exactly the statistic the window z
        wants. Best-effort: any failure leaves the window empty and it
        fills naturally bar by bar."""
        try:
            win = tp.spread_win.maxlen or 60
            y_bars = list(md.recent_bars(tp.y_symbol, win + 1) or [])
            x_bars = list(md.recent_bars(tp.x_symbol, win + 1) or [])
            if not y_bars or not x_bars:
                return
            x_by_ts = {
                getattr(b, "ts", None): float(getattr(b, "close", 0) or 0)
                for b in x_bars
            }
            # Oldest → newest, excluding the newest y bar (the live tick
            # processes it as `spread_pre` right after seeding).
            for b in y_bars[:-1]:
                ts = getattr(b, "ts", None)
                xc = x_by_ts.get(ts)
                if ts is None or xc is None or xc <= 0:
                    continue
                yc = float(getattr(b, "close", 0) or 0)
                if yc <= 0:
                    continue
                tp.spread_win.append(tp.kf.spread(yc, xc))
        except Exception as e:  # noqa: BLE001 — seeding is a convenience
            log.debug(
                "pairs_stat_arb.window_seed_err",
                pair=(tp.y_symbol, tp.x_symbol),
                err=str(e),
            )

    def health(self) -> dict[str, Any]:
        return {
            **super().health(),
            "tracked_pairs": len(self._tracked),
            "open_positions": sum(
                1 for tp in self._tracked.values() if tp.open_position
            ),
            "consecutive_losers": self._consecutive_losers,
            "auto_disabled": self._auto_disabled,
            "last_scan_at": (
                self._last_scan_at.isoformat() if self._last_scan_at else None
            ),
        }
