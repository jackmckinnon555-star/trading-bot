/**
 * TechnicalContextToggle (P.101 E) — a collapsed "Technical context" row
 * that mounts TechnicalContextPanel (and so fetches) only once opened, so a
 * grid of chart tiles doesn't issue one request per symbol on page load.
 */
import { useState } from "react";
import { TechnicalContextPanel } from "./TechnicalContextPanel";

export function TechnicalContextToggle({ symbol }: { symbol: string }) {
  const [open, setOpen] = useState(false);
  return (
    <div data-testid={`technical-context-toggle-${symbol}`}>
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        style={{
          background: "transparent",
          border: "none",
          padding: 0,
          cursor: "pointer",
          color: "var(--text-secondary)",
          fontSize: "var(--fs-xs)",
          letterSpacing: "0.06em",
          fontFamily: "var(--font-mono)",
        }}
      >
        {open ? "▾" : "▸"} TECHNICAL CONTEXT
      </button>
      {open ? <TechnicalContextPanel symbol={symbol} compact /> : null}
    </div>
  );
}
