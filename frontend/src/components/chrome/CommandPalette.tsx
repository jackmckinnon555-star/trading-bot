/**
 * CommandPalette — cmdk-powered fuzzy command runner.
 *
 * Opens with Ctrl+K (or Cmd+K on macOS). Esc closes. Enter runs the
 * highlighted command. Filters by id + title + keywords.
 */
import { useEffect, useRef } from "react";
import { Command } from "cmdk";
import type { Command as Cmd } from "../../lib/commands";
import { KeystrokeHint } from "../primitives/KeystrokeHint";
import { useFocusTrap } from "../../lib/hooks/useFocusTrap";

export interface CommandPaletteProps {
  open: boolean;
  onClose: () => void;
  commands: Cmd[];
}

export function CommandPalette({ open, onClose, commands }: CommandPaletteProps) {
  const panelRef = useRef<HTMLDivElement>(null);

  // P.64.B — restore focus to the trigger on close + keep Tab inside.
  useFocusTrap(panelRef, open);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  if (!open) return null;

  // Group commands for sectioning.
  const groups: Record<string, Cmd[]> = {};
  for (const c of commands) {
    groups[c.group] = groups[c.group] ?? [];
    groups[c.group]!.push(c);
  }

  return (
    <div
      ref={panelRef}
      role="dialog"
      aria-modal
      aria-label="command palette"
      onClick={onClose}
      style={{
        position: "fixed",
        inset: 0,
        background: "rgba(0,0,0,0.55)",
        display: "grid",
        placeItems: "start center",
        paddingTop: "10vh",
        zIndex: "var(--z-palette)" as unknown as number,
      }}
    >
      <div
        onClick={(e) => e.stopPropagation()}
        style={{
          // P.41.L — viewport-clamped width. Previously fixed at 560
          // which overflowed the right edge on tablets/phones.
          width: "min(560px, calc(100vw - 32px))",
          maxHeight: "60vh",
          overflow: "hidden",
          background: "var(--bg-panel)",
          border: "1px solid var(--border-default)",
          borderRadius: "var(--r-md)",
          boxShadow: "var(--shadow-overlay)",
          display: "flex",
          flexDirection: "column",
        }}
      >
        <Command label="command palette">
          <Command.Input
            placeholder="Type a command…"
            autoFocus
            style={{
              width: "100%",
              padding: "var(--sp-3) var(--sp-4)",
              background: "var(--bg-panel-elevated)",
              border: 0,
              borderBottom: "1px solid var(--border-subtle)",
              color: "var(--text-primary)",
              fontSize: "var(--fs-md)",
              fontFamily: "var(--font-mono)",
              outline: "none",
            }}
          />
          <Command.List
            style={{
              maxHeight: "50vh",
              overflow: "auto",
              padding: "var(--sp-2)",
            }}
          >
            <Command.Empty style={emptyStyle}>No matches</Command.Empty>
            {Object.entries(groups).map(([group, items]) => (
              <Command.Group
                key={group}
                heading={group}
                style={{ marginBottom: "var(--sp-2)" }}
              >
                {items.map((c) => (
                  <Command.Item
                    key={c.id}
                    value={`${c.title} ${c.keywords?.join(" ") ?? ""} ${c.id}`}
                    onSelect={() => {
                      c.run();
                      onClose();
                    }}
                    style={{
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "space-between",
                      padding: "var(--sp-2) var(--sp-3)",
                      cursor: "pointer",
                      fontSize: "var(--fs-sm)",
                      color: "var(--text-secondary)",
                      borderRadius: "var(--r-sm)",
                    }}
                  >
                    <span>
                      <span style={{ color: "var(--text-primary)" }}>{c.title}</span>
                      {c.subtitle && (
                        <span
                          style={{
                            marginLeft: "var(--sp-2)",
                            color: "var(--text-tertiary)",
                            fontSize: "var(--fs-xs)",
                          }}
                        >
                          {c.subtitle}
                        </span>
                      )}
                    </span>
                    {c.hotkey && <KeystrokeHint keys={c.hotkey.split("+")} />}
                  </Command.Item>
                ))}
              </Command.Group>
            ))}
          </Command.List>
        </Command>
      </div>
    </div>
  );
}

const emptyStyle: React.CSSProperties = {
  padding: "var(--sp-4)",
  color: "var(--text-tertiary)",
  fontSize: "var(--fs-sm)",
  textAlign: "center",
  letterSpacing: "0.06em",
  textTransform: "uppercase",
};
