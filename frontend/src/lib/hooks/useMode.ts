/**
 * useMode / useSwitchMode — surface the current runtime mode to React
 * and provide a one-line switcher.
 *
 * ModeSwitcher + LandingPage + the demo banner all read from this single
 * hook. (P.96 — the unreachable ModeBadge, a second mode switcher with a
 * weaker click-twice LIVE confirm, was deleted; the shipping path is
 * ModeSwitcher's typed "LIVE" confirm.)
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api";
import type { Mode, ModeStatus, ModeSwitchResult } from "../../types/mode";

export const MODE_KEY = ["mode", "status"] as const;

export function useMode(opts: { failFast?: boolean } = {}) {
  return useQuery({
    queryKey: MODE_KEY,
    queryFn: () => api.get<ModeStatus>("/api/mode"),
    staleTime: 5_000,
    retry: opts.failFast ? 0 : 1,
  });
}

export function useSwitchMode() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (target: Mode) =>
      api.post<ModeSwitchResult>(`/api/mode/${target.toLowerCase()}`),
    onSuccess: () => {
      // The soft-restart rewires every broker-dependent endpoint. Burn
      // every cached query so the UI re-fetches against the new stack.
      qc.invalidateQueries();
    },
  });
}
