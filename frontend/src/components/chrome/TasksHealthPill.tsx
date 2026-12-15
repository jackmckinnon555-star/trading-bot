/**
 * TasksHealthPill — header pill that shows live status of all
 * lifespan periodic tasks. Click opens a tooltip listing each task
 * with its last-heartbeat-age + alive/dead state.
 *
 * P.38 — gives the operator a one-glance "is the engine internally
 * healthy" indicator without opening the audit drawer or
 * `/api/health/tasks` directly.
 */
import { useState } from "react";
import { useHealthTasks } from "../../lib/hooks/useLearning";
import { summarizeTasks, taskTone } from "../../lib/taskHealth";

export function TasksHealthPill() {
  const { data, error } = useHealthTasks();
  const [open, setOpen] = useState(false);

  if (error || !data || data.status !== "ok") {
    return null;
  }
  // P.101 review 19 — counts only the loops running THIS session, turns red
  // on any dead real-money safety loop, and amber when a loop keeps
  // running but its last cycle failed (it read green before).
  const summary = summarizeTasks(data.tasks);
  const { alive, total, tone } = summary;
  const nErr = summary.erroring.length;
  const nStarting = summary.starting.length;
  const color =
    tone === "ok"
      ? "var(--pos)"
      : tone === "warn"
      ? "var(--amber)"
      : "var(--neg)";
  const dot = tone === "ok" ? "🟢" : tone === "warn" ? "🟡" : "🔴";

  return (
    <div style={{ position: "relative" }}>
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        title={
          `${alive}/${total} periodic loops alive` +
          (nErr ? `, ${nErr} reporting an error` : "") +
          (nStarting ? `, ${nStarting} starting (no beat yet in this run)` : "") +
          (summary.deadSafety.length
            ? ` - safety loop down: ${summary.deadSafety.map((t) => t.name).join(", ")}`
            : "")
        }
        aria-label={`${alive} of ${total} backend tasks alive${nErr ? `, ${nErr} with errors` : ""}`}
        style={{
          display: "inline-flex",
          alignItems: "center",
          gap: 4,
          background: "transparent",
          border: `1px solid ${color}`,
          color,
          padding: "2px 8px",
          fontSize: "var(--fs-xs)",
          fontFamily: "var(--font-mono)",
          fontWeight: 600,
          letterSpacing: "0.06em",
          borderRadius: "var(--r-sm)",
          cursor: "pointer",
        }}
      >
        <span style={{ fontSize: 9 }}>{dot}</span>
        {alive}/{total} TASKS
        {nErr ? <span data-testid="tasks-pill-errors">· {nErr} ERR</span> : null}
      </button>
      {open ? (
        <div
          role="dialog"
          aria-label="Periodic tasks status"
          style={{
            position: "absolute",
            top: "100%",
            right: 0,
            marginTop: 4,
            minWidth: 280,
            background: "var(--bg-panel)",
            border: "1px solid var(--border-default)",
            borderRadius: "var(--r-sm)",
            padding: "var(--sp-2)",
            zIndex: 50,
            fontFamily: "var(--font-mono)",
            fontSize: "var(--fs-xs)",
            boxShadow: "0 4px 12px rgba(0,0,0,0.4)",
          }}
        >
          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              alignItems: "baseline",
              marginBottom: 4,
              paddingBottom: 4,
              borderBottom: "1px solid var(--border-subtle)",
              color: "var(--text-tertiary)",
              letterSpacing: "0.06em",
              textTransform: "uppercase",
            }}
          >
            <span>Periodic loops</span>
            <button
              type="button"
              onClick={() => setOpen(false)}
              aria-label="Close"
              style={{
                background: "transparent",
                border: "none",
                color: "var(--text-tertiary)",
                fontSize: "var(--fs-xs)",
                cursor: "pointer",
              }}
            >
              ✕
            </button>
          </div>
          <ul style={{ listStyle: "none", margin: 0, padding: 0 }}>
            {summary.running.map((t) => {
              const tt = taskTone(t);
              return (
                <li
                  key={t.name}
                  style={{
                    padding: "3px 0",
                    color:
                      tt === "err"
                        ? "var(--neg)"
                        : tt === "warn"
                        ? "var(--amber)"
                        : tt === "starting"
                        ? "var(--text-tertiary)"
                        : "var(--text-secondary)",
                  }}
                >
                  <div style={{ display: "flex", justifyContent: "space-between" }}>
                    <span>
                      {t.name}
                      {t.safety ? " ⛨" : ""}
                    </span>
                    <span>
                      {tt === "ok"
                        ? "🟢"
                        : tt === "warn"
                        ? "🟡"
                        : tt === "starting"
                        ? "⚪"
                        : "🔴"}{" "}
                      <span style={{ color: "var(--text-tertiary)" }}>
                        {fmtAge(t.last_heartbeat_ts)}
                      </span>
                    </span>
                  </div>
                  {tt === "starting" ? (
                    <div
                      style={{
                        color: "var(--text-tertiary)",
                        whiteSpace: "normal",
                        paddingLeft: 8,
                      }}
                    >
                      starting - no beat yet since it started (judged dead after its start-up grace)
                    </div>
                  ) : null}
                  {t.last_error ? (
                    <div
                      style={{
                        color: "var(--text-tertiary)",
                        whiteSpace: "normal",
                        paddingLeft: 8,
                      }}
                    >
                      {t.last_error}
                    </div>
                  ) : null}
                </li>
              );
            })}
          </ul>
          {summary.idle.length ? (
            <div
              style={{
                marginTop: 6,
                paddingTop: 4,
                borderTop: "1px solid var(--border-subtle)",
                color: "var(--text-tertiary)",
              }}
            >
              Not running this session:{" "}
              {summary.idle.map((t) => t.name).join(", ")}
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

function fmtAge(ts: string): string {
  if (!ts) return "—";
  const ms = Date.now() - new Date(ts).getTime();
  if (!Number.isFinite(ms) || ms < 0) return "—";
  const s = Math.floor(ms / 1000);
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m`;
  const h = Math.floor(m / 60);
  return `${h}h`;
}
