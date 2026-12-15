"""P.53 — shared strategy registry tests.

The registry is the single source of truth for the strategy suite:
lifespan boot and soft_restart MUST produce identical strategy sets per
mode (before P.53, soft_restart registered 2 strategies vs lifespan's
~10 — the "PAPER never trades" drift bug). These tests pin the
canonical ID sets, the universe fixes, and the gate semantics.
"""
from __future__ import annotations

from types import SimpleNamespace

from app.modules.strategies.momentum_demo import _DEMO_UNIVERSE
from app.modules.strategies.registry import (
    boot_symbols,
    build_orchestrator,
    build_sizer,
    register_all_strategies,
)


class _StubOrchestrator:
    """Duck-typed register/disable recorder (capability gate always
    passes — mirrors a fully-wired orchestrator)."""

    def __init__(self) -> None:
        self.slots: dict[str, SimpleNamespace] = {}
        self.disabled: dict[str, str] = {}

    def register(self, strategy) -> None:
        self.slots[strategy.id] = SimpleNamespace(
            strategy=strategy, enabled=True
        )

    def disable(self, strategy_id: str, *, reason: str = "") -> None:
        self.disabled[strategy_id] = reason
        if strategy_id in self.slots:
            self.slots[strategy_id].enabled = False


def _settings(mode: str) -> SimpleNamespace:
    return SimpleNamespace(
        mode=mode,
        risk_per_trade_pct=0.5,
        tick_period_seconds=5.0,
        smart_sizer_enabled=False,
    )


CORE_IDS = {
    # P.60.A — MOMENTUM_BASELINE consolidated away; P.84 — MOMENTUM_V2
    # retired (the P.60.C fix-or-cut rule executed) + FIFTY_TWO_WEEK_HIGH
    # retired (NO_EDGE backtest + net-negative post-cutover record).
    "CALENDAR_SEASONALITY",
    "LLM_EVENT",
    "EARNINGS_SHORT_VOL",
    "PAIRS_STAT_ARB",
    "ORB_BREAKOUT",
    # P.98 E — ORB_SIP: the validation-book-only "Stocks in Play" probe.
    # It REGISTERS in every mode (visible in the roster with an honest
    # reason) and is never ENABLED in the primary — see
    # BASELINE_ONLY_BLOCKED below.
    "ORB_SIP",
    "SMALL_CAP_RUNNER",
    # P.60.E daily-timeframe diversifiers. P.61 RETIRED OVERNIGHT_DRIFT +
    # ETF_ROTATION (no harvestable edge); P.73 RETIRED DONCHIAN_SWING +
    # LOW_VOL_FACTOR (backtest-confirmed NO_EDGE — DONCHIAN 0.43 Sharpe /
    # 0.09 DSR; LOW_VOL 0.08 Sharpe + can-never-reach-MIN_TRADES).
    "RSI2_REVERSION",
    "CROSS_ASSET_DUAL_MOM",
    # P.73.E / p46.1 — IBS daily angle (its sibling FIFTY_TWO_WEEK_HIGH
    # was retired in P.84).
    "IBS_REVERSION",
    # P.81 / p47.4 — turn-of-month calendar effect (SPY/QQQ, one round-trip
    # per month; pre-registered spec in turn_of_month.py).
    "TURN_OF_MONTH",
    # P.97 C1/C2 — the two operator-chosen research probes (Sep 1 2026).
    # Recorded verdicts NO_EDGE (R-002 DSR 0.9265 / R-004 DSR 0.9209 —
    # the two closest misses on record); adoption is the explicit
    # operator choice the RESEARCH_LOG rules permit, NOT an edge claim.
    "QUALITY_LARGECAP_TILT",
    "VOL_MANAGED_SPY",
    "HELLO_WORLD",
}

P60E_IDS = {
    "RSI2_REVERSION",
    "CROSS_ASSET_DUAL_MOM",
    # P.73.E daily diversifier — same LIVE-gated posture (no track record).
    "IBS_REVERSION",
    # P.81 — same posture.
    "TURN_OF_MONTH",
    # P.97 — the probes carry no live track record → same LIVE-gated
    # posture (operator-enable required; PromotionGate inputs null).
    "QUALITY_LARGECAP_TILT",
    "VOL_MANAGED_SPY",
}


