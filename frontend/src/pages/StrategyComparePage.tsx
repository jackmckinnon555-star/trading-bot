/**
 * StrategyComparePage (P.41.E E6) — `/strategies/compare?a=X&b=Y` view.
 *
 * Side-by-side performance comparison between any two registered
 * strategies. Reuses existing `useStrategyStats` (one query per side,
 * pre-existing endpoint at /api/analytics/stats?strategy=X).
 *
 * Operator workflow:
 *   1. Reach via cmdk command "Compare strategies…" or paste deep-link
 *   2. Pick A + B from dropdowns; URL updates so the comparison is
 *      shareable + bookmarkable
 *   3. Read per-stat rows + a winner indicator per row
 */
import { useMemo } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { Panel, Pill } from "../components/primitives";
import { useStrategies } from "../lib/hooks/useStrategies";
import { useStrategyStats, type StatsWindow } from "../lib/hooks/useStats";
import { lookupStrategy } from "../lib/strategy_catalog";

const WINDOWS: StatsWindow[] = ["today", "1w", "1m", "all"];

interface StatRowDef {
  label: string;
  pick: (s: any) => number | null | undefined;
  fmt: (v: number) => string;
  /** Higher value wins by default. Some metrics (max_dd) are inverted. */
  higherIsBetter: boolean;
  /** Optional explainer rendered as a tooltip. */
  hint?: string;
}

const ROWS: StatRowDef[] = [
  {
    label: "TRADES",
    pick: (s) => s?.n_trades,
    fmt: (v) => Math.round(v).toString(),
    higherIsBetter: true,
    hint: "Number of closed trades in the selected window.",
  },
  {
    label: "SHARPE",
    pick: (s) => s?.sharpe_observed,
    fmt: (v) => v.toFixed(2),
    higherIsBetter: true,
    hint: "Annualized risk-adjusted return; higher is better.",
  },
  {
    label: "SHARPE CI LOW",
    pick: (s) => s?.sharpe_ci_low,
    fmt: (v) => v.toFixed(2),
    higherIsBetter: true,
    hint: "Bootstrap 95% CI lower bound; honesty floor on the headline.",
  },
  {
    label: "SHARPE CI HIGH",
    pick: (s) => s?.sharpe_ci_high,
    fmt: (v) => v.toFixed(2),
    higherIsBetter: true,
  },
  {
    label: "PSR",
    pick: (s) => s?.psr,
    fmt: (v) => v.toFixed(3),
    higherIsBetter: true,
    hint:
      "Probabilistic Sharpe Ratio (López de Prado). ≥ 0.95 = strategy " +
      "Sharpe is real after adjusting for higher moments.",
  },
  {
    label: "CAPM α ($/day)",
    pick: (s) => s?.capm_alpha ?? undefined,
    fmt: (v) => v.toFixed(2),
    higherIsBetter: true,
    hint: "Daily dollar P&L not explained by SPY. Positive = edge beyond market beta.",
  },
  {
    label: "CAPM α p-VALUE",
    pick: (s) => s?.capm_alpha_p ?? undefined,
    fmt: (v) => v.toFixed(3),
    higherIsBetter: false,
    hint:
      "Probability the observed alpha is luck. Lower is better; < 0.05 " +
      "is the conventional significance threshold.",
  },
  {
    label: "CAPM β ($ per +1% SPY)",
    pick: (s) => (s?.capm_beta == null ? undefined : s.capm_beta / 100),
    fmt: (v) => v.toFixed(2),
    higherIsBetter: false,
    hint: "Dollars of daily P&L per +1% SPY day. Closer to 0 = less market exposure.",
  },
];

