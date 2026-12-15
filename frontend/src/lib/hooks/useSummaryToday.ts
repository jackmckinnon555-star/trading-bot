/**
 * useSummaryToday (P.63.B) — the live "what did the bot do today?" digest
 * built on demand from today's CLOSED trades (`/api/summary/today`).
 */
import { useQuery } from "@tanstack/react-query";
import { api } from "../api";

export interface TodaySummary {
  date: string;
  trades: number;
  wins: number;
  losses: number;
  win_rate: number;
  total_pnl: number;
  profit_factor: number;
  symbols: number;
  best: { symbol: string; pnl: number } | null;
  worst: { symbol: string; pnl: number } | null;
  narrative: string;
  /** P.99 — the mode whose own book this counts (null when unknown). */
  mode?: string | null;
  /** P.99 — "own_book": only trades this app placed in that mode. */
  scope?: string;
}

export function useSummaryToday() {
  return useQuery<TodaySummary>({
    queryKey: ["summary", "today"],
    queryFn: () => api.get<TodaySummary>("/api/summary/today"),
    refetchInterval: 15_000,
    refetchIntervalInBackground: true,
    staleTime: 5_000,
    retry: 1,
  });
}
