/**
 * REST API types. Mirrors backend Pydantic schemas (per plan §6).
 *
 * These are kept hand-written for now; Step 60+ may introduce automated
 * generation from `/api/openapi.json`.
 */

export interface Trade {
  id: number;
  symbol: string;
  side: "BUY" | "SELL";
  entry_time: string;
  entry_price: number;
  exit_time: string | null;
  exit_price: number | null;
  qty: number;
  pnl: number | null;
  pnl_pct: number | null;
  reason: string | null;
  signal_score: number | null;
  signal_tags: string[] | null;
  regime: string | null;
  price_tier: "CHEAP" | "MID" | "EXPENSIVE" | null;
  atr_stop_mult: number | null;
  atr_target_mult: number | null;
  max_hold_seconds: number | null;
  stop_price: number | null;
  target_price: number | null;
  slippage_bps: number | null;
  status: "OPEN" | "CLOSED" | "CANCELED" | "RECONCILED";
  /** Operator-facing journal annotation (P.24). Optional; backend may
   *  omit on older clients/responses. */
  note?: string | null;
  /**
   * P.41.J — origin label. Primary rows: "LIVE" | "PAPER" | "RECONCILED" |
   * "PRIMARY" (fallback). Baseline rows merged via /api/trades?include_baseline=1:
   * "BASELINE" — the UI renders an amber BASELINE pill on these rows.
   */
  source?: string | null;
  /** Baseline-only field; null for primary rows. */
  strategy_id?: string | null;
  /**
   * P.98 C — hold observability (additive; older backends omit both).
   *
   * `hold_deadline` is `entry_time + max_hold_seconds` as ISO-UTC, null when
   * either input is missing (always null on BASELINE rows — that table has
   * no max-hold column).
   *
   * `hold_truncated` is true when the APPLIED hold on this row is SHORTER
   * than the owning strategy's REGISTERED design — i.e. the PLATFORM cap,
   * not the strategy, set this position's horizon. It is `null`, never
   * false, when the design can't be resolved (row not attributable to a
   * registered strategy, or the strategy declares no horizon).
   */
  hold_deadline?: string | null;
  hold_truncated?: boolean | null;
}

export interface Kpis {
  trades: number;
  wins: number;
  losses: number;
  win_rate: number;
  total_pnl: number;
  realized_pnl: number;
  unrealized_pnl: number;
  avg_win: number;
  avg_loss: number;
  profit_factor: number;
  sharpe: number;
  max_drawdown_pct: number;
  avg_slippage_bps: number;
}

export interface EquityPoint {
  ts: string;
  realized_pnl: number;
  unrealized_pnl: number;
  combined_pnl: number;
}

export interface OptimizerState {
  current_combo: {
    atr_stop_mult: number;
    atr_target_mult: number;
    hold_mult: number;
    min_score: number;
  };
  consecutive_rejections: number;
  last_run_at: string | null;
  best_fitness: number | null;
}

export interface TrainingState {
  trades_today: number;
  trades_total: number;
  bot_only_win_rate: number;
  with_override_win_rate: number;
  override_breakdown: {
    HUMAN_SELL: number;
    TARGET_ADJUST: number;
    STOP_ADJUST: number;
    MANUAL_ENTRY: number;
  };
  tier:
    | "TIER_1_LEARNING"
    | "TIER_2_DEVELOPING"
    | "TIER_3_CONFIDENT"
    | "FULL";
  progress_to_full: number;
}

export interface HealthResponse {
  status: "OK" | "DEGRADED" | "DOWN";
  uptime_seconds: number;
  engine: { running: boolean; killed: boolean; paused: boolean };
  regime: string;
  ws_clients: number;
  providers: Record<string, "OK" | "RECONNECTING" | "DOWN">;
  db: { write_queue_depth: number };
  memory_mb: number;
  // P.44/P.45 — DEMO price feed: "live" (real yfinance prices),
  // "degraded" (a refresh is failing but inside the grace window —
  // still serving the last real bar), "replay" (parquet cache),
  // "simulated" (synthetic fallback). null outside DEMO.
  demo_data_source?: "live" | "degraded" | "replay" | "simulated" | null;
  // P.49 — which real-bar source family is feeding DEMO prices:
  // "alpaca" (real-time IEX, built-in or user key), "yfinance"
  // (~15min delayed fallback), or "synthetic". null outside DEMO.
  demo_data_provider?: "alpaca" | "yfinance" | "synthetic" | null;
  // P.46.A.7 — seconds since the most recent REAL bar; null
  // outside DEMO or before the first refresh succeeds.
  most_recent_bar_age_s?: number | null;
}

