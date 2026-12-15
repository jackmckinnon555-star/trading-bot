/**
 * PendingReviewPanel — HITL queue UI for one strategy.
 *
 * Per pivot plan §T1.D / §P.13.3. Lists PENDING review rows with their
 * rationale + confidence + decision-window countdown. Approve / Reject
 * buttons fire `/api/pending-review/{id}/decide`; the orchestrator picks
 * up APPROVED rows on its next tick.
 *
 * Empty state: "No proposals awaiting review."
 * Backend down: graceful degradation via React Query failFast retry=0.
 */
import { useEffect, useState } from "react";
import {
  useDecideReview,
  usePendingReview,
} from "../../lib/hooks/usePendingReview";
import type { PendingReviewItem } from "../../types/pendingReview";

interface Props {
  strategyId?: string;
  /** P.101 B3 — render nothing unless something is awaiting review (the
   *  dashboard mount: an empty queue shouldn't take up space). */
  hideWhenEmpty?: boolean;
}

export function PendingReviewPanel({ strategyId, hideWhenEmpty = false }: Props) {
  const list = usePendingReview({ strategyId, failFast: true });
  const decide = useDecideReview();
  const [reasonByRow, setReasonByRow] = useState<Record<number, string>>({});

  if (hideWhenEmpty && (list.data?.items ?? []).length === 0) {
    return null;
  }

  if (list.isLoading) {
    return (
      <div
        style={{
          padding: "var(--sp-3)",
          color: "var(--text-tertiary)",
          fontSize: "var(--fs-xs)",
        }}
      >
        Loading review queue…
      </div>
    );
  }
  if (list.error && (list.data?.items ?? []).length === 0) {
    return (
      <div
        style={{
          padding: "var(--sp-3)",
          color: "var(--text-tertiary)",
          fontSize: "var(--fs-xs)",
        }}
      >
        Waiting for backend…
      </div>
    );
  }

  const items = list.data?.items ?? [];
  if (items.length === 0) {
    return (
      <div
        style={{
          padding: "var(--sp-3)",
          color: "var(--text-tertiary)",
          fontSize: "var(--fs-xs)",
        }}
      >
        No proposals awaiting review.
      </div>
    );
  }

  return (
    <div
      style={{
        display: "flex",
        flexDirection: "column",
        gap: "var(--sp-2)",
        padding: "var(--sp-3)",
      }}
    >
      <div
        className="label"
        style={{
          color: "var(--text-tertiary)",
          letterSpacing: "0.08em",
          marginBottom: 4,
        }}
      >
        AWAITING REVIEW · {items.length}
      </div>
      {items.map((it) => (
        <ReviewRow
          key={it.id}
          item={it}
          reason={reasonByRow[it.id] ?? ""}
          onReasonChange={(r) =>
            setReasonByRow((prev) => ({ ...prev, [it.id]: r }))
          }
          onApprove={() =>
            decide.mutate({
              id: it.id,
              decision: "APPROVE",
              reason: reasonByRow[it.id] || undefined,
            })
          }
          onReject={() =>
            decide.mutate({
              id: it.id,
              decision: "REJECT",
              reason: reasonByRow[it.id] || undefined,
            })
          }
          isPending={decide.isPending}
        />
      ))}
    </div>
  );
}

