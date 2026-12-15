/**
 * useViewport — small breakpoint hook (P.38 mobile responsive).
 *
 * Returns the current viewport tier so components can branch on
 * "mobile" / "tablet" / "desktop". Listens to a single resize event
 * (debounced) so multiple consumers share one event listener.
 *
 * Breakpoints (matches @media in globals.css):
 *   mobile   < 768px
 *   tablet   768–1023px
 *   desktop  ≥ 1024px (default)
 */
import { useEffect, useState } from "react";

export type ViewportTier = "mobile" | "tablet" | "desktop";

const MOBILE_MAX = 767;
const TABLET_MAX = 1023;

function classify(width: number): ViewportTier {
  if (width <= MOBILE_MAX) return "mobile";
  if (width <= TABLET_MAX) return "tablet";
  return "desktop";
}

function readWidth(): number {
  if (typeof window === "undefined") return 1440;
  return window.innerWidth;
}

export function useViewport(): {
  tier: ViewportTier;
  width: number;
  isMobile: boolean;
  isTablet: boolean;
  isDesktop: boolean;
} {
  const [width, setWidth] = useState<number>(readWidth);

  useEffect(() => {
    if (typeof window === "undefined") return;
    let timer: ReturnType<typeof setTimeout> | null = null;
    function onResize() {
      if (timer !== null) clearTimeout(timer);
      timer = setTimeout(() => {
        setWidth(window.innerWidth);
      }, 100);
    }
    window.addEventListener("resize", onResize);
    return () => {
      if (timer !== null) clearTimeout(timer);
      window.removeEventListener("resize", onResize);
    };
  }, []);

  const tier = classify(width);
  return {
    tier,
    width,
    isMobile: tier === "mobile",
    isTablet: tier === "tablet",
    isDesktop: tier === "desktop",
  };
}
