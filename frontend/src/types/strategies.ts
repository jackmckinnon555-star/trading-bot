/**
 * Strategy types — mirror the backend's /api/strategies responses.
 */

export interface StrategyHealth {
  id: string;
  last_emit_at: string | null;
  n_emitted: number;
  n_open: number;
  errors_24h: number;
}

export interface StrategyTrackRecord {
  n_trades: number;
  win_rate: number | null;
  total_pnl: number | null;
  sharpe: number | null;
  profit_factor: number | null;
  max_drawdown_pct: number | null;
  snapshot_at: string | null;
  // P.11 methodology — cost-honest deltas. Optional so legacy snapshots
  // still parse cleanly.
  backtest_sharpe?: number | null;
  expected_vs_realized_sharpe_ratio?: number | null;
  cost_drag_bps_avg?: number | null;
  realized_slippage_bps_p50?: number | null;
  realized_slippage_bps_p95?: number | null;
}

/**
 * P.61 / P.76 — conviction gate status (DEMO/PAPER overlay). Three operator-
 * facing tiers: LOCKED (risks $0 — not yet unlocked, or locked out after a poor
 * record; shadow-trades only), UNLOCKED (holds paper capital but its edge is not
 * yet proven — trading on probation), PROVEN (holds paper capital AND has earned
 * the strict edge bar). Absent in LIVE (LIVE_GATED) / when the gate isn't wired.
 */
export interface StrategyConviction {
  status: "PROVEN" | "UNLOCKED" | "LOCKED" | "LIVE_GATED";
  holds_capital: boolean;
  sample_n: number | null;
  realized_expectancy: number | null;
  realized_sharpe: number | null;
  source: "primary" | "combined" | null;
  // P.77.B1 — which graduation bar governs this record (low_cadence = a
  // smaller sample admitted over a >=90-day span with strictly higher
  // per-trade floors) + the record span behind it (null = span unknown).
  bar?: "standard" | "low_cadence" | null;
  span_days?: number | null;
  // P.78.A1 — the evaluator's own bar verdict (a PROVEN pill always traces
  // to this; never recomputed on the display side).
  meets_bar?: boolean;
  // P.63.A / P.76 — gap-to-PROVEN for LOCKED + UNLOCKED strategies (absent
  // for PROVEN / LIVE_GATED).
  readiness?: {
    trades_needed: number;
    min_trades: number;
    // P.77.B1 — the NEARER bar the readiness gap describes.
    bar?: "standard" | "low_cadence";
    expectancy_positive: boolean;
    // P.69 — strict bar: a per-trade Sharpe floor + a significance (t-stat) floor.
    sharpe_ok: boolean;
    significant: boolean;
    blockers: string[];
    summary: string;
  } | null;
}

// P.63.A — one persisted conviction snapshot (the time series the
// /api/strategies/{id}/conviction-history endpoint serves, oldest-first).
export interface ConvictionHistoryPoint {
  ts: string | null;
  n: number;
  expectancy: number | null;
  sharpe: number | null;
  source: string | null;
  status: "PROVEN" | "OBSERVING";
  proven: boolean;
}

/**
 * P.98 B3 — per-strategy turnover, computed by the nightly TrackRecordWriter
 * from the strategy's CLOSED trades in its lookback window and stored in the
 * snapshot's metadata_json. Every field is a persisted aggregate or null —
 * never modelled. `note` carries the 100%-per-hold-month construction caveat.
 */
export interface StrategyTurnover {
  n_closed: number | null;
  window_days: number | null;
  round_trips_per_month: number | null;
  avg_hold_days: number | null;
  n_closed_30d: number | null;
  traded_notional_30d: number | null;
  avg_deployed_notional: number | null;
  one_sided_monthly_turnover_pct: number | null;
  note: string | null;
}

