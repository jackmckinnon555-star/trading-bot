/**
 * ExecutionLog — 4 stat blocks (Avg Win, Avg Loss, PF, Avg Slippage) +
 * tail of execution events colored by reason.
 */
import { Panel, KpiBar, Pill } from "../primitives";
import { fmtBps, fmtMoney } from "../../lib/format";
import { useKpis } from "../../lib/hooks/useKpis";
import { useStore, selectLogs } from "../../lib/store";
import { reasonColor } from "../../lib/colors";

export function ExecutionLog() {
  const { data } = useKpis("today");
  const logs = useStore(selectLogs).filter((l) => l.module.startsWith("executor"));

  const items = [
    { key: "avg_win", label: "AVG WIN", value: data ? fmtMoney(data.avg_win) : "—", signal: 1 },
    { key: "avg_loss", label: "AVG LOSS", value: data ? fmtMoney(data.avg_loss) : "—", signal: -1 },
    {
      key: "pf",
      label: "PROFIT FACTOR",
      value: data ? data.profit_factor.toFixed(2) : "—",
      signal: data ? data.profit_factor - 1 : 0,
    },
    { key: "slip", label: "AVG SLIP", value: data ? fmtBps(data.avg_slippage_bps) : "—" },
  ];

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "var(--sp-2)" }}>
      <KpiBar items={items} size="md" />
      <Panel title="EXECUTION TAIL" meta={<Pill variant="info">live</Pill>} flush>
        <div
          style={{
            maxHeight: 200,
            overflow: "auto",
            fontSize: "var(--fs-xs)",
            fontFamily: "var(--font-mono)",
          }}
        >
          {logs.length === 0 ? (
            <div
              style={{
                padding: "var(--sp-3)",
                color: "var(--text-tertiary)",
                letterSpacing: "0.06em",
                textTransform: "uppercase",
              }}
            >
              No executions yet
            </div>
          ) : (
            logs.slice(-30).reverse().map((l, i) => {
              const isSlippage = /slippage_high/i.test(l.message);
              return (
                <div
                  key={i}
                  style={{
                    padding: "2px var(--sp-2)",
                    borderLeft: `2px solid ${
                      isSlippage ? "var(--amber)" : reasonColor(l.message)
                    }`,
                    color: "var(--text-secondary)",
                  }}
                >
                  <span style={{ color: "var(--text-tertiary)" }}>
                    {l.ts.slice(11, 19)}
                  </span>{" "}
                  <span
                    style={{ color: "var(--cyan)", marginRight: 6 }}
                  >
                    {l.module}
                  </span>
                  {l.message}
                </div>
              );
            })
          )}
        </div>
      </Panel>
    </div>
  );
}
