/**
 * P.41.H — BASELINE subsystem hooks.
 *
 * Routes:
 *   GET  /api/baseline/state               — runner state + per-book equity
 *   GET  /api/baseline/reports             — list recent weekly reports
 *   GET  /api/baseline/reports/{iso_week}  — single report detail
 *   GET  /api/baseline/recent-trades       — recent baseline trades
 *   POST /api/baseline/reset               — close + reopen all books
 *
 * All hooks gracefully degrade when subsystem is disabled
 * (`enabled=false` in response payload).
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api";
import type {
  BaselineEnableResponse,
  BaselineGenerateResponse,
  BaselinePeriodKind,
  BaselineRecentTradesResponse,
  BaselineReportDetailResponse,
  BaselineReportsListResponse,
  BaselineResetResponse,
  BaselineSettings,
  BaselineStateResponse,
} from "../../types/baseline";


export function useBaselineState(opts: { failFast?: boolean } = {}) {
  // P.41.J — poll every 5s (matches the 5s baseline tick cadence) so
  // the tick_count counter advances visibly. The endpoint is cheap
  // (single SQL select). Previously polled at 30s with 15s staleTime
  // which made the dashboard look frozen.
  //
  // P.41.K — `refetchIntervalInBackground: true`. React Query's
  // default pauses interval-based refetches when the tab loses focus
  // (visibility change → paused). Operators reported the dashboard
  // "freezing at 2-10s": the tick counter is fine, but the moment
  // the operator switches tabs (or alt-tabs to inspect another
  // window), the 5s poll stops. They return seconds-to-minutes
  // later staring at cached state, conclude it's broken. Backgrounded
  // polling is cheap (~0.2 req/s for one client) and worth the trade.
  return useQuery({
    queryKey: ["baseline", "state"] as const,
    queryFn: () => api.get<BaselineStateResponse>("/api/baseline/state"),
    staleTime: 0,
    refetchInterval: 5_000,
    refetchIntervalInBackground: true,
    retry: opts.failFast ? 0 : 1,
  });
}


export function useBaselineReports(
  limit: number = 20,
  periodKind?: BaselinePeriodKind,
) {
  const params = new URLSearchParams();
  params.set("limit", String(limit));
  if (periodKind) params.set("period_kind", periodKind);
  return useQuery({
    queryKey: ["baseline", "reports", limit, periodKind ?? "ALL"] as const,
    queryFn: () =>
      api.get<BaselineReportsListResponse>(
        `/api/baseline/reports?${params.toString()}`,
      ),
    staleTime: 60_000,
    refetchInterval: 5 * 60_000,
    refetchIntervalInBackground: false,
    retry: 1,
  });
}


/**
 * P.41.I — fetch report by `(period_kind, period_label)`. When
 * `periodKind` is omitted, falls back to the legacy
 * `/reports/{iso_week}` route for back-compat.
 */
export function useBaselineReport(
  periodLabel: string | null | undefined,
  periodKind?: BaselinePeriodKind,
) {
  return useQuery({
    queryKey: [
      "baseline",
      "report",
      periodKind ?? "WEEKLY",
      periodLabel,
    ] as const,
    queryFn: () => {
      const label = encodeURIComponent(periodLabel ?? "");
      const url = periodKind
        ? `/api/baseline/reports/${periodKind}/${label}`
        : `/api/baseline/reports/${label}`;
      return api.get<BaselineReportDetailResponse>(url);
    },
    enabled: Boolean(periodLabel),
    staleTime: Infinity,
    retry: 0,
  });
}


export function useBaselineRecentTrades(opts: {
  strategy?: string;
  limit?: number;
} = {}) {
  const params = new URLSearchParams();
  if (opts.strategy) params.set("strategy", opts.strategy);
  if (opts.limit) params.set("limit", String(opts.limit));
  const qs = params.toString();
  const url = qs
    ? `/api/baseline/recent-trades?${qs}`
    : "/api/baseline/recent-trades";
  return useQuery({
    queryKey: ["baseline", "recent-trades", qs] as const,
    queryFn: () => api.get<BaselineRecentTradesResponse>(url),
    staleTime: 30_000,
    refetchInterval: 60_000,
    refetchIntervalInBackground: false,
    retry: 1,
  });
}


export function useResetBaseline() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () =>
      api.post<BaselineResetResponse>("/api/baseline/reset", undefined),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["baseline"] });
    },
  });
}


/**
 * P.41.I — operator-initiated report generation. Accepts an optional
 * `period_kind` (default WEEKLY for back-compat).
 */
export function useGenerateBaselineReport() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (periodKind: BaselinePeriodKind = "WEEKLY") =>
      api.post<BaselineGenerateResponse>(
        `/api/baseline/reports/generate?period_kind=${periodKind}`,
        undefined,
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["baseline", "reports"] });
      qc.invalidateQueries({ queryKey: ["baseline", "report"] });
    },
  });
}


export function useBaselineSettings() {
  return useQuery({
    queryKey: ["baseline", "settings"] as const,
    queryFn: () => api.get<BaselineSettings>("/api/settings/baseline"),
    staleTime: 30_000,
    retry: 1,
  });
}


export function useSaveBaselineSettings() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (patch: Partial<BaselineSettings>) =>
      api.post<BaselineSettings>("/api/settings/baseline", patch),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["baseline", "settings"] });
      qc.invalidateQueries({ queryKey: ["baseline", "state"] });
    },
  });
}


export function useEnableBaseline() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () =>
      api.post<BaselineEnableResponse>("/api/baseline/enable", undefined),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["baseline"] });
    },
  });
}


export function useDisableBaseline() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () =>
      api.post<BaselineEnableResponse>("/api/baseline/disable", undefined),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["baseline"] });
    },
  });
}
