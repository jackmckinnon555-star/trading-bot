"""QUALITY_LARGECAP_TILT_BT — R-002 of the P.84 weekly research cadence.
P.95 research round. **BACKTEST-ONLY.**

Pre-registered in `docs/RESEARCH_LOG.md` on 2026-07-21, BEFORE any run.
The constants below ARE that registration; they were never adjusted after
seeing a result. Verbatim spec:

    Economic rationale: gross-profitability quality premium
      (Novy-Marx 2013).
    Universe: the existing 18-name mega-cap daily-cache universe
      (no new data source).
    Entry: first trading day of each month, rank by trailing 12-month
      price stability proxy (lowest downside-deviation tercile of the
      universe — the implementable stand-in for balance-sheet quality
      with price data only, stated honestly as such); BUY the top 3 not
      already held.
    Exit: position replacement at the next monthly rebalance;
      catastrophe stop entry - 3 x daily ATR(14).
    Expected turnover: ~1-3 replacements/month.
    Harness: daily replay, 10-year window.

HONESTY NOTE CARRIED FROM THE SPEC: this is NOT the Novy-Marx factor.
Gross profitability needs fundamentals this stack does not have keyless.
The registered stand-in is a PRICE-ONLY stability proxy and the spec says
so; the verdict below measures the proxy, not the published premium.

SPEC READINGS CHOSEN (recorded in the log; each is the conservative
reading — fewer trades, never the flattering one):

  R1. "trailing 12-month price stability proxy ... downside deviation" ->
      the root-mean-square of the NEGATIVE daily simple returns over the
      trailing 252 trading days (all 252 observations in the denominator,
      the standard definition). Names with fewer than 253 daily closes
      are excluded from the rank entirely rather than ranked on a short
      window.
  R2. "lowest ... tercile of the universe ... BUY the top 3 not already
      held" -> candidates are restricted to the lowest tercile
      (`n // 3`, floor) and the buys are the first 3 of THAT bucket that
      are not already on the book. When 4+ of the tercile are held the
      strategy buys fewer than 3 rather than reaching down into the
      second tercile — strictly fewer trades than the looser reading.
  R3. "first trading day of each month" -> the monthly budget is consumed
      by the first session of a new calendar month whether or not the
      rank succeeded. A month whose first session has too little history
      is SKIPPED, not deferred to the second session. (Post-ship audit
      refinement: a session whose daily cache is entirely COLD — no data
      for ANY universe name — does not consume the budget; the first
      session that actually SEES data does. A session with data but too
      few closes still consumes it, exactly as registered.)
  R4. "position replacement at the next monthly rebalance" -> rendered as
      a 21-trading-day time exit (the mean month). A name that stays in
      the top bucket is therefore CHURNED — sold and re-bought — every
      month and pays a full extra round-trip, instead of being carried
      cost-free. That is the higher-cost reading.
  R5. The spec registers NO take-profit. The replay engine requires both
      bracket legs, so the target is set 20 x ATR above entry: far enough
      that it can never bind inside a 21-day hold, leaving the registered
      time exit and the registered 3 x ATR catastrophe stop as the only
      real exits. A tighter target would have been the flattering choice.

P.98 / R-006 — THE "BANDING" LEVER (reading R6, BACKTEST-ONLY, opt-in):
  `QualityLargeCapTiltConfig.hold_band_n = None` (the default, and the
  only value the live probe ever uses) reproduces the R-002 path above
  EXACTLY — the band code is not entered. With `hold_band_n = K`
  (K > top_n; R-006 registers K = 5 over top_n = 3) the strategy keeps
  a logical BOOK of the names it holds:
    * at each monthly rebalance a book name is KEPT while it still ranks
      within the top-K of the full stability rank, and DROPPED otherwise
      (a dropped name runs off at its tranche's 21-trading-day time exit
      and is never rolled);
    * a non-member is BOUGHT only when it ranks within the top-N (a
      strict subset of the R2 tercile bucket — the reach-down R2 permits
      under None does not occur under the band, because a top-K member
      is kept rather than replaced: the fewer-trades reading);
    * a kept member whose 21-trading-day tranche ends by the TIME exit
      is ROLLED — re-entered at that session's close — so its exposure
      is continuous in 21-day tranches, each paying its own full
      round-trip (the higher-cost reading, consistent with R4);
    * the catastrophe stop (or any early exit) removes the name from the
      book; it is bought again only when it re-qualifies as a top-N name
      at a later rebalance.
  The band never touches the entry rank, the bracket, the monthly budget
  (R3) or the hold length; it only changes WHICH names are held across
  rebalances. It was pre-registered in `docs/RESEARCH_LOG.md` (R-006)
  before any run and is not a live tuning surface.

Timeframe = MULTI_DAY: reads DAILY bars (`daily_bars_cached`) and its own
daily ATR. Deliberately NOT registered in `registry._build_suite`; the
runtime id carries a `_BT` suffix distinct from every live strategy id so
its backtest can never join to (or pollute) a live track record.
"""
from __future__ import annotations

