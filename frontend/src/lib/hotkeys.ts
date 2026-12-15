/**
 * Global hotkey registry.
 *
 * Suppression rules:
 *   - When focus is in <input>, <textarea>, <select>, [contenteditable] —
 *     all single-key bindings are suppressed (Ctrl/Cmd combos still fire).
 *   - When focus is in the cmdk palette (data-cmdk attribute) — suppressed.
 *
 * Bindings (matches plan §8 Step 38):
 *   1-6     → route navigation
 *   K       → KILL  (with confirm)
 *   P       → PAUSE
 *   R       → RESUME
 *   D       → toggle daily report
 *   F       → focus first filter input on the active page
 *   T       → focus trade-log search
 *   Ctrl+E  → export menu
 *   Ctrl+K  → command palette
 *   ?       → hotkey help overlay
 *   /       → focus generic search
 *   Esc     → close any open overlay
 */
export type HotkeyHandler = (e: KeyboardEvent) => void;

export interface Hotkey {
  /** Lowercased character or named key (e.g. "Escape"). */
  key: string;
  ctrl?: boolean;
  meta?: boolean;
  shift?: boolean;
  /** Human-readable label. */
  label: string;
  /** Group for the help overlay. */
  group: "NAVIGATE" | "CONTROL" | "EXPORT" | "SEARCH" | "OVERLAY";
  /** Suppress when focused in an editable element (default true). */
  suppressInInputs?: boolean;
  handler: HotkeyHandler;
}

const isEditable = (el: EventTarget | null): boolean => {
  if (!(el instanceof HTMLElement)) return false;
  if (el.isContentEditable) return true;
  const tag = el.tagName.toLowerCase();
  if (tag === "input" || tag === "textarea" || tag === "select") return true;
  // Inside the cmdk palette? Suppress single-key shortcuts.
  if (el.closest("[data-cmdk]") !== null) return true;
  return false;
};

let bound: Hotkey[] = [];
let listener: ((e: KeyboardEvent) => void) | null = null;

function buildListener(): (e: KeyboardEvent) => void {
  return (e: KeyboardEvent) => {
    const editable = isEditable(e.target);
    for (const h of bound) {
      if (e.key.toLowerCase() !== h.key.toLowerCase() && e.key !== h.key) continue;
      if ((h.ctrl ?? false) !== (e.ctrlKey || e.metaKey)) continue;
      if ((h.shift ?? false) !== e.shiftKey) continue;
      const isCombo = h.ctrl || h.meta;
      const suppress = (h.suppressInInputs ?? true) && !isCombo && editable;
      if (suppress) continue;
      h.handler(e);
      e.preventDefault();
      e.stopPropagation();
      break;
    }
  };
}

export function setHotkeys(hotkeys: Hotkey[]): void {
  bound = hotkeys;
  if (typeof window === "undefined") return;
  if (!listener) {
    listener = buildListener();
    window.addEventListener("keydown", listener);
  }
}

export function clearHotkeys(): void {
  bound = [];
  if (listener) {
    window.removeEventListener("keydown", listener);
    listener = null;
  }
}

export function getHotkeys(): Hotkey[] {
  return [...bound];
}

/**
 * Dispatch a synthetic key event so the global listener fires the
 * matching handler. Used by KeyboardFooter buttons + onboarding
 * tour CTAs so a click and a keypress are equivalent.
 *
 * P.41.C N1 — discoverability glue: the kbd hints in the footer
 * used to be informational text. Now each is a clickable button
 * that calls this helper.
 */
export function dispatchHotkey(
  key: string,
  opts: { ctrl?: boolean; shift?: boolean; meta?: boolean } = {},
): void {
  if (typeof window === "undefined") return;
  const event = new KeyboardEvent("keydown", {
    key,
    ctrlKey: opts.ctrl ?? false,
    shiftKey: opts.shift ?? false,
    metaKey: opts.meta ?? false,
    bubbles: true,
    cancelable: true,
  });
  window.dispatchEvent(event);
}
