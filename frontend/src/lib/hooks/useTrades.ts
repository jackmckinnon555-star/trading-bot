/**
 * useTrades — paginated REST list. WS topic TRADES invalidates this key.
 * Real-time updates go through the cache invalidation pattern (Pattern A).
 *
 * P.A.5: pages can pass `{ enabled: false }` to skip the fetch when the
 * backend is known to be unreachable (e.g. SSR, offline mode, tests).
 */
import { useQuery } from "@tanstack/react-query";
import { api, url } from "../api";
import type { Trade } from "../../types/api";

export interface TradesQuery {
  from?: string;
  to?: string;
  status?: Trade["status"];
  symbol?: string;
  limit?: number;
  offset?: number;
  /**
   * P.41.J — when true (default), the response includes both `trades`
   * and `baseline_trades` rows merged + sorted by entry_time. Each
   * baseline row carries `source: "BASELINE"` so the UI can pill it.
   * Set to false to get the legacy primary-only view.
   */
  include_baseline?: boolean;
  /** Only rows tagged `strat:<id>` (filtered in SQL, before `limit`). */
  strategy?: string;
  /** Only rows with this source (e.g. PAPER). */
  source?: string;
}

export interface UseTradesOptions {
  enabled?: boolean;
  /** Suppress retries on 404/network failure for fast graceful-degradation. */
  failFast?: boolean;
  /** Optional polling cadence in ms (e.g. open-positions panel = 3000). */
  refetchIntervalMs?: number;
}

export const TRADES_KEY = (q: TradesQuery) => ["trades", q] as const;

export function useTrades(
  q: TradesQuery = {},
  options: UseTradesOptions = {},
) {
  const { enabled = true, failFast = false, refetchIntervalMs } = options;
  return useQuery({
    queryKey: TRADES_KEY(q),
    queryFn: () => api.get<Trade[]>(url("/api/trades", q)),
    staleTime: refetchIntervalMs
      ? Math.max(0, refetchIntervalMs - 500)
      : Infinity,
    refetchInterval: refetchIntervalMs,
    retry: failFast ? 0 : 1,
    enabled,
  });
}
