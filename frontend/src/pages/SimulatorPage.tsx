/**
 * SimulatorPage — full Step 41 layout.
 *
 *   ┌─ Config form (left) ──────┐  ┌─ Results panel (right) ──────────┐
 *   │ start / end                │  │ Sharpe / Sortino / Calmar / DD%   │
 *   │ atr stop / target / hold   │  │ MC 95% CIs                        │
 *   │ min score / equity / slip  │  │ Equity curve                      │
 *   │ MC runs                    │  │                                    │
 *   │ [RUN]                      │  │                                    │
 *   └────────────────────────────┘  └────────────────────────────────────┘
 */
import { useEffect, useMemo, useState } from "react";
import { Panel, ProgressBar, StatBlock } from "../components/primitives";
import {
  useRunSimulation,
  useSimResults,
  useSimStatus,
  type SimRunIn,
} from "../lib/hooks/useSimulation";
import { fmtMoney, fmtPct } from "../lib/format";
import { EquityCurve } from "../components/charts/EquityCurve";

const DEFAULTS: SimRunIn = {
  start: "2026-01-01",
  end: "2026-04-26",
  atr_stop_mult: 2.0,
  atr_target_mult: 4.0,
  hold_mult: 2.0,
  min_score: 1.5,
  monte_carlo_runs: 1_000,
  starting_equity: 100_000,
  slippage_bps: 5.0,
};

