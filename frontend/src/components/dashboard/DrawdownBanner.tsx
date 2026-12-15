/**
 * DrawdownBanner (P.27.C) — sticky top-of-dashboard alert when the
 * book-level drawdown throttle is active.
 *
 * Three states:
 *   * No active throttle → component renders nothing.
 *   * Throttle active → red/amber banner with the level + current DD
 *     + recovery progress + "Override (operator)" button.
 *   * Recovery pending → amber banner showing "M / N evaluations
 *     remaining before restore".
 *
 * The override button POSTs to `/api/learning/drawdown-recovery-confirm`
 * which restores the pre-throttle sleeves immediately + writes a
 * `DRAWDOWN_RECOVERY_OPERATOR_OVERRIDE` audit row.
 */
import { Pill } from "../primitives";
import {
  useDrawdownRecoveryConfirm,
  useDrawdownStatus,
} from "../../lib/hooks/useLearning";

export function DrawdownBanner() {
  const { data, error } = useDrawdownStatus();
  const recover = useDrawdownRecoveryConfirm();
  if (error || !data || data.status !== "ok") return null;
  if (data.active_level == null) return null;

  const dd = data.current_dd_pct;
  const ddStr = `${(dd * 100).toFixed(2)}%`;
  const tone =
    data.active_level === "DRAWDOWN_KILL"
      ? "err"
      : data.active_level === "DRAWDOWN_THROTTLE_25PCT"
      ? "err"
      : "warn";
  const accent = tone === "err" ? "var(--neg)" : "var(--amber)";
  const recoveryEvals = data.consecutive_recovery_evals ?? 0;
  const recoveryNeeded = data.recovery_required ?? 5;

  const handleOverride = () => {
    if (recover.isPending) return;
    if (
      !window.confirm(
        `Override the active drawdown throttle (${data.active_level})?\n\n` +
          `This restores the pre-throttle strategy budgets immediately. Use only when ` +
          `you believe the drawdown was driven by a transient event ` +
          `(broker glitch, single bad print).`,
      )
    ) {
      return;
    }
    const reason = window.prompt("Optional: brief reason for the override.") ?? "";
    recover.mutate({ reason: reason || undefined });
  };

  return (
    <div
      role="alert"
      style={{
        display: "flex",
        alignItems: "center",
        gap: "var(--sp-3)",
        padding: "10px 14px",
        background:
          tone === "err"
            ? "rgba(255,77,77,0.12)"
            : "rgba(231,167,33,0.10)",
        border: `1px solid ${accent}`,
        borderLeftWidth: 3,
        borderRadius: "var(--r-sm)",
        fontSize: "var(--fs-xs)",
        color: "var(--text-secondary)",
        fontFamily: "var(--font-mono)",
      }}
    >
      <Pill variant={tone} dot>
        {data.active_level.replace("DRAWDOWN_", "")}
      </Pill>
      <span style={{ flex: 1 }}>
        Book-level drawdown <strong style={{ color: accent }}>{ddStr}</strong>{" "}
        from peak{" "}
        <span className="num">${data.peak_combined_pnl.toFixed(2)}</span>.
        {data.active_level === "DRAWDOWN_KILL"
          ? " KILL switch engaged + 7-day lockout."
          : " All strategy budgets auto-scaled down."}
        {recoveryEvals > 0 && (
          <span style={{ color: "var(--text-tertiary)", marginLeft: 8 }}>
            Recovery {recoveryEvals}/{recoveryNeeded} evals.
          </span>
        )}
      </span>
      <button
        type="button"
        onClick={handleOverride}
        disabled={recover.isPending}
        style={pillBtn(accent)}
        title="Operator override — restore pre-throttle strategy budgets immediately"
      >
        {recover.isPending ? "…" : "Override"}
      </button>
    </div>
  );
}

function pillBtn(color: string): React.CSSProperties {
  return {
    padding: "3px 12px",
    background: "transparent",
    color,
    border: `1px solid ${color}`,
    fontSize: "10px",
    letterSpacing: "0.10em",
    fontWeight: 700,
    fontFamily: "var(--font-mono)",
    borderRadius: "var(--r-sm)",
    textTransform: "uppercase",
    cursor: "pointer",
  };
}
