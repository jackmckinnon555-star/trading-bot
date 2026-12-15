/**
 * useTimeMachine — wraps `/api/timemachine/*` (P.27.A endpoints, P.29 UI).
 *
 * Operator-facing slider for "show me bot state at <past timestamp>".
 * Reads:
 *   - GET /api/timemachine/snapshot?ts=ISO   nearest snapshot ≤ ts
 *   - GET /api/timemachine/diff?from=&to=    audit + state delta
 *   - GET /api/timemachine/list?kind=&limit= browse available snapshots
 */
import { useQuery } from "@tanstack/react-query";
import { api } from "../api";
import type { TimeMachineSnapshotResponse } from "../../types/api";


export interface TimeMachineDiffResponse {
  status: "ok" | "no_snapshot";
  ts_from: string;
  ts_to: string;
  audit_rows?: Array<{
    id: number;
    ts: string | null;
    action: string;
    user: string;
    payload: Record<string, unknown>;
  }>;
  added?: Record<string, unknown>;
  removed?: Record<string, unknown>;
  changed?: Record<string, { from: unknown; to: unknown }>;
}


export function useTimeMachineSnapshot(ts: string | null) {
  return useQuery<TimeMachineSnapshotResponse>({
    queryKey: ["timemachine", "snapshot", ts],
    queryFn: () => {
      const enc = encodeURIComponent(ts ?? "");
      return api.get<TimeMachineSnapshotResponse>(
        `/api/timemachine/snapshot?ts=${enc}`,
      );
    },
    enabled: ts !== null && ts.length > 0,
    staleTime: Infinity,
    refetchOnWindowFocus: false,
    retry: 0,
  });
}


export function useTimeMachineDiff(
  ts_from: string | null,
  ts_to: string | null,
  options: { enabled?: boolean } = {},
) {
  return useQuery<TimeMachineDiffResponse>({
    queryKey: ["timemachine", "diff", ts_from, ts_to],
    queryFn: () => {
      const f = encodeURIComponent(ts_from ?? "");
      const t = encodeURIComponent(ts_to ?? "");
      return api.get<TimeMachineDiffResponse>(
        `/api/timemachine/diff?from=${f}&to=${t}`,
      );
    },
    enabled:
      (options.enabled ?? true) &&
      ts_from !== null &&
      ts_to !== null &&
      ts_from.length > 0 &&
      ts_to.length > 0,
    staleTime: Infinity,
    refetchOnWindowFocus: false,
    retry: 0,
  });
}