function ReviewRow({
  item,
  reason,
  onReasonChange,
  onApprove,
  onReject,
  isPending,
}: {
  item: PendingReviewItem;
  reason: string;
  onReasonChange: (r: string) => void;
  onApprove: () => void;
  onReject: () => void;
  isPending: boolean;
}) {
  // P.72 — re-render each second so the countdown + the `expired` gate
  // (which disables Approve/Reject) track real time. Before, `remaining`
  // was computed only at render, so it advanced in ~15s jumps whenever
  // usePendingReview refetched and the disable could lag reality by ~15s.
  const [, forceTick] = useState(0);
  useEffect(() => {
    const id = setInterval(() => forceTick((n) => n + 1), 1000);
    return () => clearInterval(id);
  }, []);

  const remaining = remainingSeconds(item.decision_window_until);
  const expired = remaining <= 0;
  return (
    <div
      style={{
        background: "var(--bg-panel-elevated)",
        border: "1px solid var(--border-default)",
        borderRadius: "var(--r-sm)",
        padding: "var(--sp-2)",
        display: "flex",
        flexDirection: "column",
        gap: 6,
      }}
    >
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          fontFamily: "var(--font-mono)",
          fontSize: "var(--fs-sm)",
        }}
      >
        <span>
          <strong>{item.symbol}</strong>{" "}
          <span
            style={{
              color: item.side === "BUY" ? "var(--pos)" : "var(--neg)",
              fontWeight: 600,
              letterSpacing: "0.06em",
            }}
          >
            {item.side}
          </span>{" "}
          <span
            style={{ color: "var(--text-tertiary)", fontSize: "var(--fs-xs)" }}
          >
            · {item.strategy_id}
          </span>
          {item.mode && (
            <span
              title={`Proposed in ${item.mode} mode. It is only submitted if the engine is still in ${item.mode} when approved.`}
              style={{
                marginLeft: 6,
                color: item.mode === "LIVE" ? "var(--neg)" : "var(--text-tertiary)",
                fontSize: "var(--fs-xs)",
                letterSpacing: "0.06em",
              }}
            >
              {item.mode}
            </span>
          )}
        </span>
        <span
          style={{
            color: "var(--text-tertiary)",
            fontSize: "var(--fs-xs)",
            letterSpacing: "0.04em",
          }}
        >
          conf {fmtConfidence(item.confidence)} ·{" "}
          <span style={{ color: expired ? "var(--neg)" : "var(--amber)" }}>
            {fmtRemaining(remaining)}
          </span>
        </span>
      </div>
      {item.rationale && (
        <div
          style={{
            fontSize: "var(--fs-xs)",
            color: "var(--text-secondary)",
            lineHeight: 1.5,
            fontFamily: "var(--font-mono)",
          }}
        >
          {item.rationale}
        </div>
      )}
      <textarea
        value={reason}
        onChange={(e) => onReasonChange(e.target.value)}
        placeholder="optional decision note"
        rows={1}
        style={{
          background: "var(--bg-app)",
          border: "1px solid var(--border-subtle)",
          color: "var(--text-primary)",
          padding: "4px 6px",
          fontSize: "var(--fs-xs)",
          fontFamily: "var(--font-mono)",
          borderRadius: "var(--r-sm)",
          resize: "vertical",
        }}
      />
      <div style={{ display: "flex", gap: 6, justifyContent: "flex-end" }}>
        <button
          type="button"
          onClick={onReject}
          disabled={isPending || expired}
          style={btnStyle("var(--neg)")}
        >
          REJECT
        </button>
        <button
          type="button"
          onClick={onApprove}
          disabled={isPending || expired}
          style={btnStyle("var(--pos)")}
        >
          APPROVE
        </button>
      </div>
    </div>
  );
}

function btnStyle(color: string): React.CSSProperties {
  return {
    padding: "4px 12px",
    background: "transparent",
    color,
    border: `1px solid ${color}`,
    borderRadius: "var(--r-sm)",
    fontSize: "var(--fs-xs)",
    letterSpacing: "0.08em",
    fontWeight: 600,
    fontFamily: "var(--font-mono)",
    cursor: "pointer",
  };
}

// Exported for unit tests (P.72.R timezone-parse regression pin).
export function remainingSeconds(iso: string): number {
  if (!iso) return 0;
  // P.72.R — the backend serializes decision_window_until as a
  // TIMEZONE-NAIVE UTC timestamp (no trailing 'Z' / offset). JS Date.parse
  // interprets a no-offset date-time as LOCAL time, so the countdown was off
  // by the operator's UTC offset — every pending row rendered as already
  // expired for operators east of UTC (Approve/Reject permanently disabled),
  // and stayed actionable too long west of UTC. Treat a bare timestamp as UTC.
  const hasZone = /[Zz]$|[+-]\d\d:?\d\d$/.test(iso);
  const t = Date.parse(hasZone ? iso : iso + "Z");
  if (Number.isNaN(t)) return 0;
  return Math.floor((t - Date.now()) / 1000);
}

function fmtRemaining(s: number): string {
  if (s <= 0) return "expired";
  const m = Math.floor(s / 60);
  const r = s % 60;
  return `${m}m ${String(r).padStart(2, "0")}s left`;
}

function fmtConfidence(c: number | null): string {
  if (c == null) return "—";
  return c.toFixed(2);
}
