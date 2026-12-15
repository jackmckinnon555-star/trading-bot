/**
 * HotkeyHelp — overlay that shows all bound hotkeys grouped by category.
 * Triggered by `?`; closes with Esc.
 */
import { useEffect } from "react";
import { KeystrokeHint } from "../primitives/KeystrokeHint";
import { getHotkeys } from "../../lib/hotkeys";

const GROUP_ORDER: Array<"NAVIGATE" | "CONTROL" | "EXPORT" | "SEARCH" | "OVERLAY"> = [
  "NAVIGATE", "CONTROL", "EXPORT", "SEARCH", "OVERLAY",
];

export interface HotkeyHelpProps {
  open: boolean;
  onClose: () => void;
}

export function HotkeyHelp({ open, onClose }: HotkeyHelpProps) {
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  if (!open) return null;

  const hotkeys = getHotkeys();
  const grouped: Record<string, typeof hotkeys> = {};
  for (const h of hotkeys) {
    grouped[h.group] = grouped[h.group] ?? [];
    grouped[h.group]!.push(h);
  }

  return (
    <div
      role="dialog"
      aria-modal
      onClick={onClose}
      style={{
        position: "fixed",
        inset: 0,
        background: "rgba(0,0,0,0.6)",
        display: "grid",
        placeItems: "center",
        zIndex: "var(--z-modal)" as unknown as number,
      }}
    >
      <div
        onClick={(e) => e.stopPropagation()}
        style={{
          minWidth: 480,
          maxWidth: 720,
          padding: "var(--sp-5)",
          background: "var(--bg-panel)",
          border: "1px solid var(--border-default)",
          borderRadius: "var(--r-md)",
          boxShadow: "var(--shadow-overlay)",
        }}
      >
        <div
          style={{
            fontSize: "var(--fs-md)",
            letterSpacing: "0.08em",
            textTransform: "uppercase",
            color: "var(--text-primary)",
            marginBottom: "var(--sp-3)",
          }}
        >
          Keyboard reference
        </div>
        <div
          style={{
            display: "grid",
            gridTemplateColumns: "1fr 1fr",
            gap: "var(--sp-4)",
          }}
        >
          {GROUP_ORDER.map((g) => {
            const items = grouped[g] ?? [];
            if (items.length === 0) return null;
            return (
              <div key={g}>
                <div
                  className="label"
                  style={{ marginBottom: 6, color: "var(--text-tertiary)" }}
                >
                  {g}
                </div>
                <ul style={{ listStyle: "none", margin: 0, padding: 0, display: "flex", flexDirection: "column", gap: 4 }}>
                  {items.map((h) => (
                    <li
                      key={h.label}
                      style={{
                        display: "flex",
                        justifyContent: "space-between",
                        gap: 8,
                        fontSize: "var(--fs-xs)",
                      }}
                    >
                      <span style={{ color: "var(--text-secondary)" }}>{h.label}</span>
                      <KeystrokeHint
                        keys={(() => {
                          // P.72 — include the Shift modifier. Every nav/
                          // control hotkey is Ctrl+Shift+letter (P.41.M), so
                          // dropping Shift showed "Ctrl + K" — wrong, and it
                          // collided with the real command-palette binding.
                          const parts: string[] = [];
                          if (h.ctrl) parts.push("Ctrl");
                          else if (h.meta) parts.push("Cmd");
                          if (h.shift) parts.push("Shift");
                          parts.push(h.key.toUpperCase());
                          return parts.length > 1 ? parts : h.key.toUpperCase();
                        })()}
                      />
                    </li>
                  ))}
                </ul>
              </div>
            );
          })}
        </div>
        <div style={{ marginTop: "var(--sp-3)", textAlign: "right" }}>
          <button
            type="button"
            onClick={onClose}
            style={{
              padding: "var(--sp-1) var(--sp-3)",
              background: "var(--bg-panel-elevated)",
              border: "1px solid var(--border-default)",
              color: "var(--text-secondary)",
              fontSize: "var(--fs-xs)",
              letterSpacing: "0.08em",
              borderRadius: "var(--r-sm)",
            }}
          >
            ESC to close
          </button>
        </div>
      </div>
    </div>
  );
}
