/**
 * useEquityCurve — multi-series Bot vs SPY vs QQQ equity overlay.
 *
 * P.39 — backend `/api/analytics/equity-curve` is now wired (was a
 * synthetic-only stub through P.38). On cold-boot the endpoint
 * returns []; consumers (PnlHeader sparkline, EquityChart benchmark
 * overlay) self-empty-state on `length <= 1`.
 *
 * SPY/QQQ remain zero placeholders until live daily bars wire in;
 * the `bot` series is real cumulative realized P&L from the
 * trades_repo within the requested window.
 */
import { useQuery } from "@tanstack/react-query";
import { api, url } from "../api";

export type EquityWindow = "today" | "1w" | "1m" | "all";

export interface EquityCurvePoint {
  ts: string;
  bot: number;
  spy: number;
  qqq: number;
}

// P.56 — `series="account"` returns the REAL broker account-equity
// curve (bot = account_equity − baseline) from persisted snapshots, so
// the header sparkline + EquityChart show the actual account over time
// instead of a today-only trade reconstruction that goes blank.
export type EquitySeries = "trades" | "account";

export const EQUITY_CURVE_KEY = (w: EquityWindow, s: EquitySeries = "trades") =>
  ["equity-curve", w, s] as const;

export function useEquityCurve(
  window: EquityWindow = "today",
  series: EquitySeries = "trades",
) {
  return useQuery({
    queryKey: EQUITY_CURVE_KEY(window, series),
    queryFn: () =>
      api.get<EquityCurvePoint[]>(
        url("/api/analytics/equity-curve", { window, series }),
      ),
    staleTime: 30_000,
    refetchInterval: 60_000,
    // P.66 — keep polling on tab-blur so the header sparkline + equity chart
    // don't show stale values when the operator returns to the tab (matches
    // useHealthSummary / SystemStatusBadge; the same fix P.41.K made for the
    // baseline state).
    refetchIntervalInBackground: true,
    retry: 0,
  });
}