export interface ApiError {
  detail: string;
  request_id?: string;
}

// ─────────────────────────── P.25 attribution ───────────────────────────

export type AttributionWindow = "today" | "1w" | "1m" | "all";

export interface AttributionSummary {
  n_trades: number;
  n_open: number;
  realized_pnl: number;
  unrealized_pnl: number;
  gross_pnl: number;
  total_costs: number;
  net_pnl: number;
  cost_drag_bps_avg: number;
  expected_edge_total: number;
  /** null when no trade carries `expected_edge_dollars`. */
  edge_capture_pct: number | null;
  win_rate: number;
  avg_win: number;
  avg_loss: number;
  /** null when only winners (no denominator) — render as ∞ in UI. */
  profit_factor: number | null;
}

export interface AttributionByStrategy {
  strategy_id: string;
  n: number;
  realized: number;
  expected_edge: number;
  cost_drag_dollars: number;
  win_rate: number;
  avg_win: number;
  avg_loss: number;
}

export interface AttributionByRegime {
  regime: string;
  n: number;
  realized: number;
  win_rate: number;
}

export interface AttributionByReason {
  reason: string;
  n: number;
  realized: number;
  share_pct: number;
}

export interface AttributionByHour {
  hour_et: number;
  n: number;
  realized: number;
}

export interface AttributionDailyPoint {
  date: string;
  realized: number;
  expected_edge: number;
  cost_drag_dollars: number;
}

export interface AttributionContributor {
  id: number | null;
  symbol: string | null;
  side: "BUY" | "SELL" | null;
  pnl: number;
  regime_at_entry: string | null;
  reason: string | null;
  strategy_id: string | null;
}

export interface AttributionResponse {
  status: "ok" | "no_data" | "no_db";
  window?: AttributionWindow;
  summary: AttributionSummary;
  by_strategy: AttributionByStrategy[];
  by_regime: AttributionByRegime[];
  by_reason: AttributionByReason[];
  by_hour: AttributionByHour[];
  daily_series: AttributionDailyPoint[];
  top_winners: AttributionContributor[];
  top_losers: AttributionContributor[];
}

export interface WhyAuditRow {
  id: number;
  ts: string | null;
  action: string;
  user: string;
  payload: Record<string, unknown>;
}

export interface WhyResponse {
  status: "ok" | "not_found";
  trade_id: number;
  regime_at_entry?: string | null;
  vol_target_mult?: number | null;
  expected_edge_dollars?: number | null;
  expected_costs_dollars?: number | null;
  cost_drag_bps?: number | null;
  signal_score?: number | null;
  signal_tags?: string[];
  note?: string | null;
  audit_window?: WhyAuditRow[];
}

// P.58.D — per-trade "why it made / lost money" explainer.
export interface WhyPnlResponse {
  status: "ok" | "not_found";
  trade_id: number;
  narrative?: string;
  drivers?: Record<string, unknown>;
  llm_narrative?: string | null;
}

// ─────────────────────────── P.26 learning state ───────────────────────────

export interface FactorIc {
  factor_id: string;
  rolling_ic: number;
  n_trades: number;
  muted: number; // 0 or 1
}

export interface TunableParam {
  strategy_id: string;
  name: string;
  default: number;
  current: number;
  band_lo: number;
  band_hi: number;
  min_value: number;
  max_value: number;
  desc: string;
}

export interface LearningAdjustment {
  id: number;
  ts: string | null;
  action: string;
  payload: Record<string, unknown>;
}

export interface TierBoundsPayload {
  name: string;
  max_factor_weight_change_pct: number;
  max_param_change_pct: number;
  max_sleeve_change_pct: number;
  can_disable_strategy: boolean;
  can_enable_strategy: boolean;
  can_promote_to_live: boolean;
}

export interface SelfRefineLastRun {
  ts: string;
  summary: string;
  n_proposals: number;
  kinds: string[];
}

