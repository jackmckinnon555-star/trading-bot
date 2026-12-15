"""EarningsShortVolStrategy — sell defined-risk credit spreads ~24h
before earnings; capture IV crush after the announcement.

Per pivot plan §P.1.1 (Gao-Xing-Zhang 2018 RFS) + §P.13.5 / §P.D.

Mechanics (simplified to match the docs the operator has read):

  1. Read `ctx.finnhub.earnings_calendar()` for the next 24h window.
  2. For each upcoming announcement, fetch the option chain via
     `ctx.market_data.alpaca.get_option_chain_snapshot(...)`.
  3. Pick a defined-risk credit spread at ~±1σ implied move (from
     ATM IV) — call credit spread above current price, put credit
     spread below. Iron condor when both sides have acceptable credit.
  4. Size with `OptionsSizer.size(...)`: max-loss capped at
     `risk_per_trade_pct * equity`.
  5. Emit a `TradeProposal` with `extra` carrying the leg list (so
     the executor / paper / live broker can submit a multi-leg order).
  6. `requires_hitl=True` on first 30 days of live (per pivot plan
     §P.D risk policy).

Hard rule per pivot plan: close all legs by 14:00 ET on expiry day.
This strategy emits `extra={"close_by_et": "14:00"}` so the executor
can enforce.

Capability gates:
  - `requires=["alpaca", "finnhub", "options_chain"]` — the strategy
    refuses to register without all three.

The strategy is INTENTIONALLY simple — the prop value is the wrapper
around CostModel + SmartSizer + HITL + audit chain. The actual
edge in retail short-vol is documented (Gao-Xing-Zhang 2018) and
fully exhausted by the time it makes the academic press, so we are
NOT chasing alpha here — we are building the *infrastructure* that
makes the strategy operable + auditable.
"""
from __future__ import annotations

import math
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from datetime import time as dtime
from typing import Any
from zoneinfo import ZoneInfo

import structlog

from app.modules.market_data.models import (
    OptionLeg,
    OptionQuote,
)
from app.modules.risk.options_sizer import (
    OptionsSizer,
    OptionsSpreadInputs,
)
from app.modules.strategies.base import (
    BracketSpec,
    PlatformCtx,
    SizeHint,
    StrategyBase,
    TradeProposal,
)

log = structlog.get_logger("strategy.earnings_short_vol")
ET = ZoneInfo("America/New_York")


@dataclass(slots=True)
class EarningsShortVolConfig:
    """P.28.A.2: unfrozen so refresh_params(ctx) can hot-reload Tier-2
    overrides. Three new fields wire registry placeholders.
    """

    sleeve_pct: float = 0.10
    risk_per_trade_pct: float = 0.005
    # Width of each leg pair in strikes (default $5; adjusts per spot).
    target_width: float = 5.0
    # How far out-of-the-money the SHORT strike sits (in IV-σ units).
    short_strike_sigma: float = 1.0
    # Window before earnings to enter the spread, in hours.
    pre_earnings_window_hours: int = 24
    pre_earnings_min_hours: int = 4    # don't enter if < 4h to announcement
    requires_hitl: bool = True
    hitl_window_seconds: int = 900
    # Hard rule: flat by 14:00 ET on expiry day (per spec).
    flat_by_et: dtime = dtime(14, 0)

    # ── P.28.A.2 placeholder fields wired through ──
    # Minimum credit/width ratio for the credit spread. Trade is
    # skipped when net_credit / target_width < this ratio. Default
    # 0.20 = "at least 20% of strike width as credit" — defends
    # against picking up too-cheap spreads with poor risk/reward.
    credit_to_width_ratio_min: float = 0.20

    # Minimum IV-rank (0-100) to enter. We use `short_iv * 100` as a
    # proxy when IV-rank isn't directly exposed (raw IV is in 0-1
    # range; multiplied by 100 it's a rough rank-equivalent for
    # liquid optionable equities). When rank is unavailable, the
    # filter is a no-op (skips when 0 < threshold).
    iv_rank_floor: float = 60.0

    # Cooldown between trades on the same underlying (days). Default
    # 90d means no two trades on AAPL within 90 days regardless of
    # earnings cycle. Prevents over-concentration.
    cooldown_per_name_days: float = 90.0


