/**
 * AuditDiffPanel (P.41.E E10) — engine_state diff between two audit-row
 * timestamps.
 *
 * Operator workflow:
 *   1. In AuditLogPanel, shift-click any row → first anchor selected
 *   2. Shift-click another row → diff side panel opens
 *
 * Reuses `useTimeMachineDiff(from, to)` which wraps the existing
 * `/api/timemachine/diff` endpoint (P.27.A). Backend already returns
 * `{added, removed, changed}` — this component just renders it.
 */
import { useTimeMachineDiff } from "../../lib/hooks/useTimeMachine";

interface Props {
  ts_from: string | null;
  ts_to: string | null;
  onClose: () => void;
}

function shortJson(v: unknown): string {
  if (v == null) return "null";
  if (typeof v === "string") return v.length > 60 ? v.slice(0, 60) + "…" : v;
  if (typeof v === "number" || typeof v === "boolean") return String(v);
  try {
    const s = JSON.stringify(v);
    return s.length > 60 ? s.slice(0, 60) + "…" : s;
  } catch {
    return "<unserializable>";
  }
}

export function AuditDiffPanel({ ts_from, ts_to, onClose }: Props) {
  // Sort timestamps so `from` < `to` regardless of click order.
  let f = ts_from;
  let t = ts_to;
  if (f && t && new Date(f).getTime() > new Date(t).getTime()) {
    [f, t] = [t, f];
  }

  const sameMoment = !!(f && t && f === t);

  const { data, error, isLoading } = useTimeMachineDiff(
    sameMoment ? null : f,
    sameMoment ? null : t,
  );

  if (!ts_from || !ts_to) return null;

  if (sameMoment) {
    return (
      <aside
        role="complementary"
        aria-label="Same audit moment selected"
        style={{
          marginTop: "var(--sp-2)",
          padding: "var(--sp-3)",
          background: "var(--bg-app)",
          border: "1px solid var(--amber)",
          borderLeftWidth: 3,
          borderRadius: "var(--r-sm)",
          fontFamily: "var(--font-mono)",
          fontSize: "var(--fs-xs)",
          display: "flex",
          flexDirection: "column",
          gap: "var(--sp-2)",
        }}
      >
        <div style={{ color: "var(--amber)", fontWeight: 700, letterSpacing: "0.06em", textTransform: "uppercase", fontSize: "10px" }}>
          Same moment selected
        </div>
        <div style={{ color: "var(--text-secondary)" }}>
          You picked two audit rows that share the same timestamp
          ({(f ?? "").slice(11, 19)}). Pick a different row to compare.
        </div>
        <div style={{ display: "flex", justifyContent: "flex-end" }}>
          <button
            type="button"
            onClick={onClose}
            style={{
              background: "transparent",
              border: "1px solid var(--border-default)",
              color: "var(--text-secondary)",
              padding: "4px 10px",
              fontFamily: "var(--font-mono)",
              fontSize: "10px",
              borderRadius: "var(--r-sm)",
              cursor: "pointer",
            }}
          >
            Cancel
          </button>
        </div>
      </aside>
    );
  }

  return (
    <aside
      role="complementary"
      aria-label="Engine state diff between two audit moments"
      style={{
        marginTop: "var(--sp-2)",
        padding: "var(--sp-3)",
        background: "var(--bg-app)",
        border: "1px solid var(--cyan)",
        borderLeftWidth: 3,
        borderRadius: "var(--r-sm)",
        fontFamily: "var(--font-mono)",
        fontSize: "var(--fs-xs)",
      }}
    >
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "baseline",
          marginBottom: "var(--sp-2)",
        }}
      >
        <span
          style={{
            color: "var(--cyan)",
            fontWeight: 700,
            letterSpacing: "0.06em",
            textTransform: "uppercase",
            fontSize: "10px",
          }}
        >
          State diff
        </span>
        <button
          type="button"
          onClick={onClose}
          aria-label="Close diff"
          style={{
            background: "transparent",
            border: 0,
            color: "var(--text-tertiary)",
            cursor: "pointer",
            fontFamily: "var(--font-mono)",
            fontSize: "var(--fs-md)",
            padding: 0,
          }}
        >
          ×
        </button>
      </div>

      <div
        style={{
          color: "var(--text-tertiary)",
          marginBottom: "var(--sp-2)",
        }}
      >
        <span>
          {f?.slice(11, 19)} → {t?.slice(11, 19)}
        </span>
      </div>

      {isLoading ? (
        <div style={{ color: "var(--text-tertiary)" }}>Loading diff…</div>
      ) : error ? (
        <div style={{ color: "var(--neg)" }}>
          Failed to load diff: {(error as Error).message}
        </div>
      ) : !data || data.status !== "ok" ? (
        <div style={{ color: "var(--text-tertiary)" }}>
          No snapshot available between these moments. Time-machine
          snapshots run every 30min — pick rows further apart.
        </div>
      ) : (
        <DiffBody data={data} />
      )}
    </aside>
  );
}

