/**
 * P.77.C3 — <Term> — a jargon word with its plain-English definition one
 * hover away. Renders a dotted-underline span whose native tooltip (and
 * aria-label, for screen readers) carries the glossary definition. Unknown
 * terms render as plain text — never a broken affordance.
 */
import type { ReactNode } from "react";

import { defineTerm } from "../../lib/glossary";

export function Term({
  id,
  children,
}: {
  /** Glossary key, e.g. "sharpe", "dsr", "expectancy" (case-insensitive). */
  id: string;
  /** Visible text; defaults to the id itself. */
  children?: ReactNode;
}) {
  const definition = defineTerm(id);
  const label = children ?? id;
  if (!definition) {
    return <>{label}</>;
  }
  return (
    <span
      title={definition}
      aria-label={`${id}: ${definition}`}
      style={{
        textDecorationLine: "underline",
        textDecorationStyle: "dotted",
        textDecorationColor: "var(--text-tertiary)",
        textUnderlineOffset: 2,
        cursor: "help",
      }}
    >
      {label}
    </span>
  );
}
