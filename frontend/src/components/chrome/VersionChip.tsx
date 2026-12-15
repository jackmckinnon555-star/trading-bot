/**
 * VersionChip (P.90 B8) — running-version identity in the header.
 *
 * Shows the backend's APP_VERSION from `/api/health/summary` ("p48.2"
 * in a packaged build, "dev" in a source checkout). Reuses the shared
 * useHealthSummary poll — zero extra requests. When the backend spots a
 * newer local installer (`update_available`), the chip turns amber so
 * the operator stops running stale builds for days; the tooltip names
 * both versions. Renders nothing until the first summary arrives.
 */
import { Pill } from "../primitives";
import { useHealthSummary } from "../../lib/hooks/useHealthSummary";

export function VersionChip() {
  const { data } = useHealthSummary();
  const running = data?.app_version;
  if (!running) return null;

  const newest = data?.newest_installer_version;
  const update = Boolean(data?.update_available && newest);
  const title = update
    ? `Update: ${newest} available (you're on ${running}). Run the new TraTrading-Setup.exe to install it.`
    : `Running version ${running}`;

  return (
    <span data-testid="version-chip" style={{ flexShrink: 0 }}>
      <Pill variant={update ? "warn" : "neutral"} dot={update} title={title}>
        {update ? `${running} → ${newest}` : running}
      </Pill>
    </span>
  );
}
