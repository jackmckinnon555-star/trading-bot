/**
 * P.41.A.3 — In-app support agent drawer.
 *
 * Primary surface is the P.41 tool-use loop:
 *   1. Operator types a request, clicks Send → POST /api/support/sessions
 *   2. The session runs Claude in a background tool-use loop
 *   3. SessionTimeline polls every 2s while status='active' and
 *      renders each tool call + result as it lands
 *   4. SessionList shows recent sessions; click to switch active
 *   5. SessionInbox shows auto-captured 5xx/404 with one-click "🤖 Fix"
 *      that spawns a session pre-loaded with the failure context
 *
 * P.40's diagnose/patch/feature endpoints stay live for LIVE-mode
 * HITL flows (not surfaced in this drawer; routed via Pending Review).
 */
import { useEffect, useState } from "react";

import { Drawer } from "./Drawer";
import { SessionInbox } from "../support/SessionInbox";
import { SessionList } from "../support/SessionList";
import { SessionTimeline } from "../support/SessionTimeline";
import { toast } from "../../lib/toast";
import {
  useAgentInbox,
  useDismissInboxRow,
  useSession,
  useSessionList,
  useStartSession,
  useSupportHealth,
} from "../../lib/hooks/useSupport";
import type { AgentInboxRow } from "../../types/api";

interface Props {
  open: boolean;
  onClose: () => void;
}

export function SupportDrawer({ open, onClose }: Props) {
  const health = useSupportHealth();
  const startSession = useStartSession();
  const dismissInbox = useDismissInboxRow();

  const [activeId, setActiveId] = useState<number | null>(null);
  const [requestText, setRequestText] = useState("");

  const session = useSession(activeId);
  const sessionList = useSessionList(15);
  const inbox = useAgentInbox(15);

  // Reset on close
  useEffect(() => {
    if (!open) {
      setActiveId(null);
      setRequestText("");
    }
  }, [open]);

  // P.41.C N5 — listen for FixThisButton prefill events. Fired from
  // toast / panel error / data health buttons. We accept the prefill
  // even if drawer isn't open yet — the AppFrame will open the drawer
  // moments earlier via tra:open-drawer.
  useEffect(() => {
    function onPrefill(e: Event) {
      const detail = (e as CustomEvent<{ requestText?: string }>).detail;
      if (detail?.requestText) {
        setRequestText(detail.requestText);
        // If a session is currently active, clear it so the new
        // request starts a fresh session.
        setActiveId(null);
      }
    }
    window.addEventListener("tra:support-prefill", onPrefill);
    return () => window.removeEventListener("tra:support-prefill", onPrefill);
  }, []);

  const isLive = health.data?.mode === "LIVE";
  const anthropicReady = health.data?.anthropic_available ?? false;
  const governorAction = health.data?.governor_action ?? "UNKNOWN";

  const submit = async () => {
    const text = requestText.trim();
    if (!text || startSession.isPending) return;
    try {
      const resp = await startSession.mutateAsync({ request_text: text });
      if (resp.ok && resp.session_id != null) {
        setActiveId(resp.session_id);
        setRequestText("");
        toast.success(`Session #${resp.session_id} started`);
      } else {
        toast.warn(
          resp.detail ? `Session refused: ${resp.detail}` : resp.reason ?? "Session refused",
        );
      }
    } catch (e) {
      toast.error(`Failed to start session: ${String(e)}`);
    }
  };

  const onFix = async (row: AgentInboxRow) => {
    const text = `Fix this captured failure: ${row.source} ${row.status_code ?? ""} on ${row.path ?? "(no path)"}`;
    try {
      const resp = await startSession.mutateAsync({
        request_text: text,
        trigger_source: "operator_explicit_inbox",
        trigger_payload: row.payload ?? {},
      });
      if (resp.ok && resp.session_id != null) {
        setActiveId(resp.session_id);
        // Mark inbox row as taken-up by this session (outcome
        // updates to 'fixed' or 'could_not_fix' once the session
        // finishes; for now, mark consumed=session-spawned)
        try {
          await dismissInbox.mutateAsync({
            inbox_id: row.id,
            outcome: "ignored",
            by_session_id: resp.session_id,
          });
        } catch (e) {
          toast.warn(
            `Session #${resp.session_id} started, but the inbox row could not be marked: ${String(e)}`,
          );
        }
        toast.success(`🤖 working on ${row.path}`);
      } else {
        toast.warn(
          resp.detail
            ? `Fix session refused: ${resp.detail}`
            : resp.reason ?? "Fix session refused",
        );
      }
    } catch (e) {
      toast.error(`Failed to start fix session: ${String(e)}`);
    }
  };

  const onDismiss = async (row: AgentInboxRow) => {
    try {
      await dismissInbox.mutateAsync({
        inbox_id: row.id,
        outcome: "dismissed",
      });
    } catch {
      // best-effort; silent
    }
  };

  return (
    <Drawer open={open} onClose={onClose} title="🤖 SUPPORT AGENT" width={680}>
      <div style={{ display: "flex", flexDirection: "column", gap: "var(--sp-3)" }}>
        <_HealthPill
          available={anthropicReady}
          mode={health.data?.mode ?? "—"}
          action={governorAction}
          spend={health.data ? health.data.feature_spend_usd : null}
          cap={health.data?.feature_cap_usd ?? 30}
          error={
            health.data?.governor_error ??
            (health.isError ? "health check failed" : health.isLoading ? "loading" : null)
          }
        />

        {isLive ? (
          <div
            role="alert"
            style={{
              padding: "var(--sp-2)",
              background: "rgba(248, 101, 113, 0.06)",
              border: "1px solid var(--neg, #f86571)",
              color: "var(--neg, #f86571)",
              fontSize: "var(--fs-xs)",
              borderRadius: "var(--r-sm, 4px)",
            }}
          >
            LIVE mode: agent runs in read-only diagnostic mode. Code changes
            require explicit approval via Pending Review.
          </div>
        ) : null}

        {/* Input */}
        <section style={{ display: "flex", flexDirection: "column", gap: "var(--sp-1)" }}>
          <textarea
            value={requestText}
            onChange={(e) => setRequestText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
                e.preventDefault();
                submit();
              }
            }}
            disabled={startSession.isPending || !anthropicReady}
            placeholder={
              !anthropicReady
                ? "Anthropic key not configured. Add it in Settings → LLM."
                : "What needs support? e.g. 'fix the equity curve 500'  ·  Ctrl+Enter to send"
            }
            rows={4}
            style={{
              width: "100%",
              padding: "var(--sp-2)",
              fontFamily: "var(--font-mono)",
              fontSize: "var(--fs-xs)",
              background: "var(--bg-base)",
              color: "var(--text-primary)",
              border: "1px solid var(--border-default)",
              borderRadius: "var(--r-sm, 4px)",
              resize: "vertical",
            }}
          />
          <div
            style={{
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              gap: "var(--sp-2)",
            }}
          >
            <span style={{ color: "var(--text-tertiary)", fontSize: "11px" }}>
              {requestText.length}/4000 · Ctrl+Enter
            </span>
            <button
              type="button"
              onClick={submit}
              disabled={
                !requestText.trim() ||
                startSession.isPending ||
                !anthropicReady
              }
              style={{
                padding: "6px 14px",
                fontSize: "var(--fs-xs)",
                fontWeight: 700,
                letterSpacing: "0.08em",
                background: "var(--cyan, #4ad6ff)",
                color: "var(--bg-base)",
                border: "1px solid var(--cyan, #4ad6ff)",
                borderRadius: "var(--r-sm, 4px)",
                cursor:
                  !requestText.trim() ||
                  startSession.isPending ||
                  !anthropicReady
                    ? "not-allowed"
                    : "pointer",
                opacity:
                  !requestText.trim() ||
                  startSession.isPending ||
                  !anthropicReady
                    ? 0.5
                    : 1,
              }}
            >
              {startSession.isPending ? "STARTING…" : "SEND →"}
            </button>
          </div>
        </section>

        {/* Active session timeline */}
        {activeId !== null && session.data?.session ? (
          <SessionTimeline session={session.data.session} />
        ) : null}

        {/* Inbox */}
        <section style={{ display: "flex", flexDirection: "column", gap: "var(--sp-1)" }}>
          <_SectionHeader>
            INBOX (auto-captured failures)
          </_SectionHeader>
          <SessionInbox
            items={inbox.data?.items ?? []}
            pendingFix={startSession.isPending || dismissInbox.isPending}
            onFix={onFix}
            onDismiss={onDismiss}
          />
        </section>

        {/* Recent sessions */}
        <section style={{ display: "flex", flexDirection: "column", gap: "var(--sp-1)" }}>
          <_SectionHeader>RECENT SESSIONS</_SectionHeader>
          <SessionList
            items={sessionList.data?.items ?? []}
            activeId={activeId}
            onSelect={setActiveId}
          />
        </section>
      </div>
    </Drawer>
  );
}

