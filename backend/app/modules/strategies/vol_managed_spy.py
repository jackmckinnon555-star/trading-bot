"""VOL_MANAGED_SPY_BT — R-004 of the P.84 weekly research cadence.
P.95 research round. **BACKTEST-ONLY.**

Pre-registered in `docs/RESEARCH_LOG.md` on 2026-07-21, BEFORE any run.
The constants below ARE that registration; they were never adjusted after
seeing a result. Verbatim spec:

    Economic rationale: volatility-managed portfolios (Moreira & Muir,
      JF 2017) - scaling equity exposure inversely to realized variance
      raised Sharpe across every major factor they tested; economically
      it harvests the volatility-timing wedge (variance is persistent,
      returns are not).
    Universe: SPY only.
    Entry/exit: hold SPY sized to `min(1, target_var / realized_var)`
      where realized_var = trailing 21-day variance and target_var = its
      10-year median; rebalance only when the target weight moves >= 20%
      (trade-suppression band -> monthly-ish turnover). Implemented in the
      harness as position-resize events.
    Bracket: none (always-in-the-index with scaled size); the
      account-level breaker/throttle machinery is the risk control.
    Expected turnover: ~8-15 resizes/year.
    Harness: daily replay, 15-year window (covers 2 vol regimes).

WHY THIS IS NOT A `StrategyBase`: R-004 has no bracket and no discrete
round-trip. It is a continuously-held position whose SIZE changes. The
bracket-replay engine cannot express that, so this module exposes the
weight path as pure functions and `scripts/backtest.py` drives them
directly - the same precedent as `OVERNIGHT_DRIFT`'s close->open path and
the bespoke `pairs_replay`. It is deliberately absent from
`registry._build_suite`; its runtime id carries a `_BT` suffix distinct
from every live strategy id so its backtest can never join to (or
pollute) a live track record.

SPEC READINGS CHOSEN (recorded here BEFORE the run; each is the
conservative reading - fewer resizes, never the flattering one):

  R1. "trailing 21-day variance" -> the population variance of the last
      21 DAILY SIMPLE returns, computed from closes up to and including
      the PRIOR session. The weight applied to day t's return is knowable
      at the close of t-1; no bar contributes to the weight that scales
      it. This is the no-lookahead reading.
  R2. "rebalance only when the target weight moves >= 20%" -> a RELATIVE
      band: resize when `|w_target - w_held| / w_held >= 0.20`. The
      literal reading of "moves >= 20%". The first entry (from no
      position) always executes.
  R3. "target_var = its 10-year median" -> the median of the trailing
      2520 TRADING-DAY realized-variance observations ending at t-1 - a
      rolling, point-in-time median. Using the whole sample's median
      would leak the future into every weight; a rolling median is the
      only honest form. The strategy therefore does not trade until a
      full 10 years of variance history exists, which is why the harness
      loads ~25 years of SPY and measures only the last 15.
  R4. "min(1, ...)" -> the weight is CAPPED at 1.0 (no leverage), and
      floored at 0.0. Moreira-Muir's unconstrained version scales above
      1x in calm regimes; capping is strictly the lower-risk reading and
      is what the spec registered.
  R5. The spec registers NO stop and NO target ("Bracket: none"). The
      replay therefore models no bracket; the only exposure control is
      the weight itself.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass

TRADING_DAYS_PER_YEAR = 252


# ───────────────────────── config ─────────────────────────


@dataclass(slots=True)
class VolManagedSpyConfig:
    symbol: str = "SPY"
    var_lookback: int = 21                 # trailing 21-day variance (R1)
    target_median_days: int = 2520         # 10 years of trading days (R3)
    rebalance_band: float = 0.20           # relative move that triggers (R2)
    max_weight: float = 1.0                # min(1, ...) - no leverage (R4)
    # P.98 C — the recycle horizon, in days. R-004 registers NO hold, so the
    # 7-day platform cap has been doing the recycling (a full round-trip
    # roughly weekly — turnover the bracket-less backtest never paid). Now
    # that a MULTI_DAY strategy may keep a registered hold up to 35 days,
    # this stays at 7 by DEFAULT: raising it is an operator opt-in
    # (`settings.vms_max_hold_days`), never an automatic re-parameterisation
    # of a probe whose recorded verdict is NO_EDGE.
    max_hold_days: int = 7


# ───────────────────────── pure math ─────────────────────────


def daily_simple_returns(closes: list[float]) -> list[float]:
    """Daily simple returns; `len(out) == len(closes) - 1`.

    A non-positive close makes the whole series unusable rather than
    silently producing a garbage return, so callers get None-ish
    behaviour via an empty list instead of a fabricated number.
    """
    if len(closes) < 2:
        return []
    out: list[float] = []
    for i in range(1, len(closes)):
        prev = closes[i - 1]
        if prev <= 0:
            return []
        out.append(closes[i] / prev - 1.0)
    return out


def realized_variance(returns: list[float], lookback: int) -> float | None:
    """Population variance of the trailing `lookback` daily returns (R1).

    Returns None when there are fewer than `lookback` observations - the
    strategy is not yet armed, rather than measured on a short window.
    """
    if lookback <= 1 or len(returns) < lookback:
        return None
    window = returns[-lookback:]
    return statistics.pvariance(window)


def target_weight(realized_var: float, target_var: float, *, max_weight: float) -> float:
    """`min(max_weight, target_var / realized_var)`, floored at 0 (R4)."""
    if realized_var <= 0:
        # A dead-flat 21-day window: variance timing has nothing to say.
        # Hold the cap rather than divide by zero.
        return max_weight
    return max(0.0, min(max_weight, target_var / realized_var))


def should_resize(held: float, target: float, band: float) -> bool:
    """Relative trade-suppression band (R2).

    The first entry (held == 0) always executes; thereafter the target
    must move at least `band` RELATIVE to what is currently held.
    """
    if held <= 0.0:
        return target > 0.0
    # `>= band` with a float tolerance: an EXACT 20% move (0.50 -> 0.60)
    # computes as 0.19999999999999996 in binary floating point and would
    # otherwise be silently rejected, quietly making the registered band
    # 20.000000001%. The tolerance errs toward MORE resizes (more cost),
    # never fewer.
    return abs(target - held) / held >= band - 1e-12


# ───────────────────────── weight path ─────────────────────────


@dataclass(slots=True)
class WeightPoint:
    """The state that applies to ONE session of the replay."""

    index: int          # index into the closes series
    held_weight: float  # weight held THROUGH this session's return
    target_weight: float
    realized_var: float
    target_var: float
    resized: bool       # True when this session opened with a resize


def weight_path(
    closes: list[float], cfg: VolManagedSpyConfig | None = None
) -> list[WeightPoint]:
    """The point-in-time held-weight series.

    For each session `t` (index into `closes`), the weight was decided at
    the close of `t-1` from returns and variances that end at `t-1` (R1,
    R3). Sessions before the strategy is armed - fewer than
    `var_lookback` returns, or fewer than `target_median_days` variance
    observations - are omitted entirely rather than traded on a short
    window.
    """
    cfg = cfg or VolManagedSpyConfig()
    rets = daily_simple_returns(closes)
    if not rets:
        return []

    # Rolling realized variance. `var_at[j]` is the variance of the 21
    # returns ending at rets[j] - i.e. knowable at the close of the
    # session that produced rets[j] (which is closes index j+1).
    lb = cfg.var_lookback
    var_at: list[float | None] = []
    for j in range(len(rets)):
        # Bounded window slice: the trailing `lb` returns ending at j.
        # (Slicing the whole prefix here would make the path O(n^2).)
        start = j + 1 - lb
        var_at.append(
            realized_variance(rets[start : j + 1], lb) if start >= 0 else None
        )

    out: list[WeightPoint] = []
    held = 0.0
    observed: list[float] = []  # realized-variance history, for the median

    for j, v in enumerate(var_at):
        if v is None:
            continue
        observed.append(v)
        # `v` is knowable at close of session index j+1 in `closes`; it
        # therefore governs the NEXT session, index j+2.
        t = j + 2
        if t >= len(closes):
            break
        if len(observed) < cfg.target_median_days:
            continue  # not yet armed (R3)
        tgt_var = statistics.median(observed[-cfg.target_median_days:])
        tgt_w = target_weight(v, tgt_var, max_weight=cfg.max_weight)
        resized = should_resize(held, tgt_w, cfg.rebalance_band)
        if resized:
            held = tgt_w
        if held <= 0.0:
            continue
        out.append(
            WeightPoint(
                index=t,
                held_weight=held,
                target_weight=tgt_w,
                realized_var=v,
                target_var=tgt_var,
                resized=resized,
            )
        )
    return out


# ───────────────────────── harness handle ─────────────────────────


class VolManagedSpyStrategy:
    """A CLI handle for the backtest harness - NOT a live `StrategyBase`.

    It carries only the identity, universe and config the replay driver
    needs. It deliberately implements no `emit_proposals`: R-004 has no
    bracket and no discrete proposal, and it is never registered in
    `registry._build_suite`.
    """

    id = "VOL_MANAGED_SPY_BT"
    timeframe = "MULTI_DAY"

    def __init__(self, config: VolManagedSpyConfig | None = None) -> None:
        self.config = config or VolManagedSpyConfig()
        self.universe: list[str] = [self.config.symbol]


# ═══════════════════ P.97 C2 — the LIVE probe adapter ═══════════════════


def live_target_weight(
    closes: list[float], cfg: VolManagedSpyConfig | None = None
) -> tuple[float | None, str]:
    """Point-in-time target weight from a chronological daily-close
    series ENDING AT THE PRIOR SESSION (the caller must have dropped
    today's partial bar — the R1 no-lookahead reading).

    Reuses the `_BT` math verbatim (`daily_simple_returns`,
    `realized_variance`, `target_weight` — pinned by the existing
    backtest tests). Returns (weight, "ok") when armed, else
    (None, reason). Armed = a full `var_lookback` return window AND
    `target_median_days` rolling variance observations (R3: the
    strategy does not trade on a short median window).
    """
    cfg = cfg or VolManagedSpyConfig()
    rets = daily_simple_returns(closes)
    if not rets:
        return None, "unusable close series"
    lb = cfg.var_lookback
    if len(rets) < lb:
        return None, f"only {len(rets)} daily returns (<{lb})"
    var_series: list[float] = []
    for j in range(lb - 1, len(rets)):
        v = realized_variance(rets[j + 1 - lb: j + 1], lb)
        if v is not None:
            var_series.append(v)
    if len(var_series) < cfg.target_median_days:
        return None, (
            f"only {len(var_series)} variance observations "
            f"(<{cfg.target_median_days} — needs ~10y of daily history)"
        )
    v_now = var_series[-1]
    tgt_var = statistics.median(var_series[-cfg.target_median_days:])
    return target_weight(v_now, tgt_var, max_weight=cfg.max_weight), "ok"


def _et_zone():
    from zoneinfo import ZoneInfo

    return ZoneInfo("America/New_York")


from app.modules.strategies.base import StrategyBase  # noqa: E402


class VolManagedSpyLiveProbe(StrategyBase):
    """P.97 C2 — the operator-chosen LIVE (paper) probe of R-004, built
    as a resize-style adapter on a bracket platform.

    HONEST FRAMING (non-negotiable): the recorded backtest verdict is
    **NO_EDGE** — 3,771 sessions held, net Sharpe 0.918, DSR 0.9209,
    cost drag 0.63% (the cheapest instrument this project has ever
    measured), run 2026-08-26. BELOW the pre-registered 0.95 bar; this
    registration is NOT an edge claim. The RESEARCH_LOG's own rule
    permits probe adoption only by explicit operator choice — made on
    Sep 1 2026 ("Both now", including this adapter build). The weight
    math is the `_BT` module's verbatim (`live_target_weight` reuses
    `daily_simple_returns` / `realized_variance` / `target_weight` /
    `should_resize`, pinned by the backtest tests); parameters are the
    R-004 registration and are never tuned.

    PLATFORM ADAPTATION (documented deviations, all risk-REDUCING or
    cost-ADDING — never flattering):
      * ONE open row expresses the whole position (the platform's
        one-open-trade-per-symbol guard forbids tranches). A ≥20%
        relative weight change (the registered band, via
        `should_resize`) closes the row through the orchestrator's
        `wants_close` hook and re-enters at the new size on a later
        emit cycle — a full round-trip per resize instead of trading
        the delta (more cost than the backtest, stated honestly).
      * Every entry carries a far catastrophe stop (entry − 3× daily
        ATR(14)) because the platform bracket contract requires one;
        the registered spec has NO stop. Risk-reducing deviation.
      * `max_hold_seconds` = `config.max_hold_days` (DEFAULT 7 — the
        pre-P.98 platform cap), so the position recycles (close +
        re-enter) roughly weekly — extra turnover the bracket-less
        backtest did not pay. P.98 C lets a MULTI_DAY strategy keep a
        longer registered hold, but R-004 registers none, so this stays
        at 7 days unless the operator raises `vms_max_hold_days`.
        Cost-adding,
        stated honestly in the dossier.
      * Weight → shares: target notional = weight × sleeve (0.06) ×
        account equity, emitted as `SizeHint.fixed(qty)` — the ONE
        size-hint path where the caller's exposure is honored exactly
        (the sizer's safety multipliers still apply SHRINK-only). The
        target_dollars hint was rejected: the production SmartSizer
        discards its backsolved risk pct and would size ~5× the
        intended notional off its own base risk.

    Deep history: the 10-year rolling variance median (R3) needs
    ~2,540 daily closes — far beyond the shared daily cache's ~290 —
    so the probe fetches its OWN SPY history once per ET day via the
    market-data facade's yfinance client (keyless, one symbol). Today's
    partial bar is dropped (R1 no-lookahead). Unavailable history →
    honestly blocked, never traded on a short window.

    Restart safety: held weight + trade id persist to engine_state
    (scope-suffixed key). Accepted residual: after a restart the
    in-memory slot loses its open-trade refs, so a resize-triggered
    close resumes only when the row recycles via max-hold (≤7 days);
    the position stays fully managed (stop + max-hold sweep) throughout.
    """

    id = "VOL_MANAGED_SPY"
    # P.97 post-ship audit — the $10k validation book cannot express this
    # probe (sleeve notional 0.06 × $10k × w ≤ $600 is below one SPY share,
    # and the BaselineRunner has no lifecycle hooks for the resize adapter);
    # `registry.build_baseline_strategies` excludes it. Its REAL record
    # accrues in the primary engine.
    baseline_excluded = True
    sleeve_pct = 0.06
    timeframe = "MULTI_DAY"
    requires = ["alpaca"]

    _RESIZE_REASON = "VMS_RESIZE"
    # ~12.5 calendar years of lookback so ~2,540 trading closes arrive
    # even across market holidays.
    _FETCH_LOOKBACK_DAYS = 4_550
    _FETCH_RETRY_S = 1_800  # failed deep fetch → retry every 30 min

    def __init__(
        self, *, config: VolManagedSpyConfig | None = None
    ) -> None:
        super().__init__()
        self.config = config or VolManagedSpyConfig()
        self.universe: list[str] = [self.config.symbol]
        # position state (persisted)
        self._held_weight: float = 0.0
        self._own_trade_id: int | None = None
        self._pending_weight: float | None = None
        self._resize_pending: bool = False
        # deep-history cache
        self._closes: list[float] = []
        self._closes_asof: str | None = None   # ET date the fetch is for
        self._last_fetch_at = None
        # daily gating
        self._last_entry_attempt: str | None = None
        self._last_resize_check: str | None = None

    @property
    def _state_key(self) -> str:
        return f"strategy_{self.id}_vms_state{self._state_key_suffix()}"

    async def _persist_state(self, ctx) -> None:
        repo = getattr(ctx, "engine_state_repo", None)
        if repo is None:
            return
        try:
            await repo.set(self._state_key, {
                "held_weight": float(self._held_weight),
                "trade_id": self._own_trade_id,
            })
        except Exception:
            pass

    async def _load_state(self, ctx) -> None:
        repo = getattr(ctx, "engine_state_repo", None)
        if repo is None:
            return
        try:
            v = await repo.get(self._state_key)
        except Exception:
            return
        if isinstance(v, dict):
            try:
                self._held_weight = float(v.get("held_weight") or 0.0)
                tid = v.get("trade_id")
                self._own_trade_id = int(tid) if tid is not None else None
            except (TypeError, ValueError):
                pass

    # ── lifecycle ──

    async def warmup(self, ctx) -> None:
        await self._load_state(ctx)

    async def refresh_params(self, ctx) -> None:
        # Probe parameters are the R-004 registration — no tuning surface.
        return None

    async def on_fill(self, fill, ctx) -> None:
        # Adopt the pending weight on the ENTRY fill only.
        if getattr(fill, "leg", None) not in (None, "entry"):
            return
        if str(getattr(fill, "side", "BUY")).upper() != "BUY":
            return
        if self._pending_weight is not None:
            self._held_weight = self._pending_weight
            self._pending_weight = None
            await self._persist_state(ctx)

    async def on_close(self, trade, ctx) -> None:
        self._held_weight = 0.0
        self._own_trade_id = None
        self._resize_pending = False
        await self._persist_state(ctx)

    async def on_intraday_tick(self, trade, ctx) -> None:
        # Sight our own open row (the fill callback has no trade id).
        # P.97 post-ship audit — PERSIST the sighted id: it was learned here
        # but only `on_fill` persisted (with the id still None), so after a
        # restart the probe read its own SPY row as "held by another
        # strategy" and stood aside for the position's whole life.
        try:
            if str(getattr(trade, "symbol", "")).upper() == self.config.symbol:
                new_id = int(getattr(trade, "id"))
                if new_id != self._own_trade_id:
                    self._own_trade_id = new_id
                    await self._persist_state(ctx)
        except Exception:
            pass

    async def wants_close(self, trade, ctx):
        """Consulted by the orchestrator per open trade (P.97 C2 hook).
        Returns the close reason when a resize is pending."""
        if not self._resize_pending:
            return None
        if str(getattr(trade, "symbol", "")).upper() != self.config.symbol:
            return None
        return self._RESIZE_REASON

    # ── deep history ──

    async def _refresh_closes(self, ctx, today_et: str) -> str | None:
        """Ensure `self._closes` ends at the PRIOR session for `today_et`.
        Returns None when fresh, else a block reason."""
        from datetime import UTC, date, datetime

        if self._closes_asof == today_et and self._closes:
            return None
        now = datetime.now(UTC)
        if (
            self._last_fetch_at is not None
            and (now - self._last_fetch_at).total_seconds()
            < self._FETCH_RETRY_S
        ):
            return "deep history unavailable (retry pending)"
        self._last_fetch_at = now
        md = getattr(ctx, "market_data", None)
        yf = getattr(md, "yfinance", None) if md is not None else None
        if yf is None:
            return "no yfinance client for deep history"
        try:
            rows_by_sym = await yf.daily(
                [self.config.symbol],
                lookback_days=self._FETCH_LOOKBACK_DAYS,
            )
            rows = (rows_by_sym or {}).get(self.config.symbol) or []
        except Exception as e:
            return f"deep history fetch failed ({type(e).__name__})"
        today = date.fromisoformat(today_et)
        closes: list[float] = []
        for r in rows:
            ts = r.get("ts") if isinstance(r, dict) else getattr(r, "ts", None)
            close = (
                r.get("close") if isinstance(r, dict)
                else getattr(r, "close", None)
            )
            if ts is None or close is None:
                continue
            try:
                d = ts.date() if hasattr(ts, "date") else date.fromisoformat(
                    str(ts)[:10]
                )
            except Exception:
                continue
            # R1 no-lookahead: drop today's (possibly partial) bar.
            if d >= today:
                continue
            if float(close) > 0:
                closes.append(float(close))
        if not closes:
            return "deep history fetch returned no usable closes"
        self._closes = closes
        self._closes_asof = today_et
        return None

    # ── the emit cycle ──

    async def emit_proposals(self, ctx):
        from datetime import time as dtime

        from app.modules.strategies.base import (
            BracketSpec,
            SizeHint,
            TradeProposal,
        )
        from app.modules.strategies.rsi2_reversion import _daily_atr

        cfg = self.config
        t = self.begin_tick_thoughts()
        try:
            now_et = ctx.now.astimezone(_et_zone())
            if not (dtime(10, 0) <= now_et.time() <= dtime(15, 55)):
                t.block("outside the resize window")
                return
            today = now_et.date().isoformat()

            reason = await self._refresh_closes(ctx, today)
            if reason is not None:
                t.block(reason)
                return
            tgt_w, why = live_target_weight(self._closes, cfg)
            if tgt_w is None:
                t.block(f"not armed — {why}")
                return

            open_positions = getattr(ctx, "open_positions", None) or {}
            spy_open = cfg.symbol in open_positions

            # Reconcile: our row closed out from under us (stop /
            # max-hold recycle / manual) → we are flat again.
            if self._own_trade_id is not None and not spy_open:
                self._held_weight = 0.0
                self._own_trade_id = None
                self._resize_pending = False
                await self._persist_state(ctx)

            if self._own_trade_id is not None and spy_open:
                # P.97 post-ship audit — adopt the pending weight the moment
                # our OWN row is sighted. `_held_weight` used to be set ONLY
                # from `on_fill`, which never fires on the operator's shared
                # paper account (its trade-updates stream is dead — P.80;
                # fills arrive via the reconciler's REST sync, which does not
                # call on_fill). The band check then ran against held=0 and
                # CLOSED the entry a tick after submit, every day: a daily
                # cancel/round-trip churn with zero exposure and a fake
                # VMS_RESIZE record. The sighted row proves the order was
                # submitted; if it never fills the reconciler cancels it and
                # the flat branch re-arms tomorrow.
                if self._pending_weight is not None:
                    self._held_weight = self._pending_weight
                    self._pending_weight = None
                    await self._persist_state(ctx)
                    t.block(
                        f"entry sighted — holding weight "
                        f"{self._held_weight:.3f} (adopted; band check "
                        "resumes next session)"
                    )
                    return
                # Holding: once per day, check the registered band.
                if self._resize_pending:
                    t.block(
                        f"resize pending — close requested, target weight "
                        f"{tgt_w:.3f}"
                    )
                    return
                if self._last_resize_check == today:
                    t.block(
                        f"holding weight {self._held_weight:.3f} "
                        f"(target {tgt_w:.3f}; today's band check done)"
                    )
                    return
                self._last_resize_check = today
                if should_resize(
                    self._held_weight, tgt_w, cfg.rebalance_band
                ):
                    self._resize_pending = True
                    t.block(
                        f"RESIZE {self._held_weight:.3f} → {tgt_w:.3f} "
                        f"(≥{cfg.rebalance_band:.0%} band) — closing to "
                        f"re-enter"
                    )
                else:
                    t.block(
                        f"holding weight {self._held_weight:.3f} — target "
                        f"{tgt_w:.3f} inside the {cfg.rebalance_band:.0%} band"
                    )
                return

            # Flat.
            if spy_open:
                t.block(
                    f"{cfg.symbol} held by another strategy — the platform "
                    "allows one open row per symbol; standing aside"
                )
                return
            if tgt_w <= 0.0:
                t.block("target weight 0 — variance too high vs target")
                return
            if self._last_entry_attempt == today:
                t.block("today's entry attempt already made")
                return

            md = getattr(ctx, "market_data", None)
            bars = (
                md.daily_bars_cached(cfg.symbol, 20) if md is not None else []
            )
            atr = _daily_atr(bars, 14)
            close = float(self._closes[-1])
            if atr is None or atr <= 0:
                t.block("no usable daily ATR for the catastrophe stop")
                return
            equity = float(getattr(ctx, "equity", 0.0) or 0.0)
            # P.97 post-ship audit — size from the DESIGN sleeve (class
            # attr). The orchestrator's fixed-qty path multiplies by the
            # instance/design ratio itself (sleeve / throttle / probation),
            # so reading the mutated INSTANCE sleeve here applied every cut
            # TWICE (a 50% sleeve cut yielded a 25% position).
            design_sleeve = float(
                getattr(type(self), "sleeve_pct", self.sleeve_pct) or self.sleeve_pct
            )
            notional = tgt_w * design_sleeve * equity
            # The weight must FAITHFULLY control exposure. The
            # target_dollars hint is UNRELIABLE on the production path:
            # the orchestrator backsolves it into a risk_pct that the
            # SmartSizer (production default) then DISCARDS — it sizes
            # from its own fixed base risk against the wide 3×ATR stop,
            # which here would build ~5× the intended notional and
            # ignore the weight entirely. The fixed_qty path is the
            # faithful expression: the caller-computed qty is honored
            # and the safety multipliers (sleeve / micro-throttle /
            # probation) still apply SHRINK-ONLY.
            qty = int(notional / close) if close > 0 else 0
            if qty < 1:
                t.block(
                    f"target notional ${notional:.0f} < one share "
                    f"(${close:.2f})"
                )
                return
            stop = close - 3.0 * atr
            target = close + 20.0 * atr  # non-binding (R5 precedent)
            if stop <= 0 or stop >= close or target <= close:
                t.block("degenerate bracket")
                return

            self._last_entry_attempt = today
            self._pending_weight = tgt_w
            self.last_emit_at = ctx.now
            self.n_emitted += 1
            t.emit(
                cfg.symbol,
                f"{cfg.symbol} BUY weight {tgt_w:.3f} "
                f"({qty} sh ≈ ${qty * close:.0f}) — vol-managed exposure",
            )
            yield TradeProposal(
                strategy_id=self.id,
                tenant_id=ctx.tenant_id,
                symbol=cfg.symbol,
                side="BUY",
                size_hint=SizeHint.fixed(qty),
                bracket=BracketSpec(
                    entry_price=close,
                    stop_price=round(stop, 4),
                    target_price=round(target, 4),
                    # P.98 C — the recycle horizon (default 7 d = the
                    # pre-P.98 platform cap; operator-raisable via
                    # settings.vms_max_hold_days). Stated honestly in the
                    # class docstring + dossier.
                    max_hold_seconds=int(cfg.max_hold_days) * 86_400,
                    stop_limit_offset_bps=50.0,
                ),
                rationale=(
                    f"volmanaged BUY {cfg.symbol} weight={tgt_w:.4f} "
                    f"notional={notional:.0f} close={close:.2f} "
                    f"atr={atr:.2f} stop={stop:.2f}"
                ),
                confidence=0.55,
                proposed_at=ctx.now,
                extra={
                    "target_weight": tgt_w,
                    "held_weight": self._held_weight,
                    "daily_atr": atr,
                    "probe": "R-004",
                },
            )
        finally:
            self.end_tick_thoughts(t)

    def health(self) -> dict:
        return {
            "id": self.id,
            "last_emit_at": (
                self.last_emit_at.isoformat() if self.last_emit_at else None
            ),
            "n_emitted": self.n_emitted,
            "n_open": self.n_open,
            "errors_24h": self.errors_24h,
            "held_weight": self._held_weight,
            "resize_pending": self._resize_pending,
        }
