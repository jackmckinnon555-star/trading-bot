/**
 * SectorHeatGrid — 4×3 grid of GICS sector heat cells (11 sectors + 1 filler).
 *
 * Inputs are a per-symbol map of % moves. Empty cell rendered for the 12th
 * tile when only 11 sectors are provided.
 */
import { HeatCell } from "../primitives/HeatCell";

export interface SectorMove {
  symbol: string;
  pct: number;
  name?: string;
}

export interface SectorHeatGridProps {
  data: SectorMove[];
  onCellClick?: (symbol: string) => void;
}

export function SectorHeatGrid({ data, onCellClick }: SectorHeatGridProps) {
  // Pad to 12 cells (4x3) with a placeholder filler.
  const cells: (SectorMove | null)[] = [...data];
  while (cells.length < 12) cells.push(null);

  return (
    <div
      style={{
        display: "grid",
        gridTemplateColumns: "repeat(4, 1fr)",
        gridTemplateRows: "repeat(3, 1fr)",
        gap: "var(--sp-2)",
      }}
    >
      {cells.map((c, i) =>
        c ? (
          <HeatCell
            key={c.symbol}
            symbol={c.symbol}
            pct={c.pct}
            sub={c.name}
            onClick={onCellClick}
          />
        ) : (
          <div
            key={`empty-${i}`}
            aria-hidden
            style={{
              minHeight: 64,
              border: "1px dashed var(--border-subtle)",
              borderRadius: "var(--r-md)",
            }}
          />
        ),
      )}
    </div>
  );
}
