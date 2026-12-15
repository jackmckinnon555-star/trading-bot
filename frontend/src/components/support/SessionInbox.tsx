/**
 * P.41.A.3 — Auto-captured fix candidates.
 *
 * The error_capture middleware writes one row per /api/* 4xx/5xx
 * response. Operator sees them here with a "🤖 Fix this →" button
 * to spawn an agent session pre-loaded with the failure context.
 */
import type { AgentInboxRow } from "../../types/api";


function _ago(iso: string): string {
  if (!iso) return "—";
  try {
    const sec = (Date.now() - new Date(iso).getTime()) / 1000;
    if (sec < 60) return `${Math.round(sec)}s`;
    if (sec < 3600) return `${Math.round(sec / 60)}m`;
    if (sec < 86400) return `${Math.round(sec / 3600)}h`;
    return `${Math.round(sec / 86400)}d`;
  } catch {
    return iso.slice(0, 16);
  }
}

const _SOURCE_TONE: Record<string, string> = {
  "5xx": "var(--neg, #f86571)",
  "4xx": "var(--amber, #f0b04d)",
  frontend_error: "var(--amber, #f0b04d)",
  dead_loop: "var(--neg, #f86571)",
  audit_corruption: "var(--neg, #f86571)",
  operator_explicit: "var(--cyan, #4ad6ff)",
};

interface Props {
  items: AgentInboxRow[];
  pendingFix: boolean;
  onFix: (row: AgentInboxRow) => void;
  onDismiss: (row: AgentInboxRow) => void;
}

export function SessionInbox({ items, pendingFix, onFix, onDismiss }: Props) {
  if (items.length === 0) {
    return (
      <div
        style={{
          padding: "var(--sp-2)",
          color: "var(--text-tertiary)",
          fontSize: "11px",
          fontStyle: "italic",
        }}
      >
        No backend failures captured. The agent's inbox is clean.
      </div>
    );
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
      {items.map((r) => {
        const tone = _SOURCE_TONE[r.source] ?? "var(--text-secondary)";
        return (
          <div
            key={r.id}
            style={{
              display: "flex",
              alignItems: "center",
              gap: "var(--sp-2)",
              padding: "6px var(--sp-2)",
              background: "var(--bg-base)",
              border: "1px solid var(--border-subtle)",
              borderRadius: "var(--r-sm, 4px)",
              fontFamily: "var(--font-mono)",
              fontSize: "11px",
            }}
          >
            <span style={{ color: tone, fontWeight: 700 }}>{r.source}</span>
            {r.status_code != null ? (
              <span style={{ color: "var(--text-tertiary)" }}>
                {r.status_code}
              </span>
            ) : null}
            <span
              style={{
                color: "var(--text-primary)",
                overflow: "hidden",
                textOverflow: "ellipsis",
                whiteSpace: "nowrap",
                flex: 1,
              }}
              title={r.path ?? ""}
            >
              {r.path ?? "(no path)"}
            </span>
            <span style={{ color: "var(--text-tertiary)" }}>
              {_ago(r.ts)} ago
            </span>
            <button
              type="button"
              disabled={pendingFix}
              onClick={() => onFix(r)}
              style={{
                padding: "2px 8px",
                background: "var(--cyan, #4ad6ff)",
                color: "var(--bg-base)",
                border: "1px solid var(--cyan)",
                borderRadius: "var(--r-sm, 4px)",
                fontSize: "11px",
                fontWeight: 700,
                cursor: pendingFix ? "wait" : "pointer",
                opacity: pendingFix ? 0.5 : 1,
              }}
            >
              🤖 Fix
            </button>
            <button
              type="button"
              onClick={() => onDismiss(r)}
              aria-label="Dismiss"
              style={{
                padding: "2px 6px",
                background: "transparent",
                color: "var(--text-tertiary)",
                border: "1px solid var(--border-default)",
                borderRadius: "var(--r-sm, 4px)",
                fontSize: "11px",
                cursor: "pointer",
              }}
            >
              ✕
            </button>
          </div>
        );
      })}
    </div>
  );
}
