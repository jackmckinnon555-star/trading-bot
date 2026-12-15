/**
 * P.51 — useThoughts: polls the in-memory bot thought trace for the
 * BOT THINKING strip. 2s cadence (matches the ~5s strategy tick well
 * enough to feel live; same poll-not-WS posture as DecisionFeed).
 *
 * P.54 — INCREMENTAL polling: after the first full fetch, subsequent
 * polls pass `since_seq=<last max_seq>` so only NEW thoughts transfer
 * (the steady-state response shrinks from ~250 rows to the handful
 * recorded in the last 2s). New rows are merged client-side onto the
 * accumulated stream, capped at `limit`. If the backend's max_seq goes
 * BACKWARDS (app restart reset the trace), the accumulator resets and
 * the next fetch is full again.
 */
import { useRef } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api";
import type { Thought, ThoughtsResponse } from "../../types/thoughts";

export function useThoughts(opts: { limit?: number } = {}) {
  const limit = opts.limit ?? 250;
  // Per-component accumulator (BotThinking is the sole consumer).
  const acc = useRef<{ stream: Thought[]; maxSeq: number }>({
    stream: [],
    maxSeq: 0,
  });

  return useQuery({
    queryKey: ["thoughts", limit] as const,
    queryFn: async (): Promise<ThoughtsResponse> => {
      const prev = acc.current;
      const incremental = prev.maxSeq > 0;
      const url = incremental
        ? `/api/thoughts?limit=${limit}&since_seq=${prev.maxSeq}`
        : `/api/thoughts?limit=${limit}`;
      let resp = await api.get<ThoughtsResponse>(url);

      if (incremental && resp.max_seq < prev.maxSeq) {
        // Backend restarted (trace reset) — refetch the full window.
        resp = await api.get<ThoughtsResponse>(
          `/api/thoughts?limit=${limit}`,
        );
        acc.current = { stream: resp.stream, maxSeq: resp.max_seq };
        return resp;
      }

      const merged = incremental
        ? [...resp.stream, ...prev.stream].slice(0, limit)
        : resp.stream;
      acc.current = { stream: merged, maxSeq: resp.max_seq };
      return { ...resp, stream: merged };
    },
    staleTime: 1_500,
    refetchInterval: 2_000,
    refetchIntervalInBackground: false,
    retry: 1,
  });
}
