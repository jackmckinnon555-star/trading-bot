/**
 * BreakerBanner (P.41.E E1) — sticky alert showing the current
 * DailyLossBreaker tier whenever the breaker has fired anything
 * stricter than OK.
 *
 * Tiers (lower = milder):
 *   OK        → component renders nothing.
 *   WARN      → amber banner ("daily loss > 2%, monitor")
 *   PAUSE     → amber banner ("new entries blocked")
 *   FLATTEN   → red banner ("all positions closing")
 *   KILL_24H  → red banner ("locked until next session")
 *   KILL_7D   → red banner ("locked for 7 days")
 *
 * Reads from `GET /api/health/breaker` which surfaces the tier
 * persisted by the `_breaker_loop` periodic task in lifespan.py
 * (see P.41.E F1).
 */
import { useQuery } from "@tanstack/react-query";
import { Pill } from "../primitives";
import { api } from "../../lib/api";

interface BreakerStatus {
  status: "ok" | "no_data" | "unwired";
  tier?: "OK" | "WARN" | "PAUSE" | "FLATTEN" | "KILL_24H" | "KILL_7D";
  loss_pct?: number;
  ts?: string;
}

// P.45.AA — pull the kill-flag `until=` timestamp so the KILL_24H /
// KILL_7D banner can tell the operator exactly when it expires.
interface LockKillFlagBlock {
  until?: string;
  expired?: boolean;
  tier?: string;
  reason?: string;
  loss_pct?: number;
  written_at?: string;
}
interface LockStatusForBanner {
  kill_flag?: LockKillFlagBlock | null;
}

function formatExpiresAt(iso?: string): string | null {
  if (!iso) return null;
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return null;
    return d.toLocaleString();
  } catch {
    return null;
  }
}

const TIER_COPY: Record<string, { label: string; tone: "warn" | "err"; explainer: string }> = {
  WARN: {
    label: "WARN",
    tone: "warn",
    explainer: "Daily loss exceeds 2% — monitor closely; no auto-action.",
  },
  PAUSE: {
    label: "PAUSE",
    tone: "warn",
    explainer: "Daily loss exceeds 3% — new entries blocked, exits run normally.",
  },
  FLATTEN: {
    label: "FLATTEN",
    tone: "err",
    explainer: "Daily loss exceeds 5% — kill switch engaged, all positions closing.",
  },
  KILL_24H: {
    label: "KILL · 24H",
    tone: "err",
    explainer: "Daily loss exceeds 7% — live trading locked until next session.",
  },
  KILL_7D: {
    label: "KILL · 7D",
    tone: "err",
    explainer: "Daily loss exceeds 10% — live trading locked for 7 days.",
  },
};

export function BreakerBanner() {
  const { data } = useQuery<BreakerStatus>({
    queryKey: ["health", "breaker"],
    queryFn: () => api.get<BreakerStatus>("/api/health/breaker"),
    staleTime: 30_000,
    refetchInterval: 60_000,
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: false,
    retry: 0,
  });
  // P.45.AA — surface the persistent `until=` so KILL_24H / KILL_7D
  // banners say WHEN the lockdown expires, not just that it's active.
  const { data: lockStatus } = useQuery<LockStatusForBanner>({
    queryKey: ["live-trading", "lock-status"],
    queryFn: () =>
      api.get<LockStatusForBanner>("/api/live-trading/lock-status"),
    staleTime: 15_000,
    refetchInterval: 30_000,
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: false,
    retry: 0,
  });

  if (!data || data.status !== "ok") return null;
  const tier = data.tier ?? "OK";
  if (tier === "OK") return null;

  const copy = TIER_COPY[tier];
  if (!copy) return null;

  const lossPct = data.loss_pct ?? 0;
  const lossStr = `${(lossPct * 100).toFixed(2)}%`;
  const accent = copy.tone === "err" ? "var(--neg)" : "var(--amber)";
  const expiresAt =
    tier === "KILL_24H" || tier === "KILL_7D"
      ? formatExpiresAt(lockStatus?.kill_flag?.until)
      : null;

  return (
    <div
      role="alert"
      data-testid="breaker-banner"
      style={{
        display: "flex",
        alignItems: "center",
        gap: "var(--sp-3)",
        padding: "10px 14px",
        background:
          copy.tone === "err"
            ? "rgba(255,77,77,0.14)"
            : "rgba(231,167,33,0.10)",
        border: `1px solid ${accent}`,
        borderLeftWidth: 3,
        borderRadius: "var(--r-sm)",
        fontSize: "var(--fs-xs)",
        color: "var(--text-secondary)",
        fontFamily: "var(--font-mono)",
      }}
    >
      <Pill variant={copy.tone} dot>
        {copy.label}
      </Pill>
      <span style={{ flex: 1 }}>
        Daily P&amp;L{" "}
        <strong style={{ color: accent }}>{lossStr}</strong> of starting
        equity. {copy.explainer}
        {expiresAt ? (
          <>
            {" "}
            <strong style={{ color: accent }}>Expires:</strong> {expiresAt}.
          </>
        ) : null}
      </span>
    </div>
  );
}