function _SectionHeader({ children }: { children: React.ReactNode }) {
  return (
    <h3
      style={{
        margin: 0,
        fontSize: "var(--fs-xs)",
        letterSpacing: "0.12em",
        textTransform: "uppercase",
        color: "var(--text-tertiary)",
        fontWeight: 700,
      }}
    >
      {children}
    </h3>
  );
}

function _HealthPill({
  available,
  mode,
  action,
  spend,
  cap,
  error,
}: {
  available: boolean;
  mode: string;
  action: "OK" | "WARN" | "DISABLE" | "UNKNOWN";
  spend: number | null;
  cap: number;
  error: string | null;
}) {
  const pct = cap > 0 && spend !== null ? Math.min(100, (spend / cap) * 100) : 0;
  return (
    <div
      style={{
        display: "flex",
        alignItems: "center",
        gap: "var(--sp-2)",
        flexWrap: "wrap",
        padding: "var(--sp-2)",
        background: "var(--bg-base)",
        border: "1px solid var(--border-subtle)",
        borderRadius: "var(--r-sm, 4px)",
        fontSize: "var(--fs-xs)",
        fontFamily: "var(--font-mono)",
      }}
    >
      <span
        style={{
          color: available ? "var(--pos, #5dd6a4)" : "var(--neg, #f86571)",
          fontWeight: 700,
        }}
      >
        {available ? "● anthropic" : "○ anthropic"}
      </span>
      <span style={{ color: "var(--text-tertiary)" }}>·</span>
      <span style={{ color: "var(--text-primary)" }}>
        mode <strong>{mode}</strong>
      </span>
      <span style={{ color: "var(--text-tertiary)" }}>·</span>
      <span
        style={{
          color:
            action === "OK" || action === "UNKNOWN"
              ? "var(--text-secondary)"
              : action === "WARN"
              ? "var(--amber, #f0b04d)"
              : "var(--neg, #f86571)",
        }}
      >
        governor {action}
      </span>
      <span style={{ color: "var(--text-tertiary)" }}>·</span>
      <span style={{ color: "var(--text-secondary)" }}>
        {spend === null
          ? `budget unavailable${error ? ` (${error})` : ""}`
          : `$${spend.toFixed(2)} / $${cap.toFixed(0)} (${pct.toFixed(0)}%)`}
      </span>
    </div>
  );
}
