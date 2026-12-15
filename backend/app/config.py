"""Application settings via pydantic-settings reading from .env.

Per T1 (desktop distribution): when running as a packaged app, the
`database_url` default resolves to the per-user data directory. The env
variable `DATABASE_URL` still overrides for dev / tests / docker.
Credentials (Alpaca / Anthropic / Finnhub) live in the OS keychain via
`app.modules.secrets`; the env-var fields below stay as fallback knobs
for non-packaged developer environments.
"""
from typing import Literal

from pydantic import AliasChoices, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.paths import database_url as _platform_db_url


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=[".env", "../.env"],
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # === Alpaca ===
    # P.91 — TWO credential slots; the trading VENUE is derived from MODE:
    #   PAPER → alpaca_key/secret (or the bundled paper key), paper=True
    #   LIVE  → alpaca_live_key/secret,                        paper=False
    # These env fields are dev fallbacks; the keychain wins (see
    # app.modules.secrets + lifespan._effective_credentials).
    alpaca_key: str = ""
    alpaca_secret: str = ""
    alpaca_live_key: str = ""
    alpaca_live_secret: str = ""
    # DEPRECATED (P.91): a no-op. The venue used to hang off this flag,
    # which let mode=PAPER route real orders to the live host. It is kept
    # only so old .env files still parse; a validator WARNs when it is
    # False so nobody believes it still does anything.
    alpaca_paper: bool = True
    alpaca_data_plan: Literal["BASIC", "ALGO_TRADER_PLUS", "ELITE"] = "BASIC"

    # === LLM ===
    anthropic_key: str = ""
    openai_key: str = ""
    finnhub_key: str = ""
    flexis_key: str = ""

    # === Alerting (T1.C / P.13.2) ===
    # Slack incoming-webhook URL for breaker / kill-switch / decay /
    # reconciler-drift alerts. Empty → operator only sees structured
    # log lines (still grep-able from `data/log_archive/`). Email is
    # not implemented in T1.C; deferred to P.G+.
    slack_alerts_webhook: str = ""
    email_alerts_to: str = ""

    # === Report email delivery (P.58.C) ===
    # The end-of-day / period reports are emailed to these recipients
    # (comma-separated) the moment each report file is written, IF the
    # operator has stored a sending Gmail + App Password in Settings →
    # Credentials (smtp_user / smtp_password).
    #
    # P.95 A6 — this MUST ship empty. It used to carry two of the original
    # operator's personal addresses, and it is not only the report list:
    # `lifespan._alert_email` falls back to it whenever `email_alerts_to`
    # is unset, so it is also the CRITICAL-alert (kill switch, daily-loss
    # breaker) destination. Any non-empty default silently mails a
    # stranger another operator's reports AND their risk alerts, with no
    # consent step and no UI naming the recipients. Empty degrades
    # cleanly: `parse_email_recipients("") -> []` -> EmailConfig.enabled
    # is False -> every send path skips and reports the gap. Operators set
    # their own via Settings → Reports (POST /api/settings/email-recipients,
    # persisted in engine_state and replayed at boot) or env
    # EMAIL_REPORTS_TO. Pinned by tests/unit/test_shipped_defaults_honest.py.
    email_reports_to: str = ""
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587

    # === EDGAR + Event router (P.C.S1) ===
    # SEC fair-access policy requires a descriptive User-Agent with a
    # contact email on every request. SEC blocks default UAs, so this
    # MUST be set before EdgarClient will start. Keep the email valid;
    # SEC will throttle / block on abuse.
    # P.53 — default UA so the keyless EDGAR 8-K poller (free, no API
    # key) always runs and the EventRouter exists for LLM_EVENT. SEC
    # fair-access asks for a contact — operators should override via
    # env (EDGAR_USER_AGENT, in the environment or .env) with a real
    # address.
    edgar_user_agent: str = "TRA-Trading/1.0 (operator@local)"

    # === Multi-tenant SaaS (P.F) ===
    # When True, every request must carry an X-Tenant-Id header (or
    # tenant_id query param) — single-operator default tenant is rejected.
    # Default False so existing operator behavior is unchanged; flip to
    # True only after the AES-GCM master key is configured + per-tenant
    # Alpaca keys have been onboarded.
    saas_require_tenant_header: bool = False
    # How many symbols the news-poller pulls per cycle. The Finnhub
    # free tier caps at 60 calls/min; we call once per symbol in the
    # watchlist on each poll. Keep watchlist small in DEMO/PAPER.
    event_router_news_watchlist: list[str] = []

    # === Time / locale ===
    tz: str = "America/New_York"

    # === Server ===
    host: str = "127.0.0.1"
    port: int = 8000
    cors_origins: list[str] = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ]

    # === Database ===
    # Default resolves to <user_data_dir>/data/trading.db when no env
    # override is set. Env `DATABASE_URL=sqlite+aiosqlite:///./data/x.db`
    # still works for dev and CI.
    database_url: str = Field(default_factory=_platform_db_url)

    # === WebSocket / admin auth ===
    ws_token: str = ""
    admin_token: str = ""

    # === Dashboard auth (P.55 — cloud deploys) ===
    # Empty (the desktop default) → no auth anywhere; the app binds
    # 127.0.0.1 and behaves exactly as before. Set (TRA_DASHBOARD_
    # PASSWORD or DASHBOARD_PASSWORD env) → every /api/* request and
    # the websocket require a login; the SPA shows a password screen.
    dashboard_password: str = Field(
        default="",
        validation_alias=AliasChoices(
            "TRA_DASHBOARD_PASSWORD",
            "DASHBOARD_PASSWORD",
            "dashboard_password",
        ),
    )

    # === Live trading guard (M6+) ===
    live_trading_enabled: bool = False
    # P.91 — `live_risk_per_trade_pct` (0.25%) is RETIRED: it had zero
    # readers; the LiveRampAllocator's week-1 cap (0.25% → 1.00%) is now the
    # single source of the LIVE per-trade base risk (SmartSizerInputs.
    # base_risk_pct_override). Kept as a deprecated no-op so an operator env
    # override still parses; nothing reads it.
    live_risk_per_trade_pct: float = 0.0025  # DEPRECATED (P.91) — no readers
    # P.91 — LIVE-only upper clip on SmartSizer's vol-target multiplier
    # (PAPER/DEMO keep `smart_sizer_vol_mult_clip_hi` = 4.0). A quiet name
    # may scale the ramp's base risk up at most 2x on the real account.
    live_vol_mult_clip_hi: float = 2.0

    # P.G — per-strategy ramp (4-week curve 0.25 → 0.50 → 0.75 → 1.00%).
    # `live_ramp_started_at` is YYYY-MM-DD or empty; the SleeveAllocator
    # computes the current week + per-strategy budget. `live_ramp_paused`
    # holds the current cap when the operator pauses progression.
    live_ramp_started_at: str = ""           # ISO date or empty
    live_ramp_paused: bool = False
    live_ramp_overrides: dict[str, float] = {}   # strategy_id → fixed pct
    live_ramp_week_caps: list[float] = [        # week 1, 2, 3, 4+
        0.0025, 0.0050, 0.0075, 0.0100,
    ]

    # === Baseline subsystem (P.41.H) ===
    # Parallel background subsystem that runs every registered strategy
    # on a virtual book regardless of the primary mode. Default OFF so
    # fresh installs don't surprise friend-shareable trial flow with
    # extra background work.
    baseline_enabled: bool = False
    baseline_starting_equity_per_strategy: float = 10_000.0
    # Capital tiers the weekly report projects each strategy's P&L to.
    # Default spans retail → small-prop scale.
    baseline_capital_tiers: list[float] = [5_000.0, 25_000.0, 100_000.0, 500_000.0]
    # Tick cadence for the BaselineRunner (seconds). Independent of the
    # primary orchestrator's tick_period_seconds — typically slower
    # because baseline doesn't need real-time fills.
    baseline_tick_period_seconds: float = 5.0
    # Weekly report cron — Sunday 17:00 ET by default.
    baseline_report_cron_weekday: int = 6  # 0=Mon ... 6=Sun
    baseline_report_cron_hour: int = 17
    baseline_report_cron_minute: int = 0
    # Per-book drawdown breaker — when a virtual book drops > this pct
    # from starting_equity, it pauses for the rest of the ISO week so
    # the report doesn't include a runaway loss.
    baseline_book_drawdown_pause_pct: float = 0.25

    # === Conviction gate (P.61 / P.76) ===
    # PAPER/DEMO overlay that decides which strategies place primary (paper)
    # capital. When True (default, P.76), every scored strategy starts UNLOCKED
    # (holds paper capital) on first run and is LOCKED ($0) automatically if its
    # realized record proves poor (the conviction evaluator's demote logic); a
    # locked strategy re-unlocks only by re-earning the strict PROVEN bar. When
    # False, strategies start LOCKED and must EARN their way up (the pre-P.76
    # posture). PAPER/DEMO ONLY — LIVE is governed by the stricter PromotionGate,
    # so this flag can never loosen a real-money control.
    conviction_start_unlocked: bool = True

    # === Mode (P.13.1 T1.0) ===
    # "PAPER" (default) → real Alpaca paper trading.
    # "DEMO" → DemoBroker swap; same orchestrator, virtual fills, no
    # broker calls. Operator-flippable via /api/mode/{demo,paper,live}.
    # "LIVE" → real money; further gated by live_trading_enabled + the
    # 7-check defense in live_trading_lock.py.
    mode: str = "PAPER"
    demo_starting_equity: float = 50_000.0
    # P.56 — baseline the dashboard's account-TOTAL P&L is measured
    # against in PAPER/LIVE (total_pnl = account_equity − baseline).
    # $100k is the Alpaca paper-account default, so a fresh operator
    # sees their real gain immediately. DEMO uses demo_starting_equity
    # instead. Persisted once in engine_state on first observation;
    # override here if your paper account started at a different value.
    account_equity_baseline_default: float = 100_000.0
    demo_poll_seconds: float = 5.0
    demo_slippage_bps: float = 5.0
    demo_replay_loop: bool = True
    # P.49 — how often DEMO refreshes real bars from the data feed.
    # All installs share the bundled key's Alpaca free-tier quota
    # (~200 req/min); 60s × 1 batched request/install keeps load low.
    # Raise this if the shared key ever saturates.
    demo_alpaca_refresh_seconds: int = 60

    # === Risk parameters ===
    risk_per_trade_pct: float = 0.01  # paper default
    max_concurrent_positions: int = 5
    max_concurrent_positions_live: int = 3
    sector_concurrent_cap: int = 3
    correlation_cap: float = 0.85
    cooldown_seconds: int = 300
    daily_loss_cap_pct: float = 0.05
    slippage_warn_bps: float = 15.0
    slippage_circuit_breaker_bps: float = 25.0

    # === SmartSizer (P.11 / P.12.1 T1.A) ===
    # When True, lifespan instantiates SmartSizer and the orchestrator routes
    # every proposal through vol-target + drawdown haircut + correlation kill
    # + cost-vs-edge gate. Defaults to True; set False to fall back to the
    # legacy fixed-fractional RiskSizer for an emergency rollback.
    smart_sizer_enabled: bool = True
    target_portfolio_vol_pct_daily: float = 0.005  # 0.5% daily vol contribution
    smart_sizer_correlation_kill: float = 0.85
    smart_sizer_min_edge_to_cost_ratio: float = 2.0
    smart_sizer_vol_mult_clip_lo: float = 0.25
    smart_sizer_vol_mult_clip_hi: float = 4.0

    # === P.98 — sizing/executor alignment + measurement levers (Sep 2026) ===
    # Every flag is a rollback lever; nothing here tunes an entry parameter,
    # a conviction constant or a probe. Defaults = the operator's Sep 9 2026
    # decisions (plan file, "Operator decisions").
    # A1 — PAPER/LIVE notional caps sized INSIDE the min-of-caps chain (trim,
    # don't reject at the executor ceiling).
    sizer_notional_caps_enabled: bool = True
    # A2 — the strategy's own SizeHint fraction becomes a cut-only base override
    # (0.5% designed risk is no longer doubled to the sizer's 1% base).
    sizer_honor_strategy_risk_pct: bool = True
    # D — quarter-Kelly ceiling from the realized record (n >= 30, cut-only).
    kelly_cap_enabled: bool = True
    kelly_fraction: float = 0.25
    kelly_min_trades: int = 30
    # C — honor registered MULTI_DAY holds up to MAX_HOLD_CAP_MULTI_DAY_SECONDS
    # (35 d) instead of the flat 7-day cap; INTRADAY/EVENT_DRIVEN unchanged.
    honor_registered_holds_multi_day: bool = True
    # C — VOL_MANAGED_SPY requests 7 d itself (R-004 registers no hold); raise
    # only by explicit opt-in so the probe is not re-parameterised by default.
    vms_max_hold_days: int = 7
    # F — regime detector loop (measure-only by default: regime is computed,
    # stamped and attributed; the registered gates stay inert until enforce).
    regime_detector_enabled: bool = True
    regime_enforce_gates: bool = False

    # === Universe ===
    universe_size: int = 30  # Basic plan caps at 30; bump to 50 on ATP
    universe_rotation_min: int = 30
    sector_cap_pct: float = 0.30
    liquidity_min_dollars: float = 20_000_000
    price_floor: float = 5.0
    price_ceiling: float = 1500.0

    # === Tick scheduler ===
    # Float so integration tests can override to sub-second cadences
    # (P.41.F F5). Production default stays 5s.
    tick_period_seconds: float = 5.0
    regime_period_seconds: int = 60
    universe_period_seconds: int = 1800
    equity_sample_period_seconds: int = 60
    reconciler_period_seconds: int = 30

    # === Optimizer ===
    optimizer_cron_hour: int = 17
    optimizer_cron_minute: int = 0
    optimizer_min_trades: int = 30
    optimizer_acceptance_margin: float = 1.02
    optimizer_dsr_threshold: float = 0.95
    optimizer_rejection_review_threshold: int = 10
    optimizer_window_days: int = 90
    optimizer_n_folds: int = 5
    optimizer_train_days: int = 60
    optimizer_test_days: int = 14
    optimizer_embargo_days: int = 1

    # === Evolution ===
    evolution_period_hours: int = 6
    evolution_population_size: int = 10
    evolution_elites: int = 2
    evolution_tournament_size: int = 3
    evolution_acceptance_margin: float = 1.05  # stricter than optimizer

    # === Adaptive ===
    adaptive_human_trade_weight: float = 1.5
    adaptive_decay_half_life_days: int = 30

    # === IC tracker ===
    ic_window: int = 100
    ic_min_trades_for_decision: int = 30
    ic_mute_threshold: float = -0.02
    ic_unmute_threshold: float = 0.05
    ic_min_trades_to_unmute: int = 100

    # === Daily report ===
    daily_report_cron_hour: int = 16
    daily_report_cron_minute: int = 5

    # === P.48 — report file output ===
    # Folder where report FILES are written (daily/weekly/monthly/
    # quarterly/seasonal/annual HTML). Empty → auto-resolve to the
    # operator's Desktop ("TRA Trading Reports/"). See
    # paths.reports_output_dir().
    reports_output_dir: str = ""
    # Quarterly + seasonal report cron fire time (ET). Same 17:00
    # default as weekly/monthly/annual.
    period_report_cron_hour: int = 17
    period_report_cron_minute: int = 0

    # === Backup / retention ===
    backup_cron_hour: int = 3
    backup_cron_minute: int = 15
    backup_retention_days: int = 14
    # (P.90 B7 — the dead `log_retention_days` setting was DELETED: nothing
    # ever read it. Log retention is size-based — RotatingFileHandler in
    # cli.py, 20MB × 30 backups.)

    # === Feature flags ===
    pdt_rule_active: bool = True  # phase-in until October 20, 2027
    section_475f_elected: bool = False
    serve_frontend: bool = False
    debug: bool = False

    # === Logging ===
    log_level: Literal["DEBUG", "INFO", "WARN", "ERROR"] = "INFO"

    @model_validator(mode="after")
    def _warn_retired_alpaca_paper(self):
        # P.91 — the flag no longer selects the venue. Somebody who set
        # ALPACA_PAPER=false in an .env expected LIVE routing; tell them
        # loudly where that lives now instead of silently ignoring it.
        if self.alpaca_paper is False:
            import structlog

            structlog.get_logger("config").warning(
                "config.alpaca_paper_retired",
                hint=(
                    "ALPACA_PAPER=false is ignored since P.91 — the venue is "
                    "derived from MODE. Put a LIVE account key in "
                    "ALPACA_LIVE_KEY/ALPACA_LIVE_SECRET (or Settings → "
                    "Credentials → LIVE account) and switch to LIVE mode."
                ),
            )
        return self
