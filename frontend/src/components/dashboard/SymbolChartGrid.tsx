/**
 * SymbolChartGrid — responsive grid of `SymbolChart` tiles, one per
 * symbol the bot has touched today.
 *
 * Renders nothing when there are no active symbols (so the dashboard
 * doesn't show an empty placeholder when the bot hasn't traded).
 */
import { EmptyPlaceholder, Panel } from "../primitives";
import { useActiveSymbols } from "../../lib/hooks/useSymbolBars";
import { SymbolChart } from "./SymbolChart";
import { TechnicalContextToggle } from "./TechnicalContextToggle";

export function SymbolChartGrid() {
  const { data, error } = useActiveSymbols();
  const symbols = data?.symbols ?? [];

  if (error || data?.status === "no_db") {
    return null;
  }
  if (symbols.length === 0) {
    return (
      <Panel title="PRICE ACTION · ACTIVE SYMBOLS">
        <EmptyPlaceholder
          icon="📊"
          headline="No active symbols yet"
          hint="Charts appear here once the bot opens its first trade."
        />
      </Panel>
    );
  }

  return (
    <div
      // P.41.M — `data-stack="auto"` enrolls this grid in the global
      // narrow-viewport collapse rule (globals.css:138). At 150% browser
      // zoom on a 1920px monitor the effective viewport is ~1280px and
      // 280px tiles would push horizontal scroll; the data-stack rule
      // collapses to a single column instead.
      data-stack="auto"
      style={{
        display: "grid",
        // Tile auto-fits at ~280px min — keeps the grid readable across
        // 1280–2560 viewports without media queries.
        gridTemplateColumns: "repeat(auto-fill, minmax(280px, 1fr))",
        gap: "var(--sp-3)",
      }}
    >
      {symbols.map((s) => (
        <div key={s.symbol} style={{ display: "flex", flexDirection: "column", gap: 4 }}>
          <SymbolChart symbol={s.symbol} />
          {/* P.101 E — collapsible technical context (fetched only when opened). */}
          <TechnicalContextToggle symbol={s.symbol} />
        </div>
      ))}
    </div>
  );
}
