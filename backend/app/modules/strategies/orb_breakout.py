"""ORB_BREAKOUT — Opening Range Breakout strategy (P.45.Z).

Trades the canonical 30-minute opening range (9:30-10:00 ET) on every
symbol in its universe. After the range locks at 10:00 ET, a 5-minute
bar that CLOSES beyond the range edge triggers a directional entry:

  * Long  on an upside close past the OR high → stop at OR low,
                                                  target +R × range
  * Short on a downside close past the OR low → stop at OR high,
                                                  target -R × range

The strategy intentionally complements `BetterMomentumStrategy`
(MOMENTUM_V2), which skips the first 15 minutes of RTH (P.50; was 30
while the data feed was delayed). ORB still has exclusive use of
9:30-9:45 and — because its range must lock at 10:00 before it can
emit — never collides with MOMENTUM_V2's 9:45+ entries at the
proposal level. Sized by the rule-of-thumb that hitting the
stop loses `base_risk_per_trade_pct` of equity, so a wide opening
range produces a smaller position and a narrow one a larger position
(volatility-scaled by the range itself).

Citations
─────────
* Crabel, Toby — "Day Trading with Short Term Price Patterns and
  Opening Range Breakout" (1990). The canonical academic + practical
  introduction.
* Zarattini & Aziz — "A Profitable Day Trading Strategy For The U.S.
  Equity Market" (2023, SSRN 4729284) — modern confirmation that the
  5-min ORB on liquid US equities sustains a positive Sharpe net of
  costs in the 2016-2023 sample.

Gates (each removes one well-known failure mode):

  1. Regime           — skip CHOPPY (range-bound days kill breakouts).
  2. Weekend / off-RTH gate — no trades outside Mon-Fri RTH.
  3. Range-must-lock  — only emit after now ≥ 10:00 ET.
  4. Range-width sanity — skip when `width / atr` is outside
                          `[min_range_atr_mult, max_range_atr_mult]`.
                          Too tight = no signal; too wide = late.
  5. Late-day gate    — no new entries after `emit_until_et`
                          (default 14:30 ET) — leaves time for the
                          target to play before EOD flatten.
  6. One-per-day      — at most one entry per symbol per session.
  7. Spread filter    — refuse names whose median 5-min spread
                          exceeds `max_spread_bps`.
  8. ATR-required     — skip when the PRIOR-day daily ATR(14) is None /
                          non-positive (daily cache cold). P.97 A2 fixed
                          the units: the range/ATR band is measured vs
                          the DAILY ATR (Zarattini & Aziz), not the
                          5-min Wilder ATR — `MarketData.atr()` is no
                          longer consulted.

State is per-day: the runner detects a new trading date in ET and
resets all opening ranges + emitted-today flags so each session
starts clean.
"""
from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from datetime import time as dtime
from zoneinfo import ZoneInfo

import structlog

# P.97 A2 — the DAILY ATR helper the daily strategies already share (the
# live MarketData.atr() is 5-min-scale; the cited OR/ATR band is defined
# against the daily ATR).
from app.modules.strategies.rsi2_reversion import _daily_atr
from app.modules.strategies.base import (
    BracketSpec,
    PlatformCtx,
    SizeHint,
    StrategyBase,
    TradeProposal,
)

log = structlog.get_logger("strategy.orb_breakout")

ET = ZoneInfo("America/New_York")
RTH_OPEN = dtime(9, 30)


# ───────────────────────── config ─────────────────────────


