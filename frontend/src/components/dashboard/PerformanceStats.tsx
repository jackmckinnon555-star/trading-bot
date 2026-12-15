/**
 * PerformanceStats — research-backed statistical battery for one strategy.
 *
 * Tests included (curated for trading-strategy evaluation, NOT generic
 * correlation/regression that doesn't apply to non-normal trade returns):
 *
 *   PSR              — Bailey-de-Prado, adjusts Sharpe for fat tails
 *   Bootstrap CI     — Politis-Romano stationary bootstrap
 *   Wilcoxon         — non-parametric "is median P&L > 0?"
 *   Ljung-Box        — autocorrelation diagnostic
 *   Jarque-Bera      — normality / fat-tail test
 *   Regime breakdown — Mann-Whitney U pairwise across regimes
 *   CAPM alpha       — Newey-West HAC vs SPY benchmark
 *
 * Operator can pick the strategy + window. Empty-state handled.
 */
import { useEffect, useState } from "react";
import { Panel, Pill, Term } from "../primitives";
import { useStrategies } from "../../lib/hooks/useStrategies";
import {
  useStrategyStats,
  type StatResult,
  type StatsWindow,
} from "../../lib/hooks/useStats";
import {
  lookupStrategy,
  literatureSharpeText,
  LITERATURE_SHARPE_LABEL,
  LITERATURE_SHARPE_TOOLTIP,
} from "../../lib/strategy_catalog";

const WINDOWS: Array<{ key: StatsWindow; label: string }> = [
  { key: "today", label: "Today" },
  { key: "1w", label: "1 Week" },
  { key: "1m", label: "1 Month" },
  { key: "all", label: "All Time" },
];

export function PerformanceStats() {
  const strategies = useStrategies();
  const [strategyId, setStrategyId] = useState<string>("");
  const [window, setWindow] = useState<StatsWindow>("all");

  // Default selection — first enabled non-demo strategy with closed trades.
  useEffect(() => {
    if (strategyId) return;
    const list = strategies.data?.strategies ?? [];
    const candidate = list.find(
      (s) => s.enabled && s.id !== "MOMENTUM_DEMO" && s.id !== "HELLO_WORLD",
    ) ?? list.find((s) => s.id === "MOMENTUM_DEMO") ?? list[0];
    if (candidate) setStrategyId(candidate.id);
  }, [strategies.data, strategyId]);

  const stats = useStrategyStats(strategyId, window, {
    enabled: !!strategyId,
  });
  const cat = strategyId ? lookupStrategy(strategyId) : null;
  const data = stats.data;

  return (
    <Panel
      title="PERFORMANCE STATS · RESEARCH-BACKED"
      subtitle="How confident are we the results aren't luck?"
      meta={
        data?.status === "ok" && typeof data.psr === "number" ? (
          <Pill
            variant={
              data.psr >= 0.95
                ? "ok"
                : data.psr >= 0.8
                ? "warn"
                : "neutral"
            }
            dot
          >
            PSR {data.psr.toFixed(2)}
          </Pill>
        ) : null
      }
    >
      <div
        style={{
          display: "flex",
          gap: "var(--sp-2)",
          flexWrap: "wrap",
          alignItems: "center",
          paddingBottom: "var(--sp-2)",
          borderBottom: "1px solid var(--border-subtle)",
          marginBottom: "var(--sp-2)",
        }}
      >
        <select
          value={strategyId}
          onChange={(e) => setStrategyId(e.target.value)}
          aria-label="Select strategy for performance breakdown"
          style={selectStyle}
        >
          {(strategies.data?.strategies ?? []).map((s) => (
            <option key={s.id} value={s.id}>
              {lookupStrategy(s.id)?.display ?? s.id}
              {s.enabled ? "" : " (disabled)"}
            </option>
          ))}
        </select>
        <div style={{ display: "flex", gap: 4 }}>
          {WINDOWS.map((w) => (
            <button
              key={w.key}
              type="button"
              onClick={() => setWindow(w.key)}
              aria-pressed={window === w.key}
              style={chipStyle(window === w.key)}
            >
              {w.label}
            </button>
          ))}
        </div>
        {/* P.98 — labelled as a literature figure for the strategy class,
            never as this bot's own (the panel below IS this bot's own). */}
        {cat && literatureSharpeText(cat) ? (
          <span
            style={{
              color: "var(--text-tertiary)",
              fontSize: "var(--fs-xs)",
              marginLeft: "auto",
              fontFamily: "var(--font-sans)",
              fontStyle: "italic",
            }}
            title={LITERATURE_SHARPE_TOOLTIP}
          >
            {LITERATURE_SHARPE_LABEL} {literatureSharpeText(cat)}
          </span>
        ) : null}
      </div>

      {!data ? (
        <Hint>{stats.error ? "Waiting for backend…" : "loading…"}</Hint>
      ) : data.status === "no_data" ? (
        <Hint>{data.hint}</Hint>
      ) : (
        <Body data={data} />
      )}
      {data?.scan_truncated ? (
        <Hint>
          Only the newest 20,000 trades were scanned, so older trades in this
          window are left out of these figures.
        </Hint>
      ) : null}
    </Panel>
  );
}

