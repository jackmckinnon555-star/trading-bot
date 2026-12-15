/**
 * useLiveLimits (P.91 Batch 6) — the operator-editable LIVE risk caps.
 *
 * The GET is cheap but touches the broker for the dollars-at-equity view,
 * so it polls slowly and only while its panel is on screen. Every write
 * invalidates the readiness report too: the limits block there renders the
 * same numbers, and a stale copy of a cap the operator just changed is
 * exactly the kind of thing that makes a safety surface untrustworthy.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "../api";
import { LIVE_READINESS_KEY } from "./useLiveReadiness";
import { STRATEGIES_KEY } from "./useStrategies";
import type {
  LiveLimitsResponse,
  LiveLimitsUpdate,
} from "../../types/liveLimits";

export const LIVE_LIMITS_KEY = ["live-limits"] as const;

export function useLiveLimits(opts: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: LIVE_LIMITS_KEY,
    queryFn: () => api.get<LiveLimitsResponse>("/api/risk/live-limits"),
    enabled: opts.enabled ?? true,
    refetchInterval: 30_000,
    refetchIntervalInBackground: false,
    retry: 0,
  });
}

export function useSetLiveLimits() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: LiveLimitsUpdate) =>
      api.put<LiveLimitsResponse>("/api/risk/live-limits", body),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: LIVE_LIMITS_KEY });
      void qc.invalidateQueries({ queryKey: LIVE_READINESS_KEY });
      // Revoking `allow_shorts` stands shorting strategies down, so the
      // strategy roster can change as a side effect of a limits write.
      void qc.invalidateQueries({ queryKey: STRATEGIES_KEY });
    },
  });
}
