/**
 * ProgressBar — used for "ADAPTIVE LEARNING 0/300" on PaperTradingPage and
 * the simulator run progress.
 *
 * Renders the bar plus an optional label. Indeterminate mode shows a
 * shimmering stripe (also used for "optimizer running" state).
 */
import type { ReactNode } from "react";

export interface ProgressBarProps {
  /** Current value. Ignored when indeterminate=true. */
  value?: number;
  max?: number;
  label?: ReactNode;
  /** Right-aligned ratio text, e.g. "0/300" or "67%". Auto when omitted. */
  caption?: ReactNode;
  variant?: "default" | "warn" | "ok" | "err";
  indeterminate?: boolean;
  height?: number;
  className?: string;
}

const variantColor: Record<NonNullable<ProgressBarProps["variant"]>, string> = {
  default: "var(--cyan)",
  warn: "var(--amber)",
  ok: "var(--pos)",
  err: "var(--neg)",
};

export function ProgressBar({
  value = 0,
  max = 100,
  label,
  caption,
  variant = "default",
  indeterminate = false,
  height = 6,
  className,
}: ProgressBarProps) {
  const pct = indeterminate
    ? 100
    : max > 0
    ? Math.min(100, Math.max(0, (value / max) * 100))
    : 0;
  const autoCap = indeterminate ? "" : `${value}/${max}`;
  const fill = variantColor[variant];

  return (
    <div
      className={["progress", className].filter(Boolean).join(" ")}
      style={{ display: "flex", flexDirection: "column", gap: 4 }}
    >
      {(label !== undefined || caption !== undefined || !indeterminate) && (
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            fontSize: "var(--fs-xs)",
            color: "var(--text-tertiary)",
            letterSpacing: "0.04em",
          }}
        >
          <span>{label}</span>
          <span style={{ fontVariantNumeric: "tabular-nums" }}>
            {caption ?? autoCap}
          </span>
        </div>
      )}
      <div
        role="progressbar"
        aria-valuemin={0}
        aria-valuemax={max}
        aria-valuenow={indeterminate ? undefined : value}
        aria-busy={indeterminate || undefined}
        style={{
          height,
          background: "var(--bg-row-stripe)",
          borderRadius: height / 2,
          overflow: "hidden",
          position: "relative",
        }}
      >
        <div
          style={{
            width: `${pct}%`,
            height: "100%",
            background: fill,
            transition: indeterminate
              ? undefined
              : `width var(--t-base) var(--ease)`,
            opacity: indeterminate ? 0.5 : 1,
          }}
        />
      </div>
    </div>
  );
}