function Body({ data }: { data: NonNullable<ReturnType<typeof useStrategyStats>["data"]> }) {
  const sr = data.sharpe_observed ?? 0;
  const lo = data.sharpe_ci_low ?? sr;
  const hi = data.sharpe_ci_high ?? sr;
  const psr = data.psr ?? 0;
  return (
    <div
      style={{
        display: "grid",
        gridTemplateColumns: "minmax(240px, 1fr) minmax(240px, 1fr)",
        gap: "var(--sp-3)",
        fontFamily: "var(--font-mono)",
        fontSize: "var(--fs-xs)",
      }}
    >
      <div>
        {/* Sharpe + PSR */}
        <Section title={<><Term id="sharpe">SHARPE</Term> · OBSERVED</>}>
          <div style={{ display: "flex", alignItems: "baseline", gap: "var(--sp-3)" }}>
            <span
              className="num"
              style={{
                fontSize: "var(--fs-xl)",
                fontWeight: 700,
                color: sr >= 0 ? "var(--pos)" : "var(--neg)",
              }}
            >
              {sr.toFixed(3)}
            </span>
            <span style={{ color: "var(--text-tertiary)" }}>
              CI95: <span className="num">{lo.toFixed(2)} – {hi.toFixed(2)}</span>
            </span>
            <span style={{ color: "var(--text-tertiary)" }}>
              n=<span className="num">{data.n_trades}</span>
            </span>
          </div>
        </Section>

        <Section
          title={<><Term id="psr">PSR</Term> · BAILEY-DE-PRADO</>}
          subtitle="P[true Sharpe > 0 | observed sample]"
        >
          <Verdict value={psr.toFixed(3)} verdict={data.psr_verdict ?? ""} ok={psr >= 0.95} />
        </Section>

        {data.wilcoxon ? <StatCard r={data.wilcoxon} /> : null}
        {data.ljung_box ? <StatCard r={data.ljung_box} /> : null}
        {data.jarque_bera ? <StatCard r={data.jarque_bera} /> : null}
      </div>
      <div>
        <Section title="REGIME BREAKDOWN · MANN-WHITNEY U">
          <RegimeMatrix data={data.regime_pvalues ?? {}} />
        </Section>

        <Section
          title="CAPM ALPHA · NEWEY-WEST HAC"
          subtitle="r_strat = α + β · r_spy + ε"
        >
          <div style={{ display: "grid", gridTemplateColumns: "auto 1fr", rowGap: 4, columnGap: 12 }}>
            <span style={{ color: "var(--text-tertiary)" }}>α ($ per day)</span>
            {/* P.101 review A3 — null means "not measured" (under 10 paired
                days), never a zero. */}
            <span
              className={`num ${data.capm_alpha == null ? "" : data.capm_alpha >= 0 ? "num-pos" : "num-neg"}`}
            >
              {data.capm_alpha == null ? "—" : data.capm_alpha.toFixed(2)}
            </span>
            <span style={{ color: "var(--text-tertiary)" }}>p(α)</span>
            <span className="num">{data.capm_alpha_p == null ? "—" : data.capm_alpha_p.toFixed(3)}</span>
            <span style={{ color: "var(--text-tertiary)" }}>β ($ per +1% SPY day)</span>
            <span className="num">{data.capm_beta == null ? "—" : (data.capm_beta / 100).toFixed(2)}</span>
            <span style={{ color: "var(--text-tertiary)" }}>days paired with SPY</span>
            <span className="num">{data.capm_n_days ?? "—"}</span>
          </div>
          <div
            style={{
              marginTop: 4,
              color: "var(--text-secondary)",
              fontSize: "11px",
              lineHeight: 1.45,
            }}
          >
            {data.capm_verdict}
          </div>
          <div
            style={{
              marginTop: 4,
              color: "var(--text-tertiary)",
              fontSize: "10px",
              fontFamily: "var(--font-sans)",
              fontStyle: "italic",
            }}
          >
            Benchmark = SPY daily close (via yfinance). HAC standard
            errors via Newey-West with auto-selected lag.
          </div>
        </Section>

        <Section title={<><Term id="sharpe">ROLLING SHARPE</Term> · 20D</>}>
          {(data.rolling_sharpe ?? []).length === 0 ? (
            <Hint>Need ≥ 20 trading days of closed trades.</Hint>
          ) : (
            <RollingSpark
              values={data.rolling_sharpe ?? []}
              dates={data.rolling_sharpe_dates ?? []}
            />
          )}
        </Section>
      </div>
    </div>
  );
}

