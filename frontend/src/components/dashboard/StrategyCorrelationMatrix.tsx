/**
 * StrategyCorrelationMatrix — heatmap of pairwise correlation of each
 * strategy's DAILY realized P&L, measured over the days both strategies
 * traded (P.101 — it used to pair per-trade P&L by list position), with
 * bootstrap 95% CIs.
 *
 * Operator question this answers: "Are my strategies actually
 * diversified, or are two of them basically the same trade?" Shows
 * green for low correlation (good), amber for moderate, red for ρ > 0.7
 * (effectively the same trade — diversification benefit gone).
 *
 * Hidden when fewer than 2 strategies have ≥ 10 trading days of closes.
 */
import { Panel, Pill } from "../primitives";
import { lookupStrategy } from "../../lib/strategy_catalog";
import {
  useStrategyCorrelation,
  type CorrelationCell,
} from "../../lib/hooks/useStats";

export function StrategyCorrelationMatrix() {
  const { data, error, isLoading } = useStrategyCorrelation();
  if (error || isLoading || !data) return null;
  if (data.status !== "ok") return null;
  const keys = data.strategies_with_data ?? [];
  if (keys.length < 2) return null;

  return (
    <Panel
      title="STRATEGY CORRELATION · PAIRWISE"
      subtitle="Do our strategies win and lose together?"
      meta={
        <Pill variant="info">
          {keys.length} STRATEG{keys.length === 1 ? "Y" : "IES"}
        </Pill>
      }
    >
      <div
        style={{
          color: "var(--text-tertiary)",
          fontSize: "10px",
          marginBottom: 6,
          fontFamily: "var(--font-sans)",
          fontStyle: "italic",
        }}
      >
        Pearson ρ on daily P&L over shared trading days (≥ {data.min_days ?? data.min_obs} days).
        ρ {">"} 0.7 = strategies are effectively the same trade — diversification benefit gone.
      </div>
      <div style={{ overflowX: "auto" }}>
        <table
          style={{
            borderCollapse: "collapse",
            fontFamily: "var(--font-mono)",
            fontSize: "10px",
          }}
        >
          <thead>
            <tr>
              <th />
              {keys.map((k) => (
                <th
                  key={k}
                  style={{
                    padding: "6px 4px",
                    color: "var(--text-tertiary)",
                    letterSpacing: "0.06em",
                    textTransform: "uppercase",
                    fontWeight: 500,
                    minWidth: 64,
                    fontSize: "10px",
                  }}
                  title={lookupStrategy(k)?.display ?? k}
                >
                  {(lookupStrategy(k)?.display ?? k).slice(0, 12)}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {keys.map((a) => (
              <tr key={a}>
                <th
                  style={{
                    textAlign: "right",
                    padding: "4px 6px",
                    color: "var(--text-tertiary)",
                    letterSpacing: "0.06em",
                    textTransform: "uppercase",
                    fontWeight: 500,
                    whiteSpace: "nowrap",
                  }}
                >
                  {(lookupStrategy(a)?.display ?? a).slice(0, 14)}
                </th>
                {keys.map((b) => {
                  if (a === b) {
                    return (
                      <td key={b} style={diagCell}>
                        —
                      </td>
                    );
                  }
                  const cell = data.matrix[a]?.[b];
                  return <CorrCell key={b} cell={cell ?? null} />;
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Panel>
  );
}

function CorrCell({ cell }: { cell: CorrelationCell | null }) {
  if (!cell) {
    return (
      <td style={{ ...diagCell, color: "var(--text-tertiary)" }} title="not enough shared trading days">
        n/a
      </td>
    );
  }
  const rho = cell.rho;
  const abs = Math.abs(rho);
  let bg: string;
  let text: string;
  if (abs >= 0.7) {
    bg = rho >= 0 ? "rgba(255,77,77,0.30)" : "rgba(255,77,77,0.30)";
    text = "var(--neg)";
  } else if (abs >= 0.4) {
    bg = "rgba(231,167,33,0.20)";
    text = "var(--amber)";
  } else {
    bg = "rgba(46,204,113,0.15)";
    text = "var(--pos)";
  }
  const ciTooltip = `${cell.n.toFixed(0)} shared days  ·  CI95: [${cell.ci_low.toFixed(2)}, ${cell.ci_high.toFixed(2)}]`;
  return (
    <td
      style={{
        padding: "4px 6px",
        textAlign: "center",
        background: bg,
        color: text,
        fontWeight: 600,
        border: "1px solid var(--border-subtle)",
        cursor: "help",
      }}
      title={ciTooltip}
    >
      {rho >= 0 ? "+" : ""}
      {rho.toFixed(2)}
    </td>
  );
}

const diagCell: React.CSSProperties = {
  padding: "4px 6px",
  textAlign: "center",
  background: "var(--bg-app)",
  color: "var(--text-tertiary)",
  border: "1px solid var(--border-subtle)",
};
