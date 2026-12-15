/**
 * LiveRampPanel — operator-facing per-strategy ramp control.
 *
 * Per pivot plan §P.G. Shows a row per registered strategy with:
 *   - current week (1..4+) and per-trade-risk pct
 *   - START / PAUSE / RESUME / REVERT / OVERRIDE controls
 *   - explicit "PRE-LIVE" state when no `started_at`
 *
 * The panel is destructive-action gentle:
 *   - REVERT and OVERRIDE always reachable.
 *   - START requires no confirmation (the operator already cleared
 *     `PromotionGate` to get here).
 *   - All actions are 1-click; the backend's audit log captures every
 *     state transition for post-hoc review.
 */
import { useState } from "react";
import {
  useRampStatus,
  useRampStart,
  useRampPause,
  useRampResume,
  useRampRevert,
  useRampOverride,
  useRampClearOverride,
} from "../../lib/hooks/useLiveRamp";
import type { RampRow } from "../../types/liveRamp";


export function LiveRampPanel() {
  const status = useRampStatus({ failFast: true });
  const start = useRampStart();
  const pause = useRampPause();
  const resume = useRampResume();
  const revert = useRampRevert();
  const override_ = useRampOverride();
  const clearOverride = useRampClearOverride();

  if (status.isLoading) {
    return (
      <div
        style={{
          padding: "var(--sp-3)",
          color: "var(--text-tertiary)",
          fontSize: "var(--fs-xs)",
        }}
      >
        Loading ramp state…
      </div>
    );
  }
  if (status.error || status.data?.status === "no_ramp") {
    return (
      <div
        style={{
          padding: "var(--sp-3)",
          color: "var(--text-tertiary)",
          fontSize: "var(--fs-xs)",
        }}
      >
        Ramp allocator not running. Start the engine with broker credentials
        configured.
      </div>
    );
  }

  const rows = status.data?.rows ?? [];
  const weekCaps = status.data?.week_caps ?? [];

  const isPending =
    start.isPending
    || pause.isPending
    || resume.isPending
    || revert.isPending
    || override_.isPending
    || clearOverride.isPending;

  return (
    <div
      style={{
        padding: "var(--sp-3)",
        display: "flex",
        flexDirection: "column",
        gap: "var(--sp-2)",
      }}
    >
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "baseline",
        }}
      >
        <div className="label" style={{ color: "var(--text-tertiary)" }}>
          LIVE RAMP — per-strategy 4-week curve
        </div>
        <div
          style={{
            fontSize: "var(--fs-xs)",
            color: "var(--text-tertiary)",
            fontFamily: "var(--font-mono)",
          }}
        >
          weeks: {weekCaps.map((c) => `${(c * 100).toFixed(2)}%`).join(" → ")}
        </div>
      </div>

      {rows.length === 0 ? (
        <div
          style={{
            color: "var(--text-tertiary)",
            fontSize: "var(--fs-xs)",
            padding: "var(--sp-2)",
          }}
        >
          No strategies registered yet.
        </div>
      ) : (
        <table
          style={{
            width: "100%",
            fontSize: "var(--fs-sm)",
            fontFamily: "var(--font-mono)",
            borderCollapse: "separate",
            borderSpacing: 0,
          }}
        >
          <thead>
            <tr style={{ background: "var(--bg-panel-elevated)" }}>
              {[
                "STRATEGY",
                "WEEK",
                "PER-TRADE",
                "STARTED",
                "STATE",
                "ACTIONS",
              ].map((h) => (
                <th
                  key={h}
                  style={{
                    textAlign: h === "ACTIONS" ? "right" : "left",
                    padding: "6px var(--sp-2)",
                    fontSize: "var(--fs-xs)",
                    letterSpacing: "0.06em",
                    color: "var(--text-tertiary)",
                    fontWeight: 600,
                    borderBottom: "1px solid var(--border-default)",
                  }}
                >
                  {h}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((r, i) => (
              <RampRowView
                key={r.strategy_id}
                row={r}
                stripe={i % 2 === 0}
                isPending={isPending}
                onStart={() => start.mutate(r.strategy_id)}
                onPause={() => pause.mutate(r.strategy_id)}
                onResume={() => resume.mutate(r.strategy_id)}
                onRevert={() =>
                  revert.mutate({ strategyId: r.strategy_id, weeks: 1 })
                }
                onOverride={(pct) =>
                  override_.mutate({ strategyId: r.strategy_id, pct })
                }
                onClearOverride={() =>
                  clearOverride.mutate(r.strategy_id)
                }
              />
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}


function RampRowView({
  row,
  stripe,
  isPending,
  onStart,
  onPause,
  onResume,
  onRevert,
  onOverride,
  onClearOverride,
}: {
  row: RampRow;
  stripe: boolean;
  isPending: boolean;
  onStart: () => void;
  onPause: () => void;
  onResume: () => void;
  onRevert: () => void;
  onOverride: (pct: number) => void;
  onClearOverride: () => void;
}) {
  const [overrideInput, setOverrideInput] = useState("");
  const notStarted = !row.started_at;
  const stateLabel = notStarted
    ? "PRE-LIVE"
    : row.paused
    ? "PAUSED"
    : row.override_pct != null
    ? "OVERRIDE"
    : "RAMPING";
  const stateColor = notStarted
    ? "var(--text-tertiary)"
    : row.paused
    ? "var(--amber)"
    : row.override_pct != null
    ? "var(--info, #4a9eff)"
    : "var(--pos)";

  return (
    <tr style={{ background: stripe ? "var(--bg-panel)" : "var(--bg-row-stripe)" }}>
      <td style={cellLeft}>
        <strong>{row.strategy_id}</strong>
      </td>
      <td style={cellRight}>{row.week || "—"}</td>
      <td style={cellRight}>
        {row.current_pct > 0
          ? `${(row.current_pct * 100).toFixed(2)}%`
          : "—"}
      </td>
      <td style={cellLeft}>
        {row.started_at ? row.started_at.slice(0, 10) : "—"}
      </td>
      <td style={cellLeft}>
        <span
          style={{
            color: stateColor,
            fontSize: "var(--fs-xs)",
            fontWeight: 600,
            letterSpacing: "0.08em",
          }}
        >
          {stateLabel}
        </span>
      </td>
      <td style={{ ...cellRight, padding: "6px var(--sp-2)" }}>
        <div
          style={{
            display: "inline-flex",
            gap: 4,
            justifyContent: "flex-end",
            alignItems: "center",
          }}
        >
          {notStarted && (
            <ActionBtn onClick={onStart} disabled={isPending} color="var(--pos)">
              START
            </ActionBtn>
          )}
          {!notStarted && !row.paused && row.override_pct == null && (
            <>
              <ActionBtn onClick={onPause} disabled={isPending} color="var(--amber)">
                PAUSE
              </ActionBtn>
              <ActionBtn onClick={onRevert} disabled={isPending} color="var(--neg)">
                REVERT 1W
              </ActionBtn>
            </>
          )}
          {row.paused && (
            <ActionBtn onClick={onResume} disabled={isPending} color="var(--pos)">
              RESUME
            </ActionBtn>
          )}
          {row.override_pct != null && (
            <ActionBtn
              onClick={onClearOverride}
              disabled={isPending}
              color="var(--text-secondary)"
            >
              CLEAR OVERRIDE
            </ActionBtn>
          )}
          {!notStarted && row.override_pct == null && (
            <span
              style={{
                display: "inline-flex",
                gap: 4,
                alignItems: "center",
              }}
            >
              <input
                type="number"
                step="0.0005"
                min="0.0001"
                max="0.05"
                placeholder="0.0030"
                value={overrideInput}
                onChange={(e) => setOverrideInput(e.target.value)}
                style={{
                  width: 70,
                  padding: "2px 4px",
                  background: "var(--bg-app)",
                  border: "1px solid var(--border-subtle)",
                  color: "var(--text-primary)",
                  fontSize: "var(--fs-xs)",
                  fontFamily: "var(--font-mono)",
                  borderRadius: "var(--r-sm)",
                }}
                aria-label={`override pct for ${row.strategy_id}`}
              />
              <ActionBtn
                onClick={() => {
                  const pct = parseFloat(overrideInput);
                  if (!Number.isNaN(pct) && pct > 0 && pct <= 0.05) {
                    onOverride(pct);
                    setOverrideInput("");
                  }
                }}
                disabled={isPending || !overrideInput}
                color="var(--info, #4a9eff)"
              >
                SET
              </ActionBtn>
            </span>
          )}
        </div>
      </td>
    </tr>
  );
}


function ActionBtn({
  onClick,
  disabled,
  color,
  children,
}: {
  onClick: () => void;
  disabled?: boolean;
  color: string;
  children: React.ReactNode;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      style={{
        padding: "2px 8px",
        background: "transparent",
        color,
        border: `1px solid ${color}`,
        borderRadius: "var(--r-sm)",
        fontSize: "var(--fs-xs)",
        letterSpacing: "0.06em",
        fontWeight: 600,
        fontFamily: "var(--font-mono)",
        cursor: disabled ? "not-allowed" : "pointer",
        opacity: disabled ? 0.5 : 1,
      }}
    >
      {children}
    </button>
  );
}


const cellLeft: React.CSSProperties = {
  textAlign: "left",
  padding: "6px var(--sp-2)",
  whiteSpace: "nowrap",
};

const cellRight: React.CSSProperties = {
  textAlign: "right",
  padding: "6px var(--sp-2)",
  whiteSpace: "nowrap",
};