function StatCard({ r }: { r: StatResult }) {
  const ok =
    r.p_value !== null &&
    (r.name.startsWith("Wilcoxon")
      ? r.p_value < 0.05  // edge-detected
      : r.p_value >= 0.05); // null result is acceptable for LB / JB
  return (
    <Section title={r.name.toUpperCase()} subtitle={r.detail}>
      <Verdict
        value={r.p_value === null ? "—" : `p=${r.p_value.toFixed(4)}`}
        verdict={r.verdict}
        ok={ok}
      />
    </Section>
  );
}

function Verdict({
  value,
  verdict,
  ok,
}: {
  value: string;
  verdict: string;
  ok: boolean;
}) {
  return (
    <div
      style={{
        display: "flex",
        alignItems: "baseline",
        gap: 8,
      }}
    >
      <span
        className="num"
        style={{
          fontSize: "var(--fs-sm)",
          fontWeight: 700,
          color: ok ? "var(--pos)" : "var(--text-secondary)",
        }}
      >
        {value}
      </span>
      <span style={{ color: "var(--text-secondary)", fontSize: "11px" }}>
        {verdict}
      </span>
    </div>
  );
}

function Section({
  title,
  subtitle,
  children,
}: {
  title: React.ReactNode;
  subtitle?: string;
  children: React.ReactNode;
}) {
  return (
    <div style={{ marginBottom: "var(--sp-3)" }}>
      <div
        style={{
          color: "var(--text-tertiary)",
          fontSize: "10px",
          letterSpacing: "0.08em",
          textTransform: "uppercase",
          marginBottom: 2,
        }}
      >
        {title}
      </div>
      {subtitle ? (
        <div
          style={{
            color: "var(--text-tertiary)",
            fontSize: "10px",
            fontFamily: "var(--font-sans)",
            fontStyle: "italic",
            marginBottom: 4,
          }}
        >
          {subtitle}
        </div>
      ) : null}
      <div>{children}</div>
    </div>
  );
}

