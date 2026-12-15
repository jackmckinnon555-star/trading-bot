/**
 * AlgorithmLabPanel — the Strategy Lab's backtest viewer.
 *
 * Pick a strategy → see its most recent stored backtest (equity curve,
 * verdict, net P&L, Sharpe, DSR, trades, profit factor, cost drag) and,
 * when this build can run the backtest tool, start a fresh run for a date
 * range.
 *
 * P.101 C1 — honesty pass. Removed: a "RECENT RUNS" table of invented
 * numbers (sharpe/PF/trade counts generated from a loop index, labelled
 * FIXTURE), four parameter inputs (min score, max hold, risk bps, stop ATR)
 * that no run ever read, a SAVE button with no handler, and a "+ NEW"
 * strategy option that did nothing. The installed app cannot run the
 * backtest tool, so it now says so instead of offering a button whose run
 * could only fail.
 */
import { useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Panel } from "../primitives";
import { useStrategies } from "../../lib/hooks/useStrategies";
import {
  useBacktestCapabilities,
  useBacktestResults,
  useBacktestRunStatus,
  startBacktestRun,
} from "../../lib/hooks/useBacktest";
import { EquityCurveLightweight } from "../charts/EquityCurveLightweight";
import { fmtMoney } from "../../lib/format";
import { EventInsight } from "./EventInsight";

export interface AlgorithmLabPanelProps {
  /** When true, render without the outer <Panel> chrome — used when this
   *  component sits inside a parent Tabs panel that already supplies it. */
  chromeless?: boolean;
}

