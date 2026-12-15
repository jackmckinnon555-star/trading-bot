/**
 * useP101 — hooks for the P.101 read-only analysis surfaces: per-symbol
 * technical context (E), portfolio stress (F), the journal review (G) and the
 * pre-session checklist (H). None of these endpoints changes what the engine
 * does; the only writes are the optional AI narrative and the "reviewed"
 * stamp on the session brief.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "../api";
import type {
  JournalNarrative,
  JournalReview,
  PortfolioStress,
  SessionBrief,
  SessionBriefAck,
  TechnicalContext,
} from "../../types/p101";

const SESSION_BRIEF_KEY = ["p101", "session-brief"] as const;

export function useTechnicalContext(symbol: string | null) {
  return useQuery<TechnicalContext>({
    queryKey: ["p101", "technical", symbol],
    queryFn: () =>
      api.get<TechnicalContext>(
        `/api/symbols/${encodeURIComponent(symbol ?? "")}/technical-context`,
      ),
    enabled: Boolean(symbol),
    staleTime: 60_000,
    retry: 0,
  });
}

export function usePortfolioStress(shock = -0.2) {
  return useQuery<PortfolioStress>({
    queryKey: ["p101", "stress", shock],
    queryFn: () =>
      api.get<PortfolioStress>(`/api/risk/portfolio-stress?shock=${shock}`),
    refetchInterval: 60_000,
    refetchIntervalInBackground: false,
    retry: 0,
  });
}

export function useJournalReview(n = 20) {
  return useQuery<JournalReview>({
    queryKey: ["p101", "journal", n],
    queryFn: () =>
      api.get<JournalReview>(`/api/analytics/journal-review?n=${n}`),
    staleTime: 60_000,
    retry: 0,
  });
}

export function useJournalNarrative() {
  return useMutation<JournalNarrative, Error, number>({
    mutationFn: (n: number) =>
      api.post<JournalNarrative>(
        `/api/analytics/journal-review/narrative?n=${n}`,
      ),
  });
}

export function useSessionBrief() {
  return useQuery<SessionBrief>({
    queryKey: SESSION_BRIEF_KEY,
    queryFn: () => api.get<SessionBrief>("/api/ops/session-brief"),
    refetchInterval: 300_000,
    refetchIntervalInBackground: true,
    retry: 1,
  });
}

export function useRefreshSessionBrief() {
  const qc = useQueryClient();
  return useMutation<SessionBrief, Error, void>({
    mutationFn: () =>
      api.get<SessionBrief>("/api/ops/session-brief?refresh=true"),
    onSuccess: (data) => {
      qc.setQueryData(SESSION_BRIEF_KEY, data);
    },
  });
}

export function useAcknowledgeSessionBrief() {
  const qc = useQueryClient();
  return useMutation<SessionBriefAck, Error, string>({
    mutationFn: (session_date: string) =>
      api.post<SessionBriefAck>("/api/ops/session-brief/acknowledge", {
        session_date,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: SESSION_BRIEF_KEY });
    },
  });
}
