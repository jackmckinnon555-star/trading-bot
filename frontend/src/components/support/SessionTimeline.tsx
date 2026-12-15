/**
 * P.41.A.3 — Live timeline for an agent session.
 *
 * Renders the events log as a vertical, top-down stream. Each event
 * is one row: emoji + tool name (or text/system marker) + collapsible
 * details + duration. Auto-scrolls to bottom while the session is
 * active.
 *
 * Polled (not WS-streamed yet) via `useSession(id)`. P.41.B will
 * add WS streaming via the AGENT_STREAM topic.
 */
import { useEffect, useMemo, useRef, useState } from "react";

import type {
  AgentSessionEvent,
  AgentSessionRow,
} from "../../types/api";

interface Props {
  session: AgentSessionRow;
}

const _ICON: Record<string, string> = {
  read_file: "📖",
  write_file: "✏️",
  apply_diff: "✏️",
  search_codebase: "🔍",
  run_pytest: "🧪",
  run_tsc: "🧪",
  run_vitest: "🧪",
  get_audit_recent: "📋",
  get_health_tasks: "🩺",
  build_installer: "📦",
  soft_reload: "🔄",
  finish: "✅",
};

function _eventIcon(evt: AgentSessionEvent): string {
  if (evt.kind === "session_started") return "🚀";
  if (evt.kind === "session_finished") {
    if (evt.status === "fixed") return "✅";
    if (evt.status === "needs_operator") return "⚠️";
    return "🛑";
  }
  if (evt.kind === "assistant_text") return "🧠";
  if (evt.kind === "tokens_update") return "💰";
  if (evt.kind === "tool_call" || evt.kind === "tool_result") {
    return _ICON[evt.tool ?? ""] ?? "🔧";
  }
  return "•";
}

function _statusTone(status?: AgentSessionRow["status"]): string {
  if (status === "fixed") return "var(--pos, #5dd6a4)";
  if (status === "active") return "var(--cyan, #4ad6ff)";
  if (status === "needs_operator") return "var(--amber, #f0b04d)";
  return "var(--neg, #f86571)";
}

