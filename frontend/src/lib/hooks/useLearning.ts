/**
 * useLearning — wraps `/api/learning/state` (P.26).
 *
 * Polled every 30s; the LearningCard reads it. The TRADES WS topic
 * invalidates `["learning"]` in `Dashboard.tsx` so a fresh trade close
 * surfaces in the per-factor IC + recent adjustments list almost
 * immediately.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api";
import type {
  AddFreezeWindowRequest,
  BacktestValidationHistoryResponse,
  BucketCisResponse,
  CounterfactualForksResponse,
  DrawdownStatusResponse,
  FreezeWindowsResponse,
  HealthTasksResponse,
  LearningStateResponse,
  LlmCostResponse,
  RefineHistoryResponse,
  TierAttributionResponse,
  WalkForwardHistoryResponse,
} from "../../types/api";

export function useLearning() {
  return useQuery<LearningStateResponse>({
    queryKey: ["learning", "state"],
    queryFn: () => api.get<LearningStateResponse>("/api/learning/state"),
    staleTime: 30_000,
    refetchInterval: 60_000,
    refetchIntervalInBackground: false, // P.41.E F12
    refetchOnWindowFocus: false,
    retry: 0,
  });
}

interface RevertResponse {
  ok: boolean;
  strategy_id: string;
  param: string;
  from_value: number;
  to_value: number;
}

export function useBacktestValidationHistory(limit: number = 30) {
  return useQuery<BacktestValidationHistoryResponse>({
    queryKey: ["learning", "backtest-validation-history", limit],
    queryFn: () =>
      api.get<BacktestValidationHistoryResponse>(
        `/api/learning/backtest-validation-history?limit=${limit}`,
      ),
    staleTime: 60_000,
    refetchInterval: 120_000,
    refetchIntervalInBackground: false, // P.41.E F12
    refetchOnWindowFocus: false,
    retry: 0,
  });
}

export function useTierAttribution(window: string = "30d") {
  return useQuery<TierAttributionResponse>({
    queryKey: ["learning", "attribution", window],
    queryFn: () =>
      api.get<TierAttributionResponse>(
        `/api/learning/attribution?window=${encodeURIComponent(window)}`,
      ),
    staleTime: 60_000,
    refetchInterval: 5 * 60_000,
    refetchIntervalInBackground: false, // P.41.E F12 // 5min
    refetchOnWindowFocus: false,
    retry: 0,
  });
}

export function useDrawdownStatus() {
  return useQuery<DrawdownStatusResponse>({
    queryKey: ["learning", "drawdown-status"],
    queryFn: () =>
      api.get<DrawdownStatusResponse>("/api/learning/drawdown-status"),
    staleTime: 30_000,
    refetchInterval: 60_000,
    refetchIntervalInBackground: false, // P.41.E F12
    refetchOnWindowFocus: false,
    retry: 0,
  });
}

interface DrawdownRecoveryConfirmResponse {
  ok: boolean;
  no_active_throttle?: boolean;
  from_level?: string;
  restored_sleeves?: Record<string, number>;
}

export function useDrawdownRecoveryConfirm() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (args: { reason?: string; by?: string }) =>
      api.post<DrawdownRecoveryConfirmResponse>(
        "/api/learning/drawdown-recovery-confirm",
        { reason: args.reason, by: args.by ?? "operator" },
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["learning"] });
      qc.invalidateQueries({ queryKey: ["strategies"] });
    },
  });
}

export function useLlmCost() {
  return useQuery<LlmCostResponse>({
    queryKey: ["audit", "llm-cost"],
    queryFn: () => api.get<LlmCostResponse>("/api/audit/llm-cost"),
    staleTime: 30_000,
    refetchInterval: 60_000,
    refetchIntervalInBackground: false, // P.41.E F12
    refetchOnWindowFocus: false,
    retry: 0,
  });
}

export function useRevertParam() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (args: { strategy_id: string; param: string; by?: string }) =>
      api.post<RevertResponse>("/api/learning/revert", {
        strategy_id: args.strategy_id,
        param: args.param,
        by: args.by ?? "operator",
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["learning"] });
    },
  });
}

// ─────────────────────────── P.29 / §P.28.B-C hooks ───────────────────────────

export function useWalkForwardHistory(limit: number = 30) {
  return useQuery<WalkForwardHistoryResponse>({
    queryKey: ["learning", "walk-forward-history", limit],
    queryFn: () =>
      api.get<WalkForwardHistoryResponse>(
        `/api/learning/walk-forward-history?limit=${limit}`,
      ),
    staleTime: 60_000,
    refetchInterval: 120_000,
    refetchIntervalInBackground: false, // P.41.E F12
    refetchOnWindowFocus: false,
    retry: 0,
  });
}

export function useRefineHistory(limit: number = 16) {
  return useQuery<RefineHistoryResponse>({
    queryKey: ["learning", "refine-history", limit],
    queryFn: () =>
      api.get<RefineHistoryResponse>(
        `/api/learning/refine-history?limit=${limit}`,
      ),
    staleTime: 60_000,
    refetchInterval: 120_000,
    refetchIntervalInBackground: false, // P.41.E F12
    refetchOnWindowFocus: false,
    retry: 0,
  });
}

export function useFreezeWindows() {
  return useQuery<FreezeWindowsResponse>({
    queryKey: ["learning", "freeze-windows"],
    queryFn: () => api.get<FreezeWindowsResponse>("/api/learning/freeze-windows"),
    staleTime: 30_000,
    refetchInterval: 60_000,
    refetchIntervalInBackground: false, // P.41.E F12
    refetchOnWindowFocus: false,
    retry: 0,
  });
}

interface AddFreezeResponse {
  status: "ok";
  freeze_id: number;
}

export function useAddFreezeWindow() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (args: AddFreezeWindowRequest) =>
      api.post<AddFreezeResponse>("/api/learning/freeze-windows", args),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["learning", "freeze-windows"] });
    },
  });
}

interface DeleteFreezeResponse {
  status: "ok";
  deleted: boolean;
}

export function useDeleteFreezeWindow() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (freeze_id: number) =>
      api.delete<DeleteFreezeResponse>(
        `/api/learning/freeze-windows/${freeze_id}`,
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["learning", "freeze-windows"] });
    },
  });
}

export function useBucketCis() {
  return useQuery<BucketCisResponse>({
    queryKey: ["learning", "bucket-cis"],
    queryFn: () => api.get<BucketCisResponse>("/api/learning/bucket-cis"),
    staleTime: 60_000,
    refetchInterval: 120_000,
    refetchIntervalInBackground: false, // P.41.E F12
    refetchOnWindowFocus: false,
    retry: 0,
  });
}

export function useCounterfactualForks(limit: number = 50) {
  return useQuery<CounterfactualForksResponse>({
    queryKey: ["counterfactual", "forks", limit],
    queryFn: () =>
      api.get<CounterfactualForksResponse>(
        `/api/counterfactual/forks?limit=${limit}`,
      ),
    staleTime: 60_000,
    refetchInterval: 120_000,
    refetchIntervalInBackground: false, // P.41.E F12
    refetchOnWindowFocus: false,
    retry: 0,
  });
}

export function useHealthTasks() {
  return useQuery<HealthTasksResponse>({
    queryKey: ["health", "tasks"],
    queryFn: () => api.get<HealthTasksResponse>("/api/health/tasks"),
    staleTime: 30_000,
    refetchInterval: 60_000,
    refetchIntervalInBackground: false, // P.41.E F12
    refetchOnWindowFocus: false,
    retry: 0,
  });
}