export function AlgorithmLabPanel({
  chromeless = false,
}: AlgorithmLabPanelProps = {}) {
  const strategies = useStrategies();
  const [strategyId, setStrategyId] = useState<string>("");
  const stratList = strategies.data?.strategies ?? [];

  const qc = useQueryClient();
  const capabilities = useBacktestCapabilities();
  const runAvailable = capabilities.data?.run_available !== false;
  const backtest = useBacktestResults(strategyId, { enabled: !!strategyId });
  const result = backtest.data?.result ?? null;

  const [activeRunId, setActiveRunId] = useState<string | null>(null);
  const [runErr, setRunErr] = useState<string | null>(null);
  const runStatus = useBacktestRunStatus(activeRunId);
  const [fromDate, setFromDate] = useState<string>(() => {
    const d = new Date();
    d.setFullYear(d.getFullYear() - 1);
    return d.toISOString().slice(0, 10);
  });
  const [toDate, setToDate] = useState<string>(() =>
    new Date().toISOString().slice(0, 10),
  );

  // Refetch the stored result once, when a run finishes. (Previously this
  // ran in the render body, invalidating on every render after completion.)
  const runState = runStatus.data?.state;
  useEffect(() => {
    if (activeRunId && runState === "done") {
      qc.invalidateQueries({ queryKey: ["backtest", "results"] });
    }
  }, [activeRunId, runState, qc]);
  const isRunning = !!activeRunId && runState === "running";

  const triggerBacktest = async () => {
    if (!strategyId) return;
    setRunErr(null);
    try {
      const r = await startBacktestRun({
        strategy: strategyId,
        from_date: fromDate,
        to_date: toDate,
        capital: 50_000,
      });
      setActiveRunId(r.run_id);
    } catch (e) {
      setRunErr((e as Error).message ?? "failed to start");
    }
  };

  const eqSeries = (() => {
    if (!result?.equity_curve || !result?.equity_curve_dates) return null;
    const len = Math.min(
      result.equity_curve.length,
      result.equity_curve_dates.length,
    );
    if (len === 0) return null;
    const out: { ts: string; equity: number; drawdown: number }[] = [];
    let peak = result.capital;
    for (let i = 0; i < len; i++) {
      const v = result.equity_curve[i] ?? 0;
      const date = result.equity_curve_dates[i] ?? "";
      peak = Math.max(peak, v);
      out.push({
        ts: `${date}T16:00:00`,
        equity: v,
        drawdown: Math.min(0, v - peak),
      });
    }
    return out;
  })();

  const inputStyle: React.CSSProperties = {
    background: "var(--bg-app)",
    border: "1px solid var(--border-subtle)",
    color: "var(--text-primary)",
    padding: "4px 6px",
    fontFamily: "var(--font-mono)",
    fontSize: "var(--fs-xs)",
    borderRadius: "var(--r-sm)",
    width: "100%",
    boxSizing: "border-box",
  };
  const labelStyle: React.CSSProperties = {
    color: "var(--text-tertiary)",
    fontSize: "var(--fs-xs)",
    letterSpacing: "0.06em",
    textTransform: "uppercase",
    marginBottom: 2,
    display: "block",
  };
  const noteStyle: React.CSSProperties = {
    color: "var(--text-tertiary)",
    fontSize: "var(--fs-xs)",
    lineHeight: 1.55,
  };

  const body = (
    <div style={{ display: "flex", flexDirection: "column", gap: "var(--sp-3)" }}>
      <div>
        <label style={labelStyle} htmlFor="algolab-strategy">
          STRATEGY
        </label>
        <select
          id="algolab-strategy"
          value={strategyId}
          onChange={(e) => setStrategyId(e.target.value)}
          style={inputStyle}
        >
          <option value="">— select —</option>
          {stratList.map((s) => (
            <option key={s.id} value={s.id}>
              {s.id}
            </option>
          ))}
        </select>
      </div>

      {/* Context panel that adapts to the picked strategy (EDGAR/Finnhub
          health for LLM_EVENT, upcoming earnings for EARNINGS_SHORT_VOL). */}
      <EventInsight strategyId={strategyId} />

      {strategyId ? (
        <div
          style={{
            border: "1px solid var(--border-subtle)",
            borderRadius: "var(--r-sm)",
            padding: "var(--sp-2)",
            background: "var(--bg-panel-elevated)",
          }}
        >
          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              alignItems: "baseline",
              marginBottom: 6,
            }}
          >
            <span
              className="label"
              style={{ color: "var(--text-tertiary)", fontSize: "11px" }}
            >
              BACKTEST · LATEST STORED RESULT
            </span>
            {result ? (
              <span
                style={{
                  fontSize: "10px",
                  color:
                    result.verdict === "EDGE_DETECTED"
                      ? "var(--pos)"
                      : "var(--text-tertiary)",
                  fontWeight: 700,
                  letterSpacing: "0.06em",
                }}
              >
                {result.verdict}
              </span>
            ) : null}
          </div>
          {result?.verdict_note ? (
            <div
              style={{
                fontSize: "10px",
                color: "var(--text-tertiary)",
                marginBottom: 6,
              }}
            >
              {result.verdict_note}
            </div>
          ) : null}

          {runAvailable ? (
            <div
              style={{
                display: "grid",
                gridTemplateColumns: "1fr 1fr auto",
                gap: 6,
                marginBottom: 6,
                alignItems: "end",
              }}
            >
              <div>
                <label style={{ ...labelStyle, fontSize: "10px" }}>FROM</label>
                <input
                  type="date"
                  value={fromDate}
                  onChange={(e) => setFromDate(e.target.value)}
                  style={{ ...inputStyle, fontSize: "11px", padding: "3px 6px" }}
                />
              </div>
              <div>
                <label style={{ ...labelStyle, fontSize: "10px" }}>TO</label>
                <input
                  type="date"
                  value={toDate}
                  onChange={(e) => setToDate(e.target.value)}
                  style={{ ...inputStyle, fontSize: "11px", padding: "3px 6px" }}
                />
              </div>
              <button
                type="button"
                onClick={triggerBacktest}
                disabled={isRunning}
                style={{
                  padding: "6px 10px",
                  background: isRunning ? "var(--bg-panel)" : "var(--cyan)",
                  color: isRunning ? "var(--text-tertiary)" : "var(--bg-app)",
                  border: "1px solid var(--cyan)",
                  fontSize: "var(--fs-xs)",
                  letterSpacing: "0.08em",
                  fontWeight: 700,
                  fontFamily: "var(--font-mono)",
                  borderRadius: "var(--r-sm)",
                  cursor: isRunning ? "wait" : "pointer",
                  textTransform: "uppercase",
                  whiteSpace: "nowrap",
                }}
              >
                {isRunning ? "RUNNING…" : "RUN BACKTEST"}
              </button>
            </div>
          ) : (
            <div style={{ ...noteStyle, marginBottom: 6 }}>
              {capabilities.data?.reason ??
                "Backtests can't be started from this build."}
            </div>
          )}

          {runErr ? (
            <div style={{ color: "var(--neg)", fontSize: "10px", marginBottom: 4 }}>
              {runErr}
            </div>
          ) : null}
          {activeRunId && runStatus.data ? (
            <div
              style={{
                marginBottom: 6,
                padding: "4px 6px",
                background: "var(--bg-panel)",
                border: "1px solid var(--border-subtle)",
                borderRadius: "var(--r-sm)",
                fontSize: "10px",
                color:
                  runStatus.data.state === "done"
                    ? "var(--pos)"
                    : runStatus.data.state === "error"
                    ? "var(--neg)"
                    : "var(--text-secondary)",
                fontFamily: "var(--font-mono)",
              }}
            >
              run {activeRunId.slice(0, 8)} · {runStatus.data.state}
              {(() => {
                if (
                  runStatus.data.state !== "error" ||
                  !runStatus.data.stderr_tail
                )
                  return "";
                const lines = runStatus.data.stderr_tail.split("\n");
                const last = lines[lines.length - 1] ?? "";
                return ` · ${last.slice(0, 80)}`;
              })()}
            </div>
          ) : null}

          {!result ? (
            <div style={noteStyle}>
              {backtest.data?.hint ?? "No stored backtest for this strategy yet."}
            </div>
          ) : eqSeries && eqSeries.length > 1 ? (
            <>
              <EquityCurveLightweight data={eqSeries} height={160} />
              <div
                style={{
                  display: "grid",
                  gridTemplateColumns: "1fr 1fr 1fr",
                  gap: 4,
                  marginTop: 4,
                  fontFamily: "var(--font-mono)",
                  fontSize: "10px",
                  color: "var(--text-tertiary)",
                }}
              >
                <span>
                  NET P&L{" "}
                  <span
                    className={result.net_pnl >= 0 ? "num num-pos" : "num num-neg"}
                  >
                    {fmtMoney(result.net_pnl)}
                  </span>
                </span>
                <span>
                  SHARPE{" "}
                  <span className="num">
                    {result.sharpe_net_annualized.toFixed(2)}
                  </span>
                </span>
                <span>
                  DSR <span className="num">{result.dsr.toFixed(2)}</span>
                </span>
                <span>
                  TRADES <span className="num">{result.n_trades}</span>
                </span>
                <span>
                  PF <span className="num">{result.profit_factor.toFixed(2)}</span>
                </span>
                <span>
                  COST DRAG{" "}
                  <span className="num">{result.cost_drag_pct.toFixed(1)}%</span>
                </span>
              </div>
              <div style={{ ...noteStyle, marginTop: 4, fontSize: "10px" }}>
                {result.from_date} → {result.to_date} · data: {result.bar_source}
              </div>
            </>
          ) : (
            <div style={noteStyle}>No closed trades in the most recent backtest.</div>
          )}
        </div>
      ) : (
        <div style={noteStyle}>
          Pick a strategy to see its most recent stored backtest.
        </div>
      )}
    </div>
  );

  if (chromeless) return body;
  return <Panel title="ALGORITHM LAB">{body}</Panel>;
}
