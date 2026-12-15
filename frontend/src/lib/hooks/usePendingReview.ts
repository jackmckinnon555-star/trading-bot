/**
 * usePendingReview / useDecideReview — HITL queue React hooks.
 *
 * Per pivot plan §T1.D. The StrategiesPage detail pane renders a
 * `PendingReviewPanel` with approve / reject buttons; the orchestrator
 * picks up APPROVED rows on its next tick.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api";
import type {
  PendingReviewDecideResponse,
  PendingReviewListResponse,
} from "../../types/pendingReview";

export const PENDING_REVIEW_KEY = ["pending_review"] as const;
export const PENDING_REVIEW_RECENT_KEY = ["pending_review", "recent"] as const;

export function usePendingReview(opts: { strategyId?: string; failFast?: boolean } = {}) {
  const qs = opts.strategyId ? `?strategy_id=${encodeURIComponent(opts.strategyId)}` : "";
  return useQuery({
    queryKey: opts.strategyId
      ? ([...PENDING_REVIEW_KEY, "for", opts.strategyId] as const)
      : PENDING_REVIEW_KEY,
    queryFn: () =>
      api.get<PendingReviewListResponse>(`/api/pending-review${qs}`),
    staleTime: 5_000,
    retry: opts.failFast ? 0 : 1,
    refetchInterval: 15_000,
    // P.101 B3 — keep polling in a background tab: the queue is now on the
    // dashboard and a parked trade has only a ~15-minute decision window.
    refetchIntervalInBackground: true,
  });
}

export function useRecentPendingReview() {
  return useQuery({
    queryKey: PENDING_REVIEW_RECENT_KEY,
    queryFn: () =>
      api.get<PendingReviewListResponse>("/api/pending-review/recent"),
    staleTime: 30_000,
    refetchInterval: 30_000,
    refetchIntervalInBackground: false, // P.41.E F12
  });
}

export function useDecideReview() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (args: {
      id: number;
      decision: "APPROVE" | "REJECT";
      reason?: string;
      by?: string;
    }) =>
      api.post<PendingReviewDecideResponse>(
        `/api/pending-review/${args.id}/decide`,
        {
          decision: args.decision,
          reason: args.reason,
          by: args.by ?? "operator",
        },
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: PENDING_REVIEW_KEY });
      qc.invalidateQueries({ queryKey: PENDING_REVIEW_RECENT_KEY });
      // Approved decisions eventually become trades — refresh those too.
      qc.invalidateQueries({ queryKey: ["trades"] });
    },
  });
}
