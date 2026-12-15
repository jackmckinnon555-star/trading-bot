/**
 * StrategyLabDrawer — list registered strategies, show enabled/disabled
 * state and the operator-relevant track-record summary.
 *
 * Renders:
 *   - active strategies (id, status pill, last-action, sleeve %)
 *   - quick toggle (enable / disable) — calls /api/strategies/{id}/{enable,disable}
 *   - link to existing AlgorithmLabPanel for the param sandbox
 */
import { useEffect, useRef, useState } from "react";
import { Drawer } from "./Drawer";
import { Panel, Pill } from "../primitives";
import { useStrategies } from "../../lib/hooks/useStrategies";
import { AlgorithmLabPanel } from "../domain/AlgorithmLabPanel";
import { EnableStrategyConfirm } from "../dashboard/EnableStrategyConfirm";
import { StrategyDetail } from "../dashboard/StrategyDetail";
import { api } from "../../lib/api";
import { fmtHoldSpan } from "../../lib/format";
import { fireMilestone } from "../../lib/milestones";
import type { StrategySummary } from "../../types/strategies";

export function StrategyLabDrawer({
  open,
  onClose,
}: {
  open: boolean;
  onClose: () => void;
}) {
  const { data, refetch, isLoading } = useStrategies({ failFast: true });
  const strategies = data?.strategies ?? [];
  const [enableTarget, setEnableTarget] = useState<{
    id: string;
    gated: boolean;
  } | null>(null);
  const [detailId, setDetailId] = useState<string | null>(null);

  const requestEnable = (id: string, gated: boolean) => {
    setEnableTarget({ id, gated });
  };

  const disable = async (id: string) => {
    if (!window.confirm(`Disable ${id}?`)) return;
    try {
      await api.post(`/api/strategies/${id}/disable`);
      refetch();
    } catch (e) {
      window.alert(`Failed to disable ${id}: ${(e as Error).message}`);
    }
  };

  return (
    <>
    <EnableStrategyConfirm
      strategyId={enableTarget?.id ?? null}
      isGated={enableTarget?.gated}
      onClose={() => setEnableTarget(null)}
      onSuccess={() => {
        refetch();
        // P.41.C N2 — first strategy enabled fires the strategy-on
        // milestone, anchored to StatusCard so the operator sees
        // where decision events will appear. Drawer is closing;
        // defer slightly so the anchor exists.
        window.setTimeout(() => fireMilestone("strategy-on"), 800);
      }}
    />
    <StrategyDetail
      open={detailId !== null}
      strategyId={detailId}
      onClose={() => setDetailId(null)}
    />
    <Drawer open={open} onClose={onClose} title="Strategy Lab" width={560}>
      <div style={{ display: "flex", flexDirection: "column", gap: "var(--sp-3)" }}>
        <DemoMuteToggle />
        <Panel title="REGISTERED STRATEGIES" flush>
          {isLoading ? (
            <div style={emptyStyle}>Loading…</div>
          ) : strategies.length === 0 ? (
            <div style={emptyStyle}>No strategies registered yet.</div>
          ) : (
            <table
              style={{
                width: "100%",
                fontFamily: "var(--font-mono)",
                fontSize: "var(--fs-xs)",
                borderCollapse: "collapse",
              }}
            >
              <thead>
                <tr style={{ color: "var(--text-tertiary)" }}>
                  <th style={th("left")}>STRATEGY</th>
                  <th style={th("left")}>STATUS</th>
                  <th style={th("right")}>SLEEVE</th>
                  <th style={th("right")}>EMITS</th>
                  <th style={th("right")}> </th>
                </tr>
              </thead>
              <tbody>
                {strategies.map((s) => (
                  <tr
                    key={s.id}
                    style={{ borderTop: "1px solid var(--border-subtle)" }}
                  >
                    <td style={td("left")}>
                      <span style={{ color: "var(--text-primary)", fontWeight: 600 }}>
                        {s.id}
                      </span>
                      <HoldPair strategy={s} />
                    </td>
                    <td style={td("left")}>
                      <Pill
                        variant={s.enabled ? "ok" : "neutral"}
                        dot={s.enabled}
                      >
                        {s.enabled ? "ENABLED" : "DISABLED"}
                      </Pill>
                    </td>
                    <td style={td("right")}>
                      <SleeveSlider
                        strategyId={s.id}
                        value={s.sleeve_pct ?? 0}
                        disabled={!s.enabled}
                        onCommit={() => refetch()}
                      />
                    </td>
                    <td style={td("right")}>{s.health?.n_emitted ?? 0}</td>
                    <td style={td("right")}>
                      <div
                        style={{
                          display: "inline-flex",
                          gap: 4,
                          justifyContent: "flex-end",
                        }}
                      >
                        <button
                          type="button"
                          onClick={() => setDetailId(s.id)}
                          style={toggleBtn}
                          title="Mechanism, citations, capacity, drawdowns"
                          aria-label={`View details for ${s.id}`}
                        >
                          ⓘ details
                        </button>
                        <button
                          type="button"
                          onClick={() =>
                            s.enabled
                              ? disable(s.id)
                              : requestEnable(
                                  s.id,
                                  (s.last_error ?? "").startsWith(
                                    "promotion_gate",
                                  ),
                                )
                          }
                          style={toggleBtn}
                        >
                          {s.enabled ? "disable" : "enable"}
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </Panel>

        <AlgorithmLabPanel />
      </div>
    </Drawer>
    </>
  );
}

const emptyStyle: React.CSSProperties = {
  padding: "var(--sp-4)",
  color: "var(--text-tertiary)",
  fontSize: "var(--fs-xs)",
  textAlign: "center",
};
const th = (align: "left" | "right"): React.CSSProperties => ({
  textAlign: align,
  padding: "6px var(--sp-3)",
  fontSize: "var(--fs-xs)",
  letterSpacing: "0.06em",
  textTransform: "uppercase",
  fontWeight: 500,
});
const td = (align: "left" | "right"): React.CSSProperties => ({
  textAlign: align,
  padding: "5px var(--sp-3)",
  color: "var(--text-secondary)",
});
const toggleBtn: React.CSSProperties = {
  background: "transparent",
  border: "1px solid var(--border-default)",
  color: "var(--text-secondary)",
  fontSize: "var(--fs-xs)",
  padding: "2px 8px",
  fontFamily: "var(--font-mono)",
  cursor: "pointer",
  borderRadius: "var(--r-sm)",
};


/**
 * P.98 C (K4) — the strategy's holding horizon as a DESIGNED / APPLIED pair,
 * from the /api/strategies row (registered_hold_days / applied_hold_cap_days /
 * hold_truncated). An unknown half reads "—" (the applied cap never stands in
 * for an unknown design); CAPPED only when hold_truncated is TRUE. Renders
 * nothing when neither half is known.
 */
function HoldPair({ strategy: s }: { strategy: StrategySummary }) {
  const designed = s.registered_hold_days;
  const applied = s.applied_hold_cap_days;
  if (designed == null && applied == null) return null;
  const truncated = s.hold_truncated === true;
  return (
    <div
      data-testid={`lab-hold-${s.id}`}
      title={
        truncated
          ? "The platform hold cap is shorter than this strategy's designed horizon — new positions exit early."
          : "The strategy's designed holding horizon vs the hold the platform applies to a new position."
      }
      style={{
        color: truncated ? "var(--amber)" : "var(--text-tertiary)",
        fontSize: "10px",
        marginTop: 2,
      }}
    >
      hold designed {daysSpanOrDash(designed)} · applied {daysSpanOrDash(applied)}
      {truncated ? (
        <span style={{ marginLeft: 6 }}>
          <Pill variant="warn">CAPPED</Pill>
        </span>
      ) : null}
    </div>
  );
}

function daysSpanOrDash(days: number | null | undefined): string {
  return typeof days === "number" && Number.isFinite(days) && days > 0
    ? fmtHoldSpan(days * 86_400)
    : "—";
}

/**
 * DemoMuteToggle (P.24, gap U9) — silences MOMENTUM_DEMO entries in the
 * decision feed without disabling the strategy itself. Persists to
 * localStorage and dispatches a window event so DecisionFeed picks up
 * the change immediately.
 */
function DemoMuteToggle() {
  const [muted, setMuted] = useState<boolean>(() => {
    try {
      return localStorage.getItem("tra:mute-demo-strategy") === "1";
    } catch {
      return false;
    }
  });

  useEffect(() => {
    try {
      localStorage.setItem("tra:mute-demo-strategy", muted ? "1" : "0");
    } catch {
      /* ignore */
    }
    window.dispatchEvent(
      new CustomEvent("tra:mute-demo", { detail: { muted } }),
    );
  }, [muted]);

  return (
    <div
      style={{
        display: "flex",
        justifyContent: "space-between",
        alignItems: "center",
        padding: "8px 12px",
        border: "1px solid var(--border-subtle)",
        borderRadius: "var(--r-sm)",
        background: "var(--bg-app)",
      }}
    >
      <div style={{ display: "flex", flexDirection: "column", gap: 2 }}>
        <span
          style={{
            color: "var(--text-primary)",
            fontFamily: "var(--font-mono)",
            fontSize: "var(--fs-xs)",
            letterSpacing: "0.06em",
            textTransform: "uppercase",
            fontWeight: 700,
          }}
        >
          Mute MOMENTUM_DEMO in feed
        </span>
        <span
          style={{
            color: "var(--text-tertiary)",
            fontSize: "10px",
          }}
        >
          Hides demo-strategy decisions from the live feed without disabling.
        </span>
      </div>
      <label
        style={{
          display: "inline-flex",
          alignItems: "center",
          gap: 6,
          cursor: "pointer",
        }}
      >
        <input
          type="checkbox"
          checked={muted}
          onChange={(e) => setMuted(e.target.checked)}
        />
        <span
          style={{
            fontFamily: "var(--font-mono)",
            fontSize: "11px",
            color: muted ? "var(--amber)" : "var(--text-tertiary)",
          }}
        >
          {muted ? "MUTED" : "audible"}
        </span>
      </label>
    </div>
  );
}


// Exported for unit tests (P.72.R server-value re-sync regression pin).
export function SleeveSlider({
  strategyId,
  value,
  disabled,
  onCommit,
}: {
  strategyId: string;
  value: number;
  disabled: boolean;
  onCommit: () => void;
}) {
  const [local, setLocal] = useState<number>(Math.round(value * 100));
  const [busy, setBusy] = useState(false);

  // P.72.R — re-sync `local` only when the SERVER value actually changes.
  // The P.72 version also fired on the busy→false transition, when `value`
  // still held the OLD sleeve (onCommit's refetch is not awaited), so a
  // just-committed slider snapped back to the stale value until the
  // refetch landed. Tracking the last-seen server value also means a
  // background refetch returning an UNCHANGED value never resets a
  // mid-drag thumb, while a genuinely new server value still syncs.
  const lastServerValue = useRef(value);
  useEffect(() => {
    if (value !== lastServerValue.current) {
      lastServerValue.current = value;
      setLocal(Math.round(value * 100));
    }
  }, [value]);

  const commit = async (pct: number) => {
    setBusy(true);
    try {
      await api.post(`/api/strategies/${strategyId}/sleeve/lock`, {
        sleeve_pct: Math.max(0, Math.min(1, pct / 100)),
      });
      onCommit();
    } catch (e) {
      // P.72.R review — revert the thumb to the last-known SERVER value on
      // a failed commit. The ref-guarded sync above fires only when the
      // server value CHANGES, and a failed POST never changes it, so
      // without this reset the slider showed the uncommitted % forever
      // while the real risk-control sleeve stayed put.
      setLocal(Math.round(value * 100));
      window.alert(`Failed to set sleeve for ${strategyId}: ${(e as Error).message}`);
    } finally {
      setBusy(false);
    }
  };

  const maybeCommit = () => {
    if (!disabled && !busy && local !== Math.round(value * 100)) commit(local);
  };

  return (
    <div
      style={{
        display: "inline-flex",
        alignItems: "center",
        gap: 6,
        opacity: disabled ? 0.4 : 1,
      }}
      title={disabled ? "Enable the strategy first" : "Drag to set sleeve %"}
    >
      <input
        type="range"
        min={0}
        max={100}
        step={1}
        value={local}
        disabled={disabled || busy}
        onChange={(e) => setLocal(Number(e.target.value))}
        onMouseUp={maybeCommit}
        onTouchEnd={maybeCommit}
        // P.72.R review — keyboard-only adjustments (Tab focus + arrow
        // keys) fire onChange but never mouseup/touchend, so they were
        // display-only: the % diverged from the server sleeve forever.
        // Commit on Enter and on leaving the control.
        onKeyUp={(e) => {
          if (e.key === "Enter") maybeCommit();
        }}
        onBlur={maybeCommit}
        style={{ width: 80 }}
      />
      <span
        className="num"
        style={{
          color: "var(--text-secondary)",
          minWidth: 32,
          textAlign: "right",
          fontSize: "11px",
        }}
      >
        {local}%
      </span>
    </div>
  );
}
