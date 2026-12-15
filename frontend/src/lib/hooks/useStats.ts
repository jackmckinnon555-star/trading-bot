/**
 * useStats — performance-statistics + strategy-correlation hooks.
 */
import { useQuery } from "@tanstack/react-query";
import { api } from "../api";

export interface StatResult {
  name: string;
  value: number;
  p_value: number | null;
  verdict: string;
  detail: string;
}

export interface StrategyStatsResponse {
  status: "ok" | "no_data" | "no_db";
  strategy_id?: string;
  window?: string;
  n_trades?: number;
  hint?: string;
  sharpe_observed?: number;
  sharpe_ci_low?: number;
  sharpe_ci_high?: number;
  psr?: number;
  psr_verdict?: string;
  wilcoxon?: StatResult;
  ljung_box?: StatResult;
  jarque_bera?: StatResult;
  regime_pvalues?: Record<string, Record<string, number>>;
  capm_alpha?: number | null;
  capm_alpha_p?: number | null;
  capm_beta?: number | null;
  /** P.101 C9 — days with both a strategy P&L and an SPY return. */
  capm_n_days?: number;
  capm_units?: { alpha: string; beta: string };
  mode?: string | null;
  capm_verdict?: string;
  /** True when the 20,000-row scan cap was reached (older trades left out). */
  scan_truncated?: boolean;
  rolling_sharpe?: number[];
  rolling_sharpe_dates?: string[];
}

export type StatsWindow = "today" | "1w" | "1m" | "all";

export const STATS_KEY = (strategy: string, window: StatsWindow) =>
  ["analytics", "stats", strategy, window] as const;

export function useStrategyStats(
  strategy: string | null | undefined,
  window: StatsWindow = "all",
  opts: { enabled?: boolean } = {},
) {
  const sid = (strategy ?? "").toUpperCase();
  return useQuery({
    queryKey: STATS_KEY(sid, window),
    queryFn: () =>
      api.get<StrategyStatsResponse>(
        `/api/analytics/stats?strategy=${encodeURIComponent(sid)}&window=${window}`,
      ),
    enabled: !!sid && (opts.enabled ?? true),
    staleTime: 30_000,
    refetchInterval: 60_000,
    refetchIntervalInBackground: false, // P.41.E F12
    retry: 0,
  });
}

export interface CorrelationCell {
  rho: number;
  ci_low: number;
  ci_high: number;
  n: number;
}

export interface StrategyCorrelationResponse {
  status: "ok" | "no_db";
  strategies_with_data: string[];
  min_obs: number;
  /** P.101 — the correlation is over shared trading DAYS. */
  min_days?: number;
  basis?: string;
  mode?: string | null;
  matrix: Record<string, Record<string, CorrelationCell>>;
}

export const STRATEGY_CORR_KEY = ["analytics", "strategy-correlation"] as const;

export function useStrategyCorrelation(opts: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: STRATEGY_CORR_KEY,
    queryFn: () =>
      api.get<StrategyCorrelationResponse>("/api/analytics/strategy-correlation"),
    enabled: opts.enabled ?? true,
    staleTime: 60_000,
    refetchInterval: 120_000,
    refetchIntervalInBackground: false, // P.41.E F12
    retry: 0,
  });
}
