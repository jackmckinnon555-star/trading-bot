/**
 * useHealth — REST-owned system/provider status.
 *
 * P.78.A3 — this hook POLLS (30s) instead of the old fetch-once
 * (staleTime: Infinity) + "WS owns updates" pattern. The WS HEALTH topic
 * carries no provider fields and no heartbeat — it only fires on
 * kill_switch / daily_loss_breaker events — so REST owns provider status.
 * Consumers (ConnectionChips, DemoLiveStatus, StatusCard, ROIForecast,
 * DemoReminderBanner) only gain freshness from the interval.
 */
import { useQuery } from "@tanstack/react-query";
import { api } from "../api";
import type { HealthResponse } from "../../types/api";

export const HEALTH_KEY = ["health"] as const;

export function useHealth() {
  return useQuery({
    queryKey: HEALTH_KEY,
    queryFn: () => api.get<HealthResponse>("/api/health"),
    // staleTime just under the interval so a remounting consumer reuses
    // the cached row instead of firing an extra fetch.
    staleTime: 25_000,
    refetchInterval: 30_000,
    // Header chips must stay honest even when the tab is backgrounded.
    refetchIntervalInBackground: true,
    retry: 1,
  });
}
