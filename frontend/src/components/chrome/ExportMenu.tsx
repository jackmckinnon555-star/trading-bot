/**
 * ExportMenu — popover menu of export targets.
 *
 * Wired into the AppFrame via Ctrl+E (Step 38) and a global trigger.
 */
import { useEffect, useRef } from "react";

export interface ExportMenuProps {
  open: boolean;
  anchor?: { x: number; y: number };
  onClose: () => void;
}

const ITEMS: Array<{ label: string; href: string }> = [
  { label: "Trades · CSV", href: "/api/export/csv?table=trades" },
  { label: "Signals · CSV", href: "/api/export/csv?table=signals" },
  { label: "Equity · CSV", href: "/api/export/csv?table=equity" },
  { label: "Optimizer Runs · CSV", href: "/api/export/csv?table=optimizer_runs" },
  { label: "All · XLSX (today)", href: "/api/export/xlsx?window=today" },
  { label: "All · XLSX (week)", href: "/api/export/xlsx?window=week" },
  { label: "All · XLSX (month)", href: "/api/export/xlsx?window=month" },
  { label: "Equity Chart · PNG", href: "/api/export/png?chart=equity" },
];

export function ExportMenu({ open, anchor, onClose }: ExportMenuProps) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    const onClick = (e: MouseEvent) => {
      if (!ref.current?.contains(e.target as Node)) onClose();
    };
    window.addEventListener("keydown", onKey);
    window.addEventListener("mousedown", onClick);
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("mousedown", onClick);
    };
  }, [open, onClose]);

  if (!open) return null;
  const { x, y } = anchor ?? { x: 100, y: 60 };
  return (
    <div
      ref={ref}
      role="menu"
      aria-label="export"
      style={{
        position: "fixed",
        left: x,
        top: y,
        minWidth: 240,
        background: "var(--bg-panel)",
        border: "1px solid var(--border-default)",
        borderRadius: "var(--r-md)",
        boxShadow: "var(--shadow-overlay)",
        padding: "var(--sp-2)",
        zIndex: "var(--z-modal)" as unknown as number,
      }}
    >
      {ITEMS.map((it) => (
        <a
          key={it.href}
          href={it.href}
          onClick={() => setTimeout(onClose, 50)}
          role="menuitem"
          style={{
            display: "block",
            padding: "var(--sp-2) var(--sp-3)",
            color: "var(--text-secondary)",
            fontSize: "var(--fs-xs)",
            letterSpacing: "0.06em",
            borderRadius: "var(--r-sm)",
          }}
        >
          {it.label}
        </a>
      ))}
    </div>
  );
}
