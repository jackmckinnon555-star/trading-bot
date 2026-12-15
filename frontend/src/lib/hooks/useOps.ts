/**
 * useOps (P.94) — the operational-signal hooks.
 *
 * `/api/incidents` and `/api/alerts` have been live since P.92 with ZERO
 * frontend consumers: the only thing that ever surfaced was the scalar
 * `open_incidents` count on the status badge. The instrument shell's
 * annunciator panel is the first real reader of either.
 *
 * `/api/strategies/{id}/conviction-history` is likewise live and typed
 * (`ConvictionHistoryPoint`) with nothing fetching it.
 *
 * All three fail soft: these endpoints 503 when their subsystem is not
 * wired (no incident ledger, no alert sink), which is a normal state, not
 * an error worth retrying hard or shouting about.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "../api";
import type { ConvictionHistoryPoint } from "../../types/strategies";

export interface IncidentRow {
  id: number;
  fingerprint: string;
  action: string;
  severity: string;
  first_seen: string | null;
  last_seen: string | null;
  count: number;
  status: string;
  last_payload: Record<string, unknown> | null;
  resolution_note: string | null;
  resolved_at: string | null;
  resolved_by: string | null;
}

export interface IncidentsResponse {
  status: string;
  incidents: IncidentRow[];
  open_count: number;
}

export interface AlertRow {
  kind: string;
  severity: string;
  title: string;
  body: string;
  fields: Record<string, unknown> | null;
  ts: string | null;
}

export function useIncidents(opts: { status?: string; limit?: number } = {}) {
  const params = new URLSearchParams();
  if (opts.status) params.set("status", opts.status);
  params.set("limit", String(opts.limit ?? 50));
  const qs = params.toString();
  return useQuery({
    queryKey: ["incidents", qs] as const,
    queryFn: () => api.get<IncidentsResponse>(`/api/incidents?${qs}`),
    staleTime: 15_000,
    refetchInterval: 30_000,
    // The annunciator is always on screen in this shell, so unlike the
    // drawer-gated hooks it keeps polling when the tab loses focus.
    refetchIntervalInBackground: true,
    retry: 0,
  });
}

/**
 * P.99 INC-5 — resolve one incident with a note (the backend records it in
 * the audit log). Until now no screen could resolve an incident at all, so
 * every one stayed OPEN forever. Refreshes the ledger and the status badge's
 * open count.
 */
export function useResolveIncident() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, note }: { id: number; note: string }) =>
      api.post<{ ok: boolean; incident_id: number }>(
        `/api/incidents/${id}/resolve`,
        { note },
      ),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["incidents"] });
      void qc.invalidateQueries({ queryKey: ["health", "summary"] });
    },
  });
}

export function useAlerts() {
  return useQuery({
    queryKey: ["alerts"] as const,
    // The endpoint returns a bare array, newest first.
    queryFn: () => api.get<AlertRow[]>("/api/alerts"),
    staleTime: 15_000,
    refetchInterval: 30_000,
    refetchIntervalInBackground: true,
    retry: 0,
  });
}

export function useConvictionHistory(
  strategyId: string | null,
  limit = 200,
) {
  return useQuery({
    queryKey: ["conviction-history", strategyId, limit] as const,
    queryFn: () =>
      api.get<ConvictionHistoryPoint[]>(
        `/api/strategies/${encodeURIComponent(strategyId ?? "")}/conviction-history?limit=${limit}`,
      ),
    enabled: !!strategyId,
    staleTime: 60_000,
    retry: 0,
  });
}
