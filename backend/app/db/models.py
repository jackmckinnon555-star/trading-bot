"""SQLAlchemy 2.0 typed models for all 16 tables.

DDL spec lives in plan §5. Indexes match plan exactly. JSON columns use SQLite TEXT
under the hood; Postgres migration (Step 54) will convert to JSONB.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


# ============================================================
# 1. Trades
# ============================================================
class TradeModel(Base):
    __tablename__ = "trades"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    symbol: Mapped[str] = mapped_column(String, nullable=False)
    side: Mapped[str] = mapped_column(String, nullable=False)
    entry_time: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    entry_price: Mapped[float] = mapped_column(Float, nullable=False)
    exit_time: Mapped[datetime | None] = mapped_column(DateTime)
    exit_price: Mapped[float | None] = mapped_column(Float)
    qty: Mapped[int] = mapped_column(Integer, nullable=False)
    pnl: Mapped[float | None] = mapped_column(Float)
    pnl_pct: Mapped[float | None] = mapped_column(Float)
    reason: Mapped[str | None] = mapped_column(String)
    signal_score: Mapped[float | None] = mapped_column(Float)
    signal_tags: Mapped[list[str] | None] = mapped_column(JSON)
    regime: Mapped[str | None] = mapped_column(String)
    price_tier: Mapped[str | None] = mapped_column(String)
    atr_stop_mult: Mapped[float | None] = mapped_column(Float)
    atr_target_mult: Mapped[float | None] = mapped_column(Float)
    max_hold_seconds: Mapped[int | None] = mapped_column(Integer)
    stop_price: Mapped[float | None] = mapped_column(Float)
    target_price: Mapped[float | None] = mapped_column(Float)
    slippage_bps: Mapped[float | None] = mapped_column(Float)
    source: Mapped[str | None] = mapped_column(String)
    status: Mapped[str] = mapped_column(String, default="OPEN", nullable=False)
    alpaca_order_id: Mapped[str | None] = mapped_column(String, unique=True)
    idempotency_key: Mapped[str | None] = mapped_column(String, unique=True)
    sm_state: Mapped[str | None] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.current_timestamp())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.current_timestamp())

    # P.11 methodology — cost-honest fields, populated at submit time so
    # post-hoc analysis can decompose realized P&L into edge vs friction.
    expected_edge_dollars: Mapped[float | None] = mapped_column(Float)
    expected_costs_dollars: Mapped[float | None] = mapped_column(Float)
    cost_drag_bps: Mapped[float | None] = mapped_column(Float)
    vol_target_mult: Mapped[float | None] = mapped_column(Float)
    regime_at_entry: Mapped[str | None] = mapped_column(String)

    # P.98 B2 — MEASURED exit-side slippage on the row itself, so a round
    # trip's realized friction lives next to its pnl. `slippage_bps` above
    # is the ENTRY leg (intended entry_price vs fill); both legs use the
    # P.82 sign convention — adverse-positive (a fill worse than its
    # reference is positive; consumers abs() it). References: a bracket
    # child-leg exit measures against the row's own stop_price / target_
    # price; executor.close() measures against the two-sided FRESH quote
    # mid captured BEFORE the close (else the last ring close). NULL when
    # no honest reference exists — never a fabricated number.
    # `realized_slippage_bps_round_trip` = entry + exit when BOTH are
    # known, else NULL. `cost_drag_bps` stays the submit-time ESTIMATE.
    # Migration 0025 adds both on existing installs (the bootstrap
    # reconciler also self-heals them from this model).
    exit_slippage_bps: Mapped[float | None] = mapped_column(Float)
    realized_slippage_bps_round_trip: Mapped[float | None] = mapped_column(Float)

    # P.24 — operator-facing journal annotation. Persisted on the trade
    # row so closed trades can be annotated retrospectively without a
    # separate journal table. Null until the operator types a note.
    note: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        CheckConstraint("side IN ('BUY','SELL')", name="ck_trades_side"),
        CheckConstraint("status IN ('OPEN','CLOSED','CANCELED','RECONCILED')", name="ck_trades_status"),
        Index("idx_trades_entry_time", entry_time.desc()),
        Index("idx_trades_symbol_entry", "symbol", entry_time.desc()),
        Index("idx_trades_status", "status"),
        Index("idx_trades_reason", "reason"),
        Index("idx_trades_regime", "regime"),
        Index("idx_trades_regime_at_entry", "regime_at_entry"),
        # P.50.B3 — serves realized_pnl_today() + list_closed_on()
        # (WHERE status='CLOSED' AND exit_time range). Migration 0020
        # backfills it on existing installs (bootstrap reconcile patches
        # tables/columns, not indexes).
        Index("idx_trades_status_exit", "status", "exit_time"),
    )


# ============================================================
# 2. Signals
# ============================================================
class SignalModel(Base):
    __tablename__ = "signals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    symbol: Mapped[str] = mapped_column(String, nullable=False)
    score: Mapped[float] = mapped_column(Float, nullable=False)
    breakdown_json: Mapped[dict | None] = mapped_column(JSON)
    tags_json: Mapped[list | None] = mapped_column(JSON)
    would_trigger: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    trade_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("trades.id", ondelete="SET NULL"))
    regime: Mapped[str | None] = mapped_column(String)
    rank: Mapped[int | None] = mapped_column(Integer)
    rejection_reason: Mapped[str | None] = mapped_column(String)

    __table_args__ = (
        Index("idx_signals_ts", ts.desc()),
        Index("idx_signals_symbol_ts", "symbol", ts.desc()),
        Index("idx_signals_trade", "trade_id"),
    )


# ============================================================
# 3. Regime History
# ============================================================
class RegimeHistoryModel(Base):
    __tablename__ = "regime_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime)
    regime: Mapped[str] = mapped_column(String, nullable=False)
    vix: Mapped[float | None] = mapped_column(Float)
    spy_pct: Mapped[float | None] = mapped_column(Float)
    breadth_pct: Mapped[float | None] = mapped_column(Float)
    dispersion: Mapped[float | None] = mapped_column(Float)

    __table_args__ = (
        Index("idx_regime_started", started_at.desc()),
    )


# ============================================================
# 4. Optimizer Runs
# ============================================================
class OptimizerRunModel(Base):
    __tablename__ = "optimizer_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    fold_count: Mapped[int | None] = mapped_column(Integer)
    trade_window_start: Mapped[datetime | None] = mapped_column(DateTime)
    trade_window_end: Mapped[datetime | None] = mapped_column(DateTime)
    best_combo_json: Mapped[dict | None] = mapped_column(JSON)
    best_fitness: Mapped[float | None] = mapped_column(Float)
    current_fitness: Mapped[float | None] = mapped_column(Float)
    accepted: Mapped[int | None] = mapped_column(Integer)
    rejection_index: Mapped[int | None] = mapped_column(Integer)
    notes: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        Index("idx_optimizer_started", started_at.desc()),
    )


# ============================================================
# 5. Optimizer Params History
# ============================================================
class OptimizerParamsHistoryModel(Base):
    __tablename__ = "optimizer_params_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    applied_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    atr_stop_mult: Mapped[float | None] = mapped_column(Float)
    atr_target_mult: Mapped[float | None] = mapped_column(Float)
    max_hold_mult: Mapped[float | None] = mapped_column(Float)
    min_score: Mapped[float | None] = mapped_column(Float)
    source: Mapped[str | None] = mapped_column(String)
    run_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("optimizer_runs.id", ondelete="SET NULL"))

    __table_args__ = (
        Index("idx_optparams_applied", applied_at.desc()),
    )


# ============================================================
# 6. Evolution Generations
# ============================================================
class EvolutionGenerationModel(Base):
    __tablename__ = "evolution_generations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    gen_number: Mapped[int] = mapped_column(Integer, nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    population_json: Mapped[list | None] = mapped_column(JSON)
    best_fitness: Mapped[float | None] = mapped_column(Float)
    mean_fitness: Mapped[float | None] = mapped_column(Float)
    champion_genome_json: Mapped[dict | None] = mapped_column(JSON)

    __table_args__ = (
        Index("idx_evolution_gen", gen_number.desc()),
    )


# ============================================================
# 7. Overrides
# ============================================================
class OverrideModel(Base):
    __tablename__ = "overrides"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    trade_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("trades.id", ondelete="SET NULL"))
    kind: Mapped[str] = mapped_column(String, nullable=False)
    payload_json: Mapped[dict | None] = mapped_column(JSON)
    user_label: Mapped[str | None] = mapped_column(String)

    __table_args__ = (
        CheckConstraint(
            "kind IN ('HUMAN_SELL','TARGET_ADJUST','STOP_ADJUST','MANUAL_ENTRY')",
            name="ck_overrides_kind",
        ),
        Index("idx_overrides_ts", ts.desc()),
        Index("idx_overrides_kind", "kind"),
    )


# ============================================================
# 8. Daily Reports
# ============================================================
class DailyReportModel(Base):
    __tablename__ = "daily_reports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    date: Mapped[date] = mapped_column(Date, unique=True, nullable=False)
    trades: Mapped[int | None] = mapped_column(Integer)
    wins: Mapped[int | None] = mapped_column(Integer)
    losses: Mapped[int | None] = mapped_column(Integer)
    win_rate: Mapped[float | None] = mapped_column(Float)
    total_pnl: Mapped[float | None] = mapped_column(Float)
    avg_win: Mapped[float | None] = mapped_column(Float)
    avg_loss: Mapped[float | None] = mapped_column(Float)
    profit_factor: Mapped[float | None] = mapped_column(Float)
    avg_slippage: Mapped[float | None] = mapped_column(Float)
    narrative_md: Mapped[str | None] = mapped_column(Text)


# ============================================================
# 9. Equity Curve Snapshots
# ============================================================
class EquitySnapshotModel(Base):
    __tablename__ = "equity_curve_snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    realized_pnl: Mapped[float | None] = mapped_column(Float)
    unrealized_pnl: Mapped[float | None] = mapped_column(Float)
    combined_pnl: Mapped[float | None] = mapped_column(Float)
    open_positions: Mapped[int | None] = mapped_column(Integer)
    spy_close: Mapped[float | None] = mapped_column(Float)
    qqq_close: Mapped[float | None] = mapped_column(Float)
    # P.56 — absolute broker account equity (alpaca.get_account().equity;
    # DemoBroker reports one too). Drives the dashboard's account-total
    # P&L + the real equity curve. NULL on pre-P.56 rows; migration 0021
    # adds the column and the bootstrap reconciler backfills it on
    # existing installs.
    account_equity: Mapped[float | None] = mapped_column(Float)
    # P.91 Batch 5 review — WHICH mode's account this row measured. One DB
    # file serves DEMO/PAPER/LIVE, so without this the header's last-known
    # fallback could subtract the LIVE baseline from a PAPER-account equity
    # row after a runtime switch and report a large fabricated profit.
    # NULL on pre-0023 rows = "unknown", which readers refuse to attribute.
    mode: Mapped[str | None] = mapped_column(String(8))

    __table_args__ = (
        Index("idx_equity_ts", ts.desc()),
    )


# ============================================================
# 9b. Risk Breaches (daily-routine plan, 2026-05-29)
# ============================================================
class RiskBreachModel(Base):
    __tablename__ = "risk_breaches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String, nullable=False, default="default")
    breach_ts: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.current_timestamp()
    )
    breach_type: Mapped[str] = mapped_column(String, nullable=False)
    tier: Mapped[str] = mapped_column(String, nullable=False)
    limit_value: Mapped[float | None] = mapped_column(Float)
    current_value: Mapped[float | None] = mapped_column(Float)
    action_taken: Mapped[str | None] = mapped_column(String)
    strategy_id: Mapped[str | None] = mapped_column(String)
    payload_json: Mapped[dict | None] = mapped_column(JSON)

    __table_args__ = (
        Index("idx_risk_breaches_tenant_ts", "tenant_id", breach_ts.desc()),
        Index("idx_risk_breaches_type", "breach_type"),
    )


# ============================================================
# 10. Slippage Log
# ============================================================
class SlippageModel(Base):
    __tablename__ = "slippage_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    symbol: Mapped[str] = mapped_column(String, nullable=False)
    signal_price: Mapped[float | None] = mapped_column(Float)
    fill_price: Mapped[float | None] = mapped_column(Float)
    slippage_bps: Mapped[float | None] = mapped_column(Float)
    trade_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("trades.id", ondelete="SET NULL"))

    __table_args__ = (
        Index("idx_slippage_symbol", "symbol", ts.desc()),
    )


# ============================================================
# 11. Universe Snapshots
# ============================================================
class UniverseSnapshotModel(Base):
    __tablename__ = "universe_snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    symbols_json: Mapped[list | None] = mapped_column(JSON)
    scores_json: Mapped[dict | None] = mapped_column(JSON)
    tier_assignments_json: Mapped[dict | None] = mapped_column(JSON)

    __table_args__ = (
        Index("idx_universe_ts", ts.desc()),
    )


# ============================================================
# 12. Bot Logs
# ============================================================
class BotLogModel(Base):
    __tablename__ = "bot_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    level: Mapped[str] = mapped_column(String, nullable=False)
    module: Mapped[str] = mapped_column(String, nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    ctx_json: Mapped[dict | None] = mapped_column(JSON)

    __table_args__ = (
        Index("idx_logs_ts", ts.desc()),
        Index("idx_logs_module_ts", "module", ts.desc()),
        Index("idx_logs_level", "level"),
    )


# ============================================================
# 13. Engine State (single-row durability)
# ============================================================
class EngineStateModel(Base):
    __tablename__ = "engine_state"

    key: Mapped[str] = mapped_column(String, primary_key=True)
    value_json: Mapped[Any] = mapped_column(JSON, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.current_timestamp())


# ============================================================
# 14. News Cache
# ============================================================
class NewsCacheModel(Base):
    __tablename__ = "news_cache"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    symbol: Mapped[str | None] = mapped_column(String)
    ts: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    headline: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str | None] = mapped_column(String)
    url: Mapped[str | None] = mapped_column(String)
    sentiment: Mapped[float | None] = mapped_column(Float)

    __table_args__ = (
        Index("idx_news_symbol_ts", "symbol", ts.desc()),
        Index("idx_news_ts", ts.desc()),
    )


# ============================================================
# 15. Factor IC Snapshots (added in 0002 migration in plan;
#     baseline includes it for greenfield simplicity)
# ============================================================
class FactorIcSnapshotModel(Base):
    __tablename__ = "factor_ic_snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    factor_id: Mapped[str] = mapped_column(String, nullable=False)
    rolling_ic: Mapped[float | None] = mapped_column(Float)
    n_trades: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    weight: Mapped[float | None] = mapped_column(Float)
    muted: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    __table_args__ = (
        Index("idx_factor_ic_ts", ts.desc()),
        Index("idx_factor_ic_factor", "factor_id", ts.desc()),
    )


# ============================================================
# 16. Audit Log (hash-chained for live mode)
# ============================================================
class AuditLogModel(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime, server_default=func.current_timestamp())
    action: Mapped[str] = mapped_column(String, nullable=False)
    user: Mapped[str] = mapped_column(String, default="system", nullable=False)
    payload_json: Mapped[dict | None] = mapped_column(JSON)

    __table_args__ = (
        Index("idx_audit_log_ts", ts.desc()),
        Index("idx_audit_log_action", "action"),
    )


# ============================================================
# 17. Tenants (added in 0006_multi_tenant — pivot plan §P.A.6)
#
# Per-tenant metadata + encrypted broker credentials. Single-operator mode
# runs as one row id='default'. SaaS mode adds one row per paid seat.
# ============================================================
class TenantModel(Base):
    __tablename__ = "tenants"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    display_name: Mapped[str | None] = mapped_column(String)
    plan: Mapped[str] = mapped_column(String, nullable=False, default="free")
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.current_timestamp()
    )
    alpaca_key_encrypted: Mapped[str | None] = mapped_column(Text)
    alpaca_secret_encrypted: Mapped[str | None] = mapped_column(Text)
    anthropic_key_encrypted: Mapped[str | None] = mapped_column(Text)
    finnhub_key_encrypted: Mapped[str | None] = mapped_column(Text)
    alpaca_paper: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    metadata_json: Mapped[dict | None] = mapped_column(JSON)


# ============================================================
# 18. Strategy runs (added in 0007 — pivot plan §P.B.6)
#
# Lifecycle log: REGISTERED / STARTED / DISABLED / ENABLED / UNREGISTERED.
# Used by /api/strategies/{id}/history and the audit chain.
# ============================================================
class StrategyRunModel(Base):
    __tablename__ = "strategy_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String, nullable=False, default="default")
    strategy_id: Mapped[str] = mapped_column(String, nullable=False)
    event: Mapped[str] = mapped_column(String, nullable=False)
    ts: Mapped[datetime] = mapped_column(DateTime, server_default=func.current_timestamp())
    payload_json: Mapped[dict | None] = mapped_column(JSON)

    __table_args__ = (
        Index("idx_strategy_runs_tenant_strategy", "tenant_id", "strategy_id"),
        Index("idx_strategy_runs_ts", "ts"),
    )


# ============================================================
# 19. Strategy track record (added in 0007 — pivot plan §P.B.6)
#
# Per-(tenant, strategy) nightly snapshot. SleeveAllocator + UI consume the
# most-recent row per pair to render performance and re-allocate capital.
# ============================================================
class StrategyTrackRecordModel(Base):
    __tablename__ = "strategy_track_record"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String, nullable=False, default="default")
    strategy_id: Mapped[str] = mapped_column(String, nullable=False)
    snapshot_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.current_timestamp())
    n_trades: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    wins: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    losses: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    win_rate: Mapped[float | None] = mapped_column(Float)
    total_pnl: Mapped[float | None] = mapped_column(Float)
    realized_pnl: Mapped[float | None] = mapped_column(Float)
    unrealized_pnl: Mapped[float | None] = mapped_column(Float)
    sharpe: Mapped[float | None] = mapped_column(Float)
    sortino: Mapped[float | None] = mapped_column(Float)
    profit_factor: Mapped[float | None] = mapped_column(Float)
    max_drawdown_pct: Mapped[float | None] = mapped_column(Float)
    rolling_30d_pnl: Mapped[float | None] = mapped_column(Float)
    ic_score: Mapped[float | None] = mapped_column(Float)
    sleeve_pct: Mapped[float | None] = mapped_column(Float)
    metadata_json: Mapped[dict | None] = mapped_column(JSON)

    # P.11 methodology — realized-vs-backtest deviation tracking. Used by
    # PromotionGate (refuse promotion when realized < 50% of backtest) and
    # EdgeDecayMonitor (auto-disable when realized stays below for 60d).
    realized_slippage_bps_p50: Mapped[float | None] = mapped_column(Float)
    realized_slippage_bps_p95: Mapped[float | None] = mapped_column(Float)
    cost_drag_bps_avg: Mapped[float | None] = mapped_column(Float)
    expected_vs_realized_sharpe_ratio: Mapped[float | None] = mapped_column(Float)
    backtest_sharpe: Mapped[float | None] = mapped_column(Float)

    __table_args__ = (
        Index("idx_strategy_tr_tenant_strategy", "tenant_id", "strategy_id"),
        Index("idx_strategy_tr_snapshot", "snapshot_at"),
    )


# ============================================================
# 20. Pending review queue (T1.D / pivot plan §P.13.3)
#
# When a Strategy declares `requires_hitl=True`, the orchestrator parks
# its proposals here instead of submitting to the executor. Operator
# approves / rejects via the UI; expired entries auto-flip to EXPIRED.
# ============================================================
class PendingReviewModel(Base):
    __tablename__ = "pending_review"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String, nullable=False, default="default")
    strategy_id: Mapped[str] = mapped_column(String, nullable=False)
    symbol: Mapped[str] = mapped_column(String, nullable=False)
    side: Mapped[str] = mapped_column(String, nullable=False)
    proposed_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.current_timestamp()
    )
    decision_window_until: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    decision: Mapped[str] = mapped_column(String, nullable=False, default="PENDING")
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)
    decided_by: Mapped[str | None] = mapped_column(String)
    decided_reason: Mapped[str | None] = mapped_column(String)
    proposal_json: Mapped[dict | None] = mapped_column(JSON)
    rationale: Mapped[str | None] = mapped_column(String)
    confidence: Mapped[float | None] = mapped_column(Float)
    extra_json: Mapped[dict | None] = mapped_column(JSON)
    # P.26 — proposal_type lets the same queue carry both trade
    # proposals ("TRADE" — the existing default) and Tier-4 meta
    # proposals ("PARAM_ADJUSTMENT" / "STRATEGY_DISABLE" / "STRATEGY_ENABLE").
    proposal_type: Mapped[str] = mapped_column(
        String, nullable=False, default="TRADE", server_default="TRADE"
    )

    __table_args__ = (
        CheckConstraint(
            "decision IN ('PENDING','APPROVED','REJECTED','EXPIRED')",
            name="ck_pending_review_decision",
        ),
        CheckConstraint("side IN ('BUY','SELL')", name="ck_pending_review_side"),
        Index(
            "idx_pending_review_tenant_decision",
            "tenant_id",
            "decision",
        ),
        Index("idx_pending_review_window", "decision_window_until"),
        Index(
            "idx_pending_review_type_decision",
            "proposal_type",
            "decision",
        ),
    )


# ============================================================
# 17. Learning state snapshots (P.27.A — time machine)
# ============================================================
class LearningStateSnapshotModel(Base):
    __tablename__ = "learning_state_snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.current_timestamp()
    )
    kind: Mapped[str] = mapped_column(String, nullable=False)
    payload_json: Mapped[dict | None] = mapped_column(JSON)
    source: Mapped[str] = mapped_column(
        String, nullable=False, default="periodic", server_default="periodic"
    )

    __table_args__ = (
        CheckConstraint(
            "kind IN ('engine_state','factor_ic','tunable_params','full')",
            name="ck_snapshot_kind",
        ),
        CheckConstraint(
            "source IN ('periodic','manual','pre_apply','eod')",
            name="ck_snapshot_source",
        ),
        Index("idx_snapshots_ts", ts.desc()),
        Index("idx_snapshots_kind_ts", "kind", ts.desc()),
    )


# ============================================================
# 22. Counterfactual Forks (P.28.B2)
# ============================================================
class CounterfactualForkModel(Base):
    __tablename__ = "counterfactual_forks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parent_review_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    strategy_id: Mapped[str] = mapped_column(String, nullable=False)
    proposal_kind: Mapped[str] = mapped_column(String, nullable=False)
    proposed_change_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    ts_started: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    ts_collapsed: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    operator_decision: Mapped[str | None] = mapped_column(String, nullable=True)
    canonical_pnl: Mapped[float | None] = mapped_column(Float, nullable=True)
    counterfactual_pnl: Mapped[float | None] = mapped_column(Float, nullable=True)
    delta: Mapped[float | None] = mapped_column(Float, nullable=True)
    n_canonical_trades: Mapped[int | None] = mapped_column(Integer, nullable=True)
    n_counterfactual_trades: Mapped[int | None] = mapped_column(Integer, nullable=True)

    __table_args__ = (
        CheckConstraint(
            "proposal_kind IN ('PARAM_ADJUSTMENT','STRATEGY_DISABLE','STRATEGY_ENABLE')",
            name="ck_fork_proposal_kind",
        ),
        CheckConstraint(
            "operator_decision IS NULL OR operator_decision IN ('APPROVED','REJECTED','EXPIRED')",
            name="ck_fork_operator_decision",
        ),
        Index("idx_fork_active", "ts_collapsed"),
        Index("idx_fork_review", "parent_review_id"),
        Index("idx_fork_strategy_started", "strategy_id", "ts_started"),
    )


# ============================================================
# 23. Freeze Windows (P.28.C4)
# ============================================================
class FreezeWindowModel(Base):
    __tablename__ = "freeze_windows"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    strategy_id: Mapped[str | None] = mapped_column(String, nullable=True)
    param: Mapped[str | None] = mapped_column(String, nullable=True)
    from_iso: Mapped[str] = mapped_column(String, nullable=False)
    until_iso: Mapped[str] = mapped_column(String, nullable=False)
    reason: Mapped[str | None] = mapped_column(String, nullable=True)
    by: Mapped[str] = mapped_column(
        String, nullable=False, default="operator", server_default="operator"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.current_timestamp()
    )

    __table_args__ = (
        Index("idx_freeze_strat_param", "strategy_id", "param"),
        Index("idx_freeze_until", "until_iso"),
    )


class AgentInboxModel(Base):
    """P.41.A.3 — auto-captured 5xx/404 fix candidates.

    The error_capture middleware writes one row per failing /api/*
    response. Each row is "unconsumed" until an agent session
    references it via `consumed_by_session_id`.

    Source values:
      * 5xx, 4xx — backend HTTP responses
      * frontend_error — `agent_reporter.ts` POSTs from useQuery / boundary
      * dead_loop — health-tasks watchdog (P.41.B)
      * audit_corruption — chain verification fails (P.41.B)
      * operator_explicit — operator clicked "🤖 Fix this →"
    """

    __tablename__ = "agent_inbox"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.current_timestamp()
    )
    source: Mapped[str] = mapped_column(String, nullable=False)
    path: Mapped[str | None] = mapped_column(String, nullable=True)
    status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    payload_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    consumed_by_session_id: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )
    consumed_outcome: Mapped[str | None] = mapped_column(String, nullable=True)

    __table_args__ = (
        CheckConstraint(
            "source IN ('5xx','4xx','frontend_error','dead_loop',"
            "'audit_corruption','operator_explicit')",
            name="ck_agent_inbox_source",
        ),
        CheckConstraint(
            "consumed_outcome IS NULL OR consumed_outcome IN "
            "('fixed','could_not_fix','ignored','dismissed')",
            name="ck_agent_inbox_outcome",
        ),
        Index("idx_agent_inbox_unconsumed", "consumed_at", "ts"),
        Index("idx_agent_inbox_path_ts", "path", "ts"),
    )


class AgentSessionModel(Base):
    """P.41.A.2 — one tool-use loop run.

    Each row captures: original request, mode at start, status,
    token + tool-call counters, files modified, summary, streamed
    events. The events_json column carries the WS-streamed event
    log so the frontend can render the session timeline post-hoc
    even after the WS connection drops.
    """

    __tablename__ = "agent_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.current_timestamp()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(
        String, nullable=False, default="active", server_default="active"
    )
    trigger_source: Mapped[str] = mapped_column(
        String, nullable=False, default="operator_drawer",
        server_default="operator_drawer",
    )
    trigger_payload_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    request_text: Mapped[str] = mapped_column(Text, nullable=False)
    mode_at_start: Mapped[str] = mapped_column(
        String, nullable=False, default="DEMO", server_default="DEMO"
    )
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    tokens_in: Mapped[int] = mapped_column(Integer, nullable=False, default=0,
                                            server_default="0")
    tokens_out: Mapped[int] = mapped_column(Integer, nullable=False, default=0,
                                             server_default="0")
    cost_usd: Mapped[float] = mapped_column(Float, nullable=False, default=0.0,
                                              server_default="0.0")
    tool_calls_made: Mapped[int] = mapped_column(Integer, nullable=False, default=0,
                                                  server_default="0")
    elapsed_s: Mapped[float] = mapped_column(Float, nullable=False, default=0.0,
                                               server_default="0.0")
    files_modified_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    events_json: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        CheckConstraint(
            "status IN ('active','fixed','could_not_fix','needs_operator',"
            "'aborted','token_budget_exceeded','time_budget_exceeded',"
            "'tool_call_budget_exceeded','no_finish_called')",
            name="ck_agent_sessions_status",
        ),
        Index("idx_agent_sessions_started_desc", "started_at"),
        Index("idx_agent_sessions_status", "status"),
    )


# ============================================================
# 22. Baseline subsystem (P.41.H)
# ============================================================
class BaselineBookModel(Base):
    """One row per (tenant, strategy) virtual book.

    Opened on first baseline run for that strategy; only closed on
    operator reset. `current_equity` is updated by the runner after
    each closed trade so the dashboard summary can read it without
    re-aggregating the trade ledger.
    """

    __tablename__ = "baseline_books"

    id: Mapped[int] = mapped_column(
        Integer, primary_key=True, autoincrement=True,
    )
    tenant_id: Mapped[str] = mapped_column(
        String, nullable=False, server_default="default",
    )
    strategy_id: Mapped[str] = mapped_column(String, nullable=False)
    starting_equity: Mapped[float] = mapped_column(Float, nullable=False)
    current_equity: Mapped[float] = mapped_column(Float, nullable=False)
    opened_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.current_timestamp(),
    )
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "strategy_id", "opened_at",
            name="uq_baseline_books_tenant_strat_opened",
        ),
        Index("idx_baseline_books_strategy", "strategy_id"),
        Index("idx_baseline_books_open", "closed_at"),
    )


class BaselineTradeModel(Base):
    """Mirror of `trades` schema scoped to a baseline book.

    Kept in a separate table so baseline activity never pollutes the
    primary book's analytics, the audit chain hash flow, or the
    optimizer's training set. Cost-honest fields (expected_edge,
    expected_costs, cost_drag_bps) are populated on submit so the
    weekly report can project the ledger to higher capital tiers
    using the same CostModel.
    """

    __tablename__ = "baseline_trades"

    id: Mapped[int] = mapped_column(
        Integer, primary_key=True, autoincrement=True,
    )
    tenant_id: Mapped[str] = mapped_column(
        String, nullable=False, server_default="default",
    )
    book_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("baseline_books.id", ondelete="CASCADE"),
        nullable=False,
    )
    strategy_id: Mapped[str] = mapped_column(String, nullable=False)
    symbol: Mapped[str] = mapped_column(String, nullable=False)
    side: Mapped[str] = mapped_column(String, nullable=False)
    entry_time: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    entry_price: Mapped[float] = mapped_column(Float, nullable=False)
    exit_time: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    exit_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    qty: Mapped[int] = mapped_column(Integer, nullable=False)
    pnl: Mapped[float | None] = mapped_column(Float, nullable=True)
    pnl_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    reason: Mapped[str | None] = mapped_column(String, nullable=True)
    status: Mapped[str] = mapped_column(String, nullable=False)
    expected_edge_dollars: Mapped[float | None] = mapped_column(
        Float, nullable=True,
    )
    expected_costs_dollars: Mapped[float | None] = mapped_column(
        Float, nullable=True,
    )
    cost_drag_bps: Mapped[float | None] = mapped_column(Float, nullable=True)
    regime_at_entry: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.current_timestamp(),
    )

    __table_args__ = (
        CheckConstraint(
            "side IN ('BUY','SELL')", name="ck_baseline_trades_side",
        ),
        CheckConstraint(
            "status IN ('OPEN','CLOSED','CANCELED')",
            name="ck_baseline_trades_status",
        ),
        Index("idx_baseline_trades_book_entry", "book_id", "entry_time"),
        Index(
            "idx_baseline_trades_strategy_entry", "strategy_id", "entry_time",
        ),
        Index("idx_baseline_trades_status", "status"),
    )


class BaselineReportModel(Base):
    """One row per (tenant, iso_week) generated report.

    `payload_json` carries the full per-strategy stats + multi-capital
    projections; `narrative_md` is the optional Anthropic-narrated
    3-paragraph summary (null when no key configured).
    """

    __tablename__ = "baseline_reports"

    id: Mapped[int] = mapped_column(
        Integer, primary_key=True, autoincrement=True,
    )
    tenant_id: Mapped[str] = mapped_column(
        String, nullable=False, server_default="default",
    )
    iso_week: Mapped[str] = mapped_column(String, nullable=False)
    week_start: Mapped[date] = mapped_column(Date, nullable=False)
    week_end: Mapped[date] = mapped_column(Date, nullable=False)
    # P.41.I — three period kinds (WEEKLY | MONTHLY | ANNUAL). For
    # WEEKLY rows, period_label == iso_week ("2026-W20"). MONTHLY
    # uses "2026-05". ANNUAL uses "2026".
    period_kind: Mapped[str] = mapped_column(
        String, nullable=False, server_default="WEEKLY",
    )
    period_label: Mapped[str] = mapped_column(
        String, nullable=False, server_default="",
    )
    generated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.current_timestamp(),
    )
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    narrative_md: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "period_kind", "period_label",
            name="uq_baseline_reports_tenant_period",
        ),
        Index("idx_baseline_reports_week", "iso_week"),
        Index("idx_baseline_reports_period", "period_kind", "period_label"),
    )


# ============================================================
# Conviction snapshots (P.63.A) — one row per scored strategy per
# ConvictionEvaluator cycle (~6h). The evaluator already computes
# {n, expectancy, sharpe, source} into gate.snapshot each run; this
# persists it as a TIME SERIES so the operator can see WHEN a strategy
# graduated/demoted and HOW its realized stats trended week-by-week.
# ============================================================
class ConvictionSnapshotModel(Base):
    __tablename__ = "conviction_snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(
        String, nullable=False, server_default="default",
    )
    strategy_id: Mapped[str] = mapped_column(String, nullable=False)
    ts: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.current_timestamp(),
    )
    n: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    expectancy: Mapped[float | None] = mapped_column(Float)
    sharpe: Mapped[float | None] = mapped_column(Float)
    source: Mapped[str | None] = mapped_column(String)
    status: Mapped[str] = mapped_column(String, nullable=False)  # PROVEN | OBSERVING
    proven: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    __table_args__ = (
        Index("idx_conviction_snap_strategy", "tenant_id", "strategy_id", "ts"),
    )

# ============================================================
# Incidents (P.92 Part B) — the app's persistent memory of its OWN
# operational failures. Every `is_critical_audit_action` event upserts a
# row keyed by FINGERPRINT (action + stable payload keys, never values or
# timestamps), so recurrence shows as count/first_seen/last_seen instead
# of the app booting amnesiac. Recurrence after RESOLVED reopens the row
# (count keeps accumulating — honest). Fed by chaining the existing
# audit alert_hook fan-out; read by /api/incidents + the health summary.
# ============================================================
class IncidentModel(Base):
    __tablename__ = "incidents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(
        String, nullable=False, server_default="default",
    )
    fingerprint: Mapped[str] = mapped_column(String, nullable=False)
    action: Mapped[str] = mapped_column(String, nullable=False)
    severity: Mapped[str] = mapped_column(
        String, nullable=False, server_default="CRITICAL",
    )
    first_seen: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    last_seen: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(
        String, nullable=False, server_default="OPEN",  # OPEN | RESOLVED
    )
    last_payload_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    resolution_note: Mapped[str | None] = mapped_column(String)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime)
    resolved_by: Mapped[str | None] = mapped_column(String)

    __table_args__ = (
        UniqueConstraint("tenant_id", "fingerprint", name="uq_incident_fp"),
        Index("idx_incidents_status", "tenant_id", "status", "last_seen"),
    )
