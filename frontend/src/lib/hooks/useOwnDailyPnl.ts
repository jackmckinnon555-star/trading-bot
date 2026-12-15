/**
 * useOwnDailyPnl (P.98 H) — THIS system's P&L per US trading day.
 *
 * Backs the header's daily bars. The backend buckets this install's own
 * closed trades (source == current mode) by the America/New_York date of
 * their exit; each row carries its 09:30 ET session-open instant so the UI
 * renders the date in the PC's local zone (P.87). The payload has no total
 * on purpose — the header's total is a different figure.
 */
import { useQuery } from "@tanstack/react-query";
import { api, url } from "../api";

export interface OwnDailyDay {
  /** YYYY-MM-DD — the America/New_York trading day. */
  date: string;
  /** 09:30 ET on that day, ISO UTC — render the date from this instant. */
  session_open_utc: string;
  is_weekday: boolean;
  is_today: boolean;
  /** Sum of priced closes that day; null when nothing priced closed. */
  realized: number | null;
  /** The part of `realized` booked from estimated marks. */
  estimated: number;
  n_priced: number;
  /** Closes with no P&L recorded — never summed. */
  n_unpriced: number;
  n_estimated: number;
  /** P.99 — the day ended before the P/L baseline anchor, so none of it is
   *  in the total. Absent on an older backend. */
  before_anchor?: boolean;
  /** P.99 — the P/L baseline anchor falls inside this day. */
  contains_anchor?: boolean;
  /** P.99 — on the anchor day, the priced closes after the anchor; null
   *  when none closed after it (or on any other day). */
  realized_since_anchor?: number | null;
}

export interface OwnDailyPnl {
  available: boolean;
  reason?: string;
  mode: string | null;
  session_date_et: string;
  sessions: number;
  window_start_utc?: string;
  days: OwnDailyDay[];
  /** P.99 — the anchor the header total counts from (ISO UTC), or null. */
  anchor_utc?: string | null;
  anchor_source?: string | null;
}

export const OWN_DAILY_PNL_KEY = (sessions: number) =>
  ["own-daily-pnl", sessions] as const;

export function useOwnDailyPnl(sessions = 20) {
  return useQuery({
    queryKey: OWN_DAILY_PNL_KEY(sessions),
    queryFn: () =>
      api.get<OwnDailyPnl>(url("/api/analytics/own-daily-pnl", { sessions })),
    staleTime: 30_000,
    refetchInterval: 60_000,
    // The header is watched while the tab is in the background too.
    refetchIntervalInBackground: true,
    retry: 1,
  });
}
