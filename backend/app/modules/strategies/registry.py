"""P.53 — single source of truth for the strategy suite.

Lifespan boot and /api/control/restart (soft_restart) MUST register the
IDENTICAL strategy set for a given mode. Before this module,
soft_restart registered 2 strategies (Momentum["AAPL"] + HelloWorld)
vs lifespan's ~10 — the "PAPER never trades / only MOMENTUM_DEMO runs"
drift bug: any runtime mode switch or credential-triggered restart left
a near-empty engine until full relaunch.

Also centralizes the universe fixes (P.53 root causes #4):
- ORB scans the 18-name _DEMO_UNIVERSE in ALL modes (the momentum
  strategies that shared this fix were retired: MOMENTUM_BASELINE in
  P.60.A, MOMENTUM_V2 in P.84).
- PAIRS_STAT_ARB uses the demo universe in DEMO **and PAPER** (the
  Russell-2000 fixture is not bundled in the exe, so PAPER hit the same
  empty-universe silence P.45.G1 fixed for DEMO).

And the canonical orchestrator/sizer construction (P.53 V2 drift:
soft_restart hardcoded rth_only=True in DEMO, always RiskSizer, omitted
event_router/emit_watchdog/engine_state_repo).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import structlog

log = structlog.get_logger("strategies.registry")


@dataclass(slots=True)
class StrategyRegistrationReport:
    """What register_all_strategies actually did — consumed by the
    startup log, the soft_restart response, the equivalence tests, and
    (P.55) the /api/thoughts + /api/strategies blocked-reason surface."""

    promotion_gate: Any
    registered: list[str] = field(default_factory=list)
    enabled: list[str] = field(default_factory=list)
    disabled: dict[str, list[str]] = field(default_factory=dict)
    # P.55 — strategies the orchestrator's capability gate skipped
    # entirely (never registered), id → operator-readable reason.
    skipped: dict[str, str] = field(default_factory=dict)


# P.55 — operator-readable reasons for capability-gate skips, keyed by
# the capability name the orchestrator reported missing.
_CAP_REASONS: dict[str, str] = {
    "anthropic": "needs Anthropic key — add in Settings",
    "finnhub": "needs Finnhub key — add in Settings",
    "options_chain": "broker has no options support",
    "event_router": "no event source wired (EDGAR/Finnhub)",
    "alpaca": "no broker connected",
}


def blocked_reason_for(missing_caps: list[str]) -> str:
    return "; ".join(
        _CAP_REASONS.get(c, f"missing capability: {c}")
        for c in missing_caps
    ) or "capability check failed"


def boot_symbols(settings) -> list[str]:
    """Initial MarketData subscription universe for the current mode.

    All modes start from the 18-name _DEMO_UNIVERSE (the momentum/ORB
    scan set). DEMO, PAPER **and LIVE** additionally union the 41-name
    small-cap universe (P.53 covered DEMO; P.55 extends to PAPER —
    without it the daily cache / intraday rings never held the
    small-cap symbols there, so SMALL_CAP_RUNNER skipped every symbol
    on "prior close unavailable"; P.91 Batch 5 extends the same to LIVE
    so a promoted SMALL_CAP_RUNNER is not silently starved of data).
    In PAPER **and LIVE** the small-caps are REST-polled, not
    WS-subscribed — see `poll_only_symbols`.
    """
    from app.modules.strategies.momentum_demo import _DEMO_UNIVERSE

    syms: set[str] = set(_DEMO_UNIVERSE)
    if (getattr(settings, "mode", "") or "").upper() in ("DEMO", "PAPER", "LIVE"):
        try:
            from app.modules.strategies.small_cap_universe import (
                SmallCapUniverse,
            )

            syms |= set(SmallCapUniverse.demo_universe().symbols)
        except Exception as e:  # fixture missing in a stripped build
            log.warning("registry.small_cap_universe_err", err=str(e))
    return sorted(syms)


def poll_only_symbols(settings) -> set[str]:
    """P.55 — symbols MarketData should serve via REST polling instead
    of the websocket stream. PAPER **and LIVE** need the split: a real
    AlpacaClient free-plan websocket caps bar subscriptions at ~30
    symbols, and 18 core + 41 small-caps would blow past it. DEMO's
    DemoBroker REST-polls everything internally (no WS cap).

    P.91 Batch 5 — LIVE was NOT in this split while SMALL_CAP_RUNNER's
    `warmup()` subscribed its 41-name universe unconditionally (the
    orchestrator warms every slot, enabled or not), so a real LIVE
    client was already being handed ~58 symbols, past the ~30 cap. This
    is a live bug fix, not just parity: it must land with (or before)
    the matching `boot_symbols` change, never after."""
    if (getattr(settings, "mode", "") or "").upper() not in ("PAPER", "LIVE"):
        return set()
    try:
        from app.modules.strategies.momentum_demo import _DEMO_UNIVERSE
        from app.modules.strategies.small_cap_universe import (
            SmallCapUniverse,
        )

        # Symbols in BOTH universes (e.g. PLTR) stay on the websocket:
        # the core momentum/ORB strategies need their low-latency bars,
        # and the WS copy already feeds SMALL_CAP_RUNNER too.
        return set(SmallCapUniverse.demo_universe().symbols) - set(
            _DEMO_UNIVERSE
        )
    except Exception as e:
        log.warning("registry.small_cap_universe_err", err=str(e))
        return set()


# ── P.60.E — multi-day strategy daily-cache universe ──────────────────
# The six P.60.E rank-and-hold / overnight strategies read DAILY bars from
# the per-symbol daily cache (`daily_bars_cached`), not the intraday
# websocket. Their ETF / index / cross-asset symbols must be in the deep
# daily-cache backfill — but deliberately NOT the websocket subscription
# (that stays at the 18-name core, well under the ~30-symbol Alpaca
# free-plan cap; none of the surviving daily strategies WS-subscribe —
# they read the cache). `daily_cache_symbols` unions these onto
# `boot_symbols` for the backfill loop ONLY.
# P.61 — the 11 SPDR sector ETFs were dropped here when ETF_ROTATION was
# retired (no surviving strategy reads them); OVERNIGHT_DRIFT's WS
# subscribe is gone with it too. P.98 review2 [C7/C17] — the regime loop
# DOES read them (breadth/dispersion), so they are back in the BACKFILL via
# `daily_cache_symbols` below (taken from `regime.loop.SPDR_SECTORS`, so the
# two lists cannot drift) — still never the websocket set.
_P60E_DAILY_UNIVERSE: tuple[str, ...] = (
    # broad-market index ETFs (RSI2 / DONCHIAN / CROSS_ASSET)
    "SPY", "QQQ", "IWM", "DIA",
    # cross-asset (CROSS_ASSET_DUAL_MOM: international equity + long bonds)
    "EFA", "TLT",
)


def daily_cache_symbols(settings) -> list[str]:
    """Symbols the per-symbol DAILY cache must hold with DEEP history
    (~1 year of trading bars) — `boot_symbols` plus the P.60.E multi-day
    strategies' ETF/index/cross-asset universes, plus (P.98 review2 C7) the
    11 SPDR sector ETFs the regime loop reads for breadth/dispersion. This
    is the daily-cache backfill universe ONLY; it is deliberately NOT the
    websocket subscription set (those ETFs are read from the cache, never
    streamed, so the WS stays under the Alpaca free-plan ~30-symbol cap)."""
    from app.modules.regime.loop import SPDR_SECTORS

    return sorted(
        set(boot_symbols(settings)) | set(_P60E_DAILY_UNIVERSE) | set(SPDR_SECTORS)
    )


def build_sizer(settings):
    """SmartSizer-vs-RiskSizer selection (lifted from lifespan; the
    soft_restart branches used to hardcode RiskSizer — V2 drift)."""
    if getattr(settings, "smart_sizer_enabled", False):
        from app.modules.risk.cost_model import CostModel
        from app.modules.risk.smart_sizer import SmartSizer

        # P.91 — in LIVE the vol-target multiplier's upper clip is tighter
        # (2.0 vs the PAPER/DEMO 4.0): the ramp week cap is the base risk,
        # and a 4x low-vol scale-up on top of it would quadruple the
        # designed real-money exposure on a quiet name.
        _mode = (getattr(settings, "mode", "") or "").upper()
        _clip_hi = float(settings.smart_sizer_vol_mult_clip_hi)
        if _mode == "LIVE":
            _clip_hi = min(
                _clip_hi,
                float(getattr(settings, "live_vol_mult_clip_hi", 2.0) or 2.0),
            )

        return SmartSizer(
            target_portfolio_vol_pct_daily=settings.target_portfolio_vol_pct_daily,
            base_risk_per_trade_pct=settings.risk_per_trade_pct,
            vol_mult_clip_lo=settings.smart_sizer_vol_mult_clip_lo,
            vol_mult_clip_hi=_clip_hi,
            correlation_kill=settings.smart_sizer_correlation_kill,
            min_edge_to_cost_ratio=settings.smart_sizer_min_edge_to_cost_ratio,
            cost_model=CostModel(),
            # P.98 D — the quarter-Kelly ceiling on the PRODUCTION path only
            # (RiskSizer's own half-Kelly / n>=100 defaults are what the
            # backtests and test_risk_sizing pin, and stay untouched). The
            # cap can only shrink a plan, and f* <= 0 exactly when expectancy
            # <= 0 — which the conviction demote already locks.
            kelly_cap_enabled=bool(getattr(settings, "kelly_cap_enabled", True)),
            kelly_fraction=float(getattr(settings, "kelly_fraction", 0.25)),
            kelly_min_trades=int(getattr(settings, "kelly_min_trades", 30)),
        )
    from app.modules.risk.sizing import RiskSizer

    return RiskSizer(risk_per_trade_pct=settings.risk_per_trade_pct)


def build_orchestrator(
    *,
    settings,
    market_data,
    sizer,
    executor,
    kill_switch,
    broadcaster=None,
    audit_logger=None,
    anthropic=None,
    finnhub=None,
    edgar=None,
    event_router=None,
    db=None,
    regime_history=None,
    engine_state_repo=None,
    emit_watchdog=None,
    conviction_gate=None,
    equity_curve_repo=None,
    live_ceiling_config=None,
    tenant_id: str = "default",
):
    """Constructs StrategyOrchestrator with the canonical kwargs.

    live_ceiling_config (P.91): the shared operator-editable LIVE limits
    (`app.state.live_ceiling_config`); the orchestrator reads
    `allow_shorts` for the LIVE long-only SELL veto.

    rth_only: DEMO runs around the clock (P.19.3 — operator sees motion
    whenever they boot); PAPER/LIVE keep RTH gating. soft_restart used
    to hardcode True even in DEMO (V2 drift).

    equity_curve_repo (P.77.0): the last-known-equity fallback source for
    the orchestrator's sizing cache. Forwarded ONLY in DEMO/PAPER — LIVE
    keeps strict fail-safe behavior (a broker read failure must never be
    papered over with a stale value where real money is at stake).
    """
    from app.modules.strategies.orchestrator import StrategyOrchestrator

    mode = (settings.mode or "").upper()
    return StrategyOrchestrator(
        tenant_id=tenant_id,
        market_data=market_data,
        sizer=sizer,
        executor=executor,
        kill_switch=kill_switch,
        broadcaster=broadcaster,
        audit_logger=audit_logger,
        anthropic=anthropic,
        finnhub=finnhub,
        edgar=edgar,
        event_router=event_router,
        db=db,
        regime_history=regime_history,
        engine_state_repo=engine_state_repo,
        tick_seconds=settings.tick_period_seconds,
        rth_only=mode != "DEMO",
        emit_watchdog=emit_watchdog,
        conviction_gate=conviction_gate,
        equity_curve_repo=(equity_curve_repo if mode != "LIVE" else None),
        live_ceiling_config=live_ceiling_config,
        # P.98 — the sizing-chain flags (A1 notional caps, A2 honour the
        # strategy's own SizeHint, D quarter-Kelly, C multi-day hold cap) and
        # the regime posture (F: measure-only until the operator enforces).
        # Every one is a rollback lever; the defaults are the operator's
        # Sep 9 2026 decisions.
        sizing_flags={
            "notional_caps_enabled": bool(
                getattr(settings, "sizer_notional_caps_enabled", True)
            ),
            "honor_strategy_risk_pct": bool(
                getattr(settings, "sizer_honor_strategy_risk_pct", True)
            ),
            "kelly_cap_enabled": bool(getattr(settings, "kelly_cap_enabled", True)),
            "honor_registered_holds_multi_day": bool(
                getattr(settings, "honor_registered_holds_multi_day", True)
            ),
        },
        regime_enforce_gates=bool(getattr(settings, "regime_enforce_gates", False)),
    )


def _build_suite(settings) -> list:
    """The canonical strategy instances for the current mode."""
    from app.modules.strategies.calendar_seasonality import (
        CalendarSeasonalityStrategy,
    )
    from app.modules.strategies.cross_asset_dual_mom import (
        CrossAssetDualMomStrategy,
    )
    from app.modules.strategies.earnings_short_vol import (
        EarningsShortVolStrategy,
    )
    # P.61 — ETFRotationStrategy + OvernightDriftStrategy retired from the
    # live suite; P.73 — DonchianSwingStrategy + LowVolFactorStrategy retired
    # (backtest-confirmed NO_EDGE); P.84 — BetterMomentumStrategy
    # (MOMENTUM_V2) + FiftyTwoWeekHighStrategy retired (see below). All
    # still importable for backtests via their own modules.
    from app.modules.strategies.hello_world import HelloWorldStrategy
    from app.modules.strategies.ibs_reversion import IBSReversionStrategy
    from app.modules.strategies.llm_event import LlmEventStrategy
    from app.modules.strategies.momentum_demo import _DEMO_UNIVERSE
    from app.modules.strategies.orb_breakout import ORBBreakoutStrategy
    from app.modules.strategies.orb_sip import ORBStocksInPlayStrategy
    from app.modules.strategies.turn_of_month import TurnOfMonthStrategy
    from app.modules.strategies.pairs_stat_arb import (
        PairsStatArbConfig,
        PairsStatArbStrategy,
    )
    from app.modules.strategies.rsi2_reversion import RSI2ReversionStrategy
    from app.modules.strategies.small_cap_runner import SmallCapRunnerStrategy

    mode = (settings.mode or "").upper()
    scan_universe = list(_DEMO_UNIVERSE)

    # P.55 — DEMO/PAPER entry-gate relaxation. Single source of truth
    # is RELAXED_PARAMS in learning_bounds.py; `rx` resolves each knob
    # per mode so registry and bounds can't drift. LIVE = strict
    # in-code defaults (pinned by test_registry_relaxation.py).
    from app.modules.strategies.calendar_seasonality import (
        CalendarSeasonalityConfig,
    )
    from app.modules.strategies.earnings_short_vol import (
        EarningsShortVolConfig,
    )
    from app.modules.strategies.learning_bounds import relaxed_value
    from app.modules.strategies.small_cap_runner import SmallCapRunnerConfig

    def rx(sid: str, name: str, default: float) -> float:
        return relaxed_value(sid, name, default, mode)

    # P.84 (July 21 2026) — MOMENTUM_V2 (BetterMomentumStrategy) RETIRED,
    # ending the momentum lineage entirely. This executes the fix-or-cut
    # rule P.60.C pre-registered for itself: the re-engineered pullback
    # entry had to clear the harness + accumulate a 30-paper-day record
    # or momentum was CUT. It never did — zero closed trades in the six
    # weeks since the July-9 real-price cutover (an INTRADAY cadence, so
    # silence IS evidence), an un-backtestable intraday form, and the
    # pre-consolidation family was the June bleed (-$7k, 33% WR).
    # FIFTY_TWO_WEEK_HIGH (daily form) RETIRED under the same criterion:
    # NO_EDGE on its honest backtests (P.82 full-window re-measure DSR
    # 0.453) and a net-negative combined realized record since the
    # cutover (+$81.72 primary n=4 / -$100.91 validation n=2). The XS
    # monthly form already refused itself via the regime-fragility gate
    # (P.82.C). Both classes remain importable for backtests
    # (OVERNIGHT/ETF/DONCHIAN/LOW_VOL precedent). Cadence-fair
    # exemptions kept: CROSS_ASSET + TURN_OF_MONTH (monthly — six quiet
    # weeks is not evidence of absence), CALENDAR (event-driven),
    # RSI2 + IBS (POSITIVE post-cutover records), PAIRS + ORB (positive
    # real pre-cutover records), SMALL_CAP_RUNNER (positive both books).
    calendar = CalendarSeasonalityStrategy(
        config=CalendarSeasonalityConfig(
            min_score=rx("CALENDAR_SEASONALITY", "min_score", 0.8)
        )
    )
    # P.C.S2 — LlmEventStrategy. Registers iff anthropic + event router
    # are wired (register()'s capability check gates it). HITL by
    # default per §P.C.7.
    llm_event = LlmEventStrategy()
    # P.D — EarningsShortVolStrategy (options income; HITL by default).
    earnings_short_vol = EarningsShortVolStrategy(
        config=EarningsShortVolConfig(
            iv_rank_floor=rx("EARNINGS_SHORT_VOL", "iv_rank_floor", 60.0),
            credit_to_width_ratio_min=rx(
                "EARNINGS_SHORT_VOL", "credit_to_width_ratio_min", 0.20
            ),
            cooldown_per_name_days=rx(
                "EARNINGS_SHORT_VOL", "cooldown_per_name_days", 90.0
            ),
        )
    )

    # P.E / P.45.G1 / P.53 — PairsStatArb: the Russell-2000 JSON fixture
    # is NOT bundled in the exe, so DEMO, PAPER **and LIVE** use the
    # bundled demo universe with the ADV band disabled (else
    # `Russell2000Universe.load()` returns an EMPTY entry list, the scan
    # keeps zero pairs, and the strategy is silent all day).
    #
    # P.91 Batch 5 — LIVE previously took the `load()` path and was
    # therefore silent in the packaged build. The demo universe is
    # exactly the 18 `_DEMO_UNIVERSE` names, i.e. the same symbols the
    # websocket core already carries, so this costs ZERO additional
    # subscriptions. (PAIRS is long/short and stays structurally
    # disabled in LIVE while `allow_shorts` is False — this only means
    # that when shorting is enabled it has a universe to scan.)
    pairs_z = rx("PAIRS_STAT_ARB", "zscore_entry", 2.0)
    if mode in ("DEMO", "PAPER", "LIVE"):
        from app.modules.universe_optimizer.russell_2000 import (
            Russell2000Universe,
        )

        pairs_stat_arb = PairsStatArbStrategy(
            config=PairsStatArbConfig(
                universe_min_adv=0.0,
                universe_max_adv=None,
                entry_z=pairs_z,
                zscore_entry=pairs_z,
            ),
            universe=Russell2000Universe.demo_universe(),
        )
    else:
        pairs_stat_arb = PairsStatArbStrategy()

    # P.45.Z / P.53 — ORB trades the 9:30-10:00 ET opening range on the
    # full scan universe in ALL modes (PAPER/LIVE were ["AAPL"]).
    orb_breakout = ORBBreakoutStrategy(universe=scan_universe)

    # P.98 E — ORB_SIP: VALIDATION-BOOK-ONLY probe (operator decision,
    # Sep 2026). ORB_BREAKOUT's rule UNCHANGED plus ONE gate — opening
    # relative volume (top-5 by RVOL, RVOL >= 1.0; Zarattini & Aziz 2024,
    # "Stocks in Play"). NOT an edge claim: no backtest is possible on
    # free intraday data (bar_replay → INSUFFICIENT_HISTORY), so the $10k
    # validation book is its only evidence path; recorded verdict: none
    # yet. `baseline_only = True` → registered DISABLED in the primary
    # (BASELINE_ONLY_PROBE, below) and KEPT by build_baseline_strategies.
    # Universe = the 59-name polled set MarketData already holds (the
    # 18-name core + the 41 small caps, via the same `boot_symbols`
    # constructors) — zero new subscriptions.
    orb_sip = ORBStocksInPlayStrategy(universe=boot_symbols(settings))

    # P.47 — SMALL_CAP_RUNNER (bundled 41-name demo universe).
    small_cap_runner = SmallCapRunnerStrategy(
        config=SmallCapRunnerConfig(
            # P.60.D — LIVE default tightened 3.0 → 4.0 (lockstep with the
            # SmallCapRunnerConfig dataclass default). DEMO/PAPER stay relaxed
            # at RELAXED_PARAMS' 2.0 for comparison-data frequency.
            min_rvol=rx("SMALL_CAP_RUNNER", "min_rvol", 4.0),
            min_gap_pct=rx("SMALL_CAP_RUNNER", "min_gap_pct", 0.05),
        )
    )

    # ── P.60.E — daily-timeframe, genuinely-diversified strategies ──
    # (P.61 retired OVERNIGHT_DRIFT + ETF_ROTATION → four remain.) All read
    # DAILY bars from the per-symbol daily cache (deep-backfilled by the
    # lifespan daily_cache loop over `daily_cache_symbols`). NONE are
    # websocket-subscribed — they inherit StrategyBase's no-op warmup so the
    # ~30-symbol WS cap is never breached. Each computes its OWN daily ATR
    # (the live MarketData.atr() is 5-min-scale). PromotionGate disables them
    # in LIVE until 30 paper-days + a backtest Sharpe; DEMO/PAPER bypass lets
    # the operator observe + compare them. The roster reaches 11 scored
    # strategies.
    _index_etfs = ["SPY", "QQQ", "IWM", "DIA"]
    # P.61 — OVERNIGHT_DRIFT + ETF_ROTATION RETIRED from the live suite after a
    # rigorous backtest revisit (the operator's "optimize or remove"). Both are
    # structurally unsalvageable, not tuning failures: OVERNIGHT_DRIFT's ~3.3bps
    # gross overnight premium is dwarfed by the ~8.8bps retail round-trip cost
    # (net −2.26 Sharpe, costs 265% of gross) — cutting turnover can't help since
    # cost + edge both scale per-night; ETF_ROTATION had NEGATIVE gross Sharpe
    # (−0.09) on the 5yr window, i.e. no edge even before costs, and any "fix"
    # would be window-shopping = overfitting. The classes remain (importable for
    # backtests) but no longer trade. RSI2/DONCHIAN/CROSS_ASSET/LOW_VOL stay as
    # OBSERVING ($0 via the conviction gate) — suggestive but unconfirmed.
    cross_asset_dual_mom = CrossAssetDualMomStrategy()
    rsi2_reversion = RSI2ReversionStrategy(
        universe=list(scan_universe) + _index_etfs
    )

    # P.73.E / p46.1 — IBS mean-reversion (daily; OBSERVING at boot, now
    # carrying a POSITIVE post-cutover realized record). Reads the
    # per-symbol daily cache, computes its OWN daily ATR, and is NOT
    # websocket-subscribed (no-op subscribe warmup). Its sibling
    # FIFTY_TWO_WEEK_HIGH was retired in P.84 (see above).
    ibs_reversion = IBSReversionStrategy()
    # P.81 / p47.4 — turn-of-month equity effect (Lakonishok & Smidt 1988;
    # McConnell & Xu 2008) on SPY/QQQ (both already in the daily cache).
    # ONE round-trip per month per symbol → near-zero cost drag, the exact
    # failure mode that killed the prior daily additions on their honest
    # backtests. Pre-registered spec lives in turn_of_month.py; its replay
    # verdict is recorded whatever it says.
    turn_of_month = TurnOfMonthStrategy()

    # P.97 C1 — QUALITY_LARGECAP_TILT: operator-chosen probe of R-002
    # (Sep 1 2026, "Both now"). Recorded verdict **NO_EDGE** (DSR 0.9265,
    # the closest miss on record) — NOT an edge claim; the RESEARCH_LOG's
    # own rule permits probe adoption only by explicit operator choice
    # and this is that choice, recorded. Monthly rebalance on the same
    # 18-name daily-cache universe (no new subscriptions), parameters =
    # the R-002 registration verbatim, never tuned. Starts UNLOCKED per
    # P.76; the conviction machinery judges its real record like any
    # other strategy. The `_BT` id stays backtest-only (P.82 precedent).
    from app.modules.strategies.quality_largecap_tilt import (
        QualityLargeCapTiltLiveProbe,
    )

    quality_tilt = QualityLargeCapTiltLiveProbe(universe=scan_universe)

    # P.97 C2 — VOL_MANAGED_SPY: operator-chosen probe of R-004 (same
    # Sep 1 decision, including the resize-adapter build). Recorded
    # verdict **NO_EDGE** (DSR 0.9209, cost drag 0.63% — the cheapest
    # instrument ever measured here) — NOT an edge claim. One SPY row
    # sized to `min(1, target_var/realized_var)` × its 0.06 sleeve;
    # resizes only on the registered ≥20% band (close + re-enter via the
    # orchestrator's wants_close hook); far 3×ATR catastrophe stop is a
    # documented risk-REDUCING deviation from the bracket-less spec.
    from app.modules.strategies.vol_managed_spy import (
        VolManagedSpyLiveProbe,
    )

    # P.98 C — the probe's recycle horizon is operator-settable but
    # DEFAULTS to the pre-P.98 7 days (R-004 registers no hold, so raising
    # it would re-parameterise a probe rather than honour a design).
    from app.modules.strategies.vol_managed_spy import VolManagedSpyConfig

    _vms_days = int(getattr(settings, "vms_max_hold_days", 7) or 7)
    vol_managed_spy = VolManagedSpyLiveProbe(
        config=VolManagedSpyConfig(max_hold_days=_vms_days)
    )

    # P.73 — RETIRED DONCHIAN_SWING + LOW_VOL_FACTOR from the live suite.
    # Fresh honest 5-yr daily-replay backtests (real bars): DONCHIAN net
    # Sharpe 0.43 / DSR 0.088 (degraded from the already-marginal P.61.8
    # result; its Turtle channel-trailing stop — the documented edge — was
    # de-scoped because the platform has no broker stop-amendment path, and
    # the fixed-bracket variant has no edge → cannot fix, so cut), and
    # LOW_VOL net Sharpe 0.08 / DSR 0.246 (no edge, cost drag 77%) AND it can
    # never reach MIN_TRADES=25 in the 180-day conviction window at ~18
    # monthly trades — a zombie that can never produce a decision. Both
    # classes remain importable for backtests (precedent: OVERNIGHT/ETF,
    # P.61.8). CROSS_ASSET stays OBSERVING — INSUFFICIENT_SAMPLE (a real GEM
    # macro-hedge), not NO_EDGE. P.77.B1 closed the cadence gap: the
    # conviction gate now has a pre-registered LOW-CADENCE bar (n>=12 over a
    # >=90-day span with STRICTLY higher per-trade floors — Sharpe 0.15 /
    # t 1.0, see conviction_gate.py LOW_CADENCE_*), so low-frequency daily
    # strategies can actually graduate on a real record instead of being
    # structurally locked out.
    suite: list = [
        calendar,
        llm_event,
        earnings_short_vol,
        pairs_stat_arb,
        orb_breakout,
        # P.98 E — validation-book-only ORB "Stocks in Play" probe (see
        # above; disabled in the primary by register_all_strategies).
        orb_sip,
        small_cap_runner,
        # P.60.E roster (daily-timeframe diversifiers). P.61 retired
        # OVERNIGHT_DRIFT + ETF_ROTATION; P.73 retired DONCHIAN + LOW_VOL;
        # P.84 retired MOMENTUM_V2 + FIFTY_TWO_WEEK_HIGH (see above).
        rsi2_reversion,
        cross_asset_dual_mom,
        ibs_reversion,
        # P.81 / p47.4 — turn-of-month calendar effect (see above).
        turn_of_month,
        # P.97 C1/C2 — the two operator-chosen research probes (recorded
        # verdicts NO_EDGE; see above).
        quality_tilt,
        vol_managed_spy,
        HelloWorldStrategy(),
    ]
    if mode == "DEMO":
        from app.modules.strategies.momentum_demo import MomentumDemoStrategy

        # P.19.2 — always-on heartbeat so a fresh DEMO boot shows
        # motion within ~30s.
        suite.insert(0, MomentumDemoStrategy())
    return suite


def build_baseline_strategies(settings, registered_ids) -> list:
    """P.97 A4 — a SEPARATE set of strategy instances for the baseline
    validation-book runner.

    The baseline used to tick the primary orchestrator's OWN strategy
    objects; the inline "no mutation of their internal state" claim was
    false (`_emitted_month`, `_fired_events`, `_emitted_today`, the pairs
    Kalman state), and because the baseline reaches `emit_proposals`
    earlier in its tick it systematically burned the REAL book's one-shot
    budgets — TURN_OF_MONTH stamped `[2026, 8]` with zero real rows, and
    PAIRS' Kalman was stepped at DOUBLE the intended rate.

    Fresh instances from the same `_build_suite` (identical construction
    + the same mode-aware relaxations), filtered to what the primary
    actually registered (`registered_ids` — so capability-blocked
    strategies like a keyless LLM_EVENT stay out, exactly as before),
    minus the non-trading stubs. Each instance is stamped
    `engine_scope="baseline"` so its persisted per-strategy state keys
    are namespaced away from the primary's.
    """
    wanted = set(registered_ids)
    out = []
    for s in _build_suite(settings):
        if s.id not in wanted:
            continue
        if s.id == "HELLO_WORLD" or getattr(s, "visual_only", False):
            continue
        # P.97 review [20] — a strategy whose design trades OPTIONS
        # (EARNINGS_SHORT_VOL) is registered-but-structurally-disabled in
        # the primary; the orchestrator refuses its proposals before HITL
        # so its `symbol=<underlying>, side=SELL, fixed(contracts)` never
        # reaches the equity path as a NAKED SHORT of N shares. The
        # BaselineRunner has NO such refusal, so it would book those as
        # naked equity shorts in the validation book. Exclude it here —
        # the baseline can't validate an unroutable options strategy.
        if getattr(s, "requires_options_routing", False):
            continue
        # P.98 E — the INVERSE of the exclusions around it: a strategy that
        # declares `baseline_only` (ORB_SIP) is registered-but-DISABLED in
        # the primary (BASELINE_ONLY_PROBE) precisely so the validation
        # book can be its ONLY evidence path. It is in `registered_ids`
        # (registration succeeded; only the enable was withheld), so it
        # passes the `wanted` filter above and is deliberately KEPT here.
        # P.97 post-ship audit — a strategy that declares itself
        # `baseline_excluded` cannot be expressed on the $10k validation
        # book (VOL_MANAGED_SPY: its sleeve notional 0.06 × $10k × w ≤ $600
        # is below ONE SPY share, and the runner drives strategies only via
        # emit_proposals — no on_fill / on_intraday_tick / wants_close — so
        # the resize adapter could never run there). Excluding it is the
        # honest choice over a structurally-empty or mislabelled record;
        # the probe's REAL (paper-account) record accrues in the primary.
        if getattr(s, "baseline_excluded", False) or s.id == "VOL_MANAGED_SPY":
            continue
        s.engine_scope = "baseline"
        out.append(s)
    return out


# P.91 — operator-readable reasons for the two structural LIVE/platform
# disables (surfaced through report.disabled → /api/strategies). The
# canonical strings live on the orchestrator (review C6: it refuses to
# generically re-enable a slot carrying one of them) — imported here so the
# registry's disable(reason=) and the orchestrator's stickiness can't drift.
from app.modules.strategies.orchestrator import (  # noqa: E402
    OPTIONS_ROUTING_UNAVAILABLE,
    REQUIRES_SHORTING_LIVE_LONG_ONLY,
)

# P.98 E — structural disable reason for a `baseline_only` strategy
# (ORB_SIP): registered in the primary orchestrator in every mode but
# never ENABLED there — the $10k validation book is its only evidence
# path. The canonical home for this string is the orchestrator's
# STRUCTURAL_DISABLE_REASONS (so the generic enable paths — /enable, the
# boot override replay, a self-refine STRATEGY_ENABLE — refuse it like the
# options/shorting reasons); until the orchestrator carries it, this
# fallback keeps the registry's disable(reason=) honest and the import
# below picks the orchestrator's copy up automatically once it exists.
try:  # pragma: no cover — exercised once orchestrator.py defines it
    from app.modules.strategies.orchestrator import (  # noqa: E402
        BASELINE_ONLY_PROBE,  # P.98 E — canonical home (imported here)
    )
except ImportError:  # pragma: no cover — fallback until the owner lands it
    BASELINE_ONLY_PROBE = "BASELINE_ONLY_PROBE"

# P.91 Batch 4 — LIVE "connect only" posture: in LIVE every scored strategy
# is registered DISABLED regardless of the PromotionGate verdict; only the
# operator's guarded enable (`live_enable.guarded_enable`) or the persisted
# LIVE override replay turns one on. This reason is surfaced first in
# `report.disabled[sid]`, followed by the gate's own reasons (so the UI can
# still show WHY the gate would/wouldn't allow it).
LIVE_OPERATOR_ENABLE_REQUIRED = "live_operator_enable_required"


def _live_allow_shorts(settings, live_ceiling_config=None) -> bool:
    """P.91 — whether shorting is permitted in LIVE. Reads the shared
    LiveCeilingConfig when given; falls back to the class default (False —
    long-only) so an unset config can never loosen the posture."""
    if live_ceiling_config is not None:
        return bool(getattr(live_ceiling_config, "allow_shorts", False))
    return False


def register_all_strategies(
    orchestrator,
    *,
    settings,
    promotion_gate=None,
    live_ceiling_config=None,
    promotion_inputs=None,
) -> StrategyRegistrationReport:
    """Register the canonical suite + run the PromotionGate enable/
    disable loop (lifted near-verbatim from lifespan P.11.13/P.21.F2/
    P.31-F1; extended with the P.53 paper bypass).

    Gate semantics: HELLO_WORLD + MOMENTUM_DEMO always enabled; DEMO and
    PAPER bypass the gate (DEMO = sandbox, PAPER = the validation arena
    itself — requiring 30 paper-days before allowing paper trading was
    an unbootstrappable cycle); LIVE keeps the full 30-day/30-trade
    criteria so unproven strategies stay disabled with real capital.

    P.91 Batch 4 — `promotion_inputs` (dict strategy_id →
    `StrategyPromotionInputs`, built by `promotion_inputs.
    build_all_promotion_inputs` from REAL PAPER trades + genuine
    backtests) replaces the historical hardcoded-null inputs when given;
    absent → the nulls (only reachable under the DEMO/PAPER bypass, where
    the verdict is a bypass anyway). In LIVE the gate's verdict is
    RECORDED but never ENABLES: every scored strategy registers DISABLED
    with `LIVE_OPERATOR_ENABLE_REQUIRED` first in its reason list (the
    operator's "connect only — enable nothing" day-1 posture); only the
    guarded enable / persisted LIVE override replay turns one on.
    """
    from app.modules.strategies.promotion_gate import (
        PromotionGate,
        PromotionPolicy,
        StrategyPromotionInputs,
    )

    if promotion_gate is None:
        promotion_gate = PromotionGate(PromotionPolicy())

    report = StrategyRegistrationReport(promotion_gate=promotion_gate)
    runtime_mode = (settings.mode or "").upper()
    inputs_by_id: dict = dict(promotion_inputs or {})

    for strategy in _build_suite(settings):
        missing = orchestrator.register(strategy)
        if strategy.id not in orchestrator.slots:
            # register()'s capability gate skipped it (e.g. LLM_EVENT
            # without anthropic/event_router) — not in the report's
            # registered list by design. P.55 — record WHY so the UI
            # can show "blocked — needs Anthropic key" instead of the
            # strategy silently vanishing. (Duck-typed orchestrators
            # in tests may return None — treat as unknown.)
            report.skipped[strategy.id] = blocked_reason_for(
                list(missing or [])
            )
            continue
        report.registered.append(strategy.id)

        if strategy.id in {"MOMENTUM_DEMO", "HELLO_WORLD"}:
            # Always enabled (heartbeat + smoke stub).
            report.enabled.append(strategy.id)
            continue

        # P.91 — structural disables, ALL modes / LIVE only:
        #  (a) a strategy whose design needs OPTIONS routing can never be
        #      enabled anywhere: no options execution path exists, and its
        #      proposal (symbol=underlying, side=SELL, fixed(contracts))
        #      would reach the equity path as a naked short. The
        #      orchestrator ALSO refuses such proposals per-tick; this
        #      keeps the strategy visibly DISABLED with an honest reason.
        #  (b) in LIVE, a strategy whose design needs SHORTING (PAIRS —
        #      the y-leg short is half of a hedged spread; a SELL veto
        #      alone would leave an unhedged naked long) is disabled while
        #      `allow_shorts` is False (the operator's long-only posture).
        #  (c) P.98 E — a `baseline_only` strategy (ORB_SIP, the validation-
        #      book-only "Stocks in Play" probe) is REGISTERED (visible in
        #      the roster with an honest reason, booked on the validation
        #      book by build_baseline_strategies) but never ENABLED in the
        #      primary, in any mode — it must never trade the real paper
        #      or live book. Checked FIRST: it is an operator decision, not
        #      a platform gap, and it must not be re-evaluated below.
        if bool(getattr(strategy, "baseline_only", False)):
            orchestrator.disable(strategy.id, reason=BASELINE_ONLY_PROBE)
            report.disabled[strategy.id] = [BASELINE_ONLY_PROBE]
            log.info(
                "registry.strategy_disabled_baseline_only_probe",
                strategy=strategy.id,
            )
            continue
        if bool(getattr(strategy, "requires_options_routing", False)):
            orchestrator.disable(strategy.id, reason=OPTIONS_ROUTING_UNAVAILABLE)
            report.disabled[strategy.id] = [OPTIONS_ROUTING_UNAVAILABLE]
            log.info(
                "registry.strategy_disabled_options_routing",
                strategy=strategy.id,
            )
            continue
        if (
            runtime_mode == "LIVE"
            and bool(getattr(strategy, "requires_shorting", False))
            and not _live_allow_shorts(settings, live_ceiling_config)
        ):
            orchestrator.disable(
                strategy.id, reason=REQUIRES_SHORTING_LIVE_LONG_ONLY
            )
            report.disabled[strategy.id] = [REQUIRES_SHORTING_LIVE_LONG_ONLY]
            log.info(
                "registry.strategy_disabled_requires_shorting",
                strategy=strategy.id,
            )
            continue

        # P.91 review C6 — a strategy that reaches this point carries NO
        # structural disable (both structural gates `continue` above), so
        # a structural reason left on the slot from a PRIOR registration
        # (e.g. allow_shorts flipped True since) is stale: clear it with
        # `force=True` so the promotion verdict below governs. This is the
        # ONE place `force` is legitimate — the structural fact was just
        # re-evaluated.
        _prev_reason = None
        _dr = getattr(orchestrator, "disabled_reason_for", None)
        if callable(_dr):
            try:
                _prev_reason = _dr(strategy.id)
            except Exception:  # noqa: BLE001 — duck-typed doubles
                _prev_reason = None
        if _prev_reason in (OPTIONS_ROUTING_UNAVAILABLE, REQUIRES_SHORTING_LIVE_LONG_ONLY):
            try:
                orchestrator.enable(strategy.id, force=True)
            except TypeError:  # duck-typed orchestrator without `force`
                orchestrator.enable(strategy.id)

        inp = inputs_by_id.get(strategy.id)
        if inp is None:
            inp = StrategyPromotionInputs(
                strategy_id=strategy.id,
                paper_start_date=None,
                paper_trades_count=0,
                realized_sharpe=None,
                realized_slippage_bps_p50=None,
                backtest_sharpe=None,
                backtest_slippage_bps_estimate=None,
                breaker_fires_in_window=0,
                mode=runtime_mode,
            )
        decision = promotion_gate.can_promote(inp)
        if runtime_mode == "LIVE":
            # P.91 Batch 4 — LIVE registers every scored strategy DISABLED
            # regardless of the verdict ("connect only"). The verdict is
            # still recorded after the operator-enable marker so the UI can
            # say whether the paper-consistency gate would allow it.
            orchestrator.disable(
                strategy.id, reason=LIVE_OPERATOR_ENABLE_REQUIRED
            )
            report.disabled[strategy.id] = [
                LIVE_OPERATOR_ENABLE_REQUIRED,
                *([] if decision.allowed else list(decision.reasons)),
            ]
            log.info(
                "registry.strategy_disabled_live_operator_enable_required",
                strategy=strategy.id,
                gate_allowed=decision.allowed,
                gate_reasons=decision.reasons,
                inputs_source="real" if strategy.id in inputs_by_id else "null",
            )
        elif not decision.allowed:
            orchestrator.disable(
                strategy.id,
                reason=f"promotion_gate: {','.join(decision.reasons)}",
            )
            report.disabled[strategy.id] = list(decision.reasons)
            log.info(
                "registry.strategy_disabled_pending_promotion",
                strategy=strategy.id,
                reasons=decision.reasons,
            )
        else:
            report.enabled.append(strategy.id)
            if "mode_demo_bypass" in decision.reasons:
                log.info(
                    "registry.strategy_enabled_via_demo_bypass",
                    strategy=strategy.id,
                )
            elif "mode_paper_bypass" in decision.reasons:
                log.info(
                    "registry.strategy_enabled_via_paper_bypass",
                    strategy=strategy.id,
                )
    return report
