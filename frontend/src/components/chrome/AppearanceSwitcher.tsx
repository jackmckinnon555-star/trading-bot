/**
 * AppearanceSwitcher (P.94) — the header control that picks the dashboard
 * shell and, when the instrument shell is active, which of the five worlds
 * paints it.
 *
 * Classic is the default and the first entry: this control never changes
 * what the dashboard shows, only how it is drawn.
 *
 * Layout note: the app header is `flex-wrap: wrap` with NO `overflow:
 * hidden` on purpose (AppFrame.tsx:396-407) so popovers like this one can
 * escape downward. Do not add overflow clipping to any ancestor.
 */
import { useEffect, useRef, useState } from "react";

import {
  WORLDS,
  WORLD_META,
  useAppearance,
  type ViewWorld,
} from "../../lib/hooks/useAppearance";

export function AppearanceSwitcher() {
  const { shell, world, setShell, setWorld } = useAppearance();
  const [open, setOpen] = useState(false);
  const wrapRef = useRef<HTMLDivElement | null>(null);

  // Outside-click + Escape to close (same pattern as ModeSwitcher).
  useEffect(() => {
    if (!open) return;
    function onDown(e: MouseEvent) {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    }
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") setOpen(false);
    }
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const label = shell === "classic" ? "Classic" : WORLD_META[world].label;

  return (
    <div ref={wrapRef} style={{ position: "relative", flexShrink: 0 }}>
      <button
        type="button"
        data-testid="appearance-switcher"
        onClick={() => setOpen((v) => !v)}
        aria-haspopup="listbox"
        aria-expanded={open}
        title={
          shell === "classic"
            ? "Classic view. Click to switch to the instrument cluster."
            : `Instrument cluster — ${WORLD_META[world].label}. Click to change view.`
        }
        style={{
          background: "transparent",
          border: "1px solid var(--border-default)",
          color:
            shell === "classic" ? "var(--text-secondary)" : "var(--cyan)",
          padding: "2px 8px",
          fontSize: "var(--fs-xs)",
          letterSpacing: "0.06em",
          textTransform: "uppercase",
          borderRadius: "999px",
          cursor: "pointer",
          flexShrink: 0,
          whiteSpace: "nowrap",
        }}
      >
        {label}
      </button>

      {open ? (
        <div
          role="listbox"
          aria-label="Dashboard appearance"
          style={{
            position: "absolute",
            top: "calc(100% + 6px)",
            left: 0,
            zIndex: 110,
            minWidth: 268,
            background: "var(--bg-panel-elevated)",
            border: "1px solid var(--border-default)",
            borderRadius: "var(--r-md)",
            boxShadow: "var(--shadow-overlay)",
            padding: "var(--sp-1)",
          }}
        >
          <Row
            active={shell === "classic"}
            title="Classic"
            blurb="The dashboard exactly as it has always looked."
            onClick={() => {
              setShell("classic");
              setOpen(false);
            }}
          />
          <div
            style={{
              borderTop: "1px solid var(--border-subtle)",
              margin: "var(--sp-1) 0",
              paddingTop: "var(--sp-1)",
              fontSize: "var(--fs-xs)",
              letterSpacing: "0.1em",
              textTransform: "uppercase",
              color: "var(--text-tertiary)",
              padding: "var(--sp-1) var(--sp-2)",
            }}
          >
            Instrument cluster
          </div>
          {WORLDS.map((w: ViewWorld) => (
            <Row
              key={w}
              active={shell === "instrument" && world === w}
              title={WORLD_META[w].label}
              blurb={WORLD_META[w].blurb}
              onClick={() => {
                setWorld(w);
                setOpen(false);
              }}
            />
          ))}
        </div>
      ) : null}
    </div>
  );
}

function Row({
  active,
  title,
  blurb,
  onClick,
}: {
  active: boolean;
  title: string;
  blurb: string;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      role="option"
      aria-selected={active}
      onClick={onClick}
      style={{
        display: "block",
        width: "100%",
        textAlign: "left",
        background: active ? "var(--bg-row-hover)" : "transparent",
        border: "none",
        borderRadius: "var(--r-sm)",
        padding: "var(--sp-2)",
        cursor: "pointer",
        color: "var(--text-primary)",
      }}
    >
      <span
        style={{
          display: "block",
          fontSize: "var(--fs-sm)",
          fontWeight: active ? 600 : 400,
          color: active ? "var(--cyan)" : "var(--text-primary)",
        }}
      >
        {active ? "• " : ""}
        {title}
      </span>
      <span
        style={{
          display: "block",
          fontSize: "var(--fs-xs)",
          color: "var(--text-tertiary)",
          lineHeight: "var(--lh-normal)",
          marginTop: 2,
        }}
      >
        {blurb}
      </span>
    </button>
  );
}
