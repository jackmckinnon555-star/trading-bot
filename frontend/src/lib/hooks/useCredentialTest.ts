/**
 * useCredentialTest — mutation hook that POSTs to
 * /api/settings/credentials/test/{service} so the operator can verify
 * a stored key without leaving the Settings drawer.
 *
 * Per pivot plan §P.34 + §P.57. P.91 — `alpaca` tests the SAVED
 * paper-slot key on the paper venue; `alpaca_live` tests the SAVED
 * LIVE-slot key on the real-money venue. Both return an account
 * `profile` on success and a `VENUE_MISMATCH` status when the key
 * belongs to the other venue.
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "../api";

export type CredentialService =
  | "alpaca"
  | "alpaca_live"
  | "anthropic"
  | "finnhub"
  | "polygon_news"
  | "slack"
  // P.100 — ntfy push (the phone channel). Its test sends a REAL push.
  | "ntfy";

/** P.91 — the operator-facing broker account summary (never the full
 *  account number). Every field is optional: doubles / older backends
 *  may omit them. */
export interface AccountProfile {
  account_last4?: string | null;
  status?: string | null;
  equity?: number | null;
  pattern_day_trader?: boolean;
  daytrade_count?: number | null;
  multiplier?: number | null;
  account_type?: "margin" | "cash" | null;
  shorting_enabled?: boolean | null;
  options_approved_level?: number | null;
  options_trading_level?: number | null;
  trading_blocked?: boolean;
  account_blocked?: boolean;
}

export interface CredentialTestResult {
  ok: boolean;
  status: string;
  detail: string;
  latency_ms: number;
  slot?: "paper" | "live";
  venue?: "paper" | "live";
  profile?: AccountProfile;
}

export function useCredentialTest() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (service: CredentialService) =>
      api.post<CredentialTestResult>(
        `/api/settings/credentials/test/${service}`,
      ),
    onSuccess: () => {
      // P.96 B2 — a successful LIVE-key "Test connection" is what stamps
      // `live_key_verified` (gates 2 + 6). The Go LIVE panel polls, but the
      // header's useMode never refetched — the dropdown kept saying LIVE
      // was blocked until a reload. Invalidate both lock surfaces on every
      // test outcome (a failed re-test can flip a gate red too).
      qc.invalidateQueries({ queryKey: ["mode"] });
      qc.invalidateQueries({ queryKey: ["live-readiness"] });
    },
  });
}
