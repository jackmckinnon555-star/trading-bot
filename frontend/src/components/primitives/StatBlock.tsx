/**
 * StatBlock — single KPI cell.
 *
 * Layout: small uppercase label on top, big tabular value, optional sub
 * (e.g. delta vs prior period). Color is sign-derived unless overridden.
 *
 * Used heavily in the KPI strip on AnalyticsPage and in the "scorecard" row
 * on PaperTradingPage. 24+ instances live across the dashboard, so this MUST
 * stay layout-stable: width is content-driven, not absolute.
 */
import type { ReactNode } from "react";
import { signClass } from "../../lib/format";

export type StatTone = "auto" | "pos" | "neg" | "neutral" | "warn" | "info";
export type StatSize = "sm" | "md" | "lg";

export interface StatBlockProps {
  label: string;
  value: ReactNode;
  /** Numeric hint used to drive auto-coloring when tone="auto". */
  signal?: number | null;
  sub?: ReactNode;
  tone?: StatTone;
  size?: StatSize;
  align?: "left" | "right";
  /** Optional tooltip describing the metric (e.g. "30-day rolling Sharpe"). */
  hint?: string;
  className?: string;
}

const sizeFs: Record<StatSize, string> = {
  sm: "var(--fs-lg)",
  md: "var(--fs-xl)",
  lg: "var(--fs-2xl)",
};

const toneClass: Record<Exclude<StatTone, "auto">, string> = {
  pos: "num-pos",
  neg: "num-neg",
  neutral: "num-neutral",
  warn: "",
  info: "",
};

const toneInline: Partial<Record<StatTone, string>> = {
  warn: "var(--amber)",
  info: "var(--cyan)",
};

export function StatBlock({
  label,
  value,
  signal,
  sub,
  tone = "auto",
  size = "md",
  align = "left",
  hint,
  className,
}: StatBlockProps) {
  const valueCls =
    tone === "auto" ? signClass(signal ?? null) : toneClass[tone];

  const cls = ["stat-block", className].filter(Boolean).join(" ");

  return (
    <div
      className={cls}
      title={hint}
      style={{
        display: "flex",
        flexDirection: "column",
        gap: 2,
        textAlign: align,
      }}
    >
      <span className="label" style={{ color: "var(--text-tertiary)" }}>
        {label}
      </span>
      <span
        className={valueCls}
        style={{
          fontSize: sizeFs[size],
          lineHeight: "var(--lh-tight)",
          fontWeight: 700,
          color: toneInline[tone] ?? undefined,
          fontVariantNumeric: "tabular-nums slashed-zero",
        }}
      >
        {value}
      </span>
      {sub !== undefined && (
        <span
          style={{
            fontSize: "var(--fs-xs)",
            color: "var(--text-tertiary)",
            letterSpacing: "0.04em",
          }}
        >
          {sub}
        </span>
      )}
    </div>
  );
}
