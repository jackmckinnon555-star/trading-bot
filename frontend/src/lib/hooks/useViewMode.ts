/**
 * useViewMode (P.77.C2) — the dashboard's Simple/Advanced view split.
 *
 * "simple"   — money-first core: hero, rundown, status+decisions, today's
 *              summary, strategies, positions, equity, reports.
 * "advanced" — everything: adds the Bot Thinking stream, per-symbol
 *              charts, news, ROI, validation book, learning, attribution,
 *              performance stats and correlation.
 *
 * Default is SIMPLE for everyone (operator decision, July 13 2026) — the
 * toggle is one click and persisted, and Simple shows a "Show N advanced
 * panels" affordance at the bottom so nothing is hidden without a door.
 *
 * Persistence: localStorage `tra:view-mode` (precedent:
 * `tra:section_toc_visible`). Cross-component sync via a CustomEvent
 * (precedent: `tra:open-drawer`) so the header toggle, Dashboard and
 * SectionTOC all react in the same frame.
 */
import { useCallback, useEffect, useState } from "react";

export type ViewMode = "simple" | "advanced";

export const VIEW_MODE_KEY = "tra:view-mode";
const VIEW_MODE_EVENT = "tra:view-mode-changed";

export function readViewMode(): ViewMode {
  try {
    const v = localStorage.getItem(VIEW_MODE_KEY);
    return v === "advanced" ? "advanced" : "simple";
  } catch {
    return "simple";
  }
}

export function writeViewMode(mode: ViewMode): void {
  try {
    localStorage.setItem(VIEW_MODE_KEY, mode);
  } catch {
    /* ignore quota / SSR errors */
  }
  window.dispatchEvent(
    new CustomEvent<ViewMode>(VIEW_MODE_EVENT, { detail: mode }),
  );
}

export function useViewMode(): [ViewMode, (mode: ViewMode) => void] {
  const [mode, setMode] = useState<ViewMode>(() => readViewMode());

  useEffect(() => {
    function onChange(e: Event) {
      const m = (e as CustomEvent<ViewMode>).detail;
      if (m === "simple" || m === "advanced") setMode(m);
    }
    window.addEventListener(VIEW_MODE_EVENT, onChange);
    return () => window.removeEventListener(VIEW_MODE_EVENT, onChange);
  }, []);

  const set = useCallback((m: ViewMode) => {
    setMode(m);
    writeViewMode(m);
  }, []);

  return [mode, set];
}
