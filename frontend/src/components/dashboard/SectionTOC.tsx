/**
 * SectionTOC — sticky vertical mini-TOC for the dashboard (P.41.C N8).
 *
 * Shown only on viewports ≥ 1280px (CSS gates this via .section-toc class).
 * Uses IntersectionObserver to highlight the section currently in view.
 * Clicking a row scrolls to that section.
 *
 * Sections are defined here with their corresponding `data-section-id`
 * attribute, which Dashboard.tsx applies to its panel wrappers.
 *
 * P.41.J — hide toggle:
 *   - Small `‹` button docked top-right inside the TOC.
 *   - When hidden, a thin 16px-wide `›` tab on the left edge re-opens it.
 *   - State persisted as `localStorage["tra:section_toc_visible"]`
 *     (default "1" = visible). Survives reload.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { visibleSections } from "../../lib/sections";
import { useViewMode } from "../../lib/hooks/useViewMode";

const TOC_VISIBLE_KEY = "tra:section_toc_visible";

function _readVisible(): boolean {
  try {
    return localStorage.getItem(TOC_VISIBLE_KEY) !== "0";
  } catch {
    return true;
  }
}

function _writeVisible(visible: boolean): void {
  try {
    localStorage.setItem(TOC_VISIBLE_KEY, visible ? "1" : "0");
  } catch {
    /* ignore quota / SSR errors */
  }
}

export function SectionTOC() {
  // P.77.C2 — sections come from the SHARED lib/sections.ts registry
  // (consumed by Dashboard too, so the TOC can never drift from the page
  // again) and follow the current Simple/Advanced view mode.
  const [viewMode] = useViewMode();
  const sections = useMemo(() => visibleSections(viewMode), [viewMode]);
  const [active, setActive] = useState<string>("hero");
  const [visible, setVisible] = useState<boolean>(() => _readVisible());

  const setVisiblePersisted = useCallback((v: boolean) => {
    setVisible(v);
    _writeVisible(v);
  }, []);

  useEffect(() => {
    if (typeof IntersectionObserver === "undefined") return;
    const observer = new IntersectionObserver(
      (entries) => {
        const visibleEntries = entries
          .filter((e) => e.isIntersecting)
          .map((e) => ({
            id: (e.target as HTMLElement).getAttribute("data-section-id") ?? "",
            ratio: e.intersectionRatio,
          }))
          .filter((x) => x.id);
        if (visibleEntries.length === 0) return;
        visibleEntries.sort((a, b) => b.ratio - a.ratio);
        const top = visibleEntries[0];
        if (top) setActive(top.id);
      },
      { threshold: [0.2, 0.5, 0.8] },
    );
    for (const s of sections) {
      const el = document.querySelector(`[data-section-id="${s.id}"]`);
      if (el) observer.observe(el);
    }
    return () => observer.disconnect();
  }, [sections]);

  const onClick = useCallback((id: string) => {
    const el = document.querySelector(`[data-section-id="${id}"]`);
    if (el) {
      (el as HTMLElement).scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }, []);

  // P.51 — the TOC is position:fixed over the dashboard's top-left, so
  // it covers the left edge of whatever renders first (now the BOT
  // THINKING strip's strategy pills). Publish the occupied width as a
  // CSS variable (P.45.V `--header-actual-h` pattern) so top strips
  // can clear it; 0 when hidden or on <1280px viewports (display:none
  // → zero width).
  useEffect(() => {
    const root = document.documentElement;
    const publish = () => {
      const el = document.querySelector(".section-toc") as HTMLElement | null;
      const w = visible && el ? el.getBoundingClientRect().width : 0;
      root.style.setProperty(
        "--toc-actual-w",
        w > 0 ? `${Math.ceil(w) + 24}px` : "0px",
      );
    };
    publish();
    window.addEventListener("resize", publish);
    return () => {
      window.removeEventListener("resize", publish);
      root.style.setProperty("--toc-actual-w", "0px");
    };
  }, [visible]);

  if (!visible) {
    return (
      <button
        type="button"
        className="section-toc-reopen"
        data-testid="section-toc-reopen"
        aria-label="Show dashboard section TOC"
        title="Show dashboard sections"
        onClick={() => setVisiblePersisted(true)}
      >
        ›
      </button>
    );
  }

  return (
    <nav
      className="section-toc"
      aria-label="Dashboard sections"
      data-testid="section-toc"
    >
      <button
        type="button"
        className="section-toc-hide"
        data-testid="section-toc-hide"
        aria-label="Hide section TOC"
        title="Hide section TOC"
        onClick={() => setVisiblePersisted(false)}
      >
        ‹
      </button>
      {sections.map((s) => (
        <button
          key={s.id}
          type="button"
          onClick={() => onClick(s.id)}
          aria-current={active === s.id ? "true" : undefined}
        >
          {s.label}
        </button>
      ))}
    </nav>
  );
}
