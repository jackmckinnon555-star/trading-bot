/**
 * useHealthSummary (P.63.B/C) — shared accessor for `/api/health/summary`.
 *
 * Reuses the SAME TanStack query key as `SystemStatusBadge` so the dashboard
 * polls the endpoint once and every consumer (badge, WhyIdlePanel,
 * DemoLiveStatus feed-health) reads the same cached envelope.
 */
import { useQuery } from "@tanstack/react-query";
import { api } from "../api";

export interface HealthSummary {
  status: "ok";
  ts: string;
  overall: "green" | "amber" | "red";
  reasons: string[];
  engine_running: boolean;
  paused: boolean;
  kill_switch_engaged: boolean;
  kill_reason?: string | null;
  kill_reason_decoded?: string | null;
  breaker_tier: string;
  breaker_loss_pct: number | null;
  strategies_armed: number;
  errors_1h: number;
  warnings_1h: number;
  last_trade_ago_s: number | null;
  data_source: string | null;
  data_provider?: string | null;
  most_recent_bar_age_s: number | null;
  clock_skew_s: number | null;
  internet_ok: boolean | null;
  internet_last_check: string | null;
  db_size_mb: number | null;
  // P.63.B — single derived "why isn't the bot trading?" reason.
  idle_reason?: string | null;
  idle_detail?: string | null;
  // P.63.C — conviction-eval cadence + data-feed health.
  conviction_last_eval_ago_s?: number | null;
  feed_degraded?: boolean | null;
  // P.90 B8 — version identity: the running release ("p48.2", or "dev"
  // in a source checkout) + best-effort newest local installer scan.
  app_version?: string | null;
  newest_installer_version?: string | null;
  update_available?: boolean | null;
  // P.92 — the last wiring self-check ("every handoff checked"): status is
  // "ok" | "gaps" | "unknown" — unknown before the first run, never a
  // fabricated ok. `acknowledged` counts the documented deferred gaps.
  wiring?: {
    status: string | null;
    gaps: number;
    acknowledged: number;
    detail?: Array<{ key: string; label: string; reason: string; severity: string }>;
    ts?: string | null;
  } | null;
  // P.92 — open rows in the app's own incident ledger.
  open_incidents?: number | null;
  /**
   * P.107 — the dead-man's switch, the only alert path that survives this
   * machine dying. `ok: null` means no ping URL is configured, which is
   * the default and NOT a failure; `false` means one IS configured and the
   * ping is failing — the operator believes something off-box is watching
   * and it is not. The loop has written this to app.state since P.104 and
   * nothing read it, so a typo'd URL looked identical to a working one.
   */
  external_heartbeat?: { ok: boolean | null; last: string | null } | null;
  /**
   * P.107 — the app pins the host awake while the engine trades in RTH
   * (185.9 h of sleep in 32 days is what that exists to prevent). `wanted`
   * without `held` is the case worth knowing: the OS refused.
   */
  keep_awake?: { wanted: boolean | null; held: boolean | null } | null;
  // P.107 — rows still OPEN under a mode this app is NOT running. Every
  // exit path is mode-scoped, so nothing here manages them any more.
  cross_mode_open_positions?: Array<{ symbol: string; source: string }> | null;

  // P.98 C — the hold posture actually IN FORCE on the engine right now:
  // the flag state + the multi-day ceiling it selects (35 d when honored,
  // the flat platform cap when not). The Settings toggle reads these back.
  honor_registered_holds_multi_day?: boolean | null;
  hold_cap_multi_day_days?: number | null;
}

export function useHealthSummary() {
  return useQuery<HealthSummary>({
    queryKey: ["health", "summary"],
    queryFn: () => api.get<HealthSummary>("/api/health/summary"),
    refetchInterval: 5_000,
    refetchIntervalInBackground: true,
    staleTime: 0,
    retry: 1,
  });
}
