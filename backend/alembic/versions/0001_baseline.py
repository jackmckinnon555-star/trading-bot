"""baseline schema — all 16 tables

Revision ID: 0001_baseline
Revises:
Create Date: 2026-04-26
"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa


revision: str = "0001_baseline"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. trades
    op.create_table(
        "trades",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("symbol", sa.String(), nullable=False),
        sa.Column("side", sa.String(), nullable=False),
        sa.Column("entry_time", sa.DateTime(), nullable=False),
        sa.Column("entry_price", sa.Float(), nullable=False),
        sa.Column("exit_time", sa.DateTime(), nullable=True),
        sa.Column("exit_price", sa.Float(), nullable=True),
        sa.Column("qty", sa.Integer(), nullable=False),
        sa.Column("pnl", sa.Float(), nullable=True),
        sa.Column("pnl_pct", sa.Float(), nullable=True),
        sa.Column("reason", sa.String(), nullable=True),
        sa.Column("signal_score", sa.Float(), nullable=True),
        sa.Column("signal_tags", sa.JSON(), nullable=True),
        sa.Column("regime", sa.String(), nullable=True),
        sa.Column("price_tier", sa.String(), nullable=True),
        sa.Column("atr_stop_mult", sa.Float(), nullable=True),
        sa.Column("atr_target_mult", sa.Float(), nullable=True),
        sa.Column("max_hold_seconds", sa.Integer(), nullable=True),
        sa.Column("stop_price", sa.Float(), nullable=True),
        sa.Column("target_price", sa.Float(), nullable=True),
        sa.Column("slippage_bps", sa.Float(), nullable=True),
        sa.Column("source", sa.String(), nullable=True),
        sa.Column("status", sa.String(), nullable=False, server_default="OPEN"),
        sa.Column("alpaca_order_id", sa.String(), nullable=True, unique=True),
        sa.Column("idempotency_key", sa.String(), nullable=True, unique=True),
        sa.Column("sm_state", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.current_timestamp()),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.current_timestamp()),
        sa.CheckConstraint("side IN ('BUY','SELL')", name="ck_trades_side"),
        sa.CheckConstraint(
            "status IN ('OPEN','CLOSED','CANCELED','RECONCILED')",
            name="ck_trades_status",
        ),
    )
    op.create_index("idx_trades_entry_time", "trades", [sa.text("entry_time DESC")])
    op.create_index("idx_trades_symbol_entry", "trades", ["symbol", sa.text("entry_time DESC")])
    op.create_index("idx_trades_status", "trades", ["status"])
    op.create_index("idx_trades_reason", "trades", ["reason"])
    op.create_index("idx_trades_regime", "trades", ["regime"])

    # 2. signals
    op.create_table(
        "signals",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("ts", sa.DateTime(), nullable=False),
        sa.Column("symbol", sa.String(), nullable=False),
        sa.Column("score", sa.Float(), nullable=False),
        sa.Column("breakdown_json", sa.JSON(), nullable=True),
        sa.Column("tags_json", sa.JSON(), nullable=True),
        sa.Column("would_trigger", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("trade_id", sa.Integer(),
                   sa.ForeignKey("trades.id", ondelete="SET NULL")),
        sa.Column("regime", sa.String(), nullable=True),
        sa.Column("rank", sa.Integer(), nullable=True),
        sa.Column("rejection_reason", sa.String(), nullable=True),
    )
    op.create_index("idx_signals_ts", "signals", [sa.text("ts DESC")])
    op.create_index("idx_signals_symbol_ts", "signals", ["symbol", sa.text("ts DESC")])
    op.create_index("idx_signals_trade", "signals", ["trade_id"])

    # 3. regime_history
    op.create_table(
        "regime_history",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("ended_at", sa.DateTime(), nullable=True),
        sa.Column("regime", sa.String(), nullable=False),
        sa.Column("vix", sa.Float(), nullable=True),
        sa.Column("spy_pct", sa.Float(), nullable=True),
        sa.Column("breadth_pct", sa.Float(), nullable=True),
        sa.Column("dispersion", sa.Float(), nullable=True),
    )
    op.create_index("idx_regime_started", "regime_history", [sa.text("started_at DESC")])

    # 4. optimizer_runs
    op.create_table(
        "optimizer_runs",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("fold_count", sa.Integer(), nullable=True),
        sa.Column("trade_window_start", sa.DateTime(), nullable=True),
        sa.Column("trade_window_end", sa.DateTime(), nullable=True),
        sa.Column("best_combo_json", sa.JSON(), nullable=True),
        sa.Column("best_fitness", sa.Float(), nullable=True),
        sa.Column("current_fitness", sa.Float(), nullable=True),
        sa.Column("accepted", sa.Integer(), nullable=True),
        sa.Column("rejection_index", sa.Integer(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
    )
    op.create_index("idx_optimizer_started", "optimizer_runs", [sa.text("started_at DESC")])

    # 5. optimizer_params_history
    op.create_table(
        "optimizer_params_history",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("applied_at", sa.DateTime(), nullable=False),
        sa.Column("atr_stop_mult", sa.Float(), nullable=True),
        sa.Column("atr_target_mult", sa.Float(), nullable=True),
        sa.Column("max_hold_mult", sa.Float(), nullable=True),
        sa.Column("min_score", sa.Float(), nullable=True),
        sa.Column("source", sa.String(), nullable=True),
        sa.Column("run_id", sa.Integer(),
                   sa.ForeignKey("optimizer_runs.id", ondelete="SET NULL")),
    )
    op.create_index("idx_optparams_applied", "optimizer_params_history",
                     [sa.text("applied_at DESC")])

    # 6. evolution_generations
    op.create_table(
        "evolution_generations",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("gen_number", sa.Integer(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("population_json", sa.JSON(), nullable=True),
        sa.Column("best_fitness", sa.Float(), nullable=True),
        sa.Column("mean_fitness", sa.Float(), nullable=True),
        sa.Column("champion_genome_json", sa.JSON(), nullable=True),
    )
    op.create_index("idx_evolution_gen", "evolution_generations", [sa.text("gen_number DESC")])

    # 7. overrides
    op.create_table(
        "overrides",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("ts", sa.DateTime(), nullable=False),
        sa.Column("trade_id", sa.Integer(),
                   sa.ForeignKey("trades.id", ondelete="SET NULL")),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("payload_json", sa.JSON(), nullable=True),
        sa.Column("user_label", sa.String(), nullable=True),
        sa.CheckConstraint(
            "kind IN ('HUMAN_SELL','TARGET_ADJUST','STOP_ADJUST','MANUAL_ENTRY')",
            name="ck_overrides_kind",
        ),
    )
    op.create_index("idx_overrides_ts", "overrides", [sa.text("ts DESC")])
    op.create_index("idx_overrides_kind", "overrides", ["kind"])

    # 8. daily_reports
    op.create_table(
        "daily_reports",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("date", sa.Date(), unique=True, nullable=False),
        sa.Column("trades", sa.Integer(), nullable=True),
        sa.Column("wins", sa.Integer(), nullable=True),
        sa.Column("losses", sa.Integer(), nullable=True),
        sa.Column("win_rate", sa.Float(), nullable=True),
        sa.Column("total_pnl", sa.Float(), nullable=True),
        sa.Column("avg_win", sa.Float(), nullable=True),
        sa.Column("avg_loss", sa.Float(), nullable=True),
        sa.Column("profit_factor", sa.Float(), nullable=True),
        sa.Column("avg_slippage", sa.Float(), nullable=True),
        sa.Column("narrative_md", sa.Text(), nullable=True),
    )

    # 9. equity_curve_snapshots
    op.create_table(
        "equity_curve_snapshots",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("ts", sa.DateTime(), nullable=False),
        sa.Column("realized_pnl", sa.Float(), nullable=True),
        sa.Column("unrealized_pnl", sa.Float(), nullable=True),
        sa.Column("combined_pnl", sa.Float(), nullable=True),
        sa.Column("open_positions", sa.Integer(), nullable=True),
        sa.Column("spy_close", sa.Float(), nullable=True),
        sa.Column("qqq_close", sa.Float(), nullable=True),
    )
    op.create_index("idx_equity_ts", "equity_curve_snapshots", [sa.text("ts DESC")])

    # 10. slippage_log
    op.create_table(
        "slippage_log",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("ts", sa.DateTime(), nullable=False),
        sa.Column("symbol", sa.String(), nullable=False),
        sa.Column("signal_price", sa.Float(), nullable=True),
        sa.Column("fill_price", sa.Float(), nullable=True),
        sa.Column("slippage_bps", sa.Float(), nullable=True),
        sa.Column("trade_id", sa.Integer(),
                   sa.ForeignKey("trades.id", ondelete="SET NULL")),
    )
    op.create_index("idx_slippage_symbol", "slippage_log", ["symbol", sa.text("ts DESC")])

    # 11. universe_snapshots
    op.create_table(
        "universe_snapshots",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("ts", sa.DateTime(), nullable=False),
        sa.Column("symbols_json", sa.JSON(), nullable=True),
        sa.Column("scores_json", sa.JSON(), nullable=True),
        sa.Column("tier_assignments_json", sa.JSON(), nullable=True),
    )
    op.create_index("idx_universe_ts", "universe_snapshots", [sa.text("ts DESC")])

    # 12. bot_logs
    op.create_table(
        "bot_logs",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("ts", sa.DateTime(), nullable=False),
        sa.Column("level", sa.String(), nullable=False),
        sa.Column("module", sa.String(), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("ctx_json", sa.JSON(), nullable=True),
    )
    op.create_index("idx_logs_ts", "bot_logs", [sa.text("ts DESC")])
    op.create_index("idx_logs_module_ts", "bot_logs", ["module", sa.text("ts DESC")])
    op.create_index("idx_logs_level", "bot_logs", ["level"])

    # 13. engine_state
    op.create_table(
        "engine_state",
        sa.Column("key", sa.String(), primary_key=True),
        sa.Column("value_json", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.current_timestamp()),
    )

    # 14. news_cache
    op.create_table(
        "news_cache",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("symbol", sa.String(), nullable=True),
        sa.Column("ts", sa.DateTime(), nullable=False),
        sa.Column("headline", sa.Text(), nullable=False),
        sa.Column("source", sa.String(), nullable=True),
        sa.Column("url", sa.String(), nullable=True),
        sa.Column("sentiment", sa.Float(), nullable=True),
    )
    op.create_index("idx_news_symbol_ts", "news_cache", ["symbol", sa.text("ts DESC")])
    op.create_index("idx_news_ts", "news_cache", [sa.text("ts DESC")])

    # 15. factor_ic_snapshots
    op.create_table(
        "factor_ic_snapshots",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("ts", sa.DateTime(), nullable=False),
        sa.Column("factor_id", sa.String(), nullable=False),
        sa.Column("rolling_ic", sa.Float(), nullable=True),
        sa.Column("n_trades", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("weight", sa.Float(), nullable=True),
        sa.Column("muted", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_index("idx_factor_ic_ts", "factor_ic_snapshots", [sa.text("ts DESC")])
    op.create_index("idx_factor_ic_factor", "factor_ic_snapshots",
                     ["factor_id", sa.text("ts DESC")])

    # 16. audit_log
    op.create_table(
        "audit_log",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("ts", sa.DateTime(), server_default=sa.func.current_timestamp()),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("user", sa.String(), nullable=False, server_default="system"),
        sa.Column("payload_json", sa.JSON(), nullable=True),
    )
    op.create_index("idx_audit_log_ts", "audit_log", [sa.text("ts DESC")])
    op.create_index("idx_audit_log_action", "audit_log", ["action"])


def downgrade() -> None:
    # Drop indexes + tables in reverse dep order
    for index, table in [
        ("idx_audit_log_action", "audit_log"),
        ("idx_audit_log_ts", "audit_log"),
        ("idx_factor_ic_factor", "factor_ic_snapshots"),
        ("idx_factor_ic_ts", "factor_ic_snapshots"),
        ("idx_news_ts", "news_cache"),
        ("idx_news_symbol_ts", "news_cache"),
        ("idx_logs_level", "bot_logs"),
        ("idx_logs_module_ts", "bot_logs"),
        ("idx_logs_ts", "bot_logs"),
        ("idx_universe_ts", "universe_snapshots"),
        ("idx_slippage_symbol", "slippage_log"),
        ("idx_equity_ts", "equity_curve_snapshots"),
        ("idx_overrides_kind", "overrides"),
        ("idx_overrides_ts", "overrides"),
        ("idx_evolution_gen", "evolution_generations"),
        ("idx_optparams_applied", "optimizer_params_history"),
        ("idx_optimizer_started", "optimizer_runs"),
        ("idx_regime_started", "regime_history"),
        ("idx_signals_trade", "signals"),
        ("idx_signals_symbol_ts", "signals"),
        ("idx_signals_ts", "signals"),
        ("idx_trades_regime", "trades"),
        ("idx_trades_reason", "trades"),
        ("idx_trades_status", "trades"),
        ("idx_trades_symbol_entry", "trades"),
        ("idx_trades_entry_time", "trades"),
    ]:
        op.drop_index(index, table_name=table)

    for table in [
        "audit_log", "factor_ic_snapshots", "news_cache", "engine_state",
        "bot_logs", "universe_snapshots", "slippage_log",
        "equity_curve_snapshots", "daily_reports", "overrides",
        "evolution_generations", "optimizer_params_history",
        "optimizer_runs", "regime_history", "signals", "trades",
    ]:
        op.drop_table(table)
