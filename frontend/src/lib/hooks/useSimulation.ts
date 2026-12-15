/**
 * useSimulation — POSTs config to /api/simulator/run, polls status, then
 * fetches results when state == "done".
 *
 * The SIMULATOR WS topic is also wired to the global QueryClient invalidator
 * (Pattern A) so concurrent simulations stay in sync without us polling
 * faster than 1Hz.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api";

export interface SimRunIn {
  start: string;
  end: string;
  atr_stop_mult: number;
  atr_target_mult: number;
  hold_mult: number;
  min_score: number;
  monte_carlo_runs: number;
  starting_equity: number;
  slippage_bps: number;
}

export interface SimStatus {
  state: "queued" | "running" | "done" | "error" | "canceled";
  progress: number;
  started_at?: string;
  finished_at?: string;
  error?: string;
}

export interface SimResults {
  sim_id: string;
  config: Record<string, unknown>;
  trades: Array<{
    ts: string;
    symbol: string;
    side: string;
    entry_price: number;
    exit_price: number;
    qty: number;
    pnl: number;
    reason: string;
  }>;
  equity_curve: Array<[string, number]>;
  sharpe: number;
  sortino: number;
  calmar: number;
  max_drawdown_pct: number;
  annualized_return: number;
  profit_factor: number;
  monte_carlo: null | {
    sharpe_mean: number;
    sharpe_p05: number;
    sharpe_p95: number;
    pnl_mean: number;
    pnl_p05: number;
    pnl_p95: number;
    max_dd_mean: number;
    max_dd_p05: number;
    max_dd_p95: number;
  };
}

export function useRunSimulation() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: SimRunIn) =>
      api.post<{ sim_id: string }>("/api/simulator/run", body),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["simulator"] });
    },
  });
}

export function useSimStatus(simId: string | null) {
  return useQuery({
    queryKey: ["simulator", "status", simId],
    queryFn: () => api.get<SimStatus>(`/api/simulator/status/${simId}`),
    enabled: !!simId,
    refetchInterval: (q) => {
      const data = q.state.data as SimStatus | undefined;
      if (!data) return 1_000;
      if (data.state === "done" || data.state === "error" || data.state === "canceled") {
        return false;
      }
      return 1_000;
    },
    // P.41.E F13 — pause polling when tab is hidden (battery + quota).
    // The terminal-state guard above prevents re-polling once the sim
    // finishes; this guard prevents re-polling while the tab is in
    // background even mid-simulation.
    refetchIntervalInBackground: false,
    // Garbage-collect the query 60s after last subscriber unmounts so
    // an abandoned sim's status doesn't sit in the cache indefinitely.
    gcTime: 60_000,
  });
}

export function useSimResults(simId: string | null, enabled: boolean) {
  return useQuery({
    queryKey: ["simulator", "results", simId],
    queryFn: () => api.get<SimResults>(`/api/simulator/results/${simId}`),
    enabled: !!simId && enabled,
    staleTime: Infinity,
  });
}
