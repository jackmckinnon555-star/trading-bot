/**
 * EmptyPlaceholder (P.64.B) — a consistent "this is expected-empty, not
 * broken" panel state. Replaces the ad-hoc dashed-border / gray-text empties
 * so a quiet trading day reads as intentional rather than a failure.
 */
import type { ReactNode } from "react";

export interface EmptyPlaceholderProps {
  /** Optional leading glyph/icon (emoji or small SVG). */
  icon?: ReactNode;
  /** Short bold headline, e.g. "No trades yet". */
  headline: string;
  /** One-line secondary explanation of when content will appear. */
  hint?: string;
  /** Min height so the panel doesn't collapse. */
  minHeight?: number;
}

export function EmptyPlaceholder({
  icon,
  headline,
  hint,
  minHeight = 120,
}: EmptyPlaceholderProps) {
  return (
    <div
      role="status"
      style={{
        display: "flex",
        flexDirection: "column",
        alignItems: "center",
        justifyContent: "center",
        gap: "var(--sp-1)",
        minHeight,
        padding: "var(--sp-4)",
        textAlign: "center",
        border: "1px dashed var(--border-subtle)",
        borderRadius: "var(--r-sm)",
      }}
    >
      {icon != null && (
        <div style={{ fontSize: "var(--fs-lg)", opacity: 0.7 }} aria-hidden>
          {icon}
        </div>
      )}
      <div
        style={{
          fontSize: "var(--fs-sm)",
          fontWeight: 700,
          color: "var(--text-secondary)",
        }}
      >
        {headline}
      </div>
      {hint && (
        <div style={{ fontSize: "var(--fs-xs)", color: "var(--text-tertiary)" }}>
          {hint}
        </div>
      )}
    </div>
  );
}
