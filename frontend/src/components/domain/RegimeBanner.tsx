/**
 * RegimeBanner — top status bar on SectorNewsPage.
 *
 * Shows: SPY %, VIX, REGIME, LEADER sector, LAGGARD sector, RISK level.
 * Bound to the REGIME WS topic via the store.
 */
import { useStore, selectRegime } from "../../lib/store";
import { Pill } from "../primitives";
import { fmtPct, fmtRegime } from "../../lib/format";
import { regimeColor } from "../../lib/colors";

export interface RegimeBannerProps {
  leader?: string | null;
  laggard?: string | null;
  risk?: "LOW" | "MED" | "HIGH" | "EXTREME" | null;
}

export function RegimeBanner({ leader, laggard, risk }: RegimeBannerProps) {
  const regime = useStore(selectRegime);
  const regimeDisplay = fmtRegime(regime?.regime);
  const cells: Array<{ label: string; value: React.ReactNode }> = [
    {
      label: "SPY",
      value: (
        <span className="num">
          {regime ? fmtPct((regime.spy_pct ?? 0) * 100) : "—"}
        </span>
      ),
    },
    {
      label: "VIX",
      value: (
        <span className="num">
          {regime?.vix != null ? regime.vix.toFixed(2) : "—"}
        </span>
      ),
    },
    {
      label: "REGIME",
      // P.78.C3 — an unclassified regime is a normal not-yet-computed state,
      // not an error: render it muted (not bold) with an explanatory tooltip
      // instead of a shouting "UNKNOWN".
      value: regimeDisplay.known ? (
        <span
          style={{ color: regimeColor(regime?.regime ?? null), fontWeight: 700 }}
          title={regimeDisplay.title}
        >
          {regimeDisplay.label}
        </span>
      ) : (
        <span
          style={{ color: "var(--text-tertiary)", fontWeight: 400 }}
          title={regimeDisplay.title}
        >
          {regimeDisplay.label}
        </span>
      ),
    },
    { label: "LEADER", value: leader ?? "—" },
    { label: "LAGGARD", value: laggard ?? "—" },
    {
      label: "RISK",
      value: (
        <Pill variant={
          risk === "EXTREME" ? "err" :
          risk === "HIGH" ? "warn" :
          risk === "MED" ? "info" : "ok"
        }>
          {risk ?? "LOW"}
        </Pill>
      ),
    },
  ];
  return (
    <div
      style={{
        display: "grid",
        gridAutoFlow: "column",
        gridAutoColumns: "1fr",
        gap: 0,
        background: "var(--bg-panel)",
        border: "1px solid var(--border-subtle)",
        borderRadius: "var(--r-md)",
      }}
    >
      {cells.map((c, i) => (
        <div
          key={c.label}
          style={{
            padding: "var(--sp-2) var(--sp-4)",
            borderLeft: i > 0 ? "1px solid var(--border-subtle)" : "none",
            display: "flex",
            flexDirection: "column",
            gap: 2,
          }}
        >
          <span className="label">{c.label}</span>
          <span style={{ fontSize: "var(--fs-md)", fontWeight: 700 }}>
            {c.value}
          </span>
        </div>
      ))}
    </div>
  );
}
