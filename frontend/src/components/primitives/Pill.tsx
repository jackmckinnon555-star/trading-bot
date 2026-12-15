/**
 * Pill — small status chip. Wraps the .chip CSS class with a strict variant
 * union so callers can't drift into bespoke colors.
 *
 * Variants map to LinkedIn-screenshot semantics:
 *   ok    → green (CONNECTED, LIVE, FILLED, TARGET_HIT)
 *   warn  → amber (LEARNING, WEAK, PAUSED, RECONNECTING)
 *   err   → red   (KILLED, STOP_HIT, REJECTED, DISCONNECTED)
 *   info  → cyan  (PING, INFO, NOTIFY)
 *   neutral → gray (default)
 */
import type { ReactNode } from "react";

export type PillVariant = "ok" | "warn" | "err" | "info" | "neutral";

export interface PillProps {
  variant?: PillVariant;
  children: ReactNode;
  /** Optional dot indicator on the left. */
  dot?: boolean;
  className?: string;
  title?: string;
}

const dotColor: Record<PillVariant, string> = {
  ok: "var(--pos)",
  warn: "var(--amber)",
  err: "var(--neg)",
  info: "var(--cyan)",
  neutral: "var(--text-tertiary)",
};

export function Pill({
  variant = "neutral",
  children,
  dot = false,
  className,
  title,
}: PillProps) {
  const variantClass = variant === "neutral" ? "" : `chip--${variant}`;
  return (
    <span
      className={["chip", variantClass, className].filter(Boolean).join(" ")}
      title={title}
      role="status"
    >
      {dot && (
        <span
          aria-hidden
          style={{
            width: 6,
            height: 6,
            borderRadius: "50%",
            background: dotColor[variant],
            display: "inline-block",
          }}
        />
      )}
      {children}
    </span>
  );
}