export default function StrategyComparePage() {
  const [params, setParams] = useSearchParams();
  const strategies = useStrategies();

  const a = (params.get("a") ?? "").toUpperCase();
  const b = (params.get("b") ?? "").toUpperCase();
  const window = (params.get("window") as StatsWindow) || "all";

  const setA = (v: string) => {
    const next = new URLSearchParams(params);
    if (v) next.set("a", v);
    else next.delete("a");
    setParams(next, { replace: false });
  };
  const setB = (v: string) => {
    const next = new URLSearchParams(params);
    if (v) next.set("b", v);
    else next.delete("b");
    setParams(next, { replace: false });
  };
  const setWindow = (v: StatsWindow) => {
    const next = new URLSearchParams(params);
    next.set("window", v);
    setParams(next, { replace: true });
  };

  const allIds = useMemo(() => {
    const fromBackend = (strategies.data?.strategies ?? []).map((s) => s.id);
    return Array.from(new Set(fromBackend)).sort();
  }, [strategies.data]);

  const statsA = useStrategyStats(a || null, window);
  const statsB = useStrategyStats(b || null, window);

  const dataA = statsA.data?.status === "ok" ? statsA.data : undefined;
  const dataB = statsB.data?.status === "ok" ? statsB.data : undefined;

  const catA = a ? lookupStrategy(a) : undefined;
  const catB = b ? lookupStrategy(b) : undefined;
  const labelA = catA?.display ?? a ?? "—";
  const labelB = catB?.display ?? b ?? "—";

  return (
    <div
      style={{
        padding: "var(--sp-4)",
        display: "flex",
        flexDirection: "column",
        gap: "var(--sp-4)",
        maxWidth: 1200,
        margin: "0 auto",
      }}
    >
      <header
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
        }}
      >
        <div>
          <Link
            to="/"
            style={{
              color: "var(--text-tertiary)",
              fontFamily: "var(--font-mono)",
              fontSize: "var(--fs-xs)",
              textDecoration: "none",
            }}
          >
            ← Back to dashboard
          </Link>
          <h1
            style={{
              color: "var(--text-primary)",
              fontSize: "var(--fs-lg)",
              margin: "var(--sp-1) 0 0",
              letterSpacing: "0.04em",
            }}
          >
            Strategy comparison
          </h1>
        </div>
        <div style={{ display: "inline-flex", gap: "var(--sp-1)" }}>
          {WINDOWS.map((w) => (
            <button
              key={w}
              type="button"
              onClick={() => setWindow(w)}
              aria-pressed={window === w}
              style={{
                background: window === w ? "var(--cyan)" : "transparent",
                color: window === w ? "var(--bg-app)" : "var(--text-secondary)",
                border: `1px solid ${
                  window === w ? "var(--cyan)" : "var(--border-default)"
                }`,
                padding: "4px 12px",
                fontFamily: "var(--font-mono)",
                fontSize: "var(--fs-xs)",
                fontWeight: 700,
                letterSpacing: "0.05em",
                textTransform: "uppercase",
                borderRadius: "var(--r-sm)",
                cursor: "pointer",
              }}
            >
              {w}
            </button>
          ))}
        </div>
      </header>

      <Panel title="SELECTION" flush>
        <div
          style={{
            padding: "var(--sp-3)",
            display: "grid",
            gridTemplateColumns: "1fr auto 1fr",
            gap: "var(--sp-3)",
            alignItems: "center",
          }}
        >
          <StrategyPicker
            label="A"
            value={a}
            options={allIds}
            disabledOption={b}
            onChange={setA}
          />
          <span
            style={{
              color: "var(--text-tertiary)",
              fontFamily: "var(--font-mono)",
              fontSize: "var(--fs-md)",
            }}
          >
            vs
          </span>
          <StrategyPicker
            label="B"
            value={b}
            options={allIds}
            disabledOption={a}
            onChange={setB}
          />
        </div>
      </Panel>

      {!a || !b ? (
        <Panel title="" flush>
          <div
            style={{
              padding: "var(--sp-4)",
              color: "var(--text-tertiary)",
              fontFamily: "var(--font-mono)",
              fontSize: "var(--fs-sm)",
            }}
          >
            Pick two strategies to compare their post-cost performance
            stats over the selected window.
          </div>
        </Panel>
      ) : (
        <Panel title={`${labelA}  vs  ${labelB}  ·  ${window}`} flush>
          <div
            role="table"
            style={{
              display: "grid",
              gridTemplateColumns: "200px 1fr 1fr 64px",
              fontFamily: "var(--font-mono)",
              fontSize: "var(--fs-xs)",
            }}
          >
            <HeaderCell>STAT</HeaderCell>
            <HeaderCell align="right">{labelA}</HeaderCell>
            <HeaderCell align="right">{labelB}</HeaderCell>
            <HeaderCell align="right">WINNER</HeaderCell>
            {ROWS.map((row) => (
              <Row
                key={row.label}
                row={row}
                a={row.pick(dataA)}
                b={row.pick(dataB)}
              />
            ))}
          </div>
          {(statsA.isLoading || statsB.isLoading) && (
            <div
              style={{
                padding: "var(--sp-2) var(--sp-3)",
                color: "var(--text-tertiary)",
                fontSize: "var(--fs-xs)",
              }}
            >
              Loading…
            </div>
          )}
          {statsA.data?.status === "no_data" && (
            <NoDataNote name={labelA} hint={statsA.data.hint} />
          )}
          {statsB.data?.status === "no_data" && (
            <NoDataNote name={labelB} hint={statsB.data.hint} />
          )}
        </Panel>
      )}
    </div>
  );
}

