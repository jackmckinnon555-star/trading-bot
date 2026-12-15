/**
 * TimeMachineDrawer — operator-facing time-machine slider (P.29).
 *
 * Lets the operator slide back over the last 7 days at 30-min
 * granularity and inspect engine_state at any past moment. Reads
 * `/api/timemachine/snapshot?ts=ISO` and renders the snapshot's
 * payload. The "What changed?" toggle expands a `/api/timemachine/diff`
 * fetch comparing the chosen timestamp to now.
 */
import { useMemo, useState } from "react";
import { Drawer } from "./Drawer";
import { Pill } from "../primitives";
import {
  useTimeMachineDiff,
  useTimeMachineSnapshot,
} from "../../lib/hooks/useTimeMachine";


export interface TimeMachineDrawerProps {
  open: boolean;
  onClose: () => void;
}


export function TimeMachineDrawer({ open, onClose }: TimeMachineDrawerProps) {
  // Default: 1h ago. Slider range = last 7 days.
  const nowMs = useMemo(() => Date.now(), [open]);
  const [tsMs, setTsMs] = useState<number>(() => Date.now() - 60 * 60 * 1000);
  const [showDiff, setShowDiff] = useState(false);

  // P.72 — the drawer stays MOUNTED (only `open` toggles), so `showDiff`
  // and `tsMs` persisted across close/reopen; reopening with the diff
  // previously expanded immediately re-fired the /timemachine/diff fetch.
  // P.72.R — reset SYNCHRONOUSLY during render (the "adjust state when a
  // prop changes" pattern) instead of in a [open] effect: the effect ran a
  // commit late, so the snapshot query mounted with the previous session's
  // stale tsMs — one wasted fetch + a brief flash of the old snapshot.
  // Setting state during render makes React re-render before commit, so
  // the stale query key never subscribes.
  const [wasOpen, setWasOpen] = useState(open);
  if (open !== wasOpen) {
    setWasOpen(open);
    if (open) {
      setShowDiff(false);
      setTsMs(Date.now() - 60 * 60 * 1000);
    }
  }

  const tsIso = useMemo(() => new Date(tsMs).toISOString(), [tsMs]);
  const nowIso = useMemo(() => new Date(nowMs).toISOString(), [nowMs]);

  // P.72.R review — the drawer stays mounted in AppFrame, so gate BOTH
  // queries on `open` (passing "" disables the snapshot hook): the
  // snapshot otherwise fetched on every app load even if the operator
  // never opened Time Machine, and a diff left expanded kept refetching
  // after close until the next reopen reset it.
  const { data: snapshot } = useTimeMachineSnapshot(open ? tsIso : "");
  const { data: diff } = useTimeMachineDiff(tsIso, nowIso, {
    enabled: open && showDiff,
  });

  const minMs = nowMs - 7 * 24 * 60 * 60 * 1000;
  const maxMs = nowMs;

  const minutesAgo = Math.round((nowMs - tsMs) / 60_000);
  const hoursAgo = (minutesAgo / 60).toFixed(1);

  return (
    <Drawer open={open} onClose={onClose} title="Time Machine" width={720}>
      <div
        style={{
          display: "flex",
          flexDirection: "column",
          gap: "var(--sp-3)",
          padding: "var(--sp-3)",
          fontFamily: "var(--font-mono)",
        }}
      >
        <div
          style={{
            fontSize: "var(--fs-xs)",
            color: "var(--text-tertiary)",
            lineHeight: 1.4,
          }}
        >
          Replay engine state from the last 7 days. Slide to any past
          moment and inspect the snapshot's payload + audit overlay
          for that window.
        </div>

        {/* Time selector */}
        <div
          style={{
            display: "flex",
            flexDirection: "column",
            gap: 6,
            border: "1px solid var(--border-subtle)",
            borderRadius: "var(--r-sm)",
            padding: "var(--sp-2)",
          }}
        >
          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
            }}
          >
            <span
              style={{
                fontSize: "10px",
                color: "var(--text-tertiary)",
                letterSpacing: "0.10em",
              }}
            >
              SELECTED TIMESTAMP
            </span>
            <span
              style={{
                fontSize: "12px",
                color: "var(--text-primary)",
              }}
            >
              {new Date(tsMs).toLocaleString()} ({hoursAgo}h ago)
            </span>
          </div>
          <input
            type="range"
            min={minMs}
            max={maxMs}
            step={30 * 60 * 1000} /* 30 min */
            value={tsMs}
            onChange={(e) => setTsMs(Number(e.target.value))}
            aria-label="Time slider"
            style={{ width: "100%" }}
          />
          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              fontSize: "10px",
              color: "var(--text-tertiary)",
            }}
          >
            <span>7d ago</span>
            <span>now</span>
          </div>
          {/* Quick-jump pills */}
          <div style={{ display: "flex", gap: 4, flexWrap: "wrap" }}>
            {[
              { label: "30m", offset: 30 * 60 * 1000 },
              { label: "1h", offset: 60 * 60 * 1000 },
              { label: "6h", offset: 6 * 60 * 60 * 1000 },
              { label: "24h", offset: 24 * 60 * 60 * 1000 },
              { label: "3d", offset: 3 * 24 * 60 * 60 * 1000 },
              { label: "7d", offset: 7 * 24 * 60 * 60 * 1000 },
            ].map((q) => (
              <button
                key={q.label}
                type="button"
                onClick={() => setTsMs(nowMs - q.offset)}
                style={{
                  background: "transparent",
                  border: "1px solid var(--border-subtle)",
                  color: "var(--text-secondary)",
                  fontFamily: "var(--font-mono)",
                  fontSize: "10px",
                  padding: "2px 8px",
                  cursor: "pointer",
                }}
              >
                ‹ {q.label}
              </button>
            ))}
          </div>
        </div>

        {/* Snapshot payload */}
        <Section title="STATE AT TIMESTAMP">
          {!snapshot ? (
            <Empty>Loading…</Empty>
          ) : snapshot.status === "no_snapshot" ? (
            <Empty>
              No snapshot available for this timestamp. Snapshots
              capture every 30 minutes; try a different time.
            </Empty>
          ) : (
            <div>
              <div
                style={{
                  display: "flex",
                  gap: 8,
                  fontSize: "var(--fs-xs)",
                  color: "var(--text-secondary)",
                  marginBottom: 6,
                }}
              >
                <Pill variant="ok" dot>
                  {snapshot.snapshot?.kind ?? "unknown"}
                </Pill>
                <span style={{ color: "var(--text-tertiary)" }}>
                  source: {snapshot.snapshot?.source}
                </span>
                <span style={{ color: "var(--text-tertiary)" }}>
                  ts: {snapshot.snapshot?.ts}
                </span>
              </div>
              <pre
                style={{
                  fontSize: "10px",
                  color: "var(--text-secondary)",
                  whiteSpace: "pre-wrap",
                  wordBreak: "break-all",
                  maxHeight: 240,
                  overflow: "auto",
                  padding: 6,
                  background: "var(--bg-app)",
                  borderRadius: "var(--r-sm)",
                  margin: 0,
                }}
              >
                {JSON.stringify(snapshot.snapshot?.payload ?? {}, null, 2)}
              </pre>
              {snapshot.audit_overlay_count !== undefined ? (
                <div
                  style={{
                    fontSize: "10px",
                    color: "var(--text-tertiary)",
                    marginTop: 4,
                  }}
                >
                  {snapshot.audit_overlay_count} audit row
                  {snapshot.audit_overlay_count === 1 ? "" : "s"} in
                  overlay window
                </div>
              ) : null}
            </div>
          )}
        </Section>

        {/* Diff */}
        <button
          type="button"
          onClick={() => setShowDiff((v) => !v)}
          style={{
            background: "transparent",
            border: "1px solid var(--border-subtle)",
            color: "var(--text-primary)",
            fontFamily: "var(--font-mono)",
            fontSize: "11px",
            padding: "6px 12px",
            cursor: "pointer",
            alignSelf: "flex-start",
          }}
        >
          {showDiff ? "▼ HIDE DIFF" : "▶ WHAT CHANGED SINCE THEN?"}
        </button>

        {showDiff && diff ? (
          <Section title="STATE DELTA: SELECTED → NOW">
            {diff.status === "no_snapshot" ? (
              <Empty>No snapshots in this window.</Empty>
            ) : (
              <pre
                style={{
                  fontSize: "10px",
                  color: "var(--text-secondary)",
                  whiteSpace: "pre-wrap",
                  wordBreak: "break-all",
                  maxHeight: 320,
                  overflow: "auto",
                  padding: 6,
                  background: "var(--bg-app)",
                  borderRadius: "var(--r-sm)",
                  margin: 0,
                }}
              >
                {JSON.stringify(
                  {
                    added: diff.added,
                    removed: diff.removed,
                    changed: diff.changed,
                    audit_count: diff.audit_rows?.length ?? 0,
                  },
                  null,
                  2,
                )}
              </pre>
            )}
          </Section>
        ) : null}

        <div
          style={{
            fontSize: "10px",
            color: "var(--text-tertiary)",
            fontStyle: "italic",
            lineHeight: 1.5,
            borderTop: "1px solid var(--border-subtle)",
            paddingTop: 6,
          }}
        >
          Snapshot retention: 30-min granularity for 365 days, then
          drop. The "Replay from here" sandbox button is a P.29+ item.
        </div>
      </div>
    </Drawer>
  );
}


function Section({
  title,
  children,
}: {
  title: string;
  children: React.ReactNode;
}) {
  return (
    <div
      style={{
        display: "flex",
        flexDirection: "column",
        gap: 4,
        border: "1px solid var(--border-subtle)",
        borderRadius: "var(--r-sm)",
        padding: "var(--sp-2)",
      }}
    >
      <div
        style={{
          fontFamily: "var(--font-mono)",
          fontSize: "10px",
          letterSpacing: "0.10em",
          color: "var(--text-tertiary)",
          textTransform: "uppercase",
          fontWeight: 700,
          marginBottom: 2,
        }}
      >
        {title}
      </div>
      {children}
    </div>
  );
}


function Empty({ children }: { children: React.ReactNode }) {
  return (
    <div
      style={{
        padding: "var(--sp-3)",
        color: "var(--text-tertiary)",
        fontSize: "var(--fs-xs)",
        textAlign: "center",
      }}
    >
      {children}
    </div>
  );
}
