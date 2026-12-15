/**
 * useFocusTrap (P.64.B) — WCAG-2.1 focus management for modal surfaces.
 *
 * While `active`, keeps Tab / Shift+Tab cycling within the container's
 * focusable elements (so focus can't escape into the backdrop DOM), and on
 * deactivation restores focus to whatever element was focused when the modal
 * opened. Used by ConfirmModal, Drawer, and CommandPalette — all of which set
 * `aria-modal` but previously let Tab leak into the page behind the overlay.
 */
import { useEffect, type RefObject } from "react";

const FOCUSABLE =
  'a[href],button:not([disabled]),textarea:not([disabled]),' +
  'input:not([disabled]),select:not([disabled]),[tabindex]:not([tabindex="-1"])';

export function useFocusTrap(
  containerRef: RefObject<HTMLElement | null>,
  active: boolean,
): void {
  useEffect(() => {
    if (!active) return;
    const container = containerRef.current;
    const previouslyFocused = document.activeElement as HTMLElement | null;

    // All focusable descendants. The selector already excludes disabled +
    // tabindex=-1; inside a modal every match is visible, so we don't add a
    // layout-based visibility filter (which would also be wrong under jsdom).
    const focusables = (): HTMLElement[] =>
      Array.from(container?.querySelectorAll<HTMLElement>(FOCUSABLE) ?? []);

    // Pull focus into the modal if it isn't already inside.
    if (container && !container.contains(document.activeElement)) {
      focusables()[0]?.focus();
    }

    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Tab") return;
      const items = focusables();
      if (items.length === 0) return;
      const first = items[0]!;
      const last = items[items.length - 1]!;
      const activeEl = document.activeElement;
      const inside = container?.contains(activeEl);
      if (e.shiftKey) {
        if (activeEl === first || !inside) {
          e.preventDefault();
          last.focus();
        }
      } else if (activeEl === last || !inside) {
        e.preventDefault();
        first.focus();
      }
    };

    document.addEventListener("keydown", onKey, true);
    return () => {
      document.removeEventListener("keydown", onKey, true);
      // Restore focus to the trigger so keyboard users aren't dropped at the
      // top of the page after closing.
      previouslyFocused?.focus?.();
    };
  }, [active, containerRef]);
}
