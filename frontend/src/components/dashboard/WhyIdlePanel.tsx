/**
 * WhyIdlePanel (P.63.B) — answers the operator's #1 question at a glance:
 * "why isn't the bot trading right now?"
 *
 * Renders ONLY when the health summary carries a derived `idle_reason`
 * (paused / kill_switch / breaker / engine_down / market_closed /
 * all_locked). When the bot is actively trading, `idle_reason` is null
 * and this renders nothing.
 */
import { Pill } from "../primitives";
import { useHealthSummary } from "../../lib/hooks/useHealthSummary";

// Each reason → glyph, tone, short label, and where to fix it (if anywhere).
const REASON_META: Record<
  string,
  { label: string; tone: "warn" | "err" | "info"; remedy?: string }
> = {
  paused: { label: "Paused", tone: "warn", remedy: "Press Resume in the Status card." },
  kill_switch: {
    label: "Kill switch",
    tone: "err",
    remedy: "Clear & start from the Status card, or clear the kill flag in Settings.",
  },
  breaker: { label: "Daily-loss breaker", tone: "err" },
  engine_down: { label: "Engine down", tone: "err" },
  market_closed: { label: "Market closed", tone: "info" },
  // P.76 — "all locked" means every strategy has been locked out ($0) after a
  // poor record. It keeps shadow-trading the validation book and re-unlocks by
  // re-proving an edge, so the amber "Not trading" reads as expected, not broken.
  all_locked: {
    label: "All locked",
    tone: "warn",
    remedy:
      "Every strategy is locked out ($0) after a poor record. Each keeps shadow-trading the validation book and re-unlocks automatically once it re-proves a positive edge.",
  },
};

export function WhyIdlePanel() {
  const { data, error } = useHealthSummary();
  if (error || !data) return null;
  const reason = data.idle_reason;
  if (!reason) return null;

  const meta = REASON_META[reason] ?? { label: reason, tone: "warn" as const };
  const accent =
    meta.tone === "err"
      ? "var(--neg)"
      : meta.tone === "info"
      ? "var(--cyan)"
      : "var(--amber)";

  return (
    <div
      role="status"
      data-testid="why-idle-panel"
      style={{
        display: "flex",
        alignItems: "center",
        gap: "var(--sp-3)",
        padding: "10px 14px",
        background:
          meta.tone === "err"
            ? "rgba(255,77,77,0.12)"
            : meta.tone === "info"
            ? "rgba(80,180,220,0.10)"
            : "rgba(231,167,33,0.10)",
        border: `1px solid ${accent}`,
        borderLeftWidth: 3,
        borderRadius: "var(--r-sm)",
        fontSize: "var(--fs-xs)",
        color: "var(--text-secondary)",
        fontFamily: "var(--font-mono)",
      }}
    >
      <Pill variant={meta.tone} dot>
        {meta.label}
      </Pill>
      <span style={{ flex: 1, lineHeight: 1.45 }}>
        <strong style={{ color: accent }}>Not trading right now.</strong>{" "}
        {data.idle_detail}
        {meta.remedy && (
          <span style={{ color: "var(--text-tertiary)", marginLeft: 6 }}>
            {meta.remedy}
          </span>
        )}
      </span>
    </div>
  );
}