class EarningsShortVolStrategy(StrategyBase):
    id = "EARNINGS_SHORT_VOL"
    sleeve_pct = 0.10
    timeframe = "EVENT_DRIVEN"
    requires = ["alpaca", "finnhub", "options_chain"]
    requires_hitl: bool = True
    hitl_window_seconds: int = 900
    # P.91 — this design trades a CALL CREDIT SPREAD (two OptionLegs). No
    # options routing exists in the platform: the single submit path builds
    # an equity BracketRequest, so its proposal (symbol=<underlying>,
    # side=SELL, SizeHint.fixed(contracts)) would reach the broker as a
    # NAKED EQUITY SHORT of N=contracts SHARES through an earnings print.
    # The registry keeps it DISABLED (all modes) and the orchestrator
    # refuses its proposals before the HITL park until routing exists.
    requires_options_routing: bool = True

    def __init__(
        self,
        *,
        config: EarningsShortVolConfig | None = None,
        sizer: OptionsSizer | None = None,
    ) -> None:
        super().__init__()
        self.config = config or EarningsShortVolConfig()
        self.sleeve_pct = self.config.sleeve_pct
        self.requires_hitl = self.config.requires_hitl
        self.hitl_window_seconds = self.config.hitl_window_seconds
        self.sizer = sizer or OptionsSizer()
        # Per-symbol dedupe so we don't send the same earnings event
        # through twice when the calendar refreshes.
        self._fired_earnings: set[str] = set()
        # P.28.A.2 — per-symbol cooldown tracker. Maps symbol → last
        # fire UTC datetime. Consulted in emit_proposals so we don't
        # double-trade a name within `cooldown_per_name_days`.
        self._last_fire_per_symbol: dict[str, datetime] = {}

    # ─────────────────────── lifecycle ───────────────────────

    async def refresh_params(self, ctx: PlatformCtx) -> None:
        """P.28.A1.5 + A.2 — hot-reload Tier-2 overrides into config."""
        await self._apply_tuned_overrides_if_changed(ctx, config=self.config)

    async def warmup(self, ctx: PlatformCtx) -> None:
        if ctx.finnhub is None:
            log.warning("earnings_short_vol.warmup_no_finnhub")

    # ─────────────────────── emit ───────────────────────

    async def emit_proposals(
        self, ctx: PlatformCtx
    ) -> AsyncIterator[TradeProposal]:
        # P.51 — thought trace: t MUST stay a local (both engines tick
        # this same instance); the finally records the per-tick summary.
        t = self.begin_tick_thoughts()
        try:
            # P.45.B1 — no longer hard-exit when Finnhub is absent: in
            # keyless DEMO `_upcoming_earnings` falls back to a yfinance
            # earnings calendar. The strategy still needs a broker with an
            # options surface (the DemoBroker provides a synthetic one).
            broker = self._broker_from_ctx(ctx)
            if broker is None or not getattr(
                broker, "supports_options", False
            ):
                t.block("no options-capable broker wired")
                return

            # `_upcoming_earnings` records the empty-tick block itself
            # ("earnings calendar unavailable" on fetch error, otherwise
            # "no earnings events in window").
            events = await self._upcoming_earnings(ctx, t=t)
            for ev in events:
                t.scanned(1)
                symbol = (ev.get("symbol") or "").upper()
                if not symbol:
                    t.skip(
                        None,
                        "no_symbol",
                        "earnings event with empty symbol skipped "
                        f"(date={ev.get('date')})",
                    )
                    continue
                event_key = f"{symbol}:{ev.get('date')}"
                if event_key in self._fired_earnings:
                    t.skip(
                        symbol,
                        "dedupe",
                        f"{symbol} earnings on {ev.get('date')} already "
                        "traded this cycle",
                    )
                    continue

                # P.28.A.2 — per-name cooldown gate. Skip when this symbol
                # was traded within `cooldown_per_name_days` regardless of
                # earnings cycle. Prevents over-concentration.
                last_fire = self._last_fire_per_symbol.get(symbol)
                if last_fire is not None:
                    age_days = (ctx.now - last_fire).total_seconds() / 86400.0
                    if age_days < self.config.cooldown_per_name_days:
                        t.skip(
                            symbol,
                            "cooldown",
                            f"{symbol} in per-name cooldown — last traded "
                            f"{age_days:.1f}d ago (need "
                            f"{self.config.cooldown_per_name_days:.0f}d)",
                        )
                        continue

                proposal = await self._build_proposal_for_symbol(
                    symbol, ev, ctx, broker, t=t
                )
                if proposal is None:
                    continue
                self._fired_earnings.add(event_key)
                self._last_fire_per_symbol[symbol] = ctx.now
                self.last_emit_at = ctx.now
                self.n_emitted += 1
                short_iv = proposal.extra.get("short_iv")
                iv_txt = (
                    f"IV rank ~{float(short_iv) * 100.0:.0f}"
                    if isinstance(short_iv, (int, float)) and short_iv > 0
                    else "IV rank n/a"
                )
                t.emit(
                    symbol,
                    f"{symbol} short-vol "
                    f"{proposal.extra.get('spread_kind', 'spread')} — "
                    f"{iv_txt}, credit ratio OK, "
                    f"{proposal.extra.get('contracts')} contract(s)",
                )
                yield proposal
        finally:
            self.end_tick_thoughts(t)

    # ─────────────────────── earnings calendar wrapper ───────────────────────

    async def _upcoming_earnings(
        self, ctx: PlatformCtx, t: Any | None = None
    ) -> list[dict[str, Any]]:
        """Pull earnings within the strategy's pre-earnings window.

        Finnhub's `earnings_calendar` accepts ISO date range. We pull a
        slightly wider window than `pre_earnings_window_hours` so events
        announcing within the next ~36h are covered.

        P.51 — `t` is the per-tick TickThoughts (optional; explicit
        param, never on `self`). When the result is empty this helper
        records the whole-tick block so emit_proposals can distinguish
        "calendar broken" from "genuinely no events".
        """
        now = ctx.now
        from_d = now.date()
        to_d = (now + timedelta(hours=48)).date()
        events: list[Any] = []
        calendar_error = False
        calendar_source: str | None = None
        # P.55 — lifespan ALWAYS constructs a FinnhubClient (keyless →
        # every call silently returns None), so `is not None` alone
        # routed keyless operators into a branch that yields zero
        # events forever and reported the misleading "no earnings
        # events in window". Route by `enabled` instead.
        finnhub_usable = ctx.finnhub is not None and getattr(
            ctx.finnhub, "enabled", True
        )
        if finnhub_usable:
            calendar_source = "finnhub"
            try:
                events = await ctx.finnhub.earnings_calendar(
                    from_date=from_d.isoformat(),
                    to_date=to_d.isoformat(),
                ) or []
            except Exception as e:
                log.warning("earnings_short_vol.calendar_err", err=str(e))
                events = []
                calendar_error = True
        else:
            # P.45.B1 — keyless: fall back to the yfinance earnings
            # calendar over the DEMO universe (best-effort; empty on
            # most days — earnings are sparse).
            yf = getattr(ctx.market_data, "yfinance", None)
            if yf is not None and hasattr(yf, "earnings_calendar"):
                calendar_source = "yfinance"
                try:
                    from app.modules.strategies.momentum_demo import (
                        _DEMO_UNIVERSE,
                    )

                    events = await yf.earnings_calendar(list(_DEMO_UNIVERSE))
                except Exception as e:
                    log.warning(
                        "earnings_short_vol.yf_calendar_err", err=str(e)
                    )
                    events = []
                    calendar_error = True

        out: list[dict[str, Any]] = []
        for raw in events or []:
            if not isinstance(raw, dict):
                continue
            sym = raw.get("symbol")
            ts = self._parse_event_dt(raw)
            if sym is None or ts is None:
                continue
            hours_to_event = (ts - now).total_seconds() / 3600.0
            if (
                self.config.pre_earnings_min_hours
                <= hours_to_event
                <= self.config.pre_earnings_window_hours
            ):
                out.append({
                    **raw,
                    "_event_dt": ts,
                    "_hours_to_event": hours_to_event,
                })
        if t is not None and not out:
            if calendar_error:
                t.block("earnings calendar unavailable")
            elif calendar_source is None:
                t.block(
                    "earnings calendar unavailable — no Finnhub key and "
                    "no yfinance fallback"
                )
            else:
                t.block(f"no earnings events in window ({calendar_source})")
        return out

    @staticmethod
    def _parse_event_dt(raw: dict[str, Any]) -> datetime | None:
        """Best-effort parse of Finnhub's earnings-calendar entry shape.

        Finnhub returns `{"date": "YYYY-MM-DD", "hour": "amc"|"bmo"|...}`.
        We map BMO → 09:00 ET, AMC → 16:00 ET, default mid-day.
        """
        date_raw = raw.get("date")
        if not date_raw:
            return None
        try:
            base = datetime.strptime(str(date_raw), "%Y-%m-%d")
        except ValueError:
            return None
        hour_raw = (raw.get("hour") or "").lower()
        if "bmo" in hour_raw or hour_raw == "before":
            t = dtime(9, 0)
        elif "amc" in hour_raw or hour_raw == "after":
            t = dtime(16, 0)
        else:
            t = dtime(12, 0)
        et = datetime.combine(base.date(), t, tzinfo=ET)
        return et.astimezone(UTC)

    # ─────────────────────── proposal construction ───────────────────────

    async def _build_proposal_for_symbol(
        self,
        symbol: str,
        event: dict[str, Any],
        ctx: PlatformCtx,
        broker: Any,
        t: Any | None = None,
    ) -> TradeProposal | None:
        # P.51 — `t` is the per-tick TickThoughts (optional; explicit
        # param, never on `self`) so per-symbol gate failures here show
        # up in the thought trace.
        # Fetch chain.
        try:
            chain = await broker.get_option_chain_snapshot(symbol)
        except Exception as e:
            log.warning(
                "earnings_short_vol.chain_err", symbol=symbol, err=str(e)
            )
            if t is not None:
                t.skip(
                    symbol,
                    "chain",
                    f"{symbol} option chain fetch failed: {e}",
                )
            return None
        if not chain:
            if t is not None:
                t.skip(symbol, "chain", f"{symbol} option chain empty")
            return None

        # Spot price comes from the broker's last_price cache when present;
        # fall back to mid of the closest near-the-money contract.
        spot = self._infer_spot(symbol, chain, ctx, broker)
        if spot <= 0:
            if t is not None:
                t.skip(symbol, "spot", f"{symbol} could not infer spot price")
            return None

        # Pick legs.
        cfg = self.config
        legs, net_credit, spread_kind, short_iv = self._pick_call_credit_spread(
            chain, spot=spot, target_width=cfg.target_width,
            short_sigma=cfg.short_strike_sigma,
        )
        if legs is None:
            if t is not None:
                t.skip(
                    symbol,
                    "legs",
                    f"{symbol} no viable {spread_kind} legs in chain",
                )
            return None

        # P.28.A.2 — credit/width ratio gate. Skip spreads whose
        # credit doesn't justify the strike-width risk.
        if cfg.target_width > 0:
            ratio = float(net_credit) / float(cfg.target_width)
            if ratio < cfg.credit_to_width_ratio_min:
                log.info(
                    "earnings_short_vol.skip_low_credit_ratio",
                    symbol=symbol,
                    ratio=ratio,
                    threshold=cfg.credit_to_width_ratio_min,
                )
                if t is not None:
                    t.skip(
                        symbol,
                        "credit_ratio",
                        f"{symbol} credit/width {ratio:.2f} < "
                        f"{cfg.credit_to_width_ratio_min:.2f} min "
                        f"(credit ${net_credit:.2f} on "
                        f"${cfg.target_width:.0f} width)",
                    )
                return None

        # P.28.A.2 — IV rank floor. `short_iv` from _pick_call_credit_spread
        # is raw IV (e.g. 0.45 = 45% annualized). Convert to a 0-100
        # rank-equivalent and gate. When IV unavailable (None / 0), skip
        # the filter — operator can re-tune cfg.iv_rank_floor=0 to
        # explicitly disable.
        if cfg.iv_rank_floor > 0 and short_iv is not None and short_iv > 0:
            iv_rank_proxy = float(short_iv) * 100.0
            if iv_rank_proxy < cfg.iv_rank_floor:
                log.info(
                    "earnings_short_vol.skip_low_iv_rank",
                    symbol=symbol,
                    iv_rank=iv_rank_proxy,
                    threshold=cfg.iv_rank_floor,
                )
                if t is not None:
                    t.skip(
                        symbol,
                        "iv_rank",
                        f"{symbol} IV rank {iv_rank_proxy:.0f} < "
                        f"{cfg.iv_rank_floor:.0f} floor",
                    )
                return None

        # Size.
        sized = self.sizer.size(
            OptionsSpreadInputs(
                underlying=symbol,
                spread_kind=spread_kind,
                strike_width=cfg.target_width,
                net_credit=net_credit,
                equity=ctx.equity if ctx.equity > 0 else 50_000.0,
                risk_per_trade_pct=cfg.risk_per_trade_pct,
            )
        )
        if sized is None:
            if t is not None:
                t.skip(
                    symbol,
                    "sizer",
                    f"{symbol} sizer rejected spread (credit "
                    f"${net_credit:.2f}, width ${cfg.target_width:.0f})",
                )
            return None
        if not self.sizer.edge_clears_costs(output=sized, n_legs=len(legs)):
            if t is not None:
                t.skip(
                    symbol,
                    "edge_costs",
                    f"{symbol} credit ${sized.net_credit_dollars:.0f} does "
                    f"not clear cost model for {len(legs)} legs",
                )
            return None

        # Build TradeProposal. We use SizeHint.fixed(contracts) so the
        # orchestrator's RiskSizer doesn't try to second-guess the
        # contracts count (the OptionsSizer already accounted for risk).
        rationale = (
            f"earnings short vol: sell {sized.contracts}× "
            f"{spread_kind} on {symbol}, credit ${net_credit:.2f} × "
            f"{sized.contracts * 100} = ${sized.net_credit_dollars:.0f}; "
            f"max loss ${sized.max_loss_dollars:.0f}"
        )

        # The strategy yields a TradeProposal whose `extra.legs` carries the
        # OptionLegs. The orchestrator + executor recognize this and route
        # via `submit_option_spread` instead of the equity bracket path.
        legs_for_executor = [
            self._option_leg_to_dict(leg) for leg in legs
        ]
        return TradeProposal(
            strategy_id=self.id,
            tenant_id=ctx.tenant_id,
            symbol=symbol,
            side="SELL",   # net credit
            size_hint=SizeHint.fixed(int(sized.contracts)),
            bracket=BracketSpec(
                # For options proposals the equity bracket is informational
                # only — the executor switches paths when extra.legs is set.
                entry_price=spot,
                stop_price=spot * 0.95,
                target_price=spot * 1.05,
                max_hold_seconds=24 * 3600,
            ),
            rationale=rationale,
            confidence=0.62,
            proposed_at=ctx.now,
            extra={
                "options": True,
                "spread_kind": spread_kind,
                "contracts": sized.contracts,
                "legs": legs_for_executor,
                "net_credit": net_credit,
                "net_credit_dollars": sized.net_credit_dollars,
                "max_loss_dollars": sized.max_loss_dollars,
                "short_iv": short_iv,
                "earnings_event_at": event.get("_event_dt").isoformat(),
                "close_by_et": "14:00",
                "expiration": legs[0].contract.expiration.isoformat(),
            },
        )

    # ─────────────────────── leg picker ───────────────────────

    def _pick_call_credit_spread(
        self,
        chain: dict[str, OptionQuote],
        *,
        spot: float,
        target_width: float,
        short_sigma: float,
    ) -> tuple[list[OptionLeg] | None, float, str, float | None]:
        """Pick a vertical call credit spread above current spot.

        Short strike sits ~1σ above spot; long strike `target_width`
        above the short. Returns `(legs, net_credit_per_spread, "call_credit", iv)`.
        """
        # Calls only, sorted by strike.
        calls = sorted(
            (q for q in chain.values() if q.contract.right == "call"),
            key=lambda q: q.contract.strike,
        )
        if len(calls) < 4:
            return (None, 0.0, "call_credit", None)

        # Use ATM IV as σ proxy. Daily move ≈ spot × IV × √(1/252).
        atm_iv = self._atm_iv(calls, spot=spot) or 0.35
        daily_sigma_pct = atm_iv / math.sqrt(252.0)
        target_short_strike = spot * (1.0 + short_sigma * daily_sigma_pct)

        # Find the short call closest to target_short_strike, then the long
        # call `target_width` higher.
        short_q = self._closest_strike(calls, target_short_strike)
        if short_q is None:
            return (None, 0.0, "call_credit", None)
        long_target = short_q.contract.strike + target_width
        long_q = self._closest_strike(calls, long_target)
        if long_q is None or long_q.contract.strike <= short_q.contract.strike:
            return (None, 0.0, "call_credit", None)

        # Net credit ≈ short.bid - long.ask (we sell at bid, buy at ask).
        # Use mids if either side is missing.
        short_credit = short_q.bid if short_q.bid > 0 else short_q.mid
        long_debit = long_q.ask if long_q.ask > 0 else long_q.mid
        net_credit = max(0.0, round(short_credit - long_debit, 2))

        legs = [
            OptionLeg(contract=short_q.contract, side="SELL", qty=1,
                      limit_price=short_credit),
            OptionLeg(contract=long_q.contract, side="BUY", qty=1,
                      limit_price=long_debit),
        ]
        return (legs, net_credit, "call_credit", short_q.iv)

    @staticmethod
    def _atm_iv(
        calls: list[OptionQuote], *, spot: float
    ) -> float | None:
        """Closest-to-spot call IV, if available."""
        if not calls:
            return None
        nearest = min(calls, key=lambda q: abs(q.contract.strike - spot))
        return nearest.iv

    @staticmethod
    def _closest_strike(
        chain: list[OptionQuote], target: float
    ) -> OptionQuote | None:
        if not chain:
            return None
        return min(chain, key=lambda q: abs(q.contract.strike - target))

    # ─────────────────────── helpers ───────────────────────

    @staticmethod
    def _broker_from_ctx(ctx: PlatformCtx) -> Any:
        md = ctx.market_data
        if md is None:
            return None
        return getattr(md, "alpaca", None) or md

    @staticmethod
    def _infer_spot(
        symbol: str,
        chain: dict[str, OptionQuote],
        ctx: PlatformCtx,
        broker: Any,
    ) -> float:
        # Prefer the broker's last_price cache (DemoBroker / live client).
        last_map = getattr(broker, "_last_price", None)
        if isinstance(last_map, dict):
            v = last_map.get(symbol)
            if isinstance(v, (int, float)) and v > 0:
                return float(v)
        # Fallback: synthesize from the chain — strike of the contract
        # whose mid-price is closest to ATM (least-time-value).
        if not chain:
            return 0.0
        # The strike whose call.delta ≈ 0.5 ≈ ATM. If deltas missing,
        # use median strike.
        strikes = sorted({q.contract.strike for q in chain.values()})
        if not strikes:
            return 0.0
        return float(strikes[len(strikes) // 2])

    @staticmethod
    def _option_leg_to_dict(leg: OptionLeg) -> dict[str, Any]:
        return {
            "symbol": leg.contract.occ_symbol,
            "underlying": leg.contract.underlying,
            "strike": leg.contract.strike,
            "right": leg.contract.right,
            "expiration": leg.contract.expiration.isoformat(),
            "side": leg.side,
            "qty": leg.qty,
            "limit_price": leg.limit_price,
        }

    def health(self) -> dict[str, Any]:
        return {
            **super().health(),
            "fired_count": len(self._fired_earnings),
            "requires_hitl": self.requires_hitl,
        }
