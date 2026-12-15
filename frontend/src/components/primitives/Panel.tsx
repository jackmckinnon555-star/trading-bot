/**
 * Panel — the single block-level container for every Bloomberg-style card.
 *
 * Pattern: title row (uppercase, letter-spaced) + optional right-aligned
 * meta + body slot. Keep variants minimal; layout work belongs in the page.
 */
import type { ReactNode, CSSProperties } from "react";

export interface PanelProps {
  title?: ReactNode;
  meta?: ReactNode;
  /** P.77.C3 — one plain-English sentence under the title answering
   *  "what is this panel telling me?" for jargon-heavy panels. */
  subtitle?: ReactNode;
  /** When true, removes inner padding so the body owns all spacing. */
  flush?: boolean;
  className?: string;
  style?: CSSProperties;
  children?: ReactNode;
  /** Accessibility: when title is non-text, supply a label. */
  ariaLabel?: string;
}

export function Panel({
  title,
  meta,
  subtitle,
  flush = false,
  className,
  style,
  children,
  ariaLabel,
}: PanelProps) {
  const cls = ["panel", className].filter(Boolean).join(" ");
  return (
    <section
      className={cls}
      style={style}
      aria-label={
        ariaLabel ?? (typeof title === "string" ? title : undefined)
      }
    >
      {(title !== undefined || meta !== undefined) && (
        <header className="panel-header">
          <span>{title}</span>
          {meta !== undefined && <span>{meta}</span>}
        </header>
      )}
      {subtitle !== undefined && (
        <div
          className="panel-subtitle"
          style={{
            fontFamily: "var(--font-sans)",
            fontSize: "var(--fs-xs)",
            color: "var(--text-tertiary)",
            lineHeight: 1.4,
            padding: "2px var(--sp-3) 0",
          }}
        >
          {subtitle}
        </div>
      )}
      <div className={flush ? "" : "panel-body"}>{children}</div>
    </section>
  );
}
