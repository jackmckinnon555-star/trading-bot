/**
 * P.101 — response types for the four read-only analysis surfaces:
 *
 *   GET  /api/symbols/{symbol}/technical-context      (E)
 *   GET  /api/risk/portfolio-stress?shock=-0.20        (F)
 *   GET  /api/analytics/journal-review?n=20            (G)
 *   POST /api/analytics/journal-review/narrative?n=20  (G, optional AI)
 *   GET  /api/ops/session-brief                        (H)
 *   POST /api/ops/session-brief/acknowledge            (H)
 *
 * Units, as the backend produces them:
 *   - every `*_pct` field is already a percent (3.2 means 3.2%), EXCEPT
 *     `concentration.max_position_pct`, which is a fraction (0.05 = 5%);
 *   - `shock` is a fraction (-0.2 = a 20% fall);
 *   - `win_rate` is a fraction (0.575 = 57.5%);
 *   - a null value means "not measured", never zero.
 */

// ─────────────────────────── E — technical context ───────────────────────────

export interface SmaBlock {
  value: number | null;
  n: number;
  n_available: number;
  insufficient: boolean;
  close_vs_pct: number | null;
}

export interface RsiBlock {
  value: number | null;
  period: number;
  insufficient: boolean;
}

export interface TechnicalContext {
  status: "ok" | "no_data";
  symbol: string;
  as_of?: string;
  daily_source: "cache" | "yfinance" | "none" | string;
  n_daily?: number;
  price?: {
    last_close: number | null;
    last_close_date: string | null;
    intraday_last: number | null;
    intraday_ts: string | null;
  };
  trend?: { sma50: SmaBlock; sma200: SmaBlock };
  momentum?: { rsi2: RsiBlock; rsi14: RsiBlock };
  volatility?: {
    atr14: {
      value: number | null;
      pct_of_close: number | null;
      method: "wilder" | string;
      insufficient: boolean;
    };
  };
  range?: {
    donchian20: {
      n: number;
      insufficient: boolean;
      high?: number | null;
      low?: number | null;
      position_pct?: number | null;
    };
    high_52w: {
      insufficient: boolean;
      value?: number | null;
      n_sessions?: number;
      full_year?: boolean;
      pct_below?: number | null;
    };
  };
  volume?: {
    relative_volume: {
      value: number | null;
      basis: string;
      n_prior_sessions: number;
      insufficient: boolean;
    };
  };
  session_vwap?: {
    value: number | null;
    n_bars: number;
    price_vs_pct: number | null;
    insufficient: boolean;
  };
  regime?: { label: string | null; note: string | null };
  levels?: Array<{ label: string; price: number; n: number | null }>;
  disclaimer: string;
  reason?: string;
}

// ─────────────────────────── F — portfolio stress ───────────────────────────

export type Range2 = [number, number];

export interface StressPosition {
  symbol: string;
  side: string;
  own_qty: number;
  price: number | null;
  market_value: number | null;
  unrealized_pl: number | null;
  strategies: string[];
  beta: number | null;
  beta_ci: Range2 | null;
  beta_n: number;
  beta_reason: string | null;
  shock_loss: number | null;
  shock_loss_range: Range2 | null;
  weight_pct: number | null;
  sector: {
    label: string;
    rho: number | null;
    n: number;
    method: string | null;
  } | null;
}

export interface StressUncovered {
  symbol: string;
  market_value: number | null;
  reason: string | null;
}

export interface StressBlock {
  /** null when no position has a usable beta — not measured, never 0. */
  estimate: number | null;
  range: Range2 | null;
  n_covered?: number;
  n_positions?: number;
  covered_exposure: number;
  uncovered: StressUncovered[];
  equity: number | null;
  pct_of_equity: number | null;
  breaker_tier: string | null;
  breaker_tier_note: string;
}

export interface HistoricalReplayPosition {
  symbol: string;
  return_pct: number | null;
  pnl: number | null;
  reason?: string;
}

export interface HistoricalReplay {
  status: "ok" | "not_in_history" | "not_covered";
  window: [string, string] | null;
  note?: string;
  n_sessions?: number;
  worst_spy_decline_pct?: number | null;
  spy_decline_pct?: number;
  positions?: HistoricalReplayPosition[];
  n_covered?: number;
  n_positions?: number;
  total_pnl?: number | null;
}

export interface CorrelationPair {
  a: string;
  b: string;
  rho: number | null;
  n: number;
  reason: string | null;
}

export interface Concentration {
  /** Fraction (0.05 = 5%). */
  max_position_pct: number;
  max_exposure_ratio: number | null;
  source: string;
  gross_exposure: number;
  exposure_ratio: number | null;
  over_position_cap: string[];
}

export interface PortfolioStress {
  status: "ok" | "flat" | "unavailable";
  mode: string | null;
  as_of: string;
  /** Fraction (-0.2 = a 20% fall). */
  shock: number;
  disclaimer: string;
  reason?: string;
  equity?: number | null;
  positions?: StressPosition[];
  broker_read_ok?: boolean;
  broker_error?: string | null;
  stress?: StressBlock;
  historical_replay?: HistoricalReplay;
  correlation?: CorrelationPair[];
  concentration?: Concentration;
  actions?: Array<{ text: string; label: "not an order" | string }>;
  benchmark?: { symbol: string; n_sessions: number; source: string };
}

// ─────────────────────────── G — journal review ───────────────────────────

export interface JournalStatsRow {
  label: string;
  n: number;
  suppressed: boolean;
  /** Fraction (0.575 = 57.5%). */
  win_rate: number | null;
  avg_pnl: number | null;
  total_pnl: number | null;
}

