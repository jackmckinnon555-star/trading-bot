/**
 * P.91 Batch 6 — GET/PUT /api/risk/live-limits.
 *
 * Mirrors `app/modules/risk/live_ceilings.py::LiveCeilingConfig`. The caps
 * are EQUITY-RELATIVE: the dollar values are recomputed from live account
 * equity on every order, so `dollars_at_equity` is a snapshot, not a
 * stored limit.
 */

export interface LiveLimits {
  max_position_pct: number;
  max_daily_risk_pct: number;
  /** stop-distance risk of a single order, as a fraction of equity */
  max_risk_pct_per_trade: number;
  max_concurrent_positions: number;
  max_trades_per_day: number;
  max_qty_per_trade: number;
  /** null = pct-only (no absolute ceiling pinned). */
  max_position_value_abs: number | null;
  max_daily_dollar_risk_abs: number | null;
  allow_shorts: boolean;
  pdt_rule_active: boolean;
}

export interface LiveLimitsBounds {
  max_position_pct: [number, number];
  max_daily_risk_pct: [number, number];
  max_risk_pct_per_trade: [number, number];
  max_concurrent_positions: [number, number];
  max_trades_per_day: [number, number];
  max_qty_per_trade: [number, number];
}

export interface LiveLimitsResponse {
  status: string;
  limits: LiveLimits;
  bounds: LiveLimitsBounds;
  /** null when no live-venue broker is readable. */
  equity: number | null;
  dollars_at_equity: {
    equity: number;
    max_position_value: number;
    max_daily_dollar_risk: number;
  } | null;
  note: string;
}

/** Partial update — omitted fields keep their current value. */
export type LiveLimitsUpdate = Partial<LiveLimits> & {
  clear_max_position_value_abs?: boolean;
  clear_max_daily_dollar_risk_abs?: boolean;
};