export interface LearningStateResponse {
  status: "ok";
  factor_ic: FactorIc[];
  tunable_params: TunableParam[];
  recent_adjustments: LearningAdjustment[];
  self_refine_last_run: SelfRefineLastRun | null;
  tier_bounds: {
    TIER_1: TierBoundsPayload;
    TIER_2: TierBoundsPayload;
    TIER_3: TierBoundsPayload;
    TIER_4: TierBoundsPayload;
  };
}

// ─────────────────────────── P.27.A — LLM cost + time machine ─────────

export interface LlmFeatureCost {
  spend: number;
  cap: number;
  pct: number;
}

export interface LlmCostResponse {
  status: "ok" | "no_governor";
  cumulative_usd?: number;
  budget_usd?: number;
  pct_of_budget?: number;
  action?: "OK" | "WARN" | "DISABLE";
  reason?: string | null;
  daily?: Record<string, unknown>;
  per_feature?: Record<string, LlmFeatureCost>;
}

export interface TimeMachineSnapshotResponse {
  status: "ok" | "no_snapshot";
  requested_ts: string;
  snapshot: {
    id: number;
    ts: string;
    kind: string;
    source: string;
    payload: Record<string, unknown>;
  } | null;
  audit_overlay: Array<{
    id: number;
    ts: string | null;
    action: string;
    user: string;
    payload: Record<string, unknown>;
  }>;
  audit_overlay_count?: number;
}

// P.27.B — Tier 5 backtest validation history.

export type BacktestVerdictKind =
  | "PASS"
  | "FAIL"
  | "INSUFFICIENT_DATA"
  | "NEEDS_BAR_REPLAY"
  | "NO_CACHE";

export interface BacktestVerdictItem {
  verdict: BacktestVerdictKind;
  strategy_id: string;
  param: string;
  current_value: number;
  proposed_value: number;
  sharpe_current: number | null;
  sharpe_proposed: number | null;
  calmar_current: number | null;
  calmar_proposed: number | null;
  max_dd_current_pct: number | null;
  max_dd_proposed_pct: number | null;
  n_trades_current: number;
  n_trades_proposed: number;
  window_days: number;
  reasons: string[];
  ts: string;
}

export interface BacktestValidationHistoryResponse {
  status: "ok" | "no_cache";
  items: BacktestVerdictItem[];
  summary: {
    n_pass: number;
    n_fail: number;
    n_insufficient: number;
    n_needs_bars: number;
    total: number;
  };
}

// P.27.C — drawdown throttle status.

export type DrawdownLevel =
  | "DRAWDOWN_THROTTLE_50PCT"
  | "DRAWDOWN_THROTTLE_25PCT"
  | "DRAWDOWN_KILL"
  | null;

export interface DrawdownStatusResponse {
  status: "ok" | "no_state";
  active_level: DrawdownLevel;
  current_dd_pct: number;
  peak_combined_pnl: number;
  pre_throttle_sleeves: Record<string, number>;
  consecutive_recovery_evals: number;
  recovery_required: number;
}

// P.27.E — per-tier P&L attribution.

export interface TierContribution {
  name: string;
  label: string;
  pnl: number;
  share_pct: number;
  n_decisions: number;
}

export interface TierAttributionResponse {
  status: "ok" | "no_db";
  window?: string;
  total_pnl?: number;
  n_trades?: number;
  method?: string;
  /** P.28.D4 — operator-facing label (e.g. "Approximate (decision-count v1)"). */
  method_label?: string;
  tiers?: TierContribution[];
}

// ─────────────────────────── P.29 / §P.28.B-C-D types ───────────────────────────

export interface WalkForwardItem {
  ts: string | null;
  action: "WALK_FORWARD_KEPT" | "WALK_FORWARD_REVERTED";
  strategy_id: string | null;
  param: string | null;
  tuned_value: number | null;
  default_value: number | null;
  verdict: string | null;
  reasons: string[];
}

export interface WalkForwardHistoryResponse {
  status: "ok" | "no_audit";
  items: WalkForwardItem[];
  summary: {
    n_kept: number;
    n_reverted: number;
    total: number;
  };
}

export interface RefineHistoryItem {
  ts?: string;
  summary?: string;
  n_proposals?: number;
  kinds?: string[];
  outcomes?: Array<Record<string, unknown>>;
  governor_action?: string;
}

