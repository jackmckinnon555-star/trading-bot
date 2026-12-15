/**
 * P.40 — Hooks for the in-app support agent.
 *
 * Mirrors the existing learning/freeze-windows hook patterns:
 * `useQuery` for read endpoints, `useMutation` for the three
 * "ask Claude something" actions. Each mutation invalidates the
 * relevant query keys on success.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "../api";
import type {
  AgentInboxResponse,
  SessionDetailResponse,
  SessionListResponse,
  SessionStartRequest,
  SessionStartResponse,
  SupportApplyStatus,
  SupportDiagnoseResponse,
  SupportFeatureResponse,
  SupportHealthResponse,
  SupportHistoryResponse,
  SupportPatchResponse,
} from "../../types/api";

export const SUPPORT_HISTORY_KEY = ["support", "history"] as const;
export const SUPPORT_HEALTH_KEY = ["support", "health"] as const;
export const SUPPORT_STATUS_LIST_KEY = ["support", "status", "all"] as const;

export const supportProposalStatusKey = (id: number) =>
  ["support", "status", id] as const;

export function useSupportHealth() {
  return useQuery<SupportHealthResponse>({
    queryKey: SUPPORT_HEALTH_KEY,
    queryFn: () => api.get<SupportHealthResponse>("/api/support/health"),
    staleTime: 30_000,
    refetchInterval: 60_000,
    refetchIntervalInBackground: false,
    retry: 0,
  });
}

export function useSupportHistory(limit = 16) {
  return useQuery<SupportHistoryResponse>({
    queryKey: [...SUPPORT_HISTORY_KEY, limit],
    queryFn: () =>
      api.get<SupportHistoryResponse>(`/api/support/history?limit=${limit}`),
    staleTime: 15_000,
    refetchInterval: 30_000,
    refetchIntervalInBackground: false,
    retry: 0,
  });
}

export function useSupportProposalStatus(reviewId: number | null) {
  return useQuery<{ status: "ok"; item: SupportApplyStatus }>({
    queryKey: reviewId !== null
      ? supportProposalStatusKey(reviewId)
      : ["support", "status", "none"],
    queryFn: () =>
      api.get<{ status: "ok"; item: SupportApplyStatus }>(
        `/api/support/proposals/${reviewId}/status`,
      ),
    enabled: reviewId !== null,
    refetchInterval: 3_000,
    staleTime: 1_000,
    retry: 0,
  });
}

export function useDiagnose() {
  const qc = useQueryClient();
  return useMutation<
    SupportDiagnoseResponse,
    Error,
    { question: string; file_hints?: string[] }
  >({
    mutationFn: (body) =>
      api.post<SupportDiagnoseResponse>("/api/support/diagnose", body),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: SUPPORT_HISTORY_KEY });
      qc.invalidateQueries({ queryKey: SUPPORT_HEALTH_KEY });
    },
  });
}

export function useProposePatch() {
  const qc = useQueryClient();
  return useMutation<
    SupportPatchResponse,
    Error,
    { bug_report: string; file_hints?: string[] }
  >({
    mutationFn: (body) =>
      api.post<SupportPatchResponse>("/api/support/propose-patch", body),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: SUPPORT_HISTORY_KEY });
      qc.invalidateQueries({ queryKey: ["pending-review"] });
      qc.invalidateQueries({ queryKey: SUPPORT_HEALTH_KEY });
    },
  });
}

export function useProposeFeature() {
  const qc = useQueryClient();
  return useMutation<
    SupportFeatureResponse,
    Error,
    { feature_request: string }
  >({
    mutationFn: (body) =>
      api.post<SupportFeatureResponse>("/api/support/propose-feature", body),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: SUPPORT_HISTORY_KEY });
      qc.invalidateQueries({ queryKey: ["pending-review"] });
      qc.invalidateQueries({ queryKey: SUPPORT_HEALTH_KEY });
    },
  });
}

// ───────────── P.41.A.2/A.3 — tool-use session hooks ─────────────

export const SUPPORT_SESSION_LIST_KEY = ["support", "sessions", "list"] as const;
export const SUPPORT_INBOX_KEY = ["support", "inbox"] as const;

export const supportSessionDetailKey = (id: number) =>
  ["support", "sessions", id] as const;

/**
 * POST /api/support/sessions — start a new tool-use loop session.
 * Returns immediately with `{session_id, status: 'started'}`.
 */
export function useStartSession() {
  const qc = useQueryClient();
  return useMutation<SessionStartResponse, Error, SessionStartRequest>({
    mutationFn: (body) =>
      api.post<SessionStartResponse>("/api/support/sessions", body),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: SUPPORT_SESSION_LIST_KEY });
      qc.invalidateQueries({ queryKey: SUPPORT_HEALTH_KEY });
      qc.invalidateQueries({ queryKey: SUPPORT_INBOX_KEY });
    },
  });
}

/**
 * Poll one session by id. Refetches every 2 seconds while the
 * session is active; stops once status flips to a terminal value.
 */
export function useSession(sessionId: number | null) {
  return useQuery<SessionDetailResponse>({
    queryKey:
      sessionId !== null
        ? supportSessionDetailKey(sessionId)
        : ["support", "sessions", "none"],
    queryFn: () =>
      api.get<SessionDetailResponse>(`/api/support/sessions/${sessionId}`),
    enabled: sessionId !== null,
    refetchInterval: (query) => {
      const status = query.state.data?.session?.status;
      // Keep polling while active; stop once finished
      return status === "active" ? 2_000 : false;
    },
    staleTime: 1_000,
    retry: 0,
  });
}

export function useSessionList(limit = 10) {
  return useQuery<SessionListResponse>({
    queryKey: [...SUPPORT_SESSION_LIST_KEY, limit],
    queryFn: () =>
      api.get<SessionListResponse>(`/api/support/sessions?limit=${limit}`),
    staleTime: 15_000,
    refetchInterval: 30_000,
    refetchIntervalInBackground: false,
    retry: 0,
  });
}

export function useAgentInbox(limit = 10) {
  return useQuery<AgentInboxResponse>({
    queryKey: [...SUPPORT_INBOX_KEY, limit],
    queryFn: () =>
      api.get<AgentInboxResponse>(
        `/api/support/inbox?limit=${limit}&only_unconsumed=true`,
      ),
    staleTime: 5_000,
    refetchInterval: 15_000,
    refetchIntervalInBackground: false,
    retry: 0,
  });
}

export function useDismissInboxRow() {
  const qc = useQueryClient();
  return useMutation<
    { ok: boolean; id: number; outcome: string },
    Error,
    { inbox_id: number; outcome?: string; by_session_id?: number | null }
  >({
    mutationFn: ({ inbox_id, outcome = "dismissed", by_session_id = null }) =>
      api.post<{ ok: boolean; id: number; outcome: string }>(
        `/api/support/inbox/${inbox_id}/consume`,
        { outcome, by_session_id },
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: SUPPORT_INBOX_KEY });
    },
  });
}

export function useRevertLastPatch() {
  const qc = useQueryClient();
  return useMutation<
    { ok: boolean; review_id?: number; reverted: string[]; failed: { path: string; reason: string }[] },
    Error,
    void
  >({
    mutationFn: () =>
      api.post<{
        ok: boolean;
        review_id?: number;
        reverted: string[];
        failed: { path: string; reason: string }[];
      }>("/api/support/revert-last", {}),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: SUPPORT_HISTORY_KEY });
      qc.invalidateQueries({ queryKey: SUPPORT_STATUS_LIST_KEY });
    },
  });
}
