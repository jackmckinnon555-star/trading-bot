/**
 * TaskHealthPanel (P.41.E E3) — surfaces per-loop heartbeat status from
 * `/api/health/tasks` so dead periodic tasks become visible.
 *
 * Each row: task name, last-heartbeat age, expected interval, status dot.
 *   green  — alive (the backend's own rule), last cycle clean
 *   amber  — alive, but its last cycle reported an error (shown below it)
 *   red    — not alive
 *   grey   — not running this session (a row left from an earlier run)
 *
 * P.101 review 19 — driven by the backend's `alive` (it recomputed liveness
 * here with no 120 s floor, so fast loops read dead while the API said
 * alive) and by `last_error`, which neither view showed.
 *
 * Pre-P.41.E F3, four loops never bumped their heartbeats and showed
 * dishonestly red here. After F3 wired all 10 loops, this panel is the
 * single most-honest view of "is the bot actually self-improving?".
 */
import { useQuery } from "@tanstack/react-query";
import { Pill } from "../primitives";
import { api } from "../../lib/api";
import { summarizeTasks, taskTone, type TaskTone } from "../../lib/taskHealth";
import type { HealthTaskRow } from "../../types/api";

type TaskHealth = HealthTaskRow;

interface TasksResponse {
  status: "ok" | "unwired";
  tasks: TaskHealth[];
}

function ageSeconds(ts: string | null): number {
  if (!ts) return Number.POSITIVE_INFINITY;
  try {
    return Math.max(0, (Date.now() - Date.parse(ts)) / 1000);
  } catch {
    return Number.POSITIVE_INFINITY;
  }
}

function fmtAge(s: number): string {
  if (!Number.isFinite(s)) return "—";
  if (s < 60) return `${Math.floor(s)}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m`;
  if (s < 86400) return `${(s / 3600).toFixed(1)}h`;
  return `${(s / 86400).toFixed(1)}d`;
}

function fmtInterval(s: number): string {
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m`;
  if (s < 86400) return `${Math.floor(s / 3600)}h`;
  return `${Math.floor(s / 86400)}d`;
}

function statusFor(t: TaskHealth): TaskTone {
  return taskTone(t);
}

export function TaskHealthPanel() {
  const { data, error, isLoading } = useQuery<TasksResponse>({
    queryKey: ["health", "tasks"],
    queryFn: () => api.get<TasksResponse>("/api/health/tasks"),
    staleTime: 30_000,
    refetchInterval: 60_000,
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: false,
    retry: 0,
  });

  if (isLoading) {
    return (
      <SectionShell>
        <div style={{ color: "var(--text-tertiary)", fontSize: "var(--fs-xs)" }}>
          Loading…
        </div>
      </SectionShell>
    );
  }
  if (error || !data || data.status !== "ok") {
    return (
      <SectionShell>
        <div style={{ color: "var(--text-tertiary)", fontSize: "var(--fs-xs)" }}>
          Heartbeat repo not yet wired.
        </div>
      </SectionShell>
    );
  }
  if (!data.tasks.length) {
    return (
      <SectionShell>
        <div style={{ color: "var(--text-tertiary)", fontSize: "var(--fs-xs)" }}>
          No periodic tasks reported. Loops may still be in boot-delay window.
        </div>
      </SectionShell>
    );
  }

  // Sort: dead first (operator wants problems on top), then by name
  const sorted = [...data.tasks].sort((a, b) => {
    const sa = statusFor(a);
    const sb = statusFor(b);
    if (sa !== sb) {
      const order = { err: 0, warn: 1, starting: 2, ok: 3, idle: 4 } as const;
      return order[sa] - order[sb];
    }
    return a.name.localeCompare(b.name);
  });

  const summary = summarizeTasks(data.tasks);
  const aliveN = summary.alive;
  const totalN = summary.total;

  return (
    <SectionShell>
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          marginBottom: "var(--sp-2)",
        }}
      >
        <span
          style={{
            color: "var(--text-tertiary)",
            fontSize: "var(--fs-xs)",
            letterSpacing: "0.06em",
            textTransform: "uppercase",
          }}
        >
          Task heartbeats
        </span>
        <Pill variant={summary.tone} dot>
          {aliveN}/{totalN} alive
          {summary.erroring.length ? ` · ${summary.erroring.length} with errors` : ""}
        </Pill>
      </div>
      <div
        role="table"
        style={{
          display: "grid",
          gridTemplateColumns: "1fr auto auto auto",
          gap: "4px 12px",
          fontSize: "var(--fs-xs)",
          fontFamily: "var(--font-mono)",
        }}
      >
        <div role="row" style={hdrStyle}>
          Task
        </div>
        <div role="row" style={hdrStyle}>
          Age
        </div>
        <div role="row" style={hdrStyle}>
          Cycle
        </div>
        <div role="row" style={hdrStyle}>
          Status
        </div>
        {sorted.map((t) => {
          const tone = statusFor(t);
          const accent =
            tone === "ok"
              ? "var(--pos)"
              : tone === "warn"
              ? "var(--amber)"
              : tone === "idle" || tone === "starting"
              ? "var(--text-tertiary)"
              : "var(--neg)";
          return (
            <FragmentRow
              key={t.name}
              name={t.safety ? `${t.name} ⛨` : t.name}
              age={fmtAge(ageSeconds(t.last_heartbeat_ts))}
              cycle={fmtInterval(t.expected_interval_s)}
              tone={tone}
              accent={accent}
              note={
                tone === "idle"
                  ? "not running this session"
                  : tone === "starting"
                  ? "starting - no beat yet since it started (judged dead after its start-up grace)"
                  : t.last_error ?? null
              }
            />
          );
        })}
      </div>
    </SectionShell>
  );
}

function FragmentRow({
  name,
  age,
  cycle,
  tone,
  accent,
  note,
}: {
  name: string;
  age: string;
  cycle: string;
  tone: TaskTone;
  accent: string;
  note?: string | null;
}) {
  return (
    <>
      <div role="cell" style={{ color: "var(--text-secondary)" }}>
        {name}
      </div>
      <div role="cell" style={{ color: accent, textAlign: "right" }} className="num">
        {age}
      </div>
      <div role="cell" style={{ color: "var(--text-tertiary)", textAlign: "right" }} className="num">
        {cycle}
      </div>
      <div role="cell" style={{ textAlign: "right" }}>
        <span
          aria-label={tone}
          style={{
            display: "inline-block",
            width: 8,
            height: 8,
            borderRadius: "50%",
            background: accent,
          }}
        />
      </div>
      {note ? (
        <div
          role="cell"
          data-testid="task-note"
          style={{
            gridColumn: "1 / -1",
            color:
              tone === "idle" || tone === "starting" ? "var(--text-tertiary)" : accent,
            whiteSpace: "normal",
            paddingLeft: 8,
            marginTop: -2,
          }}
        >
          {note}
        </div>
      ) : null}
    </>
  );
}

function SectionShell({ children }: { children: React.ReactNode }) {
  return (
    <div
      style={{
        marginTop: "var(--sp-3)",
        padding: "var(--sp-3)",
        border: "1px solid var(--border-subtle)",
        borderRadius: "var(--r-sm)",
        background: "var(--bg-app)",
      }}
    >
      {children}
    </div>
  );
}

const hdrStyle: React.CSSProperties = {
  color: "var(--text-tertiary)",
  textTransform: "uppercase",
  letterSpacing: "0.06em",
  fontSize: "10px",
  fontWeight: 600,
};
