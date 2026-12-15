/**
 * Live ramp types — mirror /api/strategies/ramp/* responses.
 *
 * P.G — per-strategy 4-week live capital ramp.
 */
export interface RampRow {
  strategy_id: string;
  started_at: string | null;
  paused: boolean;
  paused_at?: string | null;
  override_pct: number | null;
  week: number;
  current_pct: number;
}

export interface RampStatusResponse {
  status: "ok" | "no_ramp";
  week_caps?: number[];
  rows: RampRow[];
}
