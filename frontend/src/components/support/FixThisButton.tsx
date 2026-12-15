/**
 * FixThisButton — generalized "🤖 Fix this" affordance (P.41.C N5).
 *
 * Click → opens SupportDrawer pre-filled with a context-aware request.
 *
 * Use cases:
 *   - Toast errors (replaces the inline button in ToastSystem)
 *   - PanelError fallbacks
 *   - DataHealthModal "agent troubleshoot" affordance
 *   - Audit chain corruption banners
 *
 * Wire pattern: dispatches the existing `tra:open-drawer` event so it
 * inherits the AppFrame's drawer state machinery, plus a sibling
 * `tra:support-prefill` event that SupportDrawer listens for to fill
 * the textarea on mount.
 */

export interface FixThisContext {
  source:
    | "panel-error"
    | "toast"
    | "data-health"
    | "audit-anomaly"
    | "manual";
  /** Endpoint that failed (for toast/panel-error). */
  endpoint?: string;
  /** HTTP status code if applicable. */
  status?: number;
  /** Free-form description (single line). */
  message?: string;
}

export function buildFixRequestText(ctx: FixThisContext): string {
  const parts: string[] = [];
  if (ctx.source === "panel-error") parts.push("A dashboard panel errored:");
  if (ctx.source === "toast") parts.push("A toast surfaced an error:");
  if (ctx.source === "data-health") parts.push("Data health check failed:");
  if (ctx.source === "audit-anomaly") parts.push("Audit chain anomaly:");
  if (ctx.source === "manual") parts.push("Diagnose:");
  if (ctx.endpoint) parts.push(`endpoint=${ctx.endpoint}`);
  if (ctx.status != null) parts.push(`status=${ctx.status}`);
  if (ctx.message) parts.push(`message="${ctx.message}"`);
  parts.push(
    "Diagnose the root cause and propose a patch (or auto-apply in DEMO).",
  );
  return parts.join(" ");
}

export interface FixThisButtonProps {
  context: FixThisContext;
  size?: "sm" | "md";
  variant?: "filled" | "outline";
  label?: string;
}

export function FixThisButton({
  context,
  size = "sm",
  variant = "outline",
  label = "🤖 Fix this",
}: FixThisButtonProps) {
  const handle = () => {
    const requestText = buildFixRequestText(context);
    window.dispatchEvent(
      new CustomEvent("tra:open-drawer", {
        detail: { drawer: "support" },
      }),
    );
    // SupportDrawer listens for this event to prefill its textarea.
    window.dispatchEvent(
      new CustomEvent("tra:support-prefill", { detail: { requestText } }),
    );
  };

  const padY = size === "sm" ? "2px" : "4px";
  const padX = size === "sm" ? "8px" : "12px";
  const fs = size === "sm" ? "var(--fs-xs)" : "var(--fs-sm)";

  const filled = variant === "filled";
  const bg = filled ? "var(--cyan, #4ad6ff)" : "transparent";
  const fg = filled ? "var(--bg-base)" : "var(--cyan, #4ad6ff)";

  return (
    <button
      type="button"
      onClick={handle}
      title="Hand this off to the support agent"
      style={{
        display: "inline-flex",
        alignItems: "center",
        gap: 4,
        padding: `${padY} ${padX}`,
        background: bg,
        color: fg,
        border: "1px solid var(--cyan, #4ad6ff)",
        fontSize: fs,
        fontWeight: 600,
        borderRadius: "var(--r-sm)",
        cursor: "pointer",
        whiteSpace: "nowrap",
      }}
    >
      {label}
    </button>
  );
}
