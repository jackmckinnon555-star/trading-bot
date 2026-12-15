/**
 * P.41.A.3 — compact list of recent agent sessions.
 *
 * Click a row to load it as the active session in the drawer.
 */
import type { AgentSessionRow } from "../../types/api";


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

const _STATUS_TONE: Record<string, string> = {
  active: "var(--cyan, #4ad6ff)",
  fixed: "var(--pos, #5dd6a4)",
  needs_operator: "var(--amber, #f0b04d)",
  could_not_fix: "var(--neg, #f86571)",
  aborted: "var(--neg, #f86571)",
  token_budget_exceeded: "var(--amber, #f0b04d)",
  time_budget_exceeded: "var(--amber, #f0b04d)",
  tool_call_budget_exceeded: "var(--amber, #f0b04d)",
  no_finish_called: "var(--amber, #f0b04d)",
};

interface Props {
  items: AgentSessionRow[];
  activeId: number | null;
  onSelect: (id: number) => void;
}

export function SessionList({ items, activeId, onSelect }: Props) {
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
        No prior sessions yet.
      </div>
    );
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
      {items.map((s) => {
        const tone = _STATUS_TONE[s.status] ?? "var(--text-secondary)";
        const isActive = s.id === activeId;
        return (
          <button
            key={s.id}
            type="button"
            onClick={() => onSelect(s.id)}
            style={{
              display: "flex",
              alignItems: "center",
              gap: "var(--sp-2)",
              padding: "6px var(--sp-2)",
              background: isActive
                ? "rgba(74, 214, 255, 0.08)"
                : "var(--bg-base)",
              border: `1px solid ${isActive ? "var(--cyan)" : "var(--border-subtle)"}`,
              borderRadius: "var(--r-sm, 4px)",
              cursor: "pointer",
              textAlign: "left",
              fontFamily: "var(--font-mono)",
              fontSize: "11px",
            }}
          >
            <span style={{ color: "var(--text-tertiary)" }}>#{s.id}</span>
            <span style={{ color: tone, fontWeight: 700 }}>
              {s.status === "active" ? "● ACTIVE" : s.status}
            </span>
            <span style={{ color: "var(--text-tertiary)" }}>
              {_ago(s.started_at)} ago
            </span>
            <span
              style={{
                color: "var(--text-secondary)",
                overflow: "hidden",
                textOverflow: "ellipsis",
                whiteSpace: "nowrap",
                flex: 1,
              }}
              title={s.request_text}
            >
              {s.request_text}
            </span>
            <span style={{ color: "var(--text-tertiary)" }}>
              {s.tool_calls_made}t · ${s.cost_usd.toFixed(2)}
            </span>
          </button>
        );
      })}
    </div>
  );
}