# P.91 Batch 3 — EARNINGS_SHORT_VOL trades an OPTIONS spread and no options
# routing exists anywhere in the platform (its proposal would reach the
# equity path as a NAKED SHORT of N=contracts SHARES). The registry keeps it
# DISABLED in EVERY mode with the honest reason; it still REGISTERS (visible
# in the roster with the reason) — it just never enables.
OPTIONS_BLOCKED = {"EARNINGS_SHORT_VOL"}

# P.98 E — a `baseline_only` strategy registers in the primary orchestrator
# but is DISABLED there in every mode, so the $10k virtual validation book is
# deliberately its only evidence path (the operator's Sep 2026 decision). The
# reason is STRUCTURAL: the generic enable paths refuse it without a force.
BASELINE_ONLY_BLOCKED = {"ORB_SIP"}
BASELINE_ONLY_PROBE = "BASELINE_ONLY_PROBE"


def test_demo_registers_full_suite_with_heartbeat():
    orch = _StubOrchestrator()
    report = register_all_strategies(orch, settings=_settings("DEMO"))
    assert set(report.registered) == CORE_IDS | {"MOMENTUM_DEMO"}
    # DEMO bypass: everything enabled — except the structural options block.
    assert set(report.enabled) == (
        (CORE_IDS | {"MOMENTUM_DEMO"}) - OPTIONS_BLOCKED - BASELINE_ONLY_BLOCKED
    )
    assert report.disabled == {
        "EARNINGS_SHORT_VOL": ["options_routing_unavailable"],
        "ORB_SIP": [BASELINE_ONLY_PROBE],
    }
    assert report.skipped == {}  # fully-wired stub skips nothing


def test_registration_report_records_skipped_with_reason():
    """P.55 — a capability-gate skip lands in report.skipped with an
    operator-readable reason (the /api/thoughts + /api/strategies
    blocked-reason surface reads this)."""

    class _SkippingOrch(_StubOrchestrator):
        def register(self, strategy):
            if strategy.id == "LLM_EVENT":
                return ["anthropic", "event_router"]
            return super().register(strategy)

    orch = _SkippingOrch()
    report = register_all_strategies(orch, settings=_settings("PAPER"))
    assert "LLM_EVENT" not in report.registered
    assert report.skipped["LLM_EVENT"] == (
        "needs Anthropic key — add in Settings; "
        "no event source wired (EDGAR/Finnhub)"
    )


def test_blocked_reason_for_unknown_cap():
    from app.modules.strategies.registry import blocked_reason_for

    assert "missing capability: quantum" in blocked_reason_for(["quantum"])
    assert blocked_reason_for([]) == "capability check failed"


def test_paper_registers_full_suite_all_enabled():
    """THE P.53 fix: PAPER is the validation arena — every strategy
    registers AND enables (no more 30-paper-days-before-paper cycle).
    MOMENTUM_DEMO is DEMO-only."""
    orch = _StubOrchestrator()
    report = register_all_strategies(orch, settings=_settings("PAPER"))
    assert set(report.registered) == CORE_IDS
    assert set(report.enabled) == CORE_IDS - OPTIONS_BLOCKED - BASELINE_ONLY_BLOCKED
    assert report.disabled == {
        "EARNINGS_SHORT_VOL": ["options_routing_unavailable"],
        "ORB_SIP": [BASELINE_ONLY_PROBE],
    }
    assert "MOMENTUM_DEMO" not in report.registered


