/**
 * Drawer — generic right-slide panel.
 *
 * Used for Settings / Strategy Lab / Audit. Closes on Esc or backdrop
 * click. Width capped at 480px, height = full viewport.
 */
import { useEffect, useRef } from "react";

import { useFocusTrap } from "../../lib/hooks/useFocusTrap";

export interface DrawerProps {
  open: boolean;
  onClose: () => void;
  title: string;
  children: React.ReactNode;
  /** Width override (default 480px). */
  width?: number;
}

export function Drawer({ open, onClose, title, children, width = 480 }: DrawerProps) {
  const panelRef = useRef<HTMLElement>(null);

  // P.64.B — keep Tab within the drawer + restore focus to the trigger on close.
  useFocusTrap(panelRef, open);

  useEffect(() => {
    if (!open) return;
    function onEsc(e: KeyboardEvent) {
      if (e.key === "Escape") onClose();
    }
    document.addEventListener("keydown", onEsc);
    return () => document.removeEventListener("keydown", onEsc);
  }, [open, onClose]);

  if (!open) return null;

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label={title}
      data-drawer="1"
      style={{
        position: "fixed",
        inset: 0,
        zIndex: 100,
        display: "flex",
        justifyContent: "flex-end",
      }}
    >
      <div
        onClick={onClose}
        style={{
          position: "absolute",
          inset: 0,
          background: "rgba(0,0,0,0.5)",
          backdropFilter: "blur(2px)",
        }}
      />
      <aside
        ref={panelRef}
        style={{
          position: "relative",
          width,
          maxWidth: "100vw",
          height: "100vh",
          background: "var(--bg-panel)",
          borderLeft: "1px solid var(--border-default)",
          display: "flex",
          flexDirection: "column",
          boxShadow: "-8px 0 24px rgba(0,0,0,0.4)",
        }}
      >
        <header
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            padding: "var(--sp-3)",
            borderBottom: "1px solid var(--border-subtle)",
          }}
        >
          <span
            style={{
              fontSize: "var(--fs-sm)",
              letterSpacing: "0.12em",
              textTransform: "uppercase",
              fontWeight: 700,
              color: "var(--text-primary)",
            }}
          >
            {title}
          </span>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close drawer"
            style={{
              background: "transparent",
              color: "var(--text-tertiary)",
              border: "none",
              fontSize: "var(--fs-lg)",
              cursor: "pointer",
              padding: "0 4px",
              lineHeight: 1,
            }}
          >
            ✕
          </button>
        </header>
        <div
          style={{
            flex: 1,
            overflowY: "auto",
            padding: "var(--sp-3)",
          }}
        >
          {children}
        </div>
      </aside>
    </div>
  );
}