@dataclass(slots=True)
class ORBBreakoutConfig:
    """Defaults justified inline; every knob is operator-tunable via
    the Tier-2 TUNABLE_PARAMS registry (`refresh_params`) so a process
    restart isn't required to retune."""

    # OR window length (minutes from RTH open).
    range_minutes: int = 30

    # P.97 review [7] — minutes past the OR window to wait before LOCKING
    # a rebuilt range, so the final 5-min bucket (which closes at the
    # window's end + WS lag) is guaranteed present. Entries for a symbol
    # start ~this many minutes later; the emit window runs to ~14:30, so
    # the cost is negligible and the range is never truncated.
    lock_grace_minutes: int = 2

    # Late-cutoff for new entries — protects against opening positions
    # too close to the EOD flat (15:55 ET).
    emit_until_et: dtime = dtime(14, 30)

    # Range-width sanity in ATR multiples. < min = too quiet, > max =
    # already moved. Values from Zarattini & Aziz Table 4.
    # P.50.A — max 3.0 → 3.5: real-time IEX quotes (P.49) remove the
    # stale-spread noise the tighter cap defended against; literature
    # supports up to 4.0, 3.5 keeps a conservative buffer. The generic
    # backtest harness can't A/B this param (no ORB replay) — ships on
    # rationale, watched live by EdgeDecayMonitor.
    min_range_atr_mult: float = 0.30
    max_range_atr_mult: float = 3.50

    # Reward ratio: target = entry ± R × range_width. R=1.5 keeps the
    # average winner ~1.5× the typical stop loss; tuned for ~45% hit
    # rate to be net-positive after costs.
    reward_multiple: float = 1.5

    # Equity-pct risked at stop. The strategy back-derives an
    # `equity_pct` exposure from this and the stop distance so a wide
    # range produces a smaller position and a narrow range a larger
    # one (volatility-scaled by the range itself).
    base_risk_per_trade_pct: float = 0.005

    # Hard cap on exposure pct after sizing — protects against the
    # back-derived `equity_pct` ballooning when the stop is extremely
    # tight.
    max_exposure_pct: float = 0.20
    min_exposure_pct: float = 0.005

    # 4 hours — EOD flatten dominates anyway; this is a backstop.
    max_hold_seconds: int = 60 * 60 * 4

    # Spread filter (same convention as BetterMomentum).
    max_spread_bps: float = 12.0

    # Regime — ORB works long AND short, so BEAR is allowed. Choppy
    # range-bound days are explicitly excluded.
    regime_whitelist: tuple[str, ...] = ("BULL", "BEAR", "UNKNOWN")

    # Minimum breakout strength as a fraction of `range_width`. 0.0 =
    # any close beyond the edge. P.70.C — activated at 0.05 (the lower end
    # of this comment's own 0.05-0.10 recommendation): require the close to
    # clear the range edge by >=5% of the range width, filtering the marginal
    # pokes that frequently false-break. A-priori-sound craft (Crabel 1990),
    # NOT a fit to recent trades; risk-reducing (more selective) so it's safe
    # on the proven book, re-validated by the conviction gate.
    min_breakout_strength: float = 0.05

    # P.70.C — volume confirmation: a genuine breakout trades on conviction.
    # Require the breakout bar's volume to be >= `min_breakout_volume_mult` of
    # the trailing-`min_volume_lookback`-bar median (a low-volume breakout is
    # noise). Skipped when the volume history is thin (fail-open).
    min_breakout_volume_mult: float = 0.8
    min_volume_lookback: int = 20

    # P.70.C — dead-flat-open skip: if the opening range is a negligible
    # fraction of price (the day opened with no real movement → choppy), the
    # breakout has no edge. Complements the ATR-relative `min_range_atr_mult`
    # gate (this is price-relative, catching low-ATR dead days the ATR gate
    # passes). 0.2% of price.
    min_range_pct_of_price: float = 0.002


# ───────────────────────── per-symbol state ─────────────────────────


@dataclass(slots=True)
class OpeningRange:
    """Mutable tracker of the OR for one symbol on one trading day.

    `high`/`low` are updated incrementally from each 5-min bar whose
    `ts` falls inside the OR window. `locked` flips True the first
    tick after `now >= or_end_et`, after which no further updates are
    applied.
    """

    symbol: str
    trading_date: date
    high: float = float("-inf")
    low: float = float("inf")
    locked: bool = False

    @property
    def width(self) -> float:
        if self.high == float("-inf") or self.low == float("inf"):
            return 0.0
        return self.high - self.low

    @property
    def is_valid(self) -> bool:
        return (
            self.high != float("-inf")
            and self.low != float("inf")
            and self.high > self.low
        )


