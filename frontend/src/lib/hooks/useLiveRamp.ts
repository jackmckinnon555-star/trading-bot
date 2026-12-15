/**
 * useLiveRamp / useRampMutations — Live ramp React hooks.
 *
 * Per pivot plan §P.G. Polls the ramp status every 60s + exposes
 * imperative mutations for start/pause/resume/revert/override.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api";
import type { RampStatusResponse } from "../../types/liveRamp";

export const RAMP_KEY = ["ramp", "status"] as const;


export function useRampStatus(opts: { failFast?: boolean } = {}) {
  return useQuery({
    queryKey: RAMP_KEY,
    queryFn: () => api.get<RampStatusResponse>("/api/strategies/ramp/status"),
    staleTime: 30_000,
    refetchInterval: 60_000,
    refetchIntervalInBackground: false, // P.41.E F12
    retry: opts.failFast ? 0 : 1,
  });
}


export function useRampStart() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (strategyId: string) =>
      api.post<{ ok: boolean }>(
        `/api/strategies/${encodeURIComponent(strategyId)}/ramp/start`,
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: RAMP_KEY }),
  });
}


export function useRampPause() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (strategyId: string) =>
      api.post<{ ok: boolean }>(
        `/api/strategies/${encodeURIComponent(strategyId)}/ramp/pause`,
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: RAMP_KEY }),
  });
}


export function useRampResume() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (strategyId: string) =>
      api.post<{ ok: boolean }>(
        `/api/strategies/${encodeURIComponent(strategyId)}/ramp/resume`,
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: RAMP_KEY }),
  });
}


export function useRampRevert() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (args: { strategyId: string; weeks?: number }) =>
      api.post<{ ok: boolean }>(
        `/api/strategies/${encodeURIComponent(args.strategyId)}/ramp/revert?weeks=${
          args.weeks ?? 1
        }`,
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: RAMP_KEY }),
  });
}


export function useRampOverride() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (args: { strategyId: string; pct: number }) =>
      api.post<{ ok: boolean }>(
        `/api/strategies/${encodeURIComponent(args.strategyId)}/ramp/override`,
        { pct: args.pct },
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: RAMP_KEY }),
  });
}


export function useRampClearOverride() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (strategyId: string) =>
      api.post<{ ok: boolean }>(
        `/api/strategies/${encodeURIComponent(strategyId)}/ramp/clear-override`,
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: RAMP_KEY }),
  });
}
