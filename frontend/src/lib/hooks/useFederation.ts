/**
 * P.43 Phase 0 — federated-sync hooks (solo mode).
 *
 * Routes:
 *   GET  /api/federation/status   — mode + instance_id + user_id
 *   POST /api/federation/user-id  — set operator initials
 *
 * Phase 0 is solo-mode only: `mode` is always "solo", `team_id` null.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api";

export interface FederationStatus {
  mode: string;
  instance_id: string;
  user_id: string;
  team_id: string | null;
  note: string;
}

export function useFederationStatus() {
  return useQuery({
    queryKey: ["federation", "status"] as const,
    queryFn: () => api.get<FederationStatus>("/api/federation/status"),
    staleTime: 60_000,
    retry: 1,
  });
}

export function useSetUserId() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (userId: string) =>
      api.post<{ ok: boolean; user_id: string }>(
        "/api/federation/user-id",
        { user_id: userId },
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["federation", "status"] });
    },
  });
}