export interface RefineHistoryResponse {
  status: "ok" | "no_state";
  items: RefineHistoryItem[];
}

export interface FreezeWindow {
  id: number;
  strategy_id: string | null;
  param: string | null;
  from_iso: string;
  until_iso: string;
  reason: string | null;
  by: string;
  created_at: string | null;
}

export interface FreezeWindowsResponse {
  status: "ok" | "no_repo";
  active: FreezeWindow[];
  expired: FreezeWindow[];
}

export interface AddFreezeWindowRequest {
  strategy_id?: string | null;
  param?: string | null;
  from_iso: string;
  until_iso: string;
  reason?: string | null;
  by?: string;
}

export interface BucketCi {
  key: string;
  alpha: number;
  beta: number;
  n: number;
  mean: number;
  variance: number;
  ci_low: number;
  ci_high: number;
  last_update_iso: string | null;
}

export interface BucketCisResponse {
  status: "ok";
  feature_flag: "bayesian" | "ewma_legacy";
  buckets: Record<string, BucketCi>;
}

export interface CounterfactualForkItem {
  id: number;
  parent_review_id: number | null;
  strategy_id: string;
  proposal_kind: string;
  proposed_change: Record<string, unknown>;
  ts_started: string | null;
  ts_collapsed: string | null;
  operator_decision: string | null;
  canonical_pnl: number | null;
  counterfactual_pnl: number | null;
  delta: number | null;
  n_canonical_trades: number | null;
  n_counterfactual_trades: number | null;
}

export interface CounterfactualForksResponse {
  status: "ok" | "no_repo";
  items: CounterfactualForkItem[];
}

export interface HealthTaskRow {
  name: string;
  last_heartbeat_ts: string;
  expected_interval_s: number;
  alive: boolean;
  /** P.83 — the loop's last-cycle error (null = healthy). */
  last_error?: string | null;
  last_error_at?: string | null;
  /** P.101 review 19 — false: a row left from a loop THIS process does not
   * run (not a dead loop); null/undefined: unknown. */
  spawned?: boolean | null;
  /** P.101 review 19 — a real-money safety loop (breaker, drawdown
   * throttle, reconciler, override expiry, equity writer). */
  safety?: boolean;
  /** P.101 review 20 — started this session less than one tolerance ago and
   * not beaten yet: starting, not dead (the backend's spawn grace). */
  in_grace?: boolean;
}

export interface HealthTasksResponse {
  status: "ok" | "unwired";
  tasks: HealthTaskRow[];
}

// ───────────── P.40 — In-app Support Agent ─────────────

export interface SupportFileRead {
  path: string;
  reason: string;
}

export interface SupportDiagnoseAnswer {
  kind: "DIAGNOSE";
  question_summary: string;
  answer_md: string;
  files_read: SupportFileRead[];
  audit_rows_consulted: number[];
  health_signals: Record<string, unknown>;
  confidence: number;
}

export interface SupportHunkSpec {
  file_path: string;
  unified_diff: string;
  line_count: number;
  rationale: string;
}

export interface SupportPatchProposal {
  kind: "PATCH";
  summary: string;
  bug_description: string;
  hunks: SupportHunkSpec[];
  new_tests: SupportHunkSpec[];
  is_test_only: boolean;
  requires_restart: boolean;
  impact_areas: string[];
  confidence: number;
}

export interface SupportFeatureProposal {
  kind: "FEATURE";
  title: string;
  scope_md: string;
  file_plan: SupportFileRead[];
  estimated_diff_lines: number;
  risks: string[];
  confidence: number;
}

export interface SupportDiagnoseResponse {
  ok: boolean;
  answer: SupportDiagnoseAnswer | null;
  parse_error?: string | null;
  governor_action?: "OK" | "WARN" | "DISABLE";
  reason?: string;
}

export interface SupportPatchResponse {
  ok: boolean;
  proposal: SupportPatchProposal | null;
  review_id: number | null;
  parse_error?: string | null;
  governor_action?: "OK" | "WARN" | "DISABLE";
  refused_reason?: "live_mode" | "governor_disabled" | string | null;
  message?: string;
}