def test_live_posture_unchanged_unproven_strategies_disabled():
    """REGRESSION PIN: the paper bypass must NOT leak into LIVE — with
    zeroed track-record inputs, every gated strategy stays disabled."""
    orch = _StubOrchestrator()
    report = register_all_strategies(orch, settings=_settings("LIVE"))
    assert set(report.registered) == CORE_IDS
    # Only the hard-bypass stub stays enabled in LIVE.
    assert set(report.enabled) == {"HELLO_WORLD"}
    gated = CORE_IDS - {"HELLO_WORLD"}
    assert set(report.disabled) == gated
    for reasons in report.disabled.values():
        assert "mode_paper_bypass" not in reasons
    # P.91 — the two STRUCTURAL disables carry their own honest reasons in
    # LIVE (not the promotion-gate list): options routing + long-only.
    assert report.disabled["EARNINGS_SHORT_VOL"] == ["options_routing_unavailable"]
    assert report.disabled["PAIRS_STAT_ARB"] == ["requires_shorting: LIVE is long-only"]
    # P.98 E — and the validation-book-only probe keeps its own reason,
    # never the promotion-gate list: it is not awaiting promotion.
    assert report.disabled["ORB_SIP"] == [BASELINE_ONLY_PROBE]


def test_momentum_universes_are_full_scan_set():
    """Root cause #4: the scan strategies were ["AAPL"] ('scanned 1').
    ORB must scan the 18-name universe in every mode. (P.60.A:
    MOMENTUM_BASELINE consolidated away; P.84: MOMENTUM_V2 retired.)"""
    for mode in ("DEMO", "PAPER", "LIVE"):
        orch = _StubOrchestrator()
        register_all_strategies(orch, settings=_settings(mode))
        uni = orch.slots["ORB_BREAKOUT"].strategy.universe
        assert set(uni) == set(_DEMO_UNIVERSE), mode


def test_pairs_uses_demo_universe_in_paper():
    """The Russell-2000 fixture isn't bundled in the exe — PAPER must
    use the bundled demo universe like DEMO does (else silent)."""
    orch = _StubOrchestrator()
    register_all_strategies(orch, settings=_settings("PAPER"))
    pairs = orch.slots["PAIRS_STAT_ARB"].strategy
    entries = pairs.universe.select(min_adv=0.0, max_adv=None)
    assert len(entries) >= 4  # demo universe is populated


def test_boot_symbols_demo_includes_small_caps():
    syms = set(boot_symbols(_settings("DEMO")))
    assert set(_DEMO_UNIVERSE) <= syms
    assert len(syms) > len(_DEMO_UNIVERSE)  # small-cap union


def test_boot_symbols_paper_unions_small_caps():
    # P.55 — PAPER boots the small-cap universe too (REST-polled, not
    # WS-subscribed — see poll_only_symbols). Before this, the daily
    # cache/rings never held the 41 names in PAPER and
    # SMALL_CAP_RUNNER skipped everything on "prior close unavailable".
    syms = set(boot_symbols(_settings("PAPER")))
    assert set(_DEMO_UNIVERSE) <= syms
    assert len(syms) > len(_DEMO_UNIVERSE)


def test_poll_only_symbols_split_applies_to_paper_and_live():
    """P.91 Batch 5 — LIVE joins the REST-poll split.

    This is a LIVE BUG FIX, not just parity: SMALL_CAP_RUNNER's
    `warmup()` subscribes its 41-name universe unconditionally and the
    orchestrator warms every slot (enabled or not), so with an empty
    poll-only set a real LIVE AlpacaClient was handed ~58 websocket
    subscriptions — well past the ~30 free-plan cap."""
    from app.modules.strategies.registry import poll_only_symbols

    for mode in ("PAPER", "LIVE"):
        poll = poll_only_symbols(_settings(mode))
        assert len(poll) >= 30, mode  # the small-cap set
        # The WS-bound remainder stays at the 18-name core (under the
        # free-plan ~30-symbol websocket cap).
        boot = set(boot_symbols(_settings(mode)))
        assert boot - poll == set(_DEMO_UNIVERSE), mode
    # DEMO's DemoBroker REST-polls everything internally — no split.
    assert poll_only_symbols(_settings("DEMO")) == set()


def test_live_data_parity_matches_paper():
    """P.91 Batch 5 — a LIVE-promoted strategy must not be silently
    starved of the data its PAPER record was built on."""
    from app.modules.strategies.registry import (
        daily_cache_symbols,
        poll_only_symbols,
    )

    for fn in (boot_symbols, daily_cache_symbols):
        assert set(fn(_settings("LIVE"))) == set(fn(_settings("PAPER"))), fn.__name__
    assert poll_only_symbols(_settings("LIVE")) == poll_only_symbols(_settings("PAPER"))


