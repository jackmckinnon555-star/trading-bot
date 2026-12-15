/**
 * KeystrokeHint — terminal-style key cap. Used in:
 *   - the persistent KeyboardFooter
 *   - the HotkeyHelp overlay (? key)
 *   - the cmdk command palette result rows
 *
 * Renders one or more keys joined by "+" (e.g. ["Ctrl","K"]).
 */
import type { ReactNode } from "react";

export interface KeystrokeHintProps {
  keys: string | string[];
  /** Optional descriptive text shown next to the key cap. */
  label?: ReactNode;
  size?: "sm" | "md";
  className?: string;
}

export function KeystrokeHint({
  keys,
  label,
  size = "sm",
  className,
}: KeystrokeHintProps) {
  const keyList = Array.isArray(keys) ? keys : [keys];
  const fs = size === "sm" ? "var(--fs-xs)" : "var(--fs-sm)";
  const padY = size === "sm" ? "1px" : "2px";
  const padX = size === "sm" ? "5px" : "7px";

  return (
    <span
      className={["kbd-hint", className].filter(Boolean).join(" ")}
      style={{
        display: "inline-flex",
        alignItems: "center",
        gap: 6,
        fontSize: fs,
        color: "var(--text-secondary)",
      }}
    >
      <span style={{ display: "inline-flex", gap: 2 }}>
        {keyList.map((k, i) => (
          <kbd
            key={`${k}-${i}`}
            style={{
              padding: `${padY} ${padX}`,
              minWidth: size === "sm" ? 16 : 20,
              textAlign: "center",
              background: "var(--bg-panel-elevated)",
              border: "1px solid var(--border-default)",
              borderRadius: "var(--r-sm)",
              fontFamily: "var(--font-mono)",
              color: "var(--text-primary)",
              fontSize: fs,
              lineHeight: 1,
            }}
          >
            {k}
          </kbd>
        ))}
      </span>
      {label !== undefined && <span>{label}</span>}
    </span>
  );
}
