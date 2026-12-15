/**
 * useAccount (P.56) — live broker-account P&L for the dashboard
 * headline. `total_pnl` = equity − baseline (the headline number);
 * `today_pnl` = equity − last_equity (the secondary stat). Read
 * straight from the broker (both AlpacaClient + DemoBroker), so it's
 * real and never blank — unlike the old today-only trade
 * reconstruction that showed 0 with no graph.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api";

export interface AccountPnl {
  available: boolean;
  equity: number;
  baseline: number;
  total_pnl: number;
  today_pnl: number;
  open_positions: number;
  // P.65 — the bot's own trading result today (realized closed-trade P&L +
  // open-position unrealized), shown as a second header line beneath the
  // account-equity "today".
  realized_today?: number;
  unrealized_open?: number;
  bot_today?: number;
  // P.71 — the BASELINE validation-book (VIRTUAL) realized P&L, surfaced as a
  // separate header line so the operator's visible shadow-book trades aren't
  // invisible to the P/L. Kept distinct from the real-account numbers above.
  // `combined_today` = real bot result + virtual validation book (labeled).
  baseline_realized_today?: number;
  baseline_realized_total?: number;
  combined_today?: number;
  // P.90 C12 — ISO timestamp of the P.73 real-price cutover. The validation
  // book's lifetime figure only counts rows after this date, so the header
  // labels it "since <date>" instead of implying an all-time record.
  baseline_since?: string | null;
  // P.74 — resilience. When the live broker read fails (a transient DNS/network
  // blip), `stale` is true and `equity_as_of` carries the timestamp of the
  // last-known account equity; the header shows a "last known · reconnecting"
  // marker instead of blanking the whole P/L to $0.
  stale?: boolean;
  equity_as_of?: string | null;
  equity_source?: "live" | "last_known" | "none";
  // P.96 D — own-book scoping. `bot_today`/`unrealized_open` now count ONLY
  // positions with an OPEN row in THIS install's book (pro-rated on shared
  // symbols, session-delta for "today"). `own_open_positions` is that book's
  // open count vs the account-wide `open_positions`; `shared_key` marks the
  // built-in shared paper key (other installs' trades move the equity).
  own_open_positions?: number;
  shared_key?: boolean;
  // P.98 H — THIS system's own P&L (the header's default view). Own book =
  // rows whose source is this install's mode. `own_total_pnl` = own closes
  // since the account's P/L baseline was set (`own_total_since`) + the own
  // book's open P&L now; `own_total_partial` = the open P&L couldn't be read,
  // so the figure is closed trades only. Null = not computable.
  own_total_pnl?: number | null;
  own_realized_since?: number | null;
  own_estimated_since?: number;
  own_unrealized_lifetime?: number | null;
  own_total_since?: string | null;
  own_total_anchor_source?:
    | "operator_reset"
    | "baseline_set"
    | "baseline_recorded"
    | "all_time"
    | null;
  own_total_partial?: boolean;
  own_closed_trades_since?: number;
  own_unpriced_closed_since?: number;
  own_estimated_closed_since?: number;
  own_entered_before_since?: number;
  session_date_et?: string | null;
  today_unrealized_basis?: string | null;
  ts: string;
}

export const ACCOUNT_KEY = ["account-pnl"] as const;

export function useAccount() {
  return useQuery({
    queryKey: ACCOUNT_KEY,
    queryFn: () => api.get<AccountPnl>("/api/analytics/account"),
    staleTime: 4_000,
    refetchInterval: 5_000,
    // P.71 — keep the header P/L live even when the tab is backgrounded (the
    // operator watches it); matches useHealthSummary / the P.66.B fix.
    refetchIntervalInBackground: true,
    retry: 1,
  });
}

export interface ResetBaselineResult {
  ok: boolean;
  new_baseline: number;
  total_pnl: number;
  ts: string;
}

/** P.65 — rebase total P&L to the current equity ("start from here"). */
export function useResetBaseline() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () =>
      api.post<ResetBaselineResult>("/api/analytics/account/reset-baseline", {}),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ACCOUNT_KEY });
      // The equity-curve re-anchors to the new baseline.
      qc.invalidateQueries({ queryKey: ["equity-curve"] });
    },
  });
}
