/**
 * StatusCard — top-left card on the Dashboard.
 *
 * Answers the operator's first question: "Is the bot doing anything?"
 *
 * Shows: live status pill (RUNNING / PAUSED / KILLED), the strategy
 * doing the work, when the last action fired, and the two big control
 * buttons (KILL / PAUSE-RESUME).
 *
 * Status truth comes from `/api/health` (engine.killed/paused) and the
 * audit feed (last STRATEGY_* timestamp). React Query polls health every
 * 5s; the audit feed pushes updates more frequently from the parent.
 */
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useHealth } from "../../lib/hooks/useHealth";
import { Panel, Pill } from "../primitives";
import { api } from "../../lib/api";
import { postKill } from "../../lib/killResult";
import { ActivitySparkline } from "./ActivitySparkline";

interface PendingReviewListResp {
  status?: string;
  items?: unknown[];
}

// P.46.G — surface the persisted kill reason in plain English so the
// operator doesn't have to dig through the audit log to learn WHY
// the engine is killed.
interface KillReasonResp {
  status: string;
  killed: boolean;
  reason?: string | null;
  decoded?: string | null;
  ts?: string | null;
  engaged_by?: string | null;
}

function useKillReason() {
  return useQuery<KillReasonResp>({
    queryKey: ["health", "kill-reason"],
    queryFn: () => api.get<KillReasonResp>("/api/health/kill-reason"),
    refetchInterval: 5_000,
    staleTime: 0,
    retry: 1,
  });
}

function usePendingReviewCount() {
  return useQuery<number>({
    queryKey: ["pending-review", "count"],
    queryFn: async () => {
      const r = await api.get<PendingReviewListResp>("/api/pending-review");
      return Array.isArray(r?.items) ? r.items.length : 0;
    },
    refetchInterval: 15_000,
    staleTime: 5_000,
    retry: false,
  });
}

export interface StatusCardProps {
  /** Most recent audit-feed entry timestamp, used for the "last action"
   *  age. Parent owns the feed query so we don't double-poll. */
  lastActionTs?: string | null;
  /** Active strategy id (e.g. "MOMENTUM_DEMO") if known. */
  activeStrategyId?: string | null;
}