export interface SupportFeatureResponse {
  ok: boolean;
  proposal: SupportFeatureProposal | null;
  review_id: number | null;
  parse_error?: string | null;
  governor_action?: "OK" | "WARN" | "DISABLE";
  refused_reason?: "live_mode" | "governor_disabled" | string | null;
  message?: string;
}

export interface SupportHistoryItem {
  ts: string;
  mode: "DIAGNOSE" | "PATCH" | "FEATURE";
  question_summary: string;
  response_summary: string;
  n_files_read: number;
  review_id: number | null;
  governor_action: string;
  outcome: Record<string, unknown>;
}

export interface SupportHistoryResponse {
  status: "ok" | "no_engine_state";
  items: SupportHistoryItem[];
}

export interface SupportApplyStatus {
  phase:
    | "applying"
    | "tests_running"
    | "applied"
    | "tests_failed"
    | "tests_timeout"
    | "apply_failed"
    | "reverted";
  review_id: number;
  reason?: string;
  return_code?: number;
  elapsed_s?: number;
  output_tail?: string;
  applied_files?: string[];
  files_applied?: string[];
  files?: { path: string; applied: boolean; reason: string }[];
  updated_at: string;
}

export interface SupportHealthResponse {
  status: "ok";
  anthropic_available: boolean;
  mode: string;
  governor_action: "OK" | "WARN" | "DISABLE";
  /** Set when the budget could not be read (spend record or governor error). */
  governor_error?: string | null;
  /** null when the spend isn't known (the budget couldn't be read). */
  feature_spend_usd: number | null;
  feature_cap_usd: number;
}

// ───────────── P.41.A.2/A.3 — agent tool-use sessions + inbox ─────────────

export type AgentSessionStatus =
  | "active"
  | "fixed"
  | "could_not_fix"
  | "needs_operator"
  | "aborted"
  | "token_budget_exceeded"
  | "time_budget_exceeded"
  | "tool_call_budget_exceeded"
  | "no_finish_called";

export interface AgentSessionEvent {
  kind:
    | "session_started"
    | "tool_call"
    | "tool_result"
    | "assistant_text"
    | "tokens_update"
    | "session_finished";
  // Tool-call shape
  tool?: string;
  call_id?: string;
  args?: Record<string, unknown>;
  // Tool-result shape
  ok?: boolean;
  preview?: string;
  duration_ms?: number;
  error?: string;
  // Assistant-text shape
  text?: string;
  // Token-update shape
  used?: number;
  // Session bookends
  status?: AgentSessionStatus;
  summary?: string;
  // Common
  ts?: string;
  session_id?: number;
  [extra: string]: unknown;
}

export interface AgentSessionRow {
  id: number;
  started_at: string;
  finished_at: string | null;
  status: AgentSessionStatus;
  trigger_source: string;
  trigger_payload: Record<string, unknown> | null;
  request_text: string;
  mode_at_start: string;
  summary: string | null;
  tokens_in: number;
  tokens_out: number;
  cost_usd: number;
  tool_calls_made: number;
  elapsed_s: number;
  files_modified: string[];
  events?: AgentSessionEvent[];
}

export interface SessionStartRequest {
  request_text: string;
  trigger_source?: string;
  trigger_payload?: Record<string, unknown> | null;
}

export interface SessionStartResponse {
  ok: boolean;
  session_id?: number;
  status?: "started";
  mode?: string;
  reason?: string;
  /** Why the budget refused (e.g. "spend cap reached"). */
  detail?: string | null;
}

export interface SessionListResponse {
  status: "ok" | "no_repo";
  items: AgentSessionRow[];
}

export interface SessionDetailResponse {
  status: "ok";
  session: AgentSessionRow;
}

export interface AgentInboxRow {
  id: number;
  ts: string;
  source: "5xx" | "4xx" | "frontend_error" | "dead_loop" | "audit_corruption" | "operator_explicit";
  path: string | null;
  status_code: number | null;
  payload: Record<string, unknown> | null;
  consumed_at: string | null;
  consumed_by_session_id: number | null;
  consumed_outcome: "fixed" | "could_not_fix" | "ignored" | "dismissed" | null;
}

export interface AgentInboxResponse {
  status: "ok" | "no_repo";
  n_items?: number;
  items: AgentInboxRow[];
}

// PendingReview types live in `types/pendingReview.ts` — see that file.
