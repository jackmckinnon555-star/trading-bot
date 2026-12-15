/**
 * useAudit / useLlmCost — audit log + LLM spend governor hooks.
 *
 * Per pivot plan §P.17.
 */
import { useQuery } from "@tanstack/react-query";
import { api } from "../api";
import type { AuditRecentResponse, LlmCostStatus } from "../../types/audit";


export function useAuditRecent(opts: {
  limit?: number;
  actionPrefix?: string;
  actions?: string[];
  failFast?: boolean;
  /** Override the default 30s refetch — DecisionFeed wants 2s for a
   *  near-live heartbeat. Set to 0 to disable polling. */
  refetchIntervalMs?: number;
} = {}) {
  const params = new URLSearchParams();
  if (opts.limit) params.set("limit", String(opts.limit));
  if (opts.actionPrefix) params.set("action_prefix", opts.actionPrefix);
  if (opts.actions?.length) params.set("action", opts.actions.join(","));
  const qs = params.toString();
  const url = qs ? `/api/audit/recent?${qs}` : "/api/audit/recent";
  return useQuery({
    queryKey: ["audit", "recent", qs] as const,
    queryFn: () => api.get<AuditRecentResponse>(url),
    staleTime: opts.refetchIntervalMs && opts.refetchIntervalMs < 10_000
      ? Math.max(0, opts.refetchIntervalMs - 500)
      : 10_000,
    refetchInterval: opts.refetchIntervalMs ?? 30_000,
    refetchIntervalInBackground: false, // P.41.E F12
    retry: opts.failFast ? 0 : 1,
  });
}


export function useLlmCost(opts: { failFast?: boolean } = {}) {
  return useQuery({
    queryKey: ["audit", "llm-cost"] as const,
    queryFn: () => api.get<LlmCostStatus>("/api/audit/llm-cost"),
    staleTime: 30_000,
    refetchInterval: 60_000,
    refetchIntervalInBackground: false, // P.41.E F12
    retry: opts.failFast ? 0 : 1,
  });
}