export type JournalRowFindingKey =
  | "exit_mix"
  | "same_day_reentry"
  | "after_loss"
  | "hold_time"
  | "entry_hour"
  | "entry_weekday"
  | "per_strategy";

export interface JournalRowFinding {
  key: JournalRowFindingKey;
  title: string;
  basis?: string;
  rows: JournalStatsRow[];
}

export interface JournalStreakFinding {
  key: "streaks";
  title: string;
  n: number;
  longest_winning: number;
  longest_losing: number;
  current: { length: number; kind: "winning" | "losing" | string } | null;
}

export interface SlippageStat {
  n: number;
  median_bps: number | null;
  suppressed: boolean;
}

export interface JournalSlippageFinding {
  key: "slippage";
  title: string;
  entry: SlippageStat;
  exit: SlippageStat;
  round_trip: SlippageStat;
}

export type JournalFinding =
  | JournalRowFinding
  | JournalStreakFinding
  | JournalSlippageFinding;

export interface JournalReview {
  status: "ok" | "no_trades" | "anchor_missing" | "unavailable" | "error";
  header: string;
  mode?: string | null;
  reason?: string;
  n_trades?: number;
  requested_n?: number;
  anchor?: { at: string | null; label: string };
  excluded?: { estimated_mark?: number; orphan_recovered?: number };
  min_n?: number;
  summary?: {
    n: number;
    suppressed: boolean;
    win_rate: number | null;
    avg_pnl: number | null;
    total_pnl: number | null;
  };
  findings?: JournalFinding[];
  notes?: Array<{
    trade_id: number;
    symbol: string;
    exit_date: string;
    pnl: number;
    note: string;
  }>;
  worst_trades?: Array<{
    trade_id: number;
    symbol: string;
    pnl: number;
    narrative: string;
    drivers: Record<string, unknown>;
  }>;
  missed_opportunities?: {
    n: number;
    by_reason: Array<{ reason: string; n: number }>;
    other_mode_rows: number;
    counterfactual: null;
    note: string;
    /** True when the 20,000-row skip scan cap was reached. */
    truncated?: boolean;
  };
}

export interface JournalNarrative {
  status: "ok";
  narrative: string | null;
  label: string;
  n_trades: number;
}

// ─────────────────────────── H — session brief ───────────────────────────

export interface BriefBlock<T> {
  ok: boolean;
  data: T | null;
  error: string | null;
}

export interface BriefHealth {
  overall: string | null;
  reasons: string[] | null;
  engine_running: boolean | null;
  paused: boolean | null;
  kill_switch_engaged: boolean | null;
  kill_reason_decoded: string | null;
  breaker_tier: string | null;
  strategies_armed: number | null;
  data_source: string | null;
  feed_degraded: boolean | null;
  open_incidents: number | null;
  idle_reason: string | null;
  idle_detail: string | null;
}

export interface BriefReadiness {
  applies: boolean;
  note?: string;
  connect_ready?: boolean | null;
  orders_ready?: boolean | null;
  blockers?: string[];
  enabled_live_count?: number | null;
  alerts_ok?: boolean | null;
}

export interface BriefPdt {
  applies: boolean;
  note?: string;
  rule_active?: boolean;
  count?: number | null;
  count_source?: string | null;
  pending?: number | null;
  headroom?: number | null;
  block_reason?: string | null;
  max_day_trades?: number;
  window?: string;
}

export interface BriefExpiringItem {
  key: string;
  label: string;
  expires_at: string;
  expired: boolean;
  note: string | null;
}

export interface BriefPosition {
  symbol: string;
  side: string;
  own_qty: number;
  price: number | null;
  market_value: number | null;
  unrealized_pl: number | null;
  priced: boolean;
  strategies: string[];
}

export interface BriefPositions {
  positions: BriefPosition[];
  gross_exposure: number;
  n_priced: number;
  n_unpriced: number;
  broker_read_ok: boolean;
  error: string | null;
}

export interface BriefEarnings {
  items: Array<{ symbol: string; date: string; hour: string | null }>;
  lookahead_days?: number;
  source?: string;
  note?: string;
}

export interface BriefMarket {
  regime: string | null;
  vix: { value: number; age_s: number } | null;
}

export interface BriefClock {
  is_open: boolean;
  next_open: string | null;
  next_close: string | null;
  source: "broker" | "wall_clock";
  caveat: string | null;
}

export interface BriefStrategyWindow {
  strategy_id: string;
  start_et: string | null;
  end_et: string | null;
  kind: "declared" | "undeclared" | "event_driven";
  note: string | null;
  enabled: boolean;
}

export interface BriefSchedule {
  clock: BriefClock;
  strategies: BriefStrategyWindow[];
  events: Array<{ at: string; event: string; label: string }>;
}

export interface SessionBrief {
  status: "ok";
  session_date: string;
  generated_at: string;
  mode: string | null;
  blocks: {
    health: BriefBlock<BriefHealth>;
    readiness: BriefBlock<BriefReadiness>;
    pdt: BriefBlock<BriefPdt>;
    expiring: BriefBlock<{ items: BriefExpiringItem[] }>;
    positions: BriefBlock<BriefPositions>;
    earnings: BriefBlock<BriefEarnings>;
    market: BriefBlock<BriefMarket>;
    schedule: BriefBlock<BriefSchedule>;
  };
  attention: string[];
  acknowledged: { session_date: string; at: string; by: string } | null;
  push: {
    enabled: boolean;
    at_et: string;
    last: { date: string; state: string; at: string } | null;
  };
}

export interface SessionBriefAck {
  status: "ok";
  acknowledged: { session_date: string; at: string; by: string };
}
