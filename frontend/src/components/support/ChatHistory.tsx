/**
 * P.40 — Compact history pane for the support drawer.
 *
 * Displays the last K agent turns from `useSupportHistory()`. Each row
 * shows mode badge + timestamp + question summary + (if applicable)
 * the operator decision outcome. Click an item to dispatch a custom
 * event so the parent drawer can re-load that turn into the input.
 */
import type { SupportHistoryItem } from "../../types/api";

interface Props {
  items: SupportHistoryItem[];
}

const _MODE_TONE: Record<SupportHistoryItem["mode"], string> = {
  DIAGNOSE: "var(--cyan, #4ad6ff)",
  PATCH: "var(--amber, #f0b04d)",
  FEATURE: "var(--magenta, #c870ff)",
};

function _fmtAgo(iso: string): string {
  if (!iso) return "—";
  try {
    const dt = new Date(iso);
    const sec = (Date.now() - dt.getTime()) / 1000;
    if (sec < 60) return `${Math.round(sec)}s ago`;
    if (sec < 3600) return `${Math.round(sec / 60)}m ago`;
    if (sec < 86400) return `${Math.round(sec / 3600)}h ago`;
    return `${Math.round(sec / 86400)}d ago`;
  } catch {
    return iso.slice(0, 16);
  }
}

export function ChatHistory({ items }: Props) {
  if (items.length === 0) {
    return (
      <div
        style={{
          padding: "var(--sp-3)",
          color: "var(--text-tertiary)",
          fontSize: "var(--fs-xs)",
          fontStyle: "italic",
        }}
      >
        No past turns yet. Your first DIAGNOSE / PATCH / FEATURE call will
        appear here.
      </div>
    );
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "var(--sp-1)" }}>
      {items.map((it, i) => (
        <div
          key={`${it.ts}-${i}`}
          style={{
            display: "flex",
            flexDirection: "column",
            gap: 2,
            padding: "var(--sp-2)",
            background: "var(--bg-base)",
            border: "1px solid var(--border-subtle)",
            borderRadius: "var(--r-sm, 4px)",
            fontSize: "var(--fs-xs)",
          }}
        >
          <div
            style={{
              display: "flex",
              alignItems: "center",
              gap: "var(--sp-2)",
            }}
          >
            <span
              style={{
                color: _MODE_TONE[it.mode] ?? "var(--text-secondary)",
                fontWeight: 700,
                letterSpacing: "0.08em",
              }}
            >
              {it.mode}
            </span>
            <span style={{ color: "var(--text-tertiary)" }}>{_fmtAgo(it.ts)}</span>
            {it.review_id != null ? (
              <span style={{ color: "var(--text-tertiary)" }}>
                · review #{it.review_id}
              </span>
            ) : null}
            {it.governor_action !== "OK" ? (
              <span style={{ color: "var(--amber, #f0b04d)", marginLeft: "auto" }}>
                {it.governor_action}
              </span>
            ) : null}
          </div>
          <div style={{ color: "var(--text-primary)" }}>
            {it.question_summary || "(no summary)"}
          </div>
          {it.response_summary ? (
            <div style={{ color: "var(--text-secondary)" }}>
              → {it.response_summary}
            </div>
          ) : null}
          {it.outcome && (it.outcome.decision || it.outcome.applied != null) ? (
            <div
              style={{
                color: "var(--text-tertiary)",
                fontSize: "11px",
                marginTop: 2,
              }}
            >
              outcome:{" "}
              {String(it.outcome.decision ?? "—")}
              {it.outcome.tests_passed != null
                ? ` · tests ${it.outcome.tests_passed ? "✓" : "✗"}`
                : ""}
              {it.outcome.applied != null
                ? ` · applied ${it.outcome.applied ? "✓" : "✗"}`
                : ""}
            </div>
          ) : null}
        </div>
      ))}
    </div>
  );
}
