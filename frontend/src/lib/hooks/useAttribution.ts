/**
 * P.25 — useAttribution + useWhy.
 *
 * Wraps `/api/analytics/attribution?window=…` (portfolio decomposition)
 * and `/api/analytics/why?trade_id=…` (per-trade audit context). Both
 * are read-only, ~30s stale. The TRADES WS topic invalidates
 * ["analytics","attribution"] in `Dashboard.tsx`, so this hook stays
 * in lock-step with new fills without polling on a tight loop.
 */
import { useQuery } from "@tanstack/react-query";
import { api } from "../api";
import type {
  AttributionResponse,
  AttributionWindow,
  WhyPnlResponse,
  WhyResponse,
} from "../../types/api";

export function useAttribution(
  window: AttributionWindow,
  opts: { enabled?: boolean } = {},
) {
  return useQuery<AttributionResponse>({
    queryKey: ["analytics", "attribution", window],
    queryFn: () =>
      api.get<AttributionResponse>(
        `/api/analytics/attribution?window=${encodeURIComponent(window)}`,
      ),
    enabled: opts.enabled ?? true,
    staleTime: 30_000,
    refetchInterval: 60_000,
    refetchIntervalInBackground: false, // P.41.E F12 — battery + quota
    refetchOnWindowFocus: false,
    retry: 0,
  });
}

export function useWhy(tradeId: number | null, enabled: boolean) {
  return useQuery<WhyResponse>({
    queryKey: ["analytics", "why", tradeId],
    queryFn: () =>
      api.get<WhyResponse>(
        `/api/analytics/why?trade_id=${encodeURIComponent(String(tradeId))}`,
      ),
    enabled: enabled && tradeId != null,
    staleTime: 60_000,
    refetchOnWindowFocus: false,
    retry: 0,
  });
}

// P.58.D — plain-English "why this trade made / lost money".
export function useWhyPnl(tradeId: number | null, enabled: boolean) {
  return useQuery<WhyPnlResponse>({
    queryKey: ["analytics", "why-pnl", tradeId],
    queryFn: () =>
      api.get<WhyPnlResponse>(
        `/api/analytics/why-pnl?trade_id=${encodeURIComponent(String(tradeId))}`,
      ),
    enabled: enabled && tradeId != null,
    staleTime: 60_000,
    refetchOnWindowFocus: false,
    retry: 0,
  });
}
