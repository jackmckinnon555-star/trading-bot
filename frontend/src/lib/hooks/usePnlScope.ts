/**
 * usePnlScope (P.98 H) — what the top-right header P&L describes.
 *
 * "system"  — THIS install's own trades (the default): its total since the
 *             account baseline was set, today's result, and one bar per
 *             trading day.
 * "account" — the whole broker account, exactly as the header showed it
 *             before P.98 H (anything else on a shared key included).
 *
 * Persistence mirrors useViewMode: localStorage `tra:header-pnl-scope`, plus
 * a CustomEvent so the header, the Settings panel and the reset panel all
 * react in the same frame.
 */
import { useCallback, useEffect, useState } from "react";

export type PnlScope = "system" | "account";

export const PNL_SCOPE_KEY = "tra:header-pnl-scope";
const PNL_SCOPE_EVENT = "tra:header-pnl-scope-changed";

export function readPnlScope(): PnlScope {
  try {
    return localStorage.getItem(PNL_SCOPE_KEY) === "account"
      ? "account"
      : "system";
  } catch {
    return "system";
  }
}

export function writePnlScope(scope: PnlScope): void {
  try {
    localStorage.setItem(PNL_SCOPE_KEY, scope);
  } catch {
    /* ignore quota / SSR errors */
  }
  window.dispatchEvent(
    new CustomEvent<PnlScope>(PNL_SCOPE_EVENT, { detail: scope }),
  );
}

export function usePnlScope(): [PnlScope, (scope: PnlScope) => void] {
  const [scope, setScope] = useState<PnlScope>(() => readPnlScope());

  useEffect(() => {
    function onChange(e: Event) {
      const s = (e as CustomEvent<PnlScope>).detail;
      if (s === "system" || s === "account") setScope(s);
    }
    window.addEventListener(PNL_SCOPE_EVENT, onChange);
    return () => window.removeEventListener(PNL_SCOPE_EVENT, onChange);
  }, []);

  const set = useCallback((s: PnlScope) => {
    setScope(s);
    writePnlScope(s);
  }, []);

  return [scope, set];
}
