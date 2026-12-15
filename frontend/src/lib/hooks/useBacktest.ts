/**
 * useBacktestResults — pulls the latest stored backtest JSON for a
 * given strategy id. Returns `result: null` when nothing has been run
 * yet, with a `hint` telling the operator how to populate.
 */
import { useQuery } from "@tanstack/react-query";
import { api } from "../api";

export interface BacktestResult {
  strategy: string;
  from_date: string;
  to_date: string;
  capital: number;
  n_trades: number;
  win_rate: number;
  gross_pnl: number;
  total_costs: number;
  net_pnl: number;
  avg_win: number;
  avg_loss: number;
  profit_factor: number;
  max_drawdown_pct: number;
  sharpe_gross_annualized: number;
  sharpe_net_annualized: number;
  sortino_net_annualized: number;
  calmar_net: number;
  dsr: number;
  cost_drag_pct: number;
  cost_breakdown: Record<string, number>;
  bar_source: string;
  realized_vol_observed: number | null;
  verdict: string;
  /** Set when a stored fixture result is served re-graded. */
  stored_verdict?: string;
  verdict_note?: string;
  started_at: string;
  finished_at: string;
  equity_curve: number[] | null;
  equity_curve_dates: string[] | null;
}

export interface BacktestResponse {
  status: "ok" | "no_results" | "bad_strategy";
  result: BacktestResult | null;
  hint?: string;
}

export const BACKTEST_KEY = (strategy: string) =>
  ["backtest", "results", strategy] as const;

export function useBacktestResults(
  strategy: string | null | undefined,
  opts: { enabled?: boolean; refetchIntervalMs?: number } = {},
) {
  const sid = (strategy ?? "").toUpperCase();
  return useQuery({
    queryKey: BACKTEST_KEY(sid),
    queryFn: () =>
      api.get<BacktestResponse>(
        `/api/backtest/results?strategy=${encodeURIComponent(sid)}`,
      ),
    enabled: !!sid && (opts.enabled ?? true),
    staleTime: opts.refetchIntervalMs
      ? Math.max(0, opts.refetchIntervalMs - 500)
      : 60_000,
    refetchInterval: opts.refetchIntervalMs,
    retry: 0,
  });
}


export interface BacktestRunStatus {
  status: "running" | "done" | "error";
  run_id: string;
  strategy: string;
  cli_name: string;
  from_date: string;
  to_date: string;
  capital: number;
  pid: number | null;
  state: "running" | "done" | "error";
  return_code: number | null;
  started_at: string;
  finished_at: string | null;
  stderr_tail: string;
  result?: BacktestResult | null;
}

export interface BacktestRunStartResponse {
  status: "started";
  run_id: string;
  strategy: string;
  cli_name: string;
  started_at: string;
}

export async function startBacktestRun(input: {
  strategy: string;
  from_date: string;
  to_date: string;
  capital?: number;
}): Promise<BacktestRunStartResponse> {
  return api.post<BacktestRunStartResponse>("/api/backtest/run", input);
}

export function useBacktestRunStatus(
  runId: string | null,
  opts: { enabled?: boolean } = {},
) {
  return useQuery({
    queryKey: ["backtest", "run", runId] as const,
    queryFn: () =>
      api.get<BacktestRunStatus>(`/api/backtest/run/${runId}/status`),
    enabled: !!runId && (opts.enabled ?? true),
    refetchInterval: (query) => {
      const data = query.state.data as BacktestRunStatus | undefined;
      // Stop polling when the run is finished.
      if (data?.state === "done" || data?.state === "error") return false;
      return 1500;
    },
    retry: 0,
  });
}

export interface BacktestCapabilities {
  status: "ok";
  /** P.101 C8 — false in the installed app (the backtest tool isn't bundled). */
  run_available: boolean;
  reason: string | null;
}

export function useBacktestCapabilities() {
  return useQuery({
    queryKey: ["backtest", "capabilities"] as const,
    queryFn: () => api.get<BacktestCapabilities>("/api/backtest/capabilities"),
    staleTime: Infinity,
    retry: 0,
  });
}