# ───────────────────────── strategy ─────────────────────────


class ORBBreakoutStrategy(StrategyBase):
    id = "ORB_BREAKOUT"
    sleeve_pct = 0.15
    timeframe = "INTRADAY"
    requires = ["alpaca"]
    requires_hitl: bool = False
    hitl_window_seconds: int = 900

    def __init__(
        self,
        *,
        universe: list[str] | None = None,
        config: ORBBreakoutConfig | None = None,
    ) -> None:
        super().__init__()
        self.config = config or ORBBreakoutConfig()
        self.universe: list[str] = list(universe or [])
        self._orb: dict[str, OpeningRange] = {}
        # Per-symbol guard so we don't double-enter on the second 5-min
        # bar that ALSO closes past the range.
        self._emitted_today: dict[str, date] = {}

    # ─────────────────────── lifecycle ───────────────────────

    @property
    def _emitted_key(self) -> str:
        return f"strategy_{self.id}_emitted_today{self._state_key_suffix()}"

    async def _load_emitted_today(self, ctx: PlatformCtx) -> None:
        """P.97 review [9] — the one-entry-per-symbol-per-session guard
        must survive a restart. A2 made the opening range durable
        (rebuildable from the ring), so without this an intraday restart
        would let ORB re-enter a symbol it already traded today. Load the
        persisted {symbol: date} map, keeping only TODAY's entries."""
        repo = getattr(ctx, "engine_state_repo", None)
        if repo is None:
            return
        try:
            v = await repo.get(self._emitted_key)
        except Exception:
            return
        if not isinstance(v, dict):
            return
        try:
            today = ctx.now.astimezone(ET).date()
        except Exception:
            return
        for sym, iso in v.items():
            try:
                d = date.fromisoformat(str(iso))
            except Exception:
                continue
            if d == today:
                self._emitted_today[str(sym)] = d

    async def _persist_emitted_today(self, ctx: PlatformCtx) -> None:
        repo = getattr(ctx, "engine_state_repo", None)
        if repo is None:
            return
        try:
            today = ctx.now.astimezone(ET).date()
            payload = {
                sym: d.isoformat()
                for sym, d in self._emitted_today.items()
                if d == today
            }
            await repo.set(self._emitted_key, payload)
        except Exception:
            pass

    async def warmup(self, ctx: PlatformCtx) -> None:
        await self._load_emitted_today(ctx)
        if not self.universe:
            return
        try:
            await ctx.market_data.update_subscriptions(self.universe)
        except Exception as e:
            log.warning("orb.warmup_subscribe_err", err=str(e))

    # ─────────────────────── proposal emit ───────────────────────

    async def emit_proposals(
        self, ctx: PlatformCtx
    ) -> AsyncIterator[TradeProposal]:
        cfg = self.config
        # P.51 — thought trace: t MUST stay a local var (since P.97 A4
        # each engine ticks its OWN instance, but a stored TickThoughts
        # would still leak across overlapping ticks); the finally records
        # the per-tick summary.
        t = self.begin_tick_thoughts()
        try:
            if not self.universe:
                t.block("universe empty — no symbols configured")
                return

            if ctx.regime is not None and ctx.regime not in cfg.regime_whitelist:
                t.block(
                    f"regime {ctx.regime} not in {sorted(cfg.regime_whitelist)}"
                )
                return

            # All time math is in ET. `ctx.now` is UTC-aware (the
            # orchestrator stamps `datetime.now(UTC)`).
            now_et = ctx.now.astimezone(ET)
            if now_et.weekday() >= 5:
                t.block("weekend — no RTH session today")
                return  # Sat / Sun — no RTH today.

            today = now_et.date()
            or_start = datetime.combine(today, RTH_OPEN, tzinfo=ET)
            or_end = or_start + timedelta(minutes=cfg.range_minutes)
            emit_until = datetime.combine(today, cfg.emit_until_et, tzinfo=ET)

            # Phase 1: before RTH open — nothing to do.
            if ctx.now < or_start:
                t.block(
                    f"before RTH open ({or_start.strftime('%H:%M')} ET) — "
                    "opening range not started"
                )
                return

            # Phase 2: inside the OR window — incrementally update each
            # symbol's high/low from the most recent 5-min bar whose ts
            # falls in the window. Does not emit.
            if ctx.now < or_end:
                t.block(
                    f"building opening range ({or_start.strftime('%H:%M')}–"
                    f"{or_end.strftime('%H:%M')} ET) — entries unlock at "
                    f"{or_end.strftime('%H:%M')}"
                )
                for sym in self.universe:
                    state = self._get_or_create_state(sym, today)
                    if state.locked:
                        continue
                    bar = ctx.market_data.last_bar(sym)
                    if bar is None:
                        continue
                    bar_ts_et = self._to_et(bar.ts)
                    if bar_ts_et < or_start or bar_ts_et >= or_end:
                        continue
                    state.high = max(state.high, float(bar.high))
                    state.low = min(state.low, float(bar.low))
                return

            # Phase 3: OR locked. Emit at most one breakout per symbol per
            # session and only inside the emit window.
            if ctx.now >= emit_until:
                t.block(
                    f"past entry cutoff {cfg.emit_until_et.strftime('%H:%M')} "
                    "ET — no new entries this session"
                )
                return

            # P.97 review [7] — the 09:55 5-min bar covering [09:55, 10:00)
            # ET does not CLOSE until 10:00 (plus WS lag), so a rebuild on
            # the very first post-10:00 tick could lock a 25-minute range
            # before that final bucket landed — the exact truncation A2
            # exists to fix. Hold the range UNLOCKED + keep rebuilding
            # (today_bars is authoritative + monotonic) until a short grace
            # past the window guarantees the final bar has arrived, then
            # lock. Entries start ~2 min later; the emit window runs to
            # ~10:30+, so the cost is negligible.
            lock_ready = ctx.now >= or_end + timedelta(
                minutes=cfg.lock_grace_minutes
            )
            for sym in self.universe:
                t.scanned()
                state = self._orb.get(sym)
                # P.97 A2 — the range no longer dies with the process. The
                # in-memory `_orb` only ever filled while the app was up
                # 9:30–10:00 ET continuously; a boot at 10:05 (or a restart
                # inside the window) left `no_range ×N` for the WHOLE
                # session, every session — the actual reason ORB went
                # silent after Jun 10 on a restart-prone box (the P.70
                # gates were exonerated). Rebuilt from the ring's own 5-min
                # history — same bars, same window, same thresholds —
                # including the 09:55 bucket the incremental Phase-2 fold
                # could never see. Keep rebuilding while not yet locked.
                if (
                    state is None
                    or state.trading_date != today
                    or not state.locked
                ):
                    rebuilt = self._rebuild_range(
                        sym, today, ctx, or_start, or_end
                    )
                    if rebuilt is not None:
                        # Rebuild returns UNLOCKED (see _rebuild_range); the
                        # caller owns the lock decision (grace above).
                        self._orb[sym] = rebuilt
                        state = rebuilt
                if state is None or state.trading_date != today:
                    t.skip(
                        sym,
                        "no_range",
                        f"{sym} no opening range captured this session "
                        "(no bars in the ring for the window)",
                    )
                    continue
                if not state.locked:
                    # P.97 post-ship audit — the lock is DATA-driven with the
                    # grace as the floor, not the ceiling: a 09:55 bucket that
                    # lands after the wall-clock grace (WS stall/reconnect)
                    # used to be ignored forever and the truncated range
                    # traded. Lock once the ring shows a bar AT/AFTER the
                    # window end (proof the aggregator crossed the boundary),
                    # or after a hard ceiling of 3× the grace so a dead feed
                    # cannot hold the range open indefinitely.
                    _crossed = False
                    try:
                        _lb = ctx.market_data.last_bar(sym)
                        _crossed = (
                            _lb is not None and self._to_et(_lb.ts) >= or_end
                        )
                    except Exception:  # noqa: BLE001 — best-effort probe
                        _crossed = False
                    _hard = ctx.now >= or_end + timedelta(
                        minutes=3 * max(1, int(cfg.lock_grace_minutes))
                    )
                    if not (lock_ready and (_crossed or _hard)):
                        t.skip_quiet(sym, "finalizing_range")
                        continue
                    state.locked = True
                if not state.is_valid:
                    t.skip(
                        sym,
                        "range",
                        f"{sym} opening range invalid (no bars captured "
                        "in window)",
                    )
                    continue
                if self._emitted_today.get(sym) == today:
                    t.skip(
                        sym,
                        "one_per_day",
                        f"{sym} already traded this session (one entry "
                        "per day)",
                    )
                    continue

                # P.97 A2 — UNITS FIX (the P.82 fix-the-ruler precedent):
                # the [min, max]×ATR band is cited from Zarattini & Aziz,
                # who define it against the DAILY ATR — but this divided a
                # 30-MINUTE range by the 5-MINUTE Wilder ATR, a ~3-5×
                # overstatement that chronically rejected valid candidates
                # as "already moved". The band values are unchanged; the
                # input now carries the cited unit. No 5-min fallback — a
                # silently wrong unit is worse than an honest skip.
                # P.97 review [10] — Zarattini & Aziz define the band vs
                # the PRIOR-day daily ATR; the daily cache may carry
                # today's forming bar (which contains the very gap +
                # opening move this gate is judging), so drop any bar
                # dated today before the ATR. Fetch 16 → up to 15 prior
                # sessions, exactly what a 14-period ATR needs.
                daily_bars = []
                with contextlib.suppress(Exception):
                    raw = ctx.market_data.daily_bars_cached(sym, 16) or []
                    daily_bars = [
                        b for b in raw
                        if self._to_et(b.ts).date() < today
                    ]
                atr = _daily_atr(daily_bars, 14)
                if atr is None or atr <= 0:
                    t.skip(
                        sym,
                        "atr",
                        f"{sym} no usable DAILY ATR yet (daily cache cold)",
                    )
                    continue

                range_atr = state.width / atr
                if range_atr < cfg.min_range_atr_mult:
                    t.skip(
                        sym,
                        "range_atr",
                        f"{sym} range {range_atr:.2f}×ATR < "
                        f"{cfg.min_range_atr_mult:.2f} min — too quiet",
                    )
                    continue
                if range_atr > cfg.max_range_atr_mult:
                    t.skip(
                        sym,
                        "range_atr",
                        f"{sym} range {range_atr:.2f}×ATR > "
                        f"{cfg.max_range_atr_mult:.2f} max — already moved",
                    )
                    continue

                # P.70.C — dead-flat-open skip. Price-relative complement to the
                # ATR gate: if the opening range is a negligible fraction of
                # price, the day opened with no real movement (choppy) → a
                # breakout has no edge. Catches low-ATR dead days the
                # ATR-relative gate passes.
                or_mid = (state.high + state.low) / 2.0
                range_pct = state.width / or_mid if or_mid > 0 else 0.0
                if range_pct < cfg.min_range_pct_of_price:
                    t.skip(
                        sym,
                        "flat_open",
                        f"{sym} OR {range_pct * 100:.2f}% of price < "
                        f"{cfg.min_range_pct_of_price * 100:.2f}% — dead-flat, "
                        "choppy day",
                    )
                    continue

                spread_bps = self._median_spread_bps(sym, ctx)
                if spread_bps is not None and spread_bps > cfg.max_spread_bps:
                    t.skip(
                        sym,
                        "spread",
                        f"{sym} spread {spread_bps:.1f}bps > "
                        f"{cfg.max_spread_bps:.0f} cap",
                    )
                    continue

                bar = ctx.market_data.last_bar(sym)
                if bar is None:
                    t.skip(sym, "no_bar", f"{sym} no bar data available")
                    continue
                bar_ts_et = self._to_et(bar.ts)
                if bar_ts_et < or_end:
                    # The last cached bar is still from the OR window — no
                    # post-OR bar has closed yet.
                    t.skip(
                        sym,
                        "no_post_or_bar",
                        f"{sym} no post-OR bar closed yet (last bar still "
                        "inside the range window)",
                    )
                    continue

                close = float(bar.close)
                side: str
                stop_price: float
                target_price: float
                if close > state.high:
                    side = "BUY"
                    stop_price = state.low
                    target_price = close + cfg.reward_multiple * state.width
                    strength = (close - state.high) / state.width
                    trigger = f"broke above OR high {state.high:.2f}"
                elif close < state.low:
                    side = "SELL"
                    stop_price = state.high
                    target_price = close - cfg.reward_multiple * state.width
                    strength = (state.low - close) / state.width
                    trigger = f"broke below OR low {state.low:.2f}"
                else:
                    t.skip(
                        sym,
                        "no_breakout",
                        f"{sym} no breakout: {close:.2f} inside "
                        f"{state.low:.2f}–{state.high:.2f}",
                    )
                    continue

                # P.70.C — volume confirmation. A genuine breakout trades on
                # conviction; a low-volume poke beyond the edge is noise.
                # Require the breakout bar's volume >= min_breakout_volume_mult ×
                # the trailing-median bar volume. Fail-open when the volume
                # history is thin (never block on missing data).
                try:
                    recent = ctx.market_data.recent_bars(
                        sym, cfg.min_volume_lookback
                    )
                except Exception:
                    recent = []
                vols = sorted(
                    b.volume
                    for b in recent
                    if getattr(b, "volume", 0) and b.volume > 0
                )
                if len(vols) >= 5:
                    median_vol = vols[len(vols) // 2]
                    if (
                        median_vol > 0
                        and bar.volume
                        < cfg.min_breakout_volume_mult * median_vol
                    ):
                        t.skip(
                            sym,
                            "low_volume",
                            f"{sym} breakout vol {bar.volume:.0f} < "
                            f"{cfg.min_breakout_volume_mult:.0%}× median "
                            f"{median_vol:.0f} — unconfirmed",
                        )
                        continue

                if strength < cfg.min_breakout_strength:
                    t.skip(
                        sym,
                        "strength",
                        f"{sym} breakout strength {strength:.2f} < "
                        f"{cfg.min_breakout_strength:.2f} min",
                    )
                    continue

                # Risk-based sizing. Emit `fraction_equity` as the RISK
                # fraction (P.45.Z baseline sizing fix + primary SmartSizer
                # already interpret it that way — `qty = equity × pct /
                # |entry-stop|`). Computing notional exposure here would
                # double-apply the stop-distance conversion.
                risk_per_share = abs(close - stop_price)
                if risk_per_share <= 0:
                    t.skip(
                        sym,
                        "risk",
                        f"{sym} degenerate risk — entry {close:.2f} equals "
                        f"stop {stop_price:.2f}",
                    )
                    continue
                risk_pct = cfg.base_risk_per_trade_pct

                self._emitted_today[sym] = today
                # P.97 review [9] — persist BEFORE the yield so an
                # abandoned drain (or a restart right after) still sees
                # the symbol as traded-today (conservative: never a
                # second same-session entry).
                await self._persist_emitted_today(ctx)
                self.last_emit_at = ctx.now
                self.n_emitted += 1

                confidence = min(
                    1.0,
                    0.5 + 0.3 * min(1.0, range_atr / cfg.max_range_atr_mult),
                )

                t.emit(
                    sym,
                    f"{sym} {side} — {trigger}, range {range_atr:.1f}×ATR, "
                    f"strength {strength:.2f}",
                )

                yield TradeProposal(
                    strategy_id=self.id,
                    tenant_id=ctx.tenant_id,
                    symbol=sym,
                    side=side,
                    size_hint=SizeHint.by_equity_pct(risk_pct),
                    bracket=BracketSpec(
                        entry_price=close,
                        stop_price=stop_price,
                        target_price=target_price,
                        max_hold_seconds=cfg.max_hold_seconds,
                        stop_limit_offset_bps=50.0,
                    ),
                    rationale=(
                        f"orb {side} {sym} close={close:.2f} "
                        f"orb=[{state.low:.2f}, {state.high:.2f}] "
                        f"range={state.width:.2f} atr={atr:.2f} "
                        f"width/atr={range_atr:.2f} strength={strength:.2f} "
                        f"R={cfg.reward_multiple}"
                    ),
                    confidence=confidence,
                    proposed_at=ctx.now,
                    extra={
                        "orb_high": state.high,
                        "orb_low": state.low,
                        "orb_width": state.width,
                        "breakout_strength": strength,
                        "atr": atr,
                        "regime_at_entry": ctx.regime,
                        "width_atr_ratio": range_atr,
                    },
                )
        finally:
            self.end_tick_thoughts(t)

    # ─────────────────────── helpers ───────────────────────

    def _rebuild_range(
        self,
        symbol: str,
        today: date,
        ctx: PlatformCtx,
        or_start: datetime,
        or_end: datetime,
    ) -> OpeningRange | None:
        """P.97 A2 — reconstruct the opening range from the ring's own
        5-min history (same bars, same window, same thresholds), so the
        range no longer requires the process to have been up continuously
        9:30–10:00 ET. Returns a LOCKED range, or None when the ring has
        no bars inside the window (the honest no_range skip)."""
        bars = []
        md = ctx.market_data
        try:
            # `today_bars` only — the real MarketData always has it (P.55),
            # and it is the ONE source whose bars are guaranteed to be
            # today's session (a broader fallback could rebuild a range
            # from bars that aren't OHLC-complete for the window).
            fn = getattr(md, "today_bars", None)
            if fn is None:
                return None
            bars = list(fn(symbol) or [])
        except Exception as e:  # noqa: BLE001 — reconstruction is best-effort
            log.debug("orb.range_rebuild_err", symbol=symbol, err=str(e))
            return None
        state: OpeningRange | None = None
        for b in bars:
            try:
                ts_et = self._to_et(b.ts)
            except Exception:  # noqa: BLE001
                continue
            if ts_et.date() != today:
                continue
            if not (or_start <= ts_et < or_end):
                continue
            if state is None:
                state = OpeningRange(symbol=symbol, trading_date=today)
            state.high = max(state.high, float(b.high))
            state.low = min(state.low, float(b.low))
        # P.97 review [7] — return UNLOCKED; the caller locks only once a
        # grace past the window guarantees the final 09:55 bucket landed.
        return state

    def _get_or_create_state(
        self, symbol: str, today: date
    ) -> OpeningRange:
        state = self._orb.get(symbol)
        if state is None or state.trading_date != today:
            state = OpeningRange(symbol=symbol, trading_date=today)
            self._orb[symbol] = state
        return state

    @staticmethod
    def _to_et(ts: datetime) -> datetime:
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=UTC)
        return ts.astimezone(ET)

    def _median_spread_bps(
        self, symbol: str, ctx: PlatformCtx
    ) -> float | None:
        md = ctx.market_data
        get_spread = getattr(md, "median_spread_bps", None)
        if get_spread is None:
            return None
        try:
            return float(get_spread(symbol))
        except Exception:
            return None

    # ─────────────────────── observability ───────────────────────

    def health(self) -> dict[str, object]:
        return {
            "id": self.id,
            "last_emit_at": (
                self.last_emit_at.isoformat() if self.last_emit_at else None
            ),
            "n_emitted": self.n_emitted,
            "n_open": self.n_open,
            "errors_24h": self.errors_24h,
            "active_ranges": sum(
                1 for s in self._orb.values() if s.locked and s.is_valid
            ),
            "tracked_symbols": len(self.universe),
        }
