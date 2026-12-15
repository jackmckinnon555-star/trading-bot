/**
 * useStrategies — pulls /api/strategies. EVOLUTION + TRADES topics
 * invalidate this key.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api";
import type {
  EnableBody,
  PromotionVerdict,
  StrategiesResponse,
  StrategyDetail,
  TrackRecordPoint,
} from "../../types/strategies";

export const STRATEGIES_KEY = ["strategies"] as const;
export const STRATEGY_DETAIL_KEY = (id: string) => ["strategies", id] as const;
export const STRATEGY_TR_KEY = (id: string) => ["strategies", id, "track-record"] as const;
export const STRATEGY_VERDICT_KEY = (id: string) =>
  ["strategies", id, "promotion-verdict"] as const;

/**
 * P.91 Batch 4 — the read-only LIVE enable verdict for one strategy
 * (`GET /api/strategies/{id}/promotion-verdict`). Fetched only when
 * `enabled` (the confirm modal in LIVE); the panel re-reads it after an
 * enable/disable via the STRATEGIES_KEY invalidation prefix.
 */
export function usePromotionVerdict(id: string | null, enabled = true) {
  return useQuery({
    queryKey: STRATEGY_VERDICT_KEY(id ?? "_"),
    queryFn: () =>
      api
        .get<{ status: string; verdict: PromotionVerdict }>(
          `/api/strategies/${encodeURIComponent(id ?? "")}/promotion-verdict`,
        )
        .then((r) => r.verdict),
    enabled: !!id && enabled,
    staleTime: 5_000,
    retry: 1,
  });
}

export function useStrategies(opts: { failFast?: boolean } = {}) {
  return useQuery({
    queryKey: STRATEGIES_KEY,
    queryFn: () => api.get<StrategiesResponse>("/api/strategies"),
    staleTime: 5_000,
    retry: opts.failFast ? 0 : 1,
    refetchInterval: 10_000,
  });
}

export function useStrategyDetail(id: string | null) {
  return useQuery({
    queryKey: STRATEGY_DETAIL_KEY(id ?? "_"),
    queryFn: () => api.get<StrategyDetail>(`/api/strategies/${id}`),
    enabled: !!id,
    staleTime: 5_000,
    retry: 1,
  });
}

export function useTrackRecord(id: string | null, limit = 90) {
  return useQuery({
    queryKey: STRATEGY_TR_KEY(id ?? "_"),
    queryFn: () =>
      api.get<TrackRecordPoint[]>(`/api/strategies/${id}/track-record?limit=${limit}`),
    enabled: !!id,
    staleTime: 60_000,
    retry: 1,
  });
}

export function useToggleStrategy() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async ({
      id,
      enable,
      reason,
      body,
    }: {
      id: string;
      enable: boolean;
      reason?: string;
      /** P.91 Batch 4 — LIVE enable body ({confirm, override, typed, note}).
       *  Omitted in DEMO/PAPER (the backend ignores it there). */
      body?: EnableBody;
    }) => {
      if (enable) {
        return api.post<ToggleResult>(
          `/api/strategies/${id}/enable`,
          body ?? undefined,
        );
      }
      // P.91 Batch 7 second-pass review — a LIVE disable can succeed
      // in-process while its record FAILS to persist; the backend answers
      // 200 with {persisted:false, warning}. Typing this `{ok:boolean}`
      // silently dropped that, so a stand-down the operator believes is
      // permanent could be undone by the next restart with no signal.
      return api.post<ToggleResult>(`/api/strategies/${id}/disable`, {
        reason: reason ?? "manual",
      });
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: STRATEGIES_KEY });
    },
  });
}

/** Enable/disable answer. `persisted:false` means the change is live in
 *  the running process but was NOT recorded — a restart may undo it. */
export interface ToggleResult {
  ok: boolean;
  persisted?: boolean;
  warning?: string;
}

export function useLockSleeve() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async ({ id, sleeve_pct }: { id: string; sleeve_pct: number }) =>
      api.post<{ ok: boolean }>(`/api/strategies/${id}/sleeve/lock`, {
        sleeve_pct,
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: STRATEGIES_KEY });
    },
  });
}