import math
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import date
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
from app.modules.strategies.rsi2_reversion import _daily_atr

log = structlog.get_logger("strategy.quality_largecap_tilt")

ET = ZoneInfo("America/New_York")


# ───────────────────────── pure ranking math ─────────────────────────


def downside_deviation(closes: list[float], lookback: int = 252) -> float | None:
    """RMS of the NEGATIVE daily simple returns over the trailing
    ``lookback`` returns (reading R1).

    Needs ``lookback + 1`` closes; returns None otherwise (the name is
    then excluded from the rank rather than ranked on a short window).
    """
    if lookback <= 0 or len(closes) < lookback + 1:
        return None
    window = closes[-(lookback + 1):]
    sq = 0.0
    for i in range(1, len(window)):
        prev = window[i - 1]
        if prev <= 0:
            return None
        r = window[i] / prev - 1.0
        if r < 0:
            sq += r * r
    return math.sqrt(sq / lookback)


def tercile_size(n: int) -> int:
    """Size of the lowest tercile of ``n`` ranked names (floor, min 1)."""
    if n <= 0:
        return 0
    return max(1, n // 3)


def rank_by_stability(
    dd_by_symbol: dict[str, float]
) -> list[tuple[str, float]]:
    """Ascending (symbol, downside_deviation) — lowest deviation first.
    Ties break alphabetically so the rank is deterministic."""
    return sorted(dd_by_symbol.items(), key=lambda p: (p[1], p[0]))


def select_buys(
    ranked: list[tuple[str, float]],
    *,
    held: set[str],
    top_n: int,
) -> list[tuple[str, float]]:
    """Reading R2 — candidates restricted to the lowest tercile of the
    ranked list; buy the first ``top_n`` of that bucket not already held."""
    k = tercile_size(len(ranked))
    bucket = ranked[:k]
    return [pair for pair in bucket if pair[0] not in held][:top_n]


def plan_band_rebalance(
    ranked: list[tuple[str, float]],
    *,
    book: set[str],
    held: set[str],
    top_n: int,
    hold_band_n: int,
) -> tuple[list[str], list[str], list[str], list[tuple[str, float]]]:
    """Reading R6 (P.98 / R-006) — the banded monthly plan. Pure.

    Returns ``(keep, drop, readopt, buys)``:

    * ``keep``    — book members still ranked within the top-``hold_band_n``
      (they stay in the book and are rolled at their time exits);
    * ``drop``    — book members ranked below the band, or no longer
      rankable: they leave the book and run off at their tranche's time
      exit, never rolled;
    * ``readopt`` — names the engine still holds from a DROPPED tranche
      that rank inside the buy zone again: back into the book with no new
      order (their running tranche is rolled when it ends);
    * ``buys``    — non-members ranked within the top-``top_n`` (still
      inside the R2 tercile), not currently held.

    Because every member is inside the top-K and every buy is inside the
    top-N ⊂ top-K, the book can never exceed ``hold_band_n`` names.
    """
    order = {sym: i for i, (sym, _dd) in enumerate(ranked)}
    keep = sorted(s for s in book if order.get(s, hold_band_n) < hold_band_n)
    kept = set(keep)
    drop = sorted(s for s in book if s not in kept)
    buy_zone = ranked[: min(tercile_size(len(ranked)), top_n)]
    readopt = sorted(s for s, _dd in buy_zone if s in held and s not in book)
    buys = [
        pair for pair in buy_zone
        if pair[0] not in book and pair[0] not in held
    ]
    return keep, drop, readopt, buys


# ───────────────────────── config ─────────────────────────


@dataclass(slots=True)
class QualityLargeCapTiltConfig:
    lookback: int = 252              # trailing 12 months of daily returns
    top_n: int = 3                   # "BUY the top 3 not already held"
    hold_days: int = 21              # ~one month, in trading days (R4)
    atr_period: int = 14
    atr_stop_mult: float = 3.0       # registered catastrophe stop
    atr_target_mult: float = 20.0    # non-binding placeholder target (R5)
    base_risk_per_trade_pct: float = 0.005
    emit_after_et: dtime = dtime(10, 0)
    emit_until_et: dtime = dtime(15, 55)
    regime_blacklist: tuple[str, ...] = ("CRASH",)
    # P.98 / R-006 — the L1 "banding" lever (reading R6 in the module
    # docstring). None = the R-002 path verbatim (the live probe never sets
    # it). K > top_n = keep a book name while it ranks within the top-K,
    # buy a non-member only when it ranks within the top-N, roll kept
    # names at their 21-trading-day time exits. BACKTEST-ONLY.
    hold_band_n: int | None = None


@dataclass(slots=True)
class _Tranche:
    """One engine position the BANDED strategy opened and has not yet
    observed closed (band mode only). ``stop``/``target`` are the exact
    bracket legs sent, so an exit bar can be classified the same way the
    replay engine classifies it (stop first, then target, then time)."""

    entry_session: int
    stop: float
    target: float


# ───────────────────────── strategy ─────────────────────────


class QualityLargeCapTiltStrategy(StrategyBase):
    id = "QUALITY_LARGECAP_TILT_BT"
    sleeve_pct = 0.06
    timeframe = "MULTI_DAY"
    requires = ["alpaca"]
    requires_hitl: bool = False
    hitl_window_seconds: int = 900

    def __init__(
        self,
        *,
        universe: list[str] | None = None,
        config: QualityLargeCapTiltConfig | None = None,
    ) -> None:
        super().__init__()
        self.config = config or QualityLargeCapTiltConfig()
        self.universe: list[str] = list(universe or [])
        self._emitted_month: str | None = None
        band = self.config.hold_band_n
        if band is not None and band <= self.config.top_n:
            raise ValueError(
                "hold_band_n must exceed top_n — the band is a HOLD buffer "
                f"above the BUY count (got hold_band_n={band}, "
                f"top_n={self.config.top_n})"
            )
        # P.98 / R-006 band state — allocated but never touched when
        # hold_band_n is None (the live probe).
        self._book: set[str] = set()
        self._tranches: dict[str, _Tranche] = {}
        self._band_session: int = 0
        self._band_last_date: date | None = None

    async def warmup(self, ctx: PlatformCtx) -> None:
        log.debug("quality_tilt.warmup", symbols=len(self.universe))

    async def refresh_params(self, ctx: PlatformCtx) -> None:
        # Backtest-only: no live tuning surface.
        return None

    async def emit_proposals(
        self, ctx: PlatformCtx
    ) -> AsyncIterator[TradeProposal]:
        cfg = self.config
        t = self.begin_tick_thoughts()
        try:
            if not self.universe:
                t.block("universe empty — no symbols configured")
                return
            if ctx.regime is not None and ctx.regime in cfg.regime_blacklist:
                t.block(f"regime {ctx.regime} blacklisted")
                return

            now_et = ctx.now.astimezone(ET)
            if not (cfg.emit_after_et <= now_et.time() <= cfg.emit_until_et):
                t.block("outside the rebalance window")
                return

            # P.98 / R-006 — reading R6. `hold_band_n = None` (the live
            # probe, and every pre-R-006 run) NEVER enters this branch, so
            # the R-002 path below is reproduced byte-for-byte.
            if cfg.hold_band_n is not None:
                async for banded in self._emit_banded(ctx, t, now_et):
                    yield banded
                return

            month_key = now_et.strftime("%Y-%m")
            if self._emitted_month == month_key:
                t.block(f"{month_key} rebalance already done")
                return
            # Reading R3 — the first session of the month consumes the
            # monthly budget whether or not the rank succeeds — PROVIDED the
            # platform had data to rank. P.97 post-ship audit: the budget was
            # stamped BEFORE any data was read, so a boot after 10:00 ET on
            # the first session (cold daily cache → zero rankable names)
            # consumed + PERSISTED the month with no trade; the stamp now
            # lands only after the scan saw at least one daily series.
            saw_data = False

            held: set[str] = set(getattr(ctx, "open_positions", None) or {})
            need = cfg.lookback + 5
            dd_by_symbol: dict[str, float] = {}
            close_by_symbol: dict[str, float] = {}
            atr_by_symbol: dict[str, float] = {}
            for sym in self.universe:
                t.scanned()
                bars = ctx.market_data.daily_bars_cached(sym, need)
                if bars:
                    saw_data = True
                closes = [float(b.close) for b in bars]
                dd = downside_deviation(closes, cfg.lookback)
                if dd is None:
                    t.skip(
                        sym, "history",
                        f"{sym} only {len(closes)} daily closes "
                        f"(<{cfg.lookback + 1})",
                    )
                    continue
                atr = _daily_atr(bars, cfg.atr_period)
                if atr is None or atr <= 0 or closes[-1] <= 0:
                    t.skip(sym, "atr", f"{sym} no usable daily ATR")
                    continue
                dd_by_symbol[sym] = dd
                close_by_symbol[sym] = closes[-1]
                atr_by_symbol[sym] = atr

            if not saw_data:
                t.block(
                    f"{month_key} — daily cache cold (no bars for any name); "
                    "budget NOT consumed, retry next tick"
                )
                return
            self._emitted_month = month_key
            if not dd_by_symbol:
                t.block("no names with enough history to rank")
                return

            ranked = rank_by_stability(dd_by_symbol)
            buys = select_buys(ranked, held=held, top_n=cfg.top_n)
            if not buys:
                t.block(
                    f"lowest tercile ({tercile_size(len(ranked))} names) "
                    f"already held — nothing to replace"
                )
                return

            for sym, dd in buys:
                close = close_by_symbol[sym]
                atr = atr_by_symbol[sym]
                stop = close - cfg.atr_stop_mult * atr
                target = close + cfg.atr_target_mult * atr
                if stop <= 0 or stop >= close or target <= close:
                    t.skip(sym, "degenerate", f"{sym} degenerate bracket")
                    continue
                self.last_emit_at = ctx.now
                self.n_emitted += 1
                t.emit(
                    sym,
                    f"{sym} BUY — lowest-tercile stability "
                    f"(downside dev {dd * 100:.2f}%/day), hold to the next "
                    f"monthly rebalance",
                )
                yield TradeProposal(
                    strategy_id=self.id,
                    tenant_id=ctx.tenant_id,
                    symbol=sym,
                    side="BUY",
                    size_hint=SizeHint.by_equity_pct(
                        cfg.base_risk_per_trade_pct
                    ),
                    bracket=BracketSpec(
                        entry_price=close,
                        stop_price=round(stop, 4),
                        target_price=round(target, 4),
                        max_hold_seconds=cfg.hold_days * 86400,
                        stop_limit_offset_bps=50.0,
                    ),
                    rationale=(
                        f"qualitytilt BUY {sym} close={close:.2f} "
                        f"downside_dev={dd:.5f} atr={atr:.2f} "
                        f"stop={stop:.2f} rank_universe={len(ranked)} "
                        f"tercile={tercile_size(len(ranked))}"
                    ),
                    confidence=0.55,
                    proposed_at=ctx.now,
                    extra={
                        "downside_deviation": dd,
                        "daily_atr": atr,
                        "rank_universe": len(ranked),
                        "tercile_size": tercile_size(len(ranked)),
                        "rebalance_month": month_key,
                    },
                )
        finally:
            self.end_tick_thoughts(t)

    # ───────────────── P.98 / R-006 — the banded path ─────────────────

    def _band_exit_reason(self, ctx: PlatformCtx, sym: str, tr: _Tranche) -> str:
        """Classify a tranche the engine has already closed, using the SAME
        precedence the replay engine uses (stop first, then target, then the
        time exit). Anything that cannot be positively identified as the
        registered TIME exit returns UNKNOWN and is treated as a
        termination — the fewer-trades reading, and the guard that stops a
        proposal the engine never filled from being "rolled" forever."""
        bars = ctx.market_data.daily_bars_cached(sym, 1)
        if not bars:
            return "UNKNOWN"
        bar = bars[-1]
        if float(bar.low) <= tr.stop:
            return "STOP"
        if float(bar.high) >= tr.target:
            return "TARGET"
        if self._band_session - tr.entry_session >= self.config.hold_days:
            return "TIME"
        return "UNKNOWN"

    async def _emit_banded(
        self, ctx: PlatformCtx, t, now_et
    ) -> AsyncIterator[TradeProposal]:
        """Reading R6 — top-N buy / top-K hold band (BACKTEST-ONLY).

        Entered ONLY when `hold_band_n` is set. Runs every session (a kept
        name's 21-trading-day tranche can end on any of them and is rolled
        that session); the RANK, the monthly budget (R3), the bracket and
        the hold length are untouched — only WHICH names are held across
        rebalances changes.
        """
        cfg = self.config
        band = int(cfg.hold_band_n or 0)
        today = now_et.date()
        if self._band_last_date is None or today != self._band_last_date:
            self._band_session += 1
            self._band_last_date = today

        held: set[str] = set(getattr(ctx, "open_positions", None) or {})

        # 1. Observe closures. The engine settles exits BEFORE it asks for
        #    proposals, so a tranche whose symbol is no longer held closed
        #    on (at latest) this session's bar.
        time_exited: list[str] = []
        for sym in sorted(self._tranches):
            if sym in held:
                continue
            tranche = self._tranches.pop(sym)
            if self._band_exit_reason(ctx, sym, tranche) == "TIME":
                time_exited.append(sym)  # book membership decided below
            else:
                self._book.discard(sym)  # stop / target / never filled

        month_key = now_et.strftime("%Y-%m")
        rebalance = self._emitted_month != month_key

        # 2. Price whatever this session might trade: the whole universe on
        #    a rebalance session, only the roll candidates otherwise.
        scan_syms = (
            list(self.universe)
            if rebalance
            else [s for s in time_exited if s in self._book]
        )
        saw_data = False
        need = cfg.lookback + 5
        dd_by_symbol: dict[str, float] = {}
        close_by_symbol: dict[str, float] = {}
        atr_by_symbol: dict[str, float] = {}
        for sym in scan_syms:
            t.scanned()
            bars = ctx.market_data.daily_bars_cached(sym, need)
            if bars:
                saw_data = True
            closes = [float(b.close) for b in bars]
            dd = downside_deviation(closes, cfg.lookback)
            if dd is None:
                t.skip(
                    sym, "history",
                    f"{sym} only {len(closes)} daily closes "
                    f"(<{cfg.lookback + 1})",
                )
                continue
            atr = _daily_atr(bars, cfg.atr_period)
            if atr is None or atr <= 0 or closes[-1] <= 0:
                t.skip(sym, "atr", f"{sym} no usable daily ATR")
                continue
            dd_by_symbol[sym] = dd
            close_by_symbol[sym] = closes[-1]
            atr_by_symbol[sym] = atr

        # 3. Monthly rebalance — reading R3 is unchanged: the first session
        #    that SEES data consumes the month whether or not the rank
        #    succeeds.
        buys: list[tuple[str, float]] = []
        ranked: list[tuple[str, float]] = []
        if rebalance:
            if not saw_data:
                t.block(
                    f"{month_key} — daily cache cold (no bars for any name); "
                    "budget NOT consumed, retry next tick"
                )
                return
            self._emitted_month = month_key
            if not dd_by_symbol:
                t.block("no names with enough history to rank")
                return
            ranked = rank_by_stability(dd_by_symbol)
            keep, drop, readopt, buys = plan_band_rebalance(
                ranked, book=self._book, held=held,
                top_n=cfg.top_n, hold_band_n=band,
            )
            for sym in drop:
                t.skip(
                    sym, "band",
                    f"{sym} fell out of the top-{band} hold band — runs off "
                    f"at its time exit, never rolled",
                )
            self._book = set(keep) | set(readopt) | {s for s, _dd in buys}

        # 4. Orders = rolls of still-banded names + the rebalance's buys.
        rolls = [s for s in time_exited if s in self._book]
        orders: list[tuple[str, float | None, str]] = [
            (s, None, "roll") for s in rolls
        ]
        orders += [(s, dd, "buy") for s, dd in buys]

        for sym, dd, kind in orders:
            close = close_by_symbol.get(sym)
            atr = atr_by_symbol.get(sym)
            if close is None or atr is None:
                # Unpriceable: the exposure cannot be (re-)established, so
                # the name leaves the book rather than holding a slot shut.
                self._book.discard(sym)
                t.skip(sym, "unpriceable", f"{sym} no usable close/ATR")
                continue
            stop = close - cfg.atr_stop_mult * atr
            target = close + cfg.atr_target_mult * atr
            if stop <= 0 or stop >= close or target <= close:
                self._book.discard(sym)
                t.skip(sym, "degenerate", f"{sym} degenerate bracket")
                continue
            self.last_emit_at = ctx.now
            self.n_emitted += 1
            t.emit(
                sym,
                f"{sym} {'ROLL' if kind == 'roll' else 'BUY'} — "
                f"top-{cfg.top_n} buy / top-{band} hold band",
            )
            self._tranches[sym] = _Tranche(
                entry_session=self._band_session, stop=stop, target=target
            )
            yield TradeProposal(
                strategy_id=self.id,
                tenant_id=ctx.tenant_id,
                symbol=sym,
                side="BUY",
                size_hint=SizeHint.by_equity_pct(cfg.base_risk_per_trade_pct),
                bracket=BracketSpec(
                    entry_price=close,
                    stop_price=round(stop, 4),
                    target_price=round(target, 4),
                    max_hold_seconds=cfg.hold_days * 86400,
                    stop_limit_offset_bps=50.0,
                ),
                rationale=(
                    f"qualitytilt {kind.upper()} {sym} close={close:.2f} "
                    f"atr={atr:.2f} stop={stop:.2f} "
                    f"band={cfg.top_n}/{band} book={len(self._book)}"
                ),
                confidence=0.55,
                proposed_at=ctx.now,
                extra={
                    "downside_deviation": (
                        dd if dd is not None else dd_by_symbol.get(sym)
                    ),
                    "daily_atr": atr,
                    "rank_universe": len(ranked),
                    "hold_band_n": band,
                    "band_action": kind,
                    "rebalance_month": month_key if rebalance else None,
                },
            )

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


class QualityLargeCapTiltLiveProbe(QualityLargeCapTiltStrategy):
    """P.97 C1 — the operator-chosen LIVE (paper) probe of R-002.

    HONEST FRAMING (non-negotiable): the recorded backtest verdict is
    **NO_EDGE** — n=338, net Sharpe 3.572, DSR 0.9265 (run 2026-08-26),
    the closest miss this project has recorded, but BELOW the
    pre-registered 0.95 bar. This
    registration is NOT an edge claim. The RESEARCH_LOG's own rule
    permits probe adoption "only by explicit operator choice", and the
    operator made that choice on Sep 1 2026 ("Both now"). The probe
    starts UNLOCKED under the P.76 posture, accumulates a real record
    on the paper/validation books, and the conviction machinery judges
    it exactly like every other strategy. The ranking + selection +
    bracket parameters are the R-002 registration verbatim and are never
    tuned (no live tuning surface — `refresh_params` is inherited as a
    no-op).

    Platform deltas vs the `_BT` class (documented; not silent):
      * runtime id `QUALITY_LARGECAP_TILT` — distinct from the `_BT`
        id so the recorded backtest can never join to (or pollute)
        this live track record (P.82 precedent);
      * the monthly rebalance budget survives restarts via the P.62
        `_persist_last_rebalance` engine-state helpers (the `_BT`
        class keeps it in memory only, which is fine for a replay but
        would re-emit after a mid-month restart on the operator's
        restart-prone box);
      * HOLD TRANSLATION (review [33]): the registered exit is 21
        TRADING days; the platform's max-hold is WALL-CLOCK, so the probe
        REQUESTS ~30 CALENDAR days (21 × 7/5). **P.97 post-ship audit —
        the platform's 7-calendar-day max-hold cap (the P.90 operator
        decision, `MAX_HOLD_CAP_SECONDS`) BINDS on the sizer path, so the
        live probe's EFFECTIVE hold is ≤7 calendar days (~5 trading) and
        it is flat the rest of the month. This is a hold-SHORTENING
        deviation from R-002 that the recorded backtest did not measure —
        stated here, in the dossier and in the CHANGELOG rather than
        implied faithful. The validation book applies the same cap so both
        engines run one exit rule.**
      * REGIME FILTER — INERT (follow-up review): the live config carries
        `regime_blacklist=("CRASH",)`, but the platform's regime detector
        emits only BULL / BEAR / CHOPPY / RISK_OFF / BACKTEST / UNKNOWN —
        never "CRASH" — so this entry can NEVER match and the live probe
        currently has NO effective regime filter (a market rout reads as
        RISK_OFF and the rebalance proceeds). Mapping the entry to RISK_OFF
        would be a real, risk-reducing behaviour change to the registered
        expression; it is left as an explicit operator decision rather
        than made silently here. The earlier p49.7 docstring claimed a
        working filter; that claim was wrong.
    """

    id = "QUALITY_LARGECAP_TILT"

    def __init__(self, **kw: object) -> None:
        # P.97 review [33] — the registered R-002 exit is 21 TRADING days;
        # the platform's max-hold is WALL-CLOCK, so the faithful
        # translation is ~30 CALENDAR days (21 × 7/5). The `_BT` backtest
        # counts trading BARS, so its 21-day intent is unchanged; only the
        # live probe needs the calendar conversion. Default the live
        # config to 30-day hold unless the caller overrides.
        # P.97 post-ship audit — NOTE the platform's 7-day max-hold cap
        # binds on the sizer path (see the class docstring): 30 is the
        # REQUEST, ≤7 calendar days is the effective hold.
        if "config" not in kw or kw.get("config") is None:
            kw["config"] = QualityLargeCapTiltConfig(hold_days=30)
        super().__init__(**kw)  # type: ignore[arg-type]
        self._persisted_month: str | None = None

    async def warmup(self, ctx: PlatformCtx) -> None:
        # Restart safety: a month already rebalanced before a restart
        # stands the strategy down for the rest of that month.
        persisted = await self._load_last_rebalance(ctx)
        if persisted is not None:
            now_et = ctx.now.astimezone(ET)
            if persisted == (now_et.year, now_et.month):
                mk = f"{persisted[0]:04d}-{persisted[1]:02d}"
                self._emitted_month = mk
                self._persisted_month = mk
        log.debug(
            "quality_tilt.live_probe_warmup", symbols=len(self.universe)
        )

    async def emit_proposals(
        self, ctx: PlatformCtx
    ) -> AsyncIterator[TradeProposal]:
        before = self._emitted_month
        # P.97 review [32] — persist in a `finally` so an ABANDONED drain
        # (consumer breaks early / raises, or the generator is closed on
        # GC) still records the consumed monthly budget. The base marks
        # the month in-memory the moment the first qualifying session
        # runs; without this, an abandoned drain left the budget consumed
        # in memory but unpersisted, so a restart re-ran the rebalance.
        try:
            async for p in super().emit_proposals(ctx):
                yield p
        finally:
            mk = self._emitted_month
            if mk and mk != before and mk != self._persisted_month:
                try:
                    y, m = mk.split("-")
                    await self._persist_last_rebalance(
                        ctx, (int(y), int(m))
                    )
                    self._persisted_month = mk
                except Exception:
                    log.warning(
                        "quality_tilt.persist_month_err", exc_info=True
                    )