export default function SimulatorPage() {
  const [cfg, setCfg] = useState<SimRunIn>(DEFAULTS);
  const [simId, setSimId] = useState<string | null>(null);
  const run = useRunSimulation();
  const status = useSimStatus(simId);
  const enableResults = status.data?.state === "done";
  const results = useSimResults(simId, enableResults);

  // Persist sim_id when run completes.
  useEffect(() => {
    if (run.data?.sim_id) setSimId(run.data.sim_id);
  }, [run.data?.sim_id]);

  const equityChartData = useMemo(() => {
    const ec = results.data?.equity_curve ?? [];
    if (ec.length === 0) return [];
    const peak: number[] = [];
    let p = -Infinity;
    for (const [, v] of ec) {
      p = Math.max(p, v);
      peak.push(p);
    }
    return ec.map(([ts, eq], i) => ({
      ts,
      equity: Number(eq.toFixed(2)),
      drawdown: Number(Math.min(0, eq - (peak[i] ?? eq)).toFixed(2)),
    }));
  }, [results.data]);

  const setField =
    <K extends keyof SimRunIn>(k: K) =>
    (v: SimRunIn[K]) =>
      setCfg((prev) => ({ ...prev, [k]: v }));

  return (
    <div
      style={{
        display: "grid",
        gridTemplateColumns: "320px minmax(0, 1fr)",
        gap: "var(--sp-3)",
      }}
    >
      <Panel title="CONFIG">
        <div style={{ display: "flex", flexDirection: "column", gap: "var(--sp-2)" }}>
          <Field label="START">
            <DateInput value={cfg.start} onChange={(v) => setField("start")(v)} />
          </Field>
          <Field label="END">
            <DateInput value={cfg.end} onChange={(v) => setField("end")(v)} />
          </Field>
          <Field label="ATR STOP MULT">
            <NumInput value={cfg.atr_stop_mult} step={0.25} onChange={setField("atr_stop_mult")} />
          </Field>
          <Field label="ATR TARGET MULT">
            <NumInput value={cfg.atr_target_mult} step={0.25} onChange={setField("atr_target_mult")} />
          </Field>
          <Field label="HOLD MULT">
            <NumInput value={cfg.hold_mult} step={0.25} onChange={setField("hold_mult")} />
          </Field>
          <Field label="MIN SCORE">
            <NumInput value={cfg.min_score} step={0.1} onChange={setField("min_score")} />
          </Field>
          <Field label="START EQUITY ($)">
            <NumInput value={cfg.starting_equity} step={10000} onChange={setField("starting_equity")} />
          </Field>
          <Field label="SLIPPAGE (bps)">
            <NumInput value={cfg.slippage_bps} step={0.5} onChange={setField("slippage_bps")} />
          </Field>
          <Field label="MC RUNS">
            <NumInput value={cfg.monte_carlo_runs} step={100} onChange={setField("monte_carlo_runs")} />
          </Field>
          <button
            type="button"
            onClick={() => {
              setSimId(null);
              run.mutate(cfg);
            }}
            disabled={run.isPending}
            style={{
              marginTop: "var(--sp-3)",
              padding: "var(--sp-2)",
              background: "var(--cyan)",
              color: "var(--bg-base)",
              fontWeight: 700,
              letterSpacing: "0.08em",
              fontSize: "var(--fs-xs)",
              borderRadius: "var(--r-sm)",
              opacity: run.isPending ? 0.5 : 1,
            }}
          >
            {run.isPending ? "QUEUEING…" : "RUN SIMULATION"}
          </button>
          {simId && (
            <div style={{ fontSize: "var(--fs-xs)", color: "var(--text-tertiary)" }}>
              sim_id: {simId}
            </div>
          )}
        </div>
      </Panel>

      <div style={{ display: "flex", flexDirection: "column", gap: "var(--sp-3)" }}>
        {simId && status.data && status.data.state !== "done" && (
          <Panel title="RUN STATUS">
            <ProgressBar
              value={(status.data.progress ?? 0) * 100}
              max={100}
              label={status.data.state.toUpperCase()}
              variant={status.data.state === "error" ? "err" : "default"}
              indeterminate={status.data.state === "queued"}
            />
            {status.data.error && (
              <div style={{ color: "var(--neg)", marginTop: 8, fontSize: "var(--fs-xs)" }}>
                {status.data.error}
              </div>
            )}
          </Panel>
        )}

        {results.data && (
          <>
            <Panel title="RESULTS — SUMMARY">
              <div
                style={{
                  display: "grid",
                  gridTemplateColumns: "repeat(6, 1fr)",
                  gap: "var(--sp-3)",
                }}
              >
                <StatBlock label="SHARPE" value={results.data.sharpe.toFixed(2)} signal={results.data.sharpe} />
                <StatBlock label="SORTINO" value={results.data.sortino.toFixed(2)} signal={results.data.sortino} />
                <StatBlock label="CALMAR" value={results.data.calmar.toFixed(2)} signal={results.data.calmar} />
                <StatBlock label="MAX DD" value={fmtPct(-results.data.max_drawdown_pct * 100)} tone="neg" />
                <StatBlock label="ANN. RET" value={fmtPct(results.data.annualized_return * 100)} signal={results.data.annualized_return} />
                <StatBlock label="PF" value={results.data.profit_factor.toFixed(2)} signal={results.data.profit_factor - 1} />
              </div>
            </Panel>

            {results.data.monte_carlo && (
              <Panel title="MONTE CARLO · 95% CIs">
                <div
                  style={{
                    display: "grid",
                    gridTemplateColumns: "repeat(3, 1fr)",
                    gap: "var(--sp-3)",
                  }}
                >
                  <StatBlock
                    label="SHARPE"
                    value={`${results.data.monte_carlo.sharpe_p05.toFixed(2)} – ${results.data.monte_carlo.sharpe_p95.toFixed(2)}`}
                    sub={`mean ${results.data.monte_carlo.sharpe_mean.toFixed(2)}`}
                  />
                  <StatBlock
                    label="TOTAL P&L"
                    value={`${fmtMoney(results.data.monte_carlo.pnl_p05)} – ${fmtMoney(results.data.monte_carlo.pnl_p95)}`}
                    sub={`mean ${fmtMoney(results.data.monte_carlo.pnl_mean)}`}
                  />
                  <StatBlock
                    label="MAX DD"
                    value={`${fmtMoney(-results.data.monte_carlo.max_dd_p95)} – ${fmtMoney(-results.data.monte_carlo.max_dd_p05)}`}
                    tone="neg"
                  />
                </div>
              </Panel>
            )}

            <Panel title="EQUITY CURVE">
              <EquityCurve data={equityChartData} height={280} />
            </Panel>
          </>
        )}

        {!simId && (
          <Panel title="SIMULATOR">
            <p style={{ color: "var(--text-secondary)" }}>
              Configure parameters on the left and run a backtest. Each run replays
              the historical fixture under the candidate exit rules and bootstraps
              {" "}<strong>{cfg.monte_carlo_runs.toLocaleString()}</strong> Monte Carlo paths
              to produce 95% confidence bands.
            </p>
          </Panel>
        )}
      </div>
    </div>
  );
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <label
      style={{
        display: "grid",
        gridTemplateColumns: "120px 1fr",
        alignItems: "center",
        gap: "var(--sp-2)",
        fontSize: "var(--fs-xs)",
        color: "var(--text-secondary)",
      }}
    >
      <span className="label">{label}</span>
      {children}
    </label>
  );
}

const inputStyle: React.CSSProperties = {
  padding: "4px 6px",
  background: "var(--bg-panel-elevated)",
  border: "1px solid var(--border-default)",
  borderRadius: "var(--r-sm)",
  color: "var(--text-primary)",
  fontFamily: "var(--font-mono)",
  fontSize: "var(--fs-xs)",
  width: "100%",
};

function DateInput({
  value,
  onChange,
}: {
  value: string;
  onChange: (v: string) => void;
}) {
  return (
    <input
      type="date"
      value={value}
      onChange={(e) => onChange(e.target.value)}
      style={inputStyle}
    />
  );
}

function NumInput({
  value,
  step,
  onChange,
}: {
  value: number;
  step: number;
  onChange: (v: number) => void;
}) {
  return (
    <input
      type="number"
      step={step}
      value={value}
      onChange={(e) => onChange(Number(e.target.value))}
      style={inputStyle}
    />
  );
}