export function StatusCard({
  lastActionTs,
  activeStrategyId,
}: StatusCardProps) {
  const { data: health } = useHealth();
  const { data: hitlPending } = usePendingReviewCount();
  const { data: killReason } = useKillReason();
  const [busy, setBusy] = useState<"" | "kill" | "retry" | "pause" | "resume" | "start">("");

  const status = computeStatus(health);
  const ageStr = lastActionTs ? formatAge(lastActionTs) : "—";
  const pendingCount = hitlPending ?? 0;

  // P.100 verification V19 — the kill response is read, not discarded: an
  // incomplete flatten (a position the broker did not confirm closed) is
  // shown as a persistent error with the backend's own note.
  const onKill = async (retry = false) => {
    if (busy) return;
    setBusy(retry ? "retry" : "kill");
    try {
      await postKill();
    } finally {
      setBusy("");
    }
  };
  const onPauseResume = async () => {
    if (busy) return;
    const next = status === "PAUSED" ? "resume" : "pause";
    setBusy(next);
    try {
      await api.post(`/api/control/${next}`);
    } catch {
      /* swallow */
    } finally {
      setBusy("");
    }
  };

  const onStart = async () => {
    if (busy) return;
    setBusy("start");
    try {
      await api.post("/api/control/start");
    } catch {
      /* swallow — endpoint may 503 if orchestrator isn't wired */
    } finally {
      setBusy("");
    }
  };

  return (
    <div data-tour="status-card">
    <Panel title="STATUS">
      <div
        style={{
          display: "flex",
          flexDirection: "column",
          gap: "var(--sp-3)",
        }}
      >
        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: "var(--sp-2)",
            flexWrap: "wrap",
          }}
        >
          <Pill variant={statusVariant(status)} dot>
            {statusLabel(status)}
          </Pill>
          {pendingCount > 0 ? (
            <Pill
              variant="warn"
              dot
              title={`${pendingCount} proposal${pendingCount === 1 ? "" : "s"} awaiting HITL approval`}
            >
              HITL PENDING ({pendingCount})
            </Pill>
          ) : null}
          <span style={{ color: "var(--text-tertiary)", fontSize: "var(--fs-xs)" }}>
            {health?.uptime_seconds
              ? `up ${formatDuration(health.uptime_seconds)}`
              : ""}
          </span>
        </div>

        <div
          style={{
            display: "grid",
            gridTemplateColumns: "auto 1fr",
            rowGap: 6,
            columnGap: "var(--sp-3)",
            fontSize: "var(--fs-sm)",
          }}
        >
          <span className="label" style={{ color: "var(--text-tertiary)" }}>
            STRATEGY
          </span>
          <span style={{ color: "var(--text-primary)", fontWeight: 600 }}>
            {activeStrategyId ?? "—"}
          </span>
          <span className="label" style={{ color: "var(--text-tertiary)" }}>
            LAST ACTION
          </span>
          <span style={{ color: "var(--text-secondary)" }}>{ageStr}</span>
        </div>

        <ActivitySparkline />

        {/* P.46.G — kill-reason banner. When the engine is killed,
            show WHY in plain English so the operator doesn't have
            to dig through the audit feed. */}
        {status === "KILLED" && killReason?.killed ? (
          <div
            role="alert"
            data-testid="kill-reason-banner"
            style={{
              padding: "var(--sp-2) var(--sp-3)",
              border: "1px solid var(--neg)",
              borderLeftWidth: 3,
              borderRadius: "var(--r-sm)",
              background: "rgba(255,77,77,0.08)",
              fontFamily: "var(--font-mono)",
              fontSize: "var(--fs-xs)",
              color: "var(--text-secondary)",
              display: "flex",
              flexDirection: "column",
              gap: 4,
            }}
          >
            <strong style={{ color: "var(--neg)" }}>
              Kill switch engaged
            </strong>
            <div style={{ color: "var(--text-primary)" }}>
              {killReason.decoded ?? killReason.reason ?? "Reason unknown"}
            </div>
            {killReason.ts ? (
              <div style={{ color: "var(--text-tertiary)", fontSize: "10px" }}>
                at {new Date(killReason.ts).toLocaleString()}
                {killReason.engaged_by
                  ? ` · by ${killReason.engaged_by}`
                  : ""}
              </div>
            ) : null}
          </div>
        ) : null}

        <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
          {status === "KILLED" ? (
            <>
              {/* P.100 verification V19 — while killed, the flatten can be
                  retried without lifting the kill (the notes tell the
                  operator to press again; the KILL button used to vanish
                  and leave only the button that resumes trading). */}
              <button
                type="button"
                onClick={() => onKill(true)}
                disabled={busy !== ""}
                style={controlBtn("err")}
                aria-label="Retry closing positions the kill could not confirm (keeps the kill engaged)"
                title="Re-runs the flatten for anything still unconfirmed. The kill stays engaged."
              >
                {busy === "retry" ? "RETRYING…" : "🛑 RETRY FLATTEN"}
              </button>
              <button
                type="button"
                onClick={onStart}
                disabled={busy !== ""}
                style={controlBtn("ok")}
                aria-label="Start the trading engine (lifts the kill switch and resumes trading)"
                title="Lifts the kill switch and resumes trading."
              >
                {busy === "start" ? "STARTING…" : "▶ START BOT (lifts the kill)"}
              </button>
            </>
          ) : (
            <>
              <button
                type="button"
                onClick={() => onKill(false)}
                disabled={busy !== ""}
                style={controlBtn("err")}
                aria-label="Kill all trades and engage kill switch"
              >
                {busy === "kill" ? "KILLING…" : "🛑 KILL"}
              </button>
              <button
                type="button"
                onClick={onPauseResume}
                disabled={busy !== ""}
                style={controlBtn("warn")}
                aria-label={status === "PAUSED" ? "Resume engine" : "Pause new entries"}
              >
                {busy === "pause"
                  ? "PAUSING…"
                  : busy === "resume"
                  ? "RESUMING…"
                  : status === "PAUSED"
                  ? "▶ RESUME"
                  : "⏸ PAUSE"}
              </button>
            </>
          )}
        </div>
      </div>
    </Panel>
    </div>
  );
}

type Status = "RUNNING" | "PAUSED" | "KILLED" | "OFFLINE";

function computeStatus(
  health: ReturnType<typeof useHealth>["data"],
): Status {
  if (!health) return "OFFLINE";
  const eng = (health as unknown as { engine?: { killed?: boolean; paused?: boolean } }).engine;
  if (eng?.killed) return "KILLED";
  if (eng?.paused) return "PAUSED";
  return "RUNNING";
}

function statusLabel(s: Status): string {
  return s === "RUNNING" ? "🟢 RUNNING" : s === "PAUSED" ? "🟡 PAUSED" : s === "KILLED" ? "🔴 KILLED" : "⚪ OFFLINE";
}

function statusVariant(s: Status): "ok" | "warn" | "err" | "neutral" {
  return s === "RUNNING" ? "ok" : s === "PAUSED" ? "warn" : s === "KILLED" ? "err" : "neutral";
}

function controlBtn(tone: "err" | "warn" | "ok"): React.CSSProperties {
  const color =
    tone === "err"
      ? "var(--neg)"
      : tone === "ok"
      ? "var(--pos)"
      : "var(--amber)";
  return {
    padding: "8px 12px",
    background: "transparent",
    color,
    border: `1px solid ${color}`,
    fontSize: "var(--fs-sm)",
    letterSpacing: "0.12em",
    fontWeight: 700,
    fontFamily: "var(--font-mono)",
    borderRadius: "var(--r-sm)",
    textTransform: "uppercase",
    cursor: "pointer",
  };
}

function formatAge(iso: string): string {
  const ts = new Date(iso).getTime();
  if (!Number.isFinite(ts)) return "—";
  const sec = Math.max(0, Math.floor((Date.now() - ts) / 1000));
  if (sec < 60) return `${sec}s ago`;
  if (sec < 3600) return `${Math.floor(sec / 60)}m ago`;
  return `${Math.floor(sec / 3600)}h ago`;
}

function formatDuration(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m`;
  return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
}