def test_live_pairs_uses_the_bundled_universe_not_an_empty_load():
    """The Russell-2000 fixture is not bundled, so `load()` yields an
    EMPTY entry list and the scan keeps zero pairs. LIVE now uses the
    same bundled demo universe as DEMO/PAPER — which is exactly the
    18-name WS core, so it costs zero extra subscriptions."""
    from app.modules.strategies.registry import _build_suite

    for mode in ("DEMO", "PAPER", "LIVE"):
        suite = {s.id: s for s in _build_suite(_settings(mode))}
        pairs = suite.get("PAIRS_STAT_ARB")
        assert pairs is not None, mode
        assert len(pairs.universe.symbols) > 0, f"{mode}: PAIRS universe is empty"


def test_build_sizer_selection():
    from app.modules.risk.sizing import RiskSizer

    assert isinstance(build_sizer(_settings("DEMO")), RiskSizer)
    smart = SimpleNamespace(
        mode="PAPER",
        smart_sizer_enabled=True,
        risk_per_trade_pct=0.5,
        target_portfolio_vol_pct_daily=1.0,
        smart_sizer_vol_mult_clip_lo=0.5,
        smart_sizer_vol_mult_clip_hi=2.0,
        smart_sizer_correlation_kill=0.8,
        smart_sizer_min_edge_to_cost_ratio=1.5,
    )
    assert type(build_sizer(smart)).__name__ == "SmartSizer"


def test_build_orchestrator_rth_only_mode_aware():
    """V2 drift pin: soft_restart used to hardcode rth_only=True even
    in DEMO. The factory derives it from mode."""
    base = dict(
        market_data=None,
        sizer=None,
        executor=None,
        kill_switch=None,
    )
    demo = build_orchestrator(settings=_settings("DEMO"), **base)
    assert demo.rth_only is False
    paper = build_orchestrator(settings=_settings("PAPER"), **base)
    assert paper.rth_only is True


# ─────────────────────────── P.60.E ───────────────────────────


def test_p60e_strategies_register_and_gate_correctly():
    """The six P.60.E daily diversifiers register in every mode (they
    need only a broker object), enable in DEMO/PAPER (sandbox / paper
    bypass), and stay DISABLED in LIVE (PromotionGate — no track record
    yet)."""
    for mode in ("DEMO", "PAPER"):
        orch = _StubOrchestrator()
        report = register_all_strategies(orch, settings=_settings(mode))
        assert P60E_IDS <= set(report.registered), mode
        assert P60E_IDS <= set(report.enabled), mode

    orch = _StubOrchestrator()
    report = register_all_strategies(orch, settings=_settings("LIVE"))
    assert P60E_IDS <= set(report.registered)
    assert P60E_IDS & set(report.enabled) == set()  # all gated in LIVE
    assert P60E_IDS <= set(report.disabled)


def test_daily_cache_symbols_supersets_boot_and_is_not_ws_subscribed():
    """P.60.E — the daily cache must hold the multi-day strategies'
    ETF/index/cross-asset universes (deep history) ON TOP OF
    boot_symbols, but those ETFs must NOT leak into the websocket/boot
    subscription set (the WS cap stays at the 18-name core + smallcaps)."""
    from app.modules.strategies.registry import (
        _P60E_DAILY_UNIVERSE,
        daily_cache_symbols,
    )

    for mode in ("DEMO", "PAPER", "LIVE"):
        s = _settings(mode)
        cache = set(daily_cache_symbols(s))
        boot = set(boot_symbols(s))
        assert boot <= cache  # cache is a superset of the boot universe
        assert set(_P60E_DAILY_UNIVERSE) <= cache  # ETFs are cached
        # The ETF/index/cross-asset symbols are daily-cache ONLY — they
        # never appear in boot_symbols (the WS/DemoBroker subscription).
        assert set(_P60E_DAILY_UNIVERSE).isdisjoint(boot), mode
