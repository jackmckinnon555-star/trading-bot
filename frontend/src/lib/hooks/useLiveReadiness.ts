/**
 * useLiveReadiness (P.91 Batch 6) — the read-only readiness report plus the
 * four write actions that satisfy a gate from inside the app.
 *
 * Polling is deliberately slow and foreground-only: the report fans out one
 * PromotionGate evaluation per scored strategy, and the backend already
 * memoizes it for ~10s. Nothing here is a live ticker — it is a checklist.
 *
 * Every mutation invalidates the report so the operator sees the effect of
 * what they just did, not the state before it.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "../api";
import type { LiveReadiness, QuizQuestion } from "../../types/liveReadiness";

export const LIVE_READINESS_KEY = ["live-readiness"] as const;
export const LIVE_QUIZ_KEY = ["live-readiness", "quiz"] as const;

export function useLiveReadiness(opts: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: LIVE_READINESS_KEY,
    queryFn: () => api.get<LiveReadiness>("/api/live-readiness"),
    enabled: opts.enabled ?? true,
    refetchInterval: 15_000,
    // A checklist in a closed drawer does not need to keep polling.
    refetchIntervalInBackground: false,
    staleTime: 5_000,
    // P.105 E — this used to be `retry: 0`. On the FIRST load the panel has
    // no cached payload, so one transient 503 (the readiness report fans out
    // a PromotionGate evaluation per strategy and 503s if any of it throws)
    // left the operator with no gate rows and therefore no Enable button
    // until the next 15-second poll. Two quick retries close that window to
    // about a second; the report is memoized server-side, so retrying is
    // cheap. Later failures keep the last good payload (TanStack holds
    // `data` across a failed refetch) and the panel marks it stale.
    retry: 2,
    retryDelay: (attempt: number) => Math.min(500 * 2 ** attempt, 3_000),
  });
}

function useReadinessMutation<TArgs, TOut>(
  fn: (args: TArgs) => Promise<TOut>,
) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: fn,
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: LIVE_READINESS_KEY });
      // The lock also drives the mode switcher's can_live and the lock panel.
      void qc.invalidateQueries({ queryKey: ["mode"] });
      void qc.invalidateQueries({ queryKey: ["live-lock"] });
      // P.105 F — clearing an engaged kill from here changes the engine
      // state the status card and badge render, not just this panel.
      void qc.invalidateQueries({ queryKey: ["health"] });
    },
  });
}

/** Gate 3 — arm real-money orders for TODAY (expires at the next date). */
export function useArmToday() {
  return useReadinessMutation((_?: void) =>
    api.post<{ ok: boolean; armed_for: string }>(
      "/api/live-readiness/arm-today",
      {},
    ),
  );
}

export function useDisarm() {
  return useReadinessMutation((_?: void) =>
    api.post<{ ok: boolean }>("/api/live-readiness/disarm", {}),
  );
}

/**
 * Gate 1 — the persisted LIVE-trading toggle. Turning it ON requires the
 * exact typed phrase; the backend enforces that, the UI only surfaces it.
 */
export function useSetLiveTradingEnabled() {
  return useReadinessMutation((args: { enabled: boolean; typed?: string }) =>
    api.post<{ ok: boolean }>("/api/live-readiness/live-trading-enabled", {
      enabled: args.enabled,
      typed: args.typed ?? "",
    }),
  );
}

/**
 * P.107 — the GET response carries `note` and `validity_days`, and the
 * backend now ships a per-question `hint`. The old type declared only
 * `questions`, so the format rule ("type it exactly; case and spaces are
 * ignored") and the 30-day validity were fetched on every open and thrown
 * away — while the grader is an exact string match that fails "1" for "1%".
 */
export interface LiveQuizResponse {
  questions: QuizQuestion[];
  note?: string;
  validity_days?: number;
}

export function useLiveQuiz(opts: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: LIVE_QUIZ_KEY,
    queryFn: () => api.get<LiveQuizResponse>("/api/live-readiness/quiz"),
    enabled: opts.enabled ?? false,
    staleTime: Infinity,
    retry: 0,
  });
}

/**
 * Gate 5 — clear an expired/reviewed daily-loss kill flag. Folded in from
 * the retired LiveLockStatus panel (P.91 Batch 6) so the readiness surface
 * is the ONE place a gate is both explained and satisfied. The endpoint is
 * audited server-side; the UI gates it behind a typed-free confirm.
 */
export function useClearKillFlag() {
  return useReadinessMutation((_?: void) =>
    api.post<{ ok?: boolean }>("/api/live-trading/clear-kill-flag", {
      confirm: true,
    }),
  );
}

/**
 * Gate 7 (`engine_kill`) — clear an engaged kill switch by starting the
 * engine. P.105 F: this gate was the only one with no fix action, so if it
 * ever engaged the operator got a red row, an explanation, and nothing to
 * click. Its remedy is the same Start the status card offers; the endpoint
 * is audited server-side and the UI confirm-gates it, because starting after
 * a kill means accepting whatever caused the kill.
 */
export function useStartEngine() {
  return useReadinessMutation((_?: void) =>
    api.post<{ ok?: boolean; killed?: boolean }>("/api/control/start", {}),
  );
}

export function useSubmitQuiz() {
  return useReadinessMutation((answers: Record<string, string>) =>
    api.post<{
      ok: boolean;
      passed: boolean;
      correct: number;
      total: number;
      /**
       * P.107 — `explain` was missing from this type, so the modal could
       * not render it even though `live_quiz.grade` attaches it to every
       * WRONG answer as the learning material. A hard real-money gate with
       * an exact-match grader and no feedback is a wall.
       */
      results: Array<{ id: string; correct: boolean; explain?: string }>;
    }>("/api/live-readiness/quiz", { answers }),
  );
}
