/**
 * useRiskFlags (P.98 C) — read + set the operator-settable risk postures.
 *
 * Today that is one flag: `honor_registered_holds_multi_day`. It is a real
 * write-path (`POST /api/settings/risk-flags`), applied to BOTH engines
 * live — the primary orchestrator and the validation-book runner move
 * together, so the two books can never diverge on hold caps — and
 * persisted, so a restart reproduces the running state.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api";

export const RISK_FLAGS_KEY = ["settings", "risk-flags"] as const;

export interface RiskFlagsOut {
  honor_registered_holds_multi_day: boolean;
  hold_cap_multi_day_days: number;
  hold_cap_default_days: number;
  /** True when the value came from the operator's persisted choice
   *  rather than the shipped default — so the UI never implies a
   *  decision that was never made. */
  operator_set: boolean;
}

export function useRiskFlags() {
  return useQuery<RiskFlagsOut>({
    queryKey: RISK_FLAGS_KEY,
    queryFn: () => api.get<RiskFlagsOut>("/api/settings/risk-flags"),
    staleTime: 15_000,
    retry: 1,
  });
}

export function useSetRiskFlags() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: { honor_registered_holds_multi_day?: boolean }) =>
      // POST, not PUT: the CORS allow_methods list is why the email
      // recipients surface is a POST too (P.91 Batch 5).
      api.post<RiskFlagsOut>("/api/settings/risk-flags", body),
    onSuccess: (data) => {
      qc.setQueryData(RISK_FLAGS_KEY, data);
      // The applied cap is echoed on /api/health/summary and stamped on
      // strategy rows + open positions — refresh what the operator can see.
      qc.invalidateQueries({ queryKey: ["health"] });
      qc.invalidateQueries({ queryKey: ["strategies"] });
      qc.invalidateQueries({ queryKey: ["trades"] });
    },
  });
}