function StrategyPicker({
  label,
  value,
  options,
  disabledOption,
  onChange,
}: {
  label: string;
  value: string;
  options: string[];
  disabledOption: string;
  onChange: (v: string) => void;
}) {
  return (
    <label
      style={{
        display: "flex",
        flexDirection: "column",
        gap: 4,
        fontFamily: "var(--font-mono)",
      }}
    >
      <span
        style={{
          color: "var(--text-tertiary)",
          fontSize: "10px",
          letterSpacing: "0.10em",
          textTransform: "uppercase",
        }}
      >
        Strategy {label}
      </span>
      <select
        value={value}
        onChange={(e) => onChange(e.target.value)}
        style={{
          background: "var(--bg-panel-elevated)",
          color: "var(--text-primary)",
          border: "1px solid var(--border-default)",
          padding: "8px 10px",
          fontFamily: "var(--font-mono)",
          fontSize: "var(--fs-sm)",
          borderRadius: "var(--r-sm)",
        }}
      >
        <option value="">— select —</option>
        {options.map((id) => {
          const cat = lookupStrategy(id);
          const display = cat ? `${cat.display} (${id})` : id;
          return (
            <option key={id} value={id} disabled={id === disabledOption}>
              {display}
            </option>
          );
        })}
      </select>
    </label>
  );
}

function HeaderCell({
  children,
  align,
}: {
  children: React.ReactNode;
  align?: "right";
}) {
  return (
    <div
      style={{
        padding: "8px var(--sp-3)",
        background: "var(--bg-panel-elevated)",
        color: "var(--text-tertiary)",
        textTransform: "uppercase",
        letterSpacing: "0.06em",
        fontSize: "10px",
        fontWeight: 700,
        textAlign: align ?? "left",
        borderBottom: "1px solid var(--border-default)",
      }}
    >
      {children}
    </div>
  );
}

function Row({
  row,
  a,
  b,
}: {
  row: StatRowDef;
  a: number | null | undefined;
  b: number | null | undefined;
}) {
  const validA = typeof a === "number" && Number.isFinite(a);
  const validB = typeof b === "number" && Number.isFinite(b);
  let winner: "A" | "B" | "tie" | null = null;
  if (validA && validB) {
    if (a === b) {
      winner = "tie";
    } else if ((a! > b!) === row.higherIsBetter) {
      winner = "A";
    } else {
      winner = "B";
    }
  }

  return (
    <>
      <div
        title={row.hint}
        style={{
          padding: "6px var(--sp-3)",
          color: "var(--text-secondary)",
          borderBottom: "1px solid var(--border-subtle)",
        }}
      >
        {row.label}
      </div>
      <div
        style={{
          padding: "6px var(--sp-3)",
          color:
            winner === "A" ? "var(--pos)" : "var(--text-primary)",
          fontWeight: winner === "A" ? 700 : 400,
          textAlign: "right",
          borderBottom: "1px solid var(--border-subtle)",
        }}
        className="num"
      >
        {validA ? row.fmt(a!) : "—"}
      </div>
      <div
        style={{
          padding: "6px var(--sp-3)",
          color:
            winner === "B" ? "var(--pos)" : "var(--text-primary)",
          fontWeight: winner === "B" ? 700 : 400,
          textAlign: "right",
          borderBottom: "1px solid var(--border-subtle)",
        }}
        className="num"
      >
        {validB ? row.fmt(b!) : "—"}
      </div>
      <div
        style={{
          padding: "6px var(--sp-3)",
          textAlign: "right",
          borderBottom: "1px solid var(--border-subtle)",
        }}
      >
        {winner === "A" ? (
          <Pill variant="ok" dot={false}>
            A
          </Pill>
        ) : winner === "B" ? (
          <Pill variant="ok" dot={false}>
            B
          </Pill>
        ) : winner === "tie" ? (
          <Pill variant="neutral" dot={false}>
            =
          </Pill>
        ) : (
          <span style={{ color: "var(--text-tertiary)" }}>—</span>
        )}
      </div>
    </>
  );
}

function NoDataNote({ name, hint }: { name: string; hint?: string }) {
  return (
    <div
      style={{
        padding: "var(--sp-2) var(--sp-3)",
        color: "var(--text-tertiary)",
        fontSize: "var(--fs-xs)",
        background: "var(--bg-app)",
        borderTop: "1px solid var(--border-subtle)",
      }}
    >
      <strong>{name}</strong>: no closed trades in this window.
      {hint ? ` ${hint}` : ""}
    </div>
  );
}
