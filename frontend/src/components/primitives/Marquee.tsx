/**
 * Marquee — scanner feed marquee (Step 33's StepperPage left rail).
 *
 * Items render top-down; new items fade in at top while the bottom is
 * trimmed to `cap` rows. Animation respects prefers-reduced-motion.
 *
 * NOT a circular ticker — this is the fade-in/fade-out scrolling list seen
 * in the LinkedIn Stepper screenshot, where the most recent event sits at
 * top and older events drift down until they're pruned.
 */
import { useMemo, type ReactNode } from "react";

export interface MarqueeItem {
  id: string;
  content: ReactNode;
  /** Optional left-edge accent color. */
  tone?: "pos" | "neg" | "neutral" | "info" | "warn";
}

export interface MarqueeProps {
  items: MarqueeItem[];
  cap?: number;
  ariaLabel?: string;
  className?: string;
}

const toneToColor: Record<NonNullable<MarqueeItem["tone"]>, string> = {
  pos: "var(--pos)",
  neg: "var(--neg)",
  info: "var(--cyan)",
  warn: "var(--amber)",
  neutral: "var(--text-tertiary)",
};

export function Marquee({
  items,
  cap = 50,
  ariaLabel = "scanner feed",
  className,
}: MarqueeProps) {
  const trimmed = useMemo(() => items.slice(0, cap), [items, cap]);

  return (
    <ul
      role="log"
      aria-live="polite"
      aria-label={ariaLabel}
      className={["marquee", className].filter(Boolean).join(" ")}
      style={{
        listStyle: "none",
        margin: 0,
        padding: 0,
        display: "flex",
        flexDirection: "column",
        gap: 1,
        overflow: "hidden",
      }}
    >
      {trimmed.map((it, idx) => (
        <li
          key={it.id}
          style={{
            display: "flex",
            alignItems: "center",
            gap: "var(--sp-2)",
            padding: "var(--sp-1) var(--sp-2)",
            fontSize: "var(--fs-xs)",
            background:
              idx % 2 === 0 ? "var(--bg-panel)" : "var(--bg-row-stripe)",
            borderLeft: it.tone
              ? `2px solid ${toneToColor[it.tone]}`
              : "2px solid transparent",
            opacity: 1 - Math.min(idx / cap, 0.6),
            animation: idx === 0 ? "marquee-fade var(--t-slow) var(--ease)" : "none",
          }}
        >
          {it.content}
        </li>
      ))}
      <style>{`
        @keyframes marquee-fade {
          from { opacity: 0; transform: translateY(-4px); }
          to   { opacity: 1; transform: translateY(0); }
        }
      `}</style>
    </ul>
  );
}
