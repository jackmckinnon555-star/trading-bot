/**
 * BaselineSummaryCard — small dashboard card surfacing the parallel
 * BASELINE subsystem at a glance (P.41.H.D).
 *
 * Shows: per-strategy current-week pace bar (sleeve P&L) + tick count
 * + link to /baseline. Empty-state when subsystem disabled.
 */
import { Link } from "react-router-dom";

import { Panel, Pill } from "../primitives";
import { fmtMoney } from "../../lib/format";
import { useBaselineState } from "../../lib/hooks/useBaseline";

export function BaselineSummaryCard(): JSX.Element {
  const { data, isError } = useBaselineState({ failFast: true });
  if (isError || !data) {
    return (
      <Panel title="BASELINE">
        <div style={emptyCopy}>
          Loading baseline state…
        </div>
      </Panel>
    );
  }
  if (!data.enabled) {
    return (
      <Panel
        title="BASELINE"
        meta={<Pill variant="warn">OFF</Pill>}
      >
        <div style={emptyCopy}>
          Parallel subsystem off. Open Settings → Baseline to enable.
          When on, every registered strategy runs against a virtual
          $10k book; you'll see weekly reports at{" "}
          <Link to="/baseline" style={{ color: "var(--cyan)" }}>
            /baseline
          </Link>
          .
        </div>
      </Panel>
    );
  }
  const books = data.books ?? [];
  return (
    <Panel
      title="BASELINE"
      meta={<Pill variant="info">PARALLEL · {data.tick_count} ticks</Pill>}
    >
      {books.length === 0 ? (
        <div style={emptyCopy}>
          Books opening… first synthetic trade fires within ~30 seconds.
        </div>
      ) : (
        <div
          style={{
            display: "flex",
            flexDirection: "column",
            gap: 6,
            padding: "var(--sp-2) var(--sp-3)",
          }}
        >
          {books.slice(0, 6).map((b) => (
            <div
              key={b.id}
              data-strategy={b.strategy_id}
              style={{
                display: "grid",
                gridTemplateColumns: "minmax(0, 1fr) 90px",
                alignItems: "center",
                gap: "var(--sp-2)",
                fontSize: "var(--fs-xs)",
              }}
            >
              <span
                // P.41.L — title attribute so the full strategy id is
                // reachable on hover when the cell ellipsizes.
                title={b.strategy_id}
                style={{
                  color: "var(--text-secondary)",
                  whiteSpace: "nowrap",
                  overflow: "hidden",
                  textOverflow: "ellipsis",
                }}
              >
                {b.strategy_id}
              </span>
              <span
                style={{
                  textAlign: "right",
                  fontVariantNumeric: "tabular-nums",
                  color:
                    b.pnl >= 0
                      ? "var(--pos)"
                      : "var(--neg)",
                }}
              >
                {fmtMoney(b.pnl)}
              </span>
            </div>
          ))}
          <Link
            to="/baseline"
            style={{
              fontSize: "var(--fs-xs)",
              color: "var(--cyan)",
              textDecoration: "none",
              marginTop: 4,
            }}
          >
            View weekly report →
          </Link>
        </div>
      )}
    </Panel>
  );
}


const emptyCopy: React.CSSProperties = {
  padding: "var(--sp-3)",
  color: "var(--text-tertiary)",
  fontSize: "var(--fs-xs)",
  lineHeight: 1.5,
};
