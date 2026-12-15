/**
 * useReloadOnVersionChange (P.99) — after an upgrade, an already-open window
 * reloads once onto the new UI.
 *
 * The backend reports its release in `/api/health/summary` (`app_version`,
 * polled every 5 s). This remembers the first real release it sees on this
 * page; when a later poll reports a different one (the app was upgraded and
 * restarted underneath the open window), it reloads. index.html is served
 * no-cache, so the reload fetches the new bundle.
 *
 * Guards:
 *   - "dev" (a source checkout) is ignored.
 *   - sessionStorage `tra:reloaded-for` remembers the release it reloaded for,
 *     so a page that comes back still behind never loops.
 *   - Never while a dialog is open (`[aria-modal="true"]`): the next poll
 *     tries again, so a confirm or a half-typed setting isn't thrown away.
 *
 * Residual: a page first loaded while the backend was already on the new
 * release has nothing older to compare against; the installer's own window
 * restart (Batch 6) covers that case.
 */
import { useEffect, useRef } from "react";
import { useHealthSummary } from "./useHealthSummary";

export const RELOADED_FOR_KEY = "tra:reloaded-for";

function dialogOpen(): boolean {
  return document.querySelector('[aria-modal="true"]') !== null;
}

export function useReloadOnVersionChange(
  reload: () => void = () => window.location.reload(),
): void {
  const { data, dataUpdatedAt } = useHealthSummary();
  const version = data?.app_version ?? null;
  const firstSeen = useRef<string | null>(null);
  const reloadRef = useRef(reload);
  reloadRef.current = reload;

  useEffect(() => {
    if (!version || version === "dev") return;
    if (firstSeen.current === null) {
      firstSeen.current = version;
      return;
    }
    if (version === firstSeen.current) return;

    let reloadedFor: string | null = null;
    try {
      reloadedFor = window.sessionStorage.getItem(RELOADED_FOR_KEY);
    } catch {
      /* storage blocked — fall through; the reload itself still happens once */
    }
    if (reloadedFor === version) return;
    if (dialogOpen()) return;

    try {
      window.sessionStorage.setItem(RELOADED_FOR_KEY, version);
    } catch {
      /* ignore */
    }
    reloadRef.current();
  }, [version, dataUpdatedAt]);
}
