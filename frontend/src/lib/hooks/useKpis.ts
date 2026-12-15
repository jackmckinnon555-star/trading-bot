/**
 * useKpis — analytics top-strip KPI bag, hydrated from REST and invalidated
 * on WS topic KPI per Pattern A (plan §7).
 */
import { useQuery } from "@tanstack/react-query";
import { api, url } from "../api";
import type { Kpis } from "../../types/api";

export type KpiWindow = "today" | "week" | "month" | "all";

export const KPI_KEY = (w: KpiWindow) => ["kpis", w] as const;

export function useKpis(window: KpiWindow = "today") {
  return useQuery({
    queryKey: KPI_KEY(window),
    queryFn: () => api.get<Kpis>(url("/api/analytics/kpis", { window })),
    staleTime: Infinity,
    retry: 1,
  });
}
