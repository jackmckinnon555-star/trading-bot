/**
 * useSymbolBars — pulls recent bars for a symbol from
 * /api/symbols/{symbol}/recent-bars. Polls every 5s while the chart is
 * mounted so live trades visibly update.
 */
import { useQuery } from "@tanstack/react-query";
import { api } from "../api";

export interface SymbolBar {
  ts: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

export interface SymbolBarsResponse {
  status: "ok" | "no_data" | "no_market_data" | "no_rings" | "bad_timeframe";
  symbol: string;
  timeframe?: string;
  bars: SymbolBar[];
}

export interface ActiveSymbol {
  symbol: string;
  trades: number;
  open: number;
}

export interface ActiveSymbolsResponse {
  status: "ok" | "no_db" | "error";
  symbols: ActiveSymbol[];
}

export const SYMBOL_BARS_KEY = (symbol: string, lookback: number) =>
  ["symbol-bars", symbol, lookback] as const;

export const ACTIVE_SYMBOLS_KEY = ["active-symbols"] as const;

export function useSymbolBars(
  symbol: string | null | undefined,
  opts: { lookbackMinutes?: number; refetchIntervalMs?: number; enabled?: boolean } = {},
) {
  const lookback = opts.lookbackMinutes ?? 120;
  const sym = (symbol ?? "").toUpperCase();
  return useQuery({
    queryKey: SYMBOL_BARS_KEY(sym, lookback),
    queryFn: () =>
      api.get<SymbolBarsResponse>(
        `/api/symbols/${encodeURIComponent(sym)}/recent-bars?lookback_minutes=${lookback}`,
      ),
    enabled: !!sym && (opts.enabled ?? true),
    staleTime: opts.refetchIntervalMs
      ? Math.max(0, opts.refetchIntervalMs - 500)
      : 4_000,
    refetchInterval: opts.refetchIntervalMs ?? 5_000,
    retry: 0,
  });
}

export function useActiveSymbols(opts: { refetchIntervalMs?: number } = {}) {
  return useQuery({
    queryKey: ACTIVE_SYMBOLS_KEY,
    queryFn: () => api.get<ActiveSymbolsResponse>("/api/symbols/active"),
    staleTime: 4_000,
    refetchInterval: opts.refetchIntervalMs ?? 5_000,
    retry: 0,
  });
}