/** P.98 B3 — realized cost of the same closed-trade window. */
export interface StrategyRealizedCost {
  // p50 of the round-trip slippage column when present; falls back to the
  // one-way slippage_bps column — `slippage_source` says which.
  realized_slippage_bps_round_trip_p50: number | null;
  slippage_source: "round_trip" | "one_way_slippage_bps" | null;
  realized_cost_dollars: number | null;
  gross_positive_pnl: number | null;
  realized_cost_pct_of_gross: number | null;
  cost_source: "round_trip_bps" | "cost_drag_bps" | "mixed" | "none" | null;
  cost_source_counts: Record<string, number> | null;
}

/** P.98 B3 — {regime_at_entry or "UNKNOWN": {n, pnl}}. */
export type StrategyPnlByRegime = Record<string, { n: number; pnl: number }>;

export interface StrategySummary {
  id: string;
  enabled: boolean;
  // P.78.C6 — everything below `enabled` is OPTIONAL: blocked rows
  // (`registered: false`, e.g. EARNINGS_SHORT_VOL without a Finnhub key)
  // carry ONLY id/registered/enabled/blocked_reason/track_record. These
  // fields were declared required, so TypeScript could not flag an
  // unguarded `s.health.x` over the full list — a latent crash class the
  // compiler now catches.
  sleeve_pct?: number;
  timeframe?: "INTRADAY" | "EVENT_DRIVEN" | "MULTI_DAY";
  open_trades?: number;
  last_emit_at?: string | null;
  error_count?: number;
  last_error?: string | null;
  health?: StrategyHealth;
  track_record?: StrategyTrackRecord | null;
  conviction?: StrategyConviction | null;
  // P.98 B3 — first-class turnover / realized-cost / P&L-by-regime stats from
  // the latest snapshot's metadata_json. Optional AND nullable: absent on
  // blocked rows, null until a post-P.98 snapshot has been written.
  turnover?: StrategyTurnover | null;
  realized_cost?: StrategyRealizedCost | null;
  pnl_by_regime?: StrategyPnlByRegime | null;
  // P.55/P.77.B4 — capability-skipped strategies (never registered) appear as
  // rows with `registered: false` + a plain-English blocked_reason (e.g.
  // "needs Finnhub key — add in Settings").
  registered?: boolean;
  blocked_reason?: string | null;
  // P.98 C — the holding horizon, designed vs applied (calendar days).
  //   registered_hold_days   what the strategy DESIGNED (its registered
  //                          bracket horizon).
  //   applied_hold_cap_days  what the platform applies to a NEW position:
  //                          the design, or the platform ceiling when it
  //                          binds (35 d for MULTI_DAY while the operator's
  //                          honor toggle is on, 7 d otherwise).
  //   hold_truncated         the ceiling shortened the design.
  // All three are null together when the design isn't discoverable from the
  // registered strategy (blocked rows, or a strategy that declares none) —
  // never a cap standing in for a design.
  registered_hold_days?: number | null;
  applied_hold_cap_days?: number | null;
  hold_truncated?: boolean | null;
}

export interface StrategiesResponse {
  status: "ok" | "no_orchestrator";
  tenant_id?: string;
  paused?: boolean;
  running?: boolean;
  strategies: StrategySummary[];
}

export interface StrategyDetail extends StrategySummary {
  tenant_id: string;
  events: Array<{
    ts: string | null;
    event: string;
    payload: Record<string, unknown> | null;
  }>;
}

/**
 * P.91 Batch 4 — the read-only LIVE enable verdict
 * (`GET /api/strategies/{id}/promotion-verdict`). Every number is a
 * persisted count / date / P&L or the PromotionGate's own reason string;
 * `gate_label` says explicitly that the gate is a PAPER-CONSISTENCY gate,
 * not an edge claim.
 */
/** P.100 P0.6 — one criterion of the paper-consistency gate, resolved
 *  server-side. `not_evaluated` is a real, honest third state: the
 *  slippage criterion can NEVER run (its backtest estimate is hardcoded
 *  null upstream), and the ratio/recency criteria abstain when their
 *  inputs are missing. Rendering any of those as a satisfied row was a
 *  claim the data does not support. `blocking` is true when the criterion
 *  is why the gate refuses, even if it could not be measured. */
