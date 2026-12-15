/**
 * OpenIncidentsList (P.99 INC-5) — the open incident ledger, each row with a
 * Resolve action.
 *
 * Incidents stayed OPEN until the operator resolved them, and no screen had a
 * way to do that: the status badge only showed a count. Some incidents now
 * resolve themselves (a failed close that later went through). The rest,
 * unexpected restarts in particular, need a person to look and say so. A
 * short note is required because the resolution is saved to the audit log.
 */
import { useState } from "react";

import {
  useIncidents,
  useResolveIncident,
  type IncidentRow,
} from "../../lib/hooks/useOps";

const ACTION_LABELS: Record<string, string> = {
  PROCESS_RESTART_UNEXPECTED: "App restarted unexpectedly",
  TRADE_CLOSE_FAILED: "A close didn't go through",
  RECONCILED_ORPHAN_READOPTED: "Position re-adopted from the broker",
  LOCAL_BACKUP_FAILED: "Database backup failed",
  DATA_FEED_DEGRADED: "Market data degraded",
  STRATEGY_TICK_STALLED: "Strategy loop stalled",
  LIVE_BROKER_READ_STALLED: "Live account unreadable",
  WIRING_GAP_CRITICAL: "A safety control isn't attached",
};

const CAUSE_LABELS: Record<string, string> = {
  pc_restarted_or_lost_power: "the PC restarted or lost power",
  app_process_died: "the app stopped while the PC stayed on",
};

function actionLabel(action: string): string {
  const known = ACTION_LABELS[action];
  if (known) return known;
  const words = action.replaceAll("_", " ").toLowerCase();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

function detailOf(row: IncidentRow): string | null {
  const p = row.last_payload ?? {};
  const cause = typeof p.cause === "string" ? CAUSE_LABELS[p.cause] : undefined;
  if (cause) return `Last time: ${cause}`;
  if (typeof p.symbol === "string" && p.symbol) return p.symbol;
  return null;
}

function stamp(iso: string | null): string {
  if (!iso) return "—";
  const d = new Date(/Z|[+-]\d{2}:?\d{2}$/.test(iso) ? iso : `${iso}Z`);
  if (Number.isNaN(d.getTime())) return "—";
  return d.toLocaleString([], {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

const noteStyle = {
  color: "var(--text-tertiary)",
  fontSize: "var(--fs-xs)",
} as const;

const buttonStyle = {
  background: "var(--bg-panel-elevated, transparent)",
  border: "1px solid var(--border-subtle)",
  borderRadius: "var(--r-sm)",
  color: "var(--text-primary)",
  cursor: "pointer",
  fontSize: "var(--fs-xs)",
  padding: "2px 8px",
} as const;

export function OpenIncidentsList({
  limit = 20,
  compact = false,
}: {
  limit?: number;
  compact?: boolean;
}) {
  const incidents = useIncidents({ status: "OPEN", limit });
  if (incidents.isError) {
    return (
      <div style={noteStyle}>
        The incident ledger isn't available on this instance.
      </div>
    );
  }
  if (incidents.isLoading) {
    return <div style={noteStyle}>Loading incidents…</div>;
  }
  const rows = incidents.data?.incidents ?? [];
  if (rows.length === 0) {
    return <div style={noteStyle}>No open incidents.</div>;
  }
  return (
    <ul
      aria-label="Open incidents"
      style={{ listStyle: "none", margin: 0, padding: 0, display: "grid", gap: 6 }}
    >
      {rows.map((row) => (
        <IncidentItem key={row.id} row={row} compact={compact} />
      ))}
    </ul>
  );
}

function IncidentItem({ row, compact }: { row: IncidentRow; compact: boolean }) {
  const [open, setOpen] = useState(false);
  const [note, setNote] = useState("");
  const resolve = useResolveIncident();
  const trimmed = note.trim();
  const detail = detailOf(row);

  const submit = () => {
    if (!trimmed || resolve.isPending) return;
    resolve.mutate(
      { id: row.id, note: trimmed },
      {
        onSuccess: () => {
          setOpen(false);
          setNote("");
        },
      },
    );
  };

  const cancel = () => {
    setOpen(false);
    setNote("");
    resolve.reset();
  };

  return (
    <li style={{ borderTop: "1px solid var(--border-subtle)", paddingTop: 6 }}>
      <div
        style={{
          display: "flex",
          flexWrap: "wrap",
          gap: 8,
          alignItems: "baseline",
          justifyContent: "space-between",
        }}
      >
        <span style={{ minWidth: 0 }}>
          <span
            style={{
              color: row.severity === "CRITICAL" ? "var(--neg)" : "var(--amber)",
              fontWeight: 600,
            }}
          >
            {actionLabel(row.action)}
          </span>
          <span style={noteStyle}>
            {" "}
            · seen {row.count}× · last {stamp(row.last_seen)}
          </span>
        </span>
        {!open ? (
          <button
            type="button"
            onClick={() => setOpen(true)}
            aria-label={`Resolve incident ${row.id}`}
            style={buttonStyle}
          >
            Resolve
          </button>
        ) : null}
      </div>
      {detail && !compact ? <div style={noteStyle}>{detail}</div> : null}
      {detail && compact ? (
        <div style={{ ...noteStyle, fontSize: "10px" }}>{detail}</div>
      ) : null}
      {open ? (
        <div style={{ display: "grid", gap: 4, marginTop: 4 }}>
          <label htmlFor={`resolve-note-${row.id}`} style={noteStyle}>
            What did you check? (saved to the audit log)
          </label>
          <textarea
            id={`resolve-note-${row.id}`}
            value={note}
            onChange={(e) => setNote(e.target.value)}
            rows={2}
            maxLength={2000}
            style={{
              background: "var(--bg-base)",
              border: "1px solid var(--border-subtle)",
              borderRadius: "var(--r-sm)",
              color: "var(--text-primary)",
              font: "inherit",
              padding: 4,
              resize: "vertical",
            }}
          />
          <div style={{ display: "flex", gap: 6 }}>
            <button
              type="button"
              onClick={submit}
              disabled={!trimmed || resolve.isPending}
              style={buttonStyle}
            >
              {resolve.isPending ? "Resolving…" : "Mark resolved"}
            </button>
            <button
              type="button"
              onClick={cancel}
              style={{ ...buttonStyle, border: "none", color: "var(--text-tertiary)" }}
            >
              Cancel
            </button>
          </div>
          {resolve.isError ? (
            <div role="alert" style={{ color: "var(--neg)", fontSize: "var(--fs-xs)" }}>
              Couldn't resolve it. Try again.
            </div>
          ) : null}
        </div>
      ) : null}
    </li>
  );
}