export function SessionTimeline({ session }: Props) {
  const events = session.events ?? [];
  const containerRef = useRef<HTMLDivElement | null>(null);
  const [autoScroll, setAutoScroll] = useState(true);

  // Auto-scroll to bottom while active + autoScroll enabled
  useEffect(() => {
    if (!autoScroll) return;
    if (session.status !== "active") return;
    const el = containerRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [events.length, autoScroll, session.status]);

  // Pair tool_call + tool_result by call_id so we can fold them into one row.
  const rows = useMemo(() => _foldEvents(events), [events]);

  return (
    <section
      style={{
        display: "flex",
        flexDirection: "column",
        gap: "var(--sp-2)",
      }}
    >
      <header
        style={{
          display: "flex",
          alignItems: "center",
          gap: "var(--sp-2)",
          padding: "var(--sp-2)",
          background: "var(--bg-base)",
          border: `1px solid ${_statusTone(session.status)}`,
          borderRadius: "var(--r-sm, 4px)",
        }}
      >
        <span
          style={{
            fontWeight: 700,
            letterSpacing: "0.12em",
            color: _statusTone(session.status),
            fontSize: "var(--fs-xs)",
          }}
        >
          SESSION #{session.id} · {session.status.toUpperCase()}
        </span>
        <span style={{ color: "var(--text-tertiary)", fontSize: "11px" }}>
          {session.tool_calls_made} tool calls · ${session.cost_usd.toFixed(3)} ·{" "}
          {session.elapsed_s.toFixed(1)}s
        </span>
        {session.summary ? (
          <span
            style={{
              marginLeft: "auto",
              fontSize: "var(--fs-xs)",
              color: "var(--text-secondary)",
              maxWidth: 300,
              overflow: "hidden",
              textOverflow: "ellipsis",
              whiteSpace: "nowrap",
            }}
            title={session.summary}
          >
            {session.summary}
          </span>
        ) : null}
      </header>

      {events.length === 0 ? (
        <div
          style={{
            padding: "var(--sp-3)",
            textAlign: "center",
            color: "var(--text-tertiary)",
            fontSize: "var(--fs-xs)",
            fontStyle: "italic",
          }}
        >
          {session.status === "active"
            ? "Waiting for first tool call…"
            : "No events recorded for this session."}
        </div>
      ) : (
        <div
          ref={containerRef}
          style={{
            display: "flex",
            flexDirection: "column",
            gap: "var(--sp-1)",
            maxHeight: 480,
            overflowY: "auto",
            paddingRight: 4,
          }}
        >
          {rows.map((row, i) => (
            <TimelineRow key={i} row={row} />
          ))}
        </div>
      )}

      {session.status === "active" ? (
        <label
          style={{
            display: "inline-flex",
            alignItems: "center",
            gap: 6,
            color: "var(--text-tertiary)",
            fontSize: "11px",
          }}
        >
          <input
            type="checkbox"
            checked={autoScroll}
            onChange={(e) => setAutoScroll(e.target.checked)}
          />
          auto-scroll
        </label>
      ) : null}
    </section>
  );
}

// ─── helpers ──────────────────────────────────────────────────────

interface _FoldedRow {
  evt: AgentSessionEvent;
  result?: AgentSessionEvent;
}

function _foldEvents(events: AgentSessionEvent[]): _FoldedRow[] {
  const rows: _FoldedRow[] = [];
  const byCallId: Record<string, _FoldedRow> = {};
  for (const e of events) {
    if (e.kind === "tool_call" && e.call_id) {
      const r: _FoldedRow = { evt: e };
      rows.push(r);
      byCallId[e.call_id] = r;
    } else if (e.kind === "tool_result" && e.call_id) {
      const owner = byCallId[e.call_id];
      if (owner) {
        owner.result = e;
      } else {
        rows.push({ evt: e });
      }
    } else {
      rows.push({ evt: e });
    }
  }
  return rows;
}

function TimelineRow({ row }: { row: _FoldedRow }) {
  const [open, setOpen] = useState(false);
  const e = row.evt;
  const r = row.result;

  if (e.kind === "session_started") {
    return (
      <_SimpleLine icon="🚀" tone="var(--cyan)">
        Session started
      </_SimpleLine>
    );
  }
  if (e.kind === "session_finished") {
    return (
      <_SimpleLine icon={_eventIcon(e)} tone={_statusTone(e.status as any)}>
        Session finished — {e.status} {e.summary ? `· ${e.summary}` : ""}
      </_SimpleLine>
    );
  }
  if (e.kind === "assistant_text") {
    return (
      <div
        style={{
          padding: "6px var(--sp-2)",
          background: "var(--bg-base)",
          border: "1px solid var(--border-subtle)",
          borderRadius: "var(--r-sm, 4px)",
          fontSize: "var(--fs-xs)",
          color: "var(--text-secondary)",
          fontStyle: "italic",
          whiteSpace: "pre-wrap",
        }}
      >
        🧠 {e.text}
      </div>
    );
  }
  if (e.kind === "tokens_update") {
    return (
      <_SimpleLine icon="💰" tone="var(--text-tertiary)">
        Tokens used: {e.used}
      </_SimpleLine>
    );
  }

  // tool_call (paired with tool_result via _foldEvents)
  const toolName = e.tool ?? "?";
  const args = e.args ? JSON.stringify(e.args) : "";
  const ok = r?.ok ?? null;
  const dur = r?.duration_ms;
  const preview = r?.preview;

  return (
    <div
      style={{
        background: "var(--bg-base)",
        border: "1px solid var(--border-subtle)",
        borderRadius: "var(--r-sm, 4px)",
        fontSize: "var(--fs-xs)",
        fontFamily: "var(--font-mono)",
      }}
    >
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        style={{
          display: "flex",
          alignItems: "center",
          gap: "var(--sp-2)",
          width: "100%",
          padding: "6px var(--sp-2)",
          background: "transparent",
          border: "none",
          color: "var(--text-primary)",
          cursor: "pointer",
          textAlign: "left",
        }}
      >
        <span style={{ fontSize: "14px" }}>{_eventIcon(e)}</span>
        <span style={{ fontWeight: 700 }}>{toolName}</span>
        <span
          style={{
            color: "var(--text-tertiary)",
            maxWidth: 360,
            overflow: "hidden",
            textOverflow: "ellipsis",
            whiteSpace: "nowrap",
          }}
        >
          {args.length > 60 ? args.slice(0, 60) + "…" : args}
        </span>
        <span style={{ marginLeft: "auto", color: "var(--text-tertiary)" }}>
          {ok === null ? "…" : ok ? "✓" : "✗"}
          {typeof dur === "number" ? ` ${dur}ms` : ""}
        </span>
      </button>
      {open ? (
        <div
          style={{
            padding: "0 var(--sp-2) var(--sp-2)",
            color: "var(--text-secondary)",
            fontSize: "11px",
            display: "flex",
            flexDirection: "column",
            gap: 4,
          }}
        >
          {args ? (
            <pre
              style={{
                margin: 0,
                padding: 6,
                background: "rgba(0,0,0,0.18)",
                borderRadius: "var(--r-sm, 4px)",
                whiteSpace: "pre-wrap",
                wordBreak: "break-all",
              }}
            >
              {args}
            </pre>
          ) : null}
          {preview ? (
            <pre
              style={{
                margin: 0,
                padding: 6,
                background: "rgba(0,0,0,0.18)",
                borderRadius: "var(--r-sm, 4px)",
                whiteSpace: "pre-wrap",
                wordBreak: "break-all",
                color: ok ? "var(--text-secondary)" : "var(--neg)",
              }}
            >
              {preview}
            </pre>
          ) : null}
          {r?.error ? (
            <div style={{ color: "var(--neg, #f86571)" }}>error: {r.error}</div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

function _SimpleLine({
  icon,
  tone,
  children,
}: {
  icon: string;
  tone: string;
  children: React.ReactNode;
}) {
  return (
    <div
      style={{
        display: "flex",
        alignItems: "center",
        gap: "var(--sp-2)",
        padding: "6px var(--sp-2)",
        background: "var(--bg-base)",
        border: "1px solid var(--border-subtle)",
        borderRadius: "var(--r-sm, 4px)",
        fontSize: "var(--fs-xs)",
        color: tone,
      }}
    >
      <span style={{ fontSize: "14px" }}>{icon}</span>
      <span>{children}</span>
    </div>
  );
}