function DiffBody({
  data,
}: {
  data: import("../../lib/hooks/useTimeMachine").TimeMachineDiffResponse;
}) {
  const added = data.added ?? {};
  const removed = data.removed ?? {};
  const changed = data.changed ?? {};
  const auditRows = data.audit_rows ?? [];

  const addedEntries = Object.entries(added);
  const removedEntries = Object.entries(removed);
  const changedEntries = Object.entries(changed);

  const totalDiffs =
    addedEntries.length + removedEntries.length + changedEntries.length;

  if (totalDiffs === 0 && auditRows.length === 0) {
    return (
      <div style={{ color: "var(--text-tertiary)" }}>
        No engine_state changes between these moments.
      </div>
    );
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
      {changedEntries.length > 0 && (
        <DiffGroup
          label="CHANGED"
          color="var(--amber)"
          count={changedEntries.length}
        >
          {changedEntries.map(([k, v]) => (
            <div
              key={k}
              style={{
                display: "grid",
                gridTemplateColumns: "auto 1fr",
                gap: 6,
                padding: "2px 0",
              }}
            >
              <span
                style={{
                  color: "var(--text-tertiary)",
                  fontWeight: 600,
                }}
              >
                {k}
              </span>
              <span style={{ color: "var(--text-secondary)" }}>
                <span style={{ color: "var(--neg)" }}>
                  {shortJson(v.from)}
                </span>
                {"  →  "}
                <span style={{ color: "var(--pos)" }}>{shortJson(v.to)}</span>
              </span>
            </div>
          ))}
        </DiffGroup>
      )}
      {addedEntries.length > 0 && (
        <DiffGroup
          label="ADDED"
          color="var(--pos)"
          count={addedEntries.length}
        >
          {addedEntries.map(([k, v]) => (
            <div
              key={k}
              style={{
                display: "grid",
                gridTemplateColumns: "auto 1fr",
                gap: 6,
                padding: "2px 0",
              }}
            >
              <span
                style={{
                  color: "var(--text-tertiary)",
                  fontWeight: 600,
                }}
              >
                {k}
              </span>
              <span style={{ color: "var(--pos)" }}>{shortJson(v)}</span>
            </div>
          ))}
        </DiffGroup>
      )}
      {removedEntries.length > 0 && (
        <DiffGroup
          label="REMOVED"
          color="var(--neg)"
          count={removedEntries.length}
        >
          {removedEntries.map(([k, v]) => (
            <div
              key={k}
              style={{
                display: "grid",
                gridTemplateColumns: "auto 1fr",
                gap: 6,
                padding: "2px 0",
              }}
            >
              <span
                style={{
                  color: "var(--text-tertiary)",
                  fontWeight: 600,
                }}
              >
                {k}
              </span>
              <span style={{ color: "var(--neg)" }}>{shortJson(v)}</span>
            </div>
          ))}
        </DiffGroup>
      )}
      {auditRows.length > 0 && (
        <DiffGroup
          label="AUDIT EVENTS BETWEEN"
          color="var(--cyan)"
          count={auditRows.length}
        >
          {auditRows.slice(0, 50).map((r) => (
            <div
              key={r.id}
              style={{
                display: "grid",
                gridTemplateColumns: "60px 1fr",
                gap: 6,
                padding: "1px 0",
                fontSize: "10px",
              }}
            >
              <span style={{ color: "var(--text-tertiary)" }}>
                {r.ts ? r.ts.slice(11, 19) : "—"}
              </span>
              <span style={{ color: "var(--text-secondary)" }}>
                <strong style={{ color: "var(--text-primary)" }}>
                  {r.action}
                </strong>
              </span>
            </div>
          ))}
          {auditRows.length > 50 && (
            <div style={{ color: "var(--text-tertiary)", fontSize: "10px" }}>
              + {auditRows.length - 50} more not shown
            </div>
          )}
        </DiffGroup>
      )}
    </div>
  );
}

function DiffGroup({
  label,
  color,
  count,
  children,
}: {
  label: string;
  color: string;
  count: number;
  children: React.ReactNode;
}) {
  return (
    <section>
      <header
        style={{
          color,
          fontSize: "10px",
          letterSpacing: "0.06em",
          fontWeight: 700,
          textTransform: "uppercase",
          marginBottom: 2,
        }}
      >
        {label} ({count})
      </header>
      <div style={{ paddingLeft: 6 }}>{children}</div>
    </section>
  );
}