function RegimeMatrix({
  data,
}: {
  data: Record<string, Record<string, number>>;
}) {
  const keys = Object.keys(data);
  if (keys.length < 2) {
    return (
      <Hint>
        Need ≥ 2 regimes with ≥ 5 trades each. Most pairwise comparisons fall
        back to "single regime — no comparison".
      </Hint>
    );
  }
  return (
    <table
      style={{
        width: "100%",
        borderCollapse: "collapse",
        fontFamily: "var(--font-mono)",
        fontSize: "10px",
      }}
    >
      <thead>
        <tr>
          <th style={{ padding: 2 }}></th>
          {keys.map((k) => (
            <th
              key={k}
              style={{
                padding: 2,
                color: "var(--text-tertiary)",
                textTransform: "uppercase",
                fontWeight: 500,
                letterSpacing: "0.06em",
              }}
            >
              {k}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {keys.map((a) => (
          <tr key={a}>
            <th
              style={{
                padding: 2,
                textAlign: "right",
                color: "var(--text-tertiary)",
                textTransform: "uppercase",
                fontWeight: 500,
                letterSpacing: "0.06em",
              }}
            >
              {a}
            </th>
            {keys.map((b) => {
              const cell = data[a]?.[b];
              if (a === b) {
                return <td key={b} style={{ padding: 2, color: "var(--text-tertiary)" }}>—</td>;
              }
              if (cell === undefined) {
                return <td key={b} style={{ padding: 2, color: "var(--text-tertiary)" }}>n/a</td>;
              }
              const sig = cell < 0.05;
              return (
                <td
                  key={b}
                  className="num"
                  style={{
                    padding: 2,
                    textAlign: "right",
                    color: sig ? "var(--amber)" : "var(--text-secondary)",
                    fontWeight: sig ? 600 : 400,
                  }}
                >
                  {cell.toFixed(3)}
                </td>
              );
            })}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function RollingSpark({ values, dates }: { values: number[]; dates: string[] }) {
  if (values.length === 0) return null;
  const min = Math.min(...values);
  const max = Math.max(...values);
  const range = Math.max(0.001, max - min);
  const last = values[values.length - 1] ?? 0;
  const lastDate = dates[dates.length - 1] ?? "";
  return (
    <div>
      <svg
        width="100%"
        viewBox="0 0 200 30"
        preserveAspectRatio="none"
        style={{ display: "block" }}
      >
        <polyline
          points={values
            .map((v, i) => {
              const x = (i / Math.max(1, values.length - 1)) * 200;
              const y = 30 - ((v - min) / range) * 28 - 1;
              return `${x.toFixed(1)},${y.toFixed(1)}`;
            })
            .join(" ")}
          stroke={last >= 0 ? "var(--pos)" : "var(--neg)"}
          fill="none"
          strokeWidth="1.5"
        />
        <line x1="0" x2="200" y1="15" y2="15" stroke="var(--border-subtle)" strokeWidth="0.5" />
      </svg>
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          color: "var(--text-tertiary)",
          fontSize: "10px",
          marginTop: 2,
        }}
      >
        <span>{dates[0]}</span>
        <span>
          last: <span className="num">{last.toFixed(2)}</span> ({lastDate})
        </span>
      </div>
    </div>
  );
}

function Hint({ children }: { children: React.ReactNode }) {
  return (
    <div
      style={{
        color: "var(--text-tertiary)",
        fontSize: "var(--fs-xs)",
        padding: "var(--sp-2)",
        lineHeight: 1.5,
      }}
    >
      {children}
    </div>
  );
}

const selectStyle: React.CSSProperties = {
  background: "var(--bg-app)",
  border: "1px solid var(--border-subtle)",
  color: "var(--text-primary)",
  padding: "4px 6px",
  fontFamily: "var(--font-mono)",
  fontSize: "var(--fs-xs)",
  borderRadius: "var(--r-sm)",
};

const chipStyle = (active: boolean): React.CSSProperties => ({
  padding: "3px 8px",
  background: active ? "var(--bg-panel-elevated)" : "transparent",
  color: active ? "var(--text-primary)" : "var(--text-tertiary)",
  border: `1px solid ${active ? "var(--cyan)" : "var(--border-subtle)"}`,
  borderRadius: "var(--r-sm)",
  fontSize: "var(--fs-xs)",
  letterSpacing: "0.06em",
  fontWeight: 600,
  fontFamily: "var(--font-mono)",
  cursor: "pointer",
});