export interface PromotionCriterion {
  key: string;
  label: string;
  status: "pass" | "fail" | "not_evaluated";
  code: string | null;
  detail: string | null;
  blocking: boolean;
}

export interface PromotionVerdict {
  strategy_id: string;
  mode: string;
  registered: boolean;
  enabled: boolean;
  structural_blockers: string[];
  alert: {
    ok: boolean;
    channel: string | null;
    verified_at: string | null;
    age_days: number | null;
    // P.100 — ntfy joins the channel map. Optional so an older backend
    // (or a fixture) does not fail the type.
    configured: { slack: boolean; email: boolean; ntfy?: boolean };
    reason: string | null;
    max_age_days: number;
  };
  gate: {
    allowed: boolean;
    reasons: string[];
    /** P.100 P0.6 — one row per criterion, already resolved server-side.
     *  The old screen derived ticks by splitting each reason on "(" while
     *  the gate formats details after ": ", so every DETAILED failure
     *  missed its lookup and rendered as a green tick. Never parse reason
     *  strings here again. */
    criteria?: PromotionCriterion[];
    /** Stable codes for the reasons above (detail stripped). */
    reason_codes?: string[];
    realized_sharpe: number | null;
    backtest_sharpe: number | null;
    paper_days: number;
    paper_trades: number;
  };
  gate_label: string;
  record: {
    paper: {
      n: number;
      first_entry: string | null;
      last_exit: string | null;
      total_pnl: number;
      realized_sharpe_per_trade: number | null;
      realized_slippage_bps_p50: number | null;
    } | null;
    backtest: {
      strategy_id: string;
      sharpe_net: number | null;
      finished_at: string | null;
      dsr: number | null;
      verdict: string | null;
      bar_source: string | null;
      n_trades: number | null;
      /** P.100 B5 — the result came from a SYNTHESIZED instrument (a
       *  seeded-RNG pairs/event fixture), so it is not a baseline. */
      is_fixture?: boolean;
    } | null;
  };
  ramp: {
    week1_pct?: number | null;
    current_pct?: number | null;
    [k: string]: unknown;
  };
  inputs: {
    paper_start_date: string | null;
    paper_trades_count: number;
    realized_sharpe: number | null;
    realized_slippage_bps_p50: number | null;
    backtest_sharpe: number | null;
    backtest_slippage_bps_estimate: number | null;
    breaker_fires_in_window: number;
    /** P.100 P0.6 — the two inputs criteria 4 and 7 are judged on. */
    realized_sharpe_annualized?: number | null;
    paper_last_exit?: string | null;
  };
  can_enable_without_override: boolean;
}

/** P.91 Batch 4 — body of `POST /api/strategies/{id}/enable` in LIVE. */
export interface EnableBody {
  confirm?: boolean;
  override?: boolean;
  typed?: string | null;
  note?: string | null;
}

/** P.91 Batch 4 — the structured 409 body the LIVE enable path returns. */
export interface EnableRefusal {
  ok: false;
  status: "refused" | "needs_confirm" | "needs_override" | "error";
  reasons: string[];
  override_used: boolean;
  verdict: PromotionVerdict | null;
}

/**
 * P.91 Batch 7 — the 200 body of a successful LIVE enable.
 *
 * `persisted` is the one field that matters after the fact: the enable is
 * always real in the running process, but if the arming RECORD could not be
 * written the strategy silently reverts to DISABLED on the next boot (the
 * replay finds nothing to restore). A bare "enabled" hid that.
 */
export interface EnableSuccess {
  ok: true;
  status: "enabled";
  reasons: string[];
  override_used: boolean;
  persisted: boolean;
  verdict: PromotionVerdict | null;
}

export interface TrackRecordPoint {
  snapshot_at: string | null;
  n_trades: number;
  win_rate: number | null;
  total_pnl: number | null;
  sharpe: number | null;
  profit_factor: number | null;
  max_drawdown_pct: number | null;
  sleeve_pct: number | null;
}
