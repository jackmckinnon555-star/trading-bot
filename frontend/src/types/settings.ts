/**
 * Settings + onboarding API types — mirror backend/app/api/settings.py.
 *
 * P.91 — two Alpaca credential SLOTS; the trading venue is derived from
 * MODE (PAPER → alpaca_key/secret or the built-in paper key; LIVE →
 * alpaca_live_key/secret). The old free-standing `alpaca_paper` flag is
 * retired on the backend and no longer accepted.
 */

export type CredentialName =
  | "alpaca_key"
  | "alpaca_secret"
  | "alpaca_live_key"
  | "alpaca_live_secret"
  | "alpaca_data_plan"
  | "anthropic_key"
  | "finnhub_key"
  | "polygon_news_key"
  | "flexis_key"
  | "slack_alerts_webhook"
  // P.100 — ntfy push. The TOPIC is the secret; the backend never
  // previews it, so the UI must not imply it can show it back.
  | "ntfy_topic"
  | "ntfy_server"
  | "ntfy_token"
  | "email_alerts_to"
  | "smtp_user"
  | "smtp_password";

export interface CredentialStatus {
  name: CredentialName;
  is_set: boolean;
  preview: string | null;
}

export interface CredentialsListOut {
  tenant_id: string;
  keychain_ok: boolean;
  keychain_backend: string;
  credentials: CredentialStatus[];
}

export interface OnboardingStatus {
  first_run: boolean;
  keychain_ok: boolean;
  keychain_backend: string;
  have_alpaca_keys: boolean;
  have_anthropic_key: boolean;
  quiz_completed: boolean;
  user_data_dir: string;
  /** P.91 — one-time note when the boot migration moved/removed the
   *  retired `alpaca_paper` flag (null when nothing happened). */
  credential_migration_note?: string | null;
}

export interface SoftRestartResult {
  ok: boolean;
  rebuilt: boolean;
  alpaca_paper?: boolean;
  /** P.91 — the EFFECTIVE venue the rebuilt client trades on. */
  venue?: "paper" | "live" | null;
  credential_origin?: "user" | "builtin" | null;
  reason?: string;
  error?: string;
  next_step?: string;
}

/** P.91 Batch 5 — GET/POST /api/settings/email-recipients. */
export interface EmailRecipientsOut {
  recipients: string[];
  /** "persisted" once the operator has set them; "config_default" until then. */
  source: "persisted" | "config_default";
  /** SMTP creds stored AND at least one recipient — i.e. reports will send. */
  email_enabled: boolean;
}
