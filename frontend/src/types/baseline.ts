// P.41.H BASELINE subsystem — frontend types.
//
// Shapes mirror `backend/app/api/baseline.py` payloads exactly.

export interface BaselineProjection {
  capital: number;
  projected_pnl: number;
  cost_drag_bps: number;
  cost_drag_dollars: number;
  n_trades: number;
  notes: string[];
}

export interface BaselineStrategyRow {
  strategy_id: string;
  n_trades: number;
  wins: number;
  losses: number;
  win_rate: number;
  sleeve_equity_start: number;
  sleeve_equity_end: number;
  realized_pnl_sleeve: number;
  sharpe_observed: number | null;
  max_drawdown_pct: number;
  projections: BaselineProjection[];
  notes: string[];
}

export interface BaselineAggregate {
  diversified_book_pnl_at_50k_total: number;
  best_strategy: string | null;
  worst_strategy: string | null;
  n_strategies_positive: number;
  n_strategies_total: number;
}

export interface BaselineReportPayload {
  iso_week: string;
  week_start: string;
  week_end: string;
  generated_at: string;
  tenant_id: string;
  sleeve_equity_per_strategy: number;
  capital_tiers: number[];
  strategies: BaselineStrategyRow[];
  aggregate: BaselineAggregate;
  narrative_md: string | null;
}

// P.41.I — three period kinds. Default WEEKLY preserves existing behavior.
export type BaselinePeriodKind = "WEEKLY" | "MONTHLY" | "ANNUAL";

export interface BaselineReportSummary {
  id: number;
  tenant_id: string;
  iso_week: string;
  // P.41.I new fields
  period_kind: BaselinePeriodKind;
  period_label: string;
  week_start: string | null;
  week_end: string | null;
  generated_at: string | null;
  narrative_present: boolean;
}

export interface BaselineReportsListResponse {
  enabled: boolean;
  period_kind: BaselinePeriodKind | null;
  reports: BaselineReportSummary[];
}

export interface BaselineReportDetailResponse {
  enabled: boolean;
  id: number;
  // P.41.I new fields
  period_kind: BaselinePeriodKind;
  period_label: string;
  iso_week: string;
  week_start: string | null;
  week_end: string | null;
  generated_at: string | null;
  payload: BaselineReportPayload;
  narrative_md: string | null;
}

export interface BaselineBookState {
  id: number;
  tenant_id: string;
  strategy_id: string;
  starting_equity: number;
  current_equity: number;
  pnl: number;
  opened_at: string | null;
}

export interface BaselineStateResponse {
  enabled: boolean;
  reason?: string;
  tick_count: number;
  paused_books?: number[];
  tracked_orders?: number;
  books: BaselineBookState[];
}

export interface BaselineTrade {
  id: number;
  tenant_id: string;
  book_id: number;
  strategy_id: string;
  symbol: string;
  side: string;
  entry_time: string | null;
  entry_price: number;
  exit_time: string | null;
  exit_price: number | null;
  qty: number;
  pnl: number | null;
  pnl_pct: number | null;
  reason: string | null;
  status: string;
}

export interface BaselineRecentTradesResponse {
  enabled: boolean;
  trades: BaselineTrade[];
}

export interface BaselineResetResponse {
  status: string;
  closed: number;
  orphaned_open_trades: number;
  reopened: number;
  book_ids: Record<string, number>;
}

export interface BaselineGenerateResponse {
  status: string;
  // P.41.I new fields
  period_kind: BaselinePeriodKind;
  period_label: string;
  iso_week: string;
  report_id: number | null;
  artifact_path: string | null;
  n_strategies: number;
  narrative_present: boolean;
}

export interface BaselineSettings {
  enabled: boolean;
  starting_equity: number;
  capital_tiers: number[];
  drawdown_pause_pct: number;
}

export interface BaselineEnableResponse {
  status: string;
  enabled: boolean;
  restart_required: boolean;
}
