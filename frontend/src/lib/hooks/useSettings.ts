/**
 * useSettings / useOnboarding — surface the OS-keychain credential state
 * and onboarding flag to React.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api";
import type {
  CredentialName,
  CredentialsListOut,
  EmailRecipientsOut,
  OnboardingStatus,
  SoftRestartResult,
} from "../../types/settings";

export const CREDENTIALS_KEY = ["settings", "credentials"] as const;
export const ONBOARDING_KEY = ["onboarding", "status"] as const;

export function useCredentials(opts: { failFast?: boolean } = {}) {
  return useQuery({
    queryKey: CREDENTIALS_KEY,
    queryFn: () => api.get<CredentialsListOut>("/api/settings/credentials"),
    staleTime: 30_000,
    retry: opts.failFast ? 0 : 1,
  });
}

export function useOnboarding(opts: { failFast?: boolean } = {}) {
  return useQuery({
    queryKey: ONBOARDING_KEY,
    queryFn: () => api.get<OnboardingStatus>("/api/onboarding/status"),
    staleTime: 30_000,
    retry: opts.failFast ? 0 : 1,
  });
}

export function useStoreCredentials() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (
      items: Array<{ name: CredentialName; value: string }>,
    ) =>
      api.post<{
        ok: boolean;
        stored: string[];
        // P.54 — saving an Anthropic key auto-rebuilds the engine so
        // LLM_EVENT registers; the drawer surfaces these fields.
        rebuilt?: boolean;
        anthropic_swapped?: boolean;
        restart_recommended?: boolean;
        // P.107 — the three things a save can do that a green tick hid:
        // tear the engine down and fail to bring it back, leave the engine
        // on the PREVIOUS live account, and revoke the LIVE alert-channel
        // verification.
        engine_rebuild_failed?: boolean;
        engine_rebuild_error?: string | null;
        live_key_changed_while_live?: boolean;
        alert_channel_unverified?: boolean;
        /** Machine-readable next step, so the UI renders a control rather
         *  than the operator reading an endpoint name. */
        action?: "restart_engine" | null;
        note?: string;
      }>(
        "/api/settings/credentials",
        { items },
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: CREDENTIALS_KEY });
      qc.invalidateQueries({ queryKey: ONBOARDING_KEY });
      qc.invalidateQueries({ queryKey: ["health"] });
      qc.invalidateQueries({ queryKey: ["strategies"] });
      // P.96 B2 — saving a credential can change the LIVE gates (key gate,
      // account gate), but useMode never refetches on focus and had no
      // invalidation here — so the header dropdown kept showing LIVE
      // blocked with stale reasons until a reload while the Go LIVE panel
      // (15s poll) already showed the gate green. Two surfaces, one lock.
      qc.invalidateQueries({ queryKey: ["mode"] });
      qc.invalidateQueries({ queryKey: ["live-readiness"] });
    },
  });
}

export function useDeleteCredential() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (name: CredentialName) =>
      api.delete<{ ok: boolean }>(`/api/settings/credentials/${name}`),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: CREDENTIALS_KEY });
      // P.96 review — the B2 drift class recurs on the DELETE path:
      // clearing the LIVE key server-side wipes `live_key_verified` and
      // invalidates the live lock, so without these the header dropdown
      // kept a stale unlocked LIVE row (backend still 409s fresh — no
      // gate weakened — but the operator got confirm-then-refusal
      // instead of the locked row + Go LIVE routing).
      qc.invalidateQueries({ queryKey: ["mode"] });
      qc.invalidateQueries({ queryKey: ["live-readiness"] });
    },
  });
}

export function useSoftRestart() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.post<SoftRestartResult>("/api/control/restart"),
    onSuccess: () => {
      qc.invalidateQueries(); // wide refresh — engine state just changed
    },
  });
}

export function useCompleteOnboarding() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.post<{ ok: boolean }>("/api/onboarding/complete"),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ONBOARDING_KEY });
    },
  });
}

/**
 * P.91 Batch 5 — report-email recipients.
 *
 * `settings.email_reports_to` shipped with two hardcoded addresses and no
 * writer, so an operator connecting their own account had no way to send
 * their own reports anywhere else. These read/write the persisted list.
 *
 * POST (not PUT) — the backend CORS `allow_methods` excludes PUT, so a PUT
 * would die in the browser preflight.
 */
export const EMAIL_RECIPIENTS_KEY = ["settings", "email-recipients"] as const;

export function useEmailRecipients(opts: { failFast?: boolean } = {}) {
  return useQuery({
    queryKey: EMAIL_RECIPIENTS_KEY,
    queryFn: () =>
      api.get<EmailRecipientsOut>("/api/settings/email-recipients"),
    staleTime: 30_000,
    retry: opts.failFast ? 0 : 1,
  });
}

export function useSaveEmailRecipients() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (recipients: string) =>
      api.post<EmailRecipientsOut>("/api/settings/email-recipients", {
        recipients,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: EMAIL_RECIPIENTS_KEY });
      // The Reports card shows the delivery destination + enabled state.
      void qc.invalidateQueries({ queryKey: ["reports", "output-status"] });
    },
  });
}
