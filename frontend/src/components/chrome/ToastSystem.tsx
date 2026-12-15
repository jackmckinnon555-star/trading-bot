/**
 * ToastSystem — bottom-right stacked toast notifications (P.37 §B1).
 *
 * Mounted once near the AppFrame root. Subscribes to the global toast
 * queue (lib/toast.ts) and renders each entry as an animated card.
 * Auto-dismisses non-persistent toasts after 8 seconds.
 *
 * A11y: each toast is `role="status"` with `aria-live="polite"`
 * (assertive for `tone="error"`). Esc dismisses the newest toast that
 * isn't persistent; a persistent (kill / breaker) toast needs its close-X.
 */
import { useEffect } from "react";
import { createPortal } from "react-dom";
import { useToasts, toast, type ToastEntry } from "../../lib/toast";
import { FixThisButton } from "../support/FixThisButton";

const AUTO_DISMISS_MS = 8000;

const TONE: Record<
  ToastEntry["tone"],
  { color: string; bg: string; emoji: string; aria: "polite" | "assertive" }
> = {
  info: { color: "var(--cyan)", bg: "rgba(74,214,255,0.10)", emoji: "🔵", aria: "polite" },
  success: { color: "var(--pos)", bg: "rgba(46,204,113,0.10)", emoji: "🟢", aria: "polite" },
  warn: { color: "var(--amber)", bg: "rgba(231,167,33,0.10)", emoji: "🟡", aria: "polite" },
  error: { color: "var(--neg)", bg: "rgba(231,76,60,0.10)", emoji: "🛑", aria: "assertive" },
};

export function ToastSystem() {
  const items = useToasts();

  // Auto-dismiss timers.
  useEffect(() => {
    const timers: ReturnType<typeof setTimeout>[] = [];
    for (const t of items) {
      if (t.persist) continue;
      const remaining = AUTO_DISMISS_MS - (Date.now() - t.createdAt);
      if (remaining <= 0) {
        toast.dismiss(t.id);
      } else {
        timers.push(setTimeout(() => toast.dismiss(t.id), remaining));
      }
    }
    return () => timers.forEach(clearTimeout);
  }, [items]);

  // Esc dismisses the newest non-persistent toast. The same key closes
  // drawers and palettes, so it must not also clear a kill or breaker toast.
  // (Not gated on defaultPrevented: the app's Escape hotkey prevents the
  // default on every press, which would stop Esc dismissing any toast.)
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.key !== "Escape") return;
      const top = [...items].reverse().find((t) => !t.persist);
      if (top) toast.dismiss(top.id);
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [items]);

  if (typeof document === "undefined" || items.length === 0) return null;

  return createPortal(
    <div
      data-testid="toast-system"
      style={{
        position: "fixed",
        right: 16,
        bottom: 16,
        zIndex: 9000,
        display: "flex",
        flexDirection: "column-reverse",
        gap: 8,
        maxWidth: "min(420px, 90vw)",
        pointerEvents: "none",
      }}
    >
      {items.map((t) => (
        <ToastCard key={t.id} entry={t} />
      ))}
    </div>,
    document.body,
  );
}

// P.38 F1 — extracted pure helper so a regression test can assert
// the `border` shorthand precedes the `borderLeft` long-form override
// in iteration order. (JSDOM's var() parsing is too partial to test
// this via rendered DOM; inspecting the JS object key order is the
// reliable path.)
export function _toastCardStyle(toneKey: ToastEntry["tone"]): React.CSSProperties {
  const tone = TONE[toneKey];
  return {
    display: "flex",
    alignItems: "flex-start",
    gap: 10,
    padding: "10px 12px",
    background: tone.bg,
    // Declare the `border` shorthand FIRST so `borderLeft` below
    // survives — React inline-style key order matters here.
    border: "1px solid var(--border-default)",
    borderLeft: `3px solid ${tone.color}`,
    borderRadius: "var(--r-sm)",
    color: "var(--text-primary)",
    fontSize: "var(--fs-sm)",
    fontFamily: "var(--font-mono)",
    boxShadow: "0 4px 12px rgba(0,0,0,0.4)",
    pointerEvents: "auto",
    animation: "toast-slide-in 200ms ease-out",
  };
}

function ToastCard({ entry }: { entry: ToastEntry }) {
  const tone = TONE[entry.tone];
  return (
    <div
      role="status"
      aria-live={tone.aria}
      aria-label={entry.message.slice(0, 100)}
      data-toast-id={entry.id}
      data-tone={entry.tone}
      style={_toastCardStyle(entry.tone)}
    >
      <span style={{ fontSize: 14, lineHeight: 1.2 }}>{tone.emoji}</span>
      <div style={{ flex: 1, minWidth: 0, lineHeight: 1.4 }}>
        {entry.message}
        {entry.fixContext && (
          <div style={{ marginTop: 6 }}>
            <FixThisButton context={entry.fixContext} size="sm" />
          </div>
        )}
      </div>
      <button
        type="button"
        onClick={() => toast.dismiss(entry.id)}
        aria-label="Dismiss notification"
        style={{
          background: "transparent",
          border: "none",
          color: "var(--text-tertiary)",
          fontSize: "var(--fs-md)",
          cursor: "pointer",
          padding: 0,
          marginLeft: 4,
          lineHeight: 1,
        }}
      >
        ×
      </button>
    </div>
  );
}
