/**
 * PnlAttribution — P.25.
 *
 * Single panel that answers two operator questions in one place:
 *   1. "What's my total +/-?"  → headline row (realized · net · cost
 *      drag · edge captured) with a window switcher (today/1w/1m/all).
 *   2. "What and why?" → tabbed breakdown by strategy / regime / exit
 *      reason / hour-of-day / daily series, plus a TOP-3 winners and
 *      TOP-3 losers footer with a "→ Why" link that opens the existing
 *      TradeChartModal (which P.25 augments with an AUDIT TRAIL block).
 *
 * Window selection persists to localStorage so the operator's choice
 * survives reloads.
 */
import { useMemo, useState } from "react";
import { Panel, Pill, StatBlock, Tabs } from "../primitives";
import { EmptyHint } from "../primitives/EmptyHint";
import { useAttribution } from "../../lib/hooks/useAttribution";
import { lookupStrategy } from "../../lib/strategy_catalog";
import { fmtMoney, fmtPct, fmtBps } from "../../lib/format";
import type {
  AttributionByHour,
  AttributionByReason,
  AttributionByRegime,
  AttributionByStrategy,
  AttributionContributor,
  AttributionDailyPoint,
  AttributionWindow,
  Trade,
} from "../../types/api";

const WINDOW_KEY = "tra:attribution-window";

type TabKey = "STRATEGY" | "REGIME" | "REASON" | "HOUR" | "DAILY";

export interface PnlAttributionProps {
  /** Click "→ Why" on a contributor row → parent opens TradeChartModal
   *  for that trade id. We don't fetch the full Trade here; the parent
   *  finds it from its existing trades query. */
  onSelectContributor?: (id: number) => void;
  /** Optional list of all trades (parent passes the same list it uses
   *  for OpenPositions/TodayTrades) so contributor rows can inflate
   *  into full Trade objects without a second fetch. */
  trades?: readonly Trade[];
  /** Same callback shape as OpenPositions / TodayTrades — opens modal. */
  onSelectTrade?: (trade: Trade) => void;
}

function readStoredWindow(): AttributionWindow {
  try {
    const v = localStorage.getItem(WINDOW_KEY);
    if (v === "today" || v === "1w" || v === "1m" || v === "all") return v;
  } catch {
    /* ignore */
  }
  return "today";
}

export function PnlAttribution({
  onSelectContributor,
  trades = [],
  onSelectTrade,
}: PnlAttributionProps) {
  const [window, setWindow] = useState<AttributionWindow>(() =>
    readStoredWindow(),
  );
  const [tab, setTab] = useState<TabKey>("STRATEGY");

  const { data, isLoading, error } = useAttribution(window);

  const tradesById = useMemo(() => {
    const m = new Map<number, Trade>();
    for (const t of trades) m.set(t.id, t);
    return m;
  }, [trades]);

  const handleContrib = (c: AttributionContributor) => {
    if (c.id == null) return;
    if (onSelectTrade) {
      const t = tradesById.get(c.id);
      if (t) {
        onSelectTrade(t);
        return;
      }
    }
    onSelectContributor?.(c.id);
  };

  const setWin = (w: AttributionWindow) => {
    setWindow(w);
    try {
      localStorage.setItem(WINDOW_KEY, w);
    } catch {
      /* ignore */
    }
  };

  return (
    <Panel
      title="P&L ATTRIBUTION · WHAT & WHY"
      subtitle="Where the money came from — and what costs ate."
      meta={
        <div style={{ display: "inline-flex", gap: 6, alignItems: "center" }}>
          <WindowChips value={window} onChange={setWin} />
          <Pill
            variant={
              error ? "err" : isLoading ? "warn" : data?.status === "no_data" ? "neutral" : "ok"
            }
            dot
          >
            {error ? "OFFLINE" : isLoading ? "…" : data?.summary?.n_trades ?? 0}{" "}
            TRADES
          </Pill>
        </div>
      }
    >
      {isLoading || !data ? (
        <Empty>{error ? "Waiting for backend…" : "Loading attribution…"}</Empty>
      ) : data.status === "no_db" || data.summary.n_trades === 0 ? (
        <EmptyHint
          summary="No closed trades in this window."
          ctaKey="l"
          ctaLabel="Open Strategy Lab"
          trailing="— first attribution row appears as soon as a position closes."
        />
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: "var(--sp-3)" }}>
          <HeadlineRow data={data.summary} />
          <Tabs<TabKey>
            ariaLabel="Attribution view"
            active={tab}
            onChange={setTab}
            items={[
              { key: "STRATEGY", label: "Strategy", count: data.by_strategy.length },
              { key: "REGIME", label: "Regime", count: data.by_regime.length },
              { key: "REASON", label: "Reason", count: data.by_reason.length },
              { key: "HOUR", label: "Hour (ET)", count: data.by_hour.length },
              { key: "DAILY", label: "Daily", count: data.daily_series.length },
            ]}
          />
          <div style={{ minHeight: 160 }}>
            {tab === "STRATEGY" && <StrategyTable rows={data.by_strategy} />}
            {tab === "REGIME" && <RegimeTable rows={data.by_regime} />}
            {tab === "REASON" && <ReasonTable rows={data.by_reason} />}
            {tab === "HOUR" && <HourBars rows={data.by_hour} />}
            {tab === "DAILY" && <DailyBars rows={data.daily_series} />}
          </div>
          <Contributors
            winners={data.top_winners}
            losers={data.top_losers}
            onSelect={handleContrib}
          />
        </div>
      )}
    </Panel>
  );
}

// ─────────────────────────── window chips ───────────────────────────

function WindowChips({
  value,
  onChange,
}: {
  value: AttributionWindow;
  onChange: (w: AttributionWindow) => void;
}) {
  const opts: Array<{ key: AttributionWindow; label: string }> = [
    { key: "today", label: "TODAY" },
    { key: "1w", label: "1W" },
    { key: "1m", label: "1M" },
    { key: "all", label: "ALL" },
  ];
  return (
    <div role="tablist" aria-label="P&L window" style={{ display: "inline-flex", gap: 2 }}>
      {opts.map((o) => {
        const active = o.key === value;
        return (
          <button
            key={o.key}
            type="button"
            role="tab"
            aria-selected={active}
            onClick={() => onChange(o.key)}
            style={{
              padding: "2px 8px",
              fontFamily: "var(--font-mono)",
              fontSize: "10px",
              letterSpacing: "0.10em",
              background: active ? "var(--bg-app)" : "transparent",
              color: active ? "var(--text-primary)" : "var(--text-tertiary)",
              border: "1px solid",
              borderColor: active ? "var(--text-primary)" : "var(--border-subtle)",
              borderRadius: "var(--r-sm)",
              cursor: "pointer",
              fontWeight: 600,
            }}
          >
            {o.label}
          </button>
        );
      })}
    </div>
  );
}

// ─────────────────────────── headline ───────────────────────────

function HeadlineRow({
  data,
}: {
  data: import("../../types/api").AttributionSummary;
}) {
  const edgeCaptureLabel =
    data.edge_capture_pct == null
      ? "—"
      : `${(data.edge_capture_pct * 100).toFixed(0)}%`;
  const edgeCaptureSub =
    data.edge_capture_pct == null
      ? "no expected_edge data"
      : `realized ${fmtMoney(data.realized_pnl)} of ${fmtMoney(data.expected_edge_total)} expected`;

  return (
    <div
      style={{
        display: "grid",
        gridTemplateColumns: "repeat(4, minmax(0, 1fr))",
        gap: "var(--sp-3)",
      }}
    >
      <StatBlock
        label="REALIZED"
        signal={data.realized_pnl}
        value={fmtMoney(data.realized_pnl)}
        sub={
          <span>
            {data.n_trades} closed · win {fmtPct(data.win_rate)}
          </span>
        }
        size="md"
      />
      <StatBlock
        label="NET (after costs)"
        signal={data.net_pnl}
        value={fmtMoney(data.net_pnl)}
        sub={
          <span>
            unrealized{" "}
            <span className={data.unrealized_pnl >= 0 ? "num num-pos" : "num num-neg"}>
              {fmtMoney(data.unrealized_pnl)}
            </span>
          </span>
        }
        size="md"
      />
      <StatBlock
        label="COST DRAG"
        tone="warn"
        value={fmtMoney(-Math.abs(data.total_costs))}
        sub={<span>{fmtBps(data.cost_drag_bps_avg)} avg per trade</span>}
        size="md"
      />
      <StatBlock
        label="EDGE CAPTURED"
        tone="info"
        value={edgeCaptureLabel}
        sub={<span>{edgeCaptureSub}</span>}
        size="md"
        hint="Realized P&L as a % of total expected_edge_dollars across closed trades."
      />
    </div>
  );
}

// ─────────────────────────── tables ───────────────────────────

const cellHead: React.CSSProperties = {
  textAlign: "right",
  padding: "6px 10px",
  fontSize: "10px",
  letterSpacing: "0.06em",
  textTransform: "uppercase",
  color: "var(--text-tertiary)",
  fontWeight: 500,
  fontFamily: "var(--font-mono)",
};
const cellHeadLeft: React.CSSProperties = { ...cellHead, textAlign: "left" };
const cell: React.CSSProperties = {
  textAlign: "right",
  padding: "5px 10px",
  fontSize: "var(--fs-xs)",
  fontFamily: "var(--font-mono)",
  color: "var(--text-secondary)",
  borderTop: "1px solid var(--border-subtle)",
};
const cellLeft: React.CSSProperties = {
  ...cell,
  textAlign: "left",
  color: "var(--text-primary)",
  fontWeight: 600,
};

function pnlClass(n: number): string {
  return n > 0 ? "num num-pos" : n < 0 ? "num num-neg" : "num";
}

function StrategyTable({ rows }: { rows: AttributionByStrategy[] }) {
  if (rows.length === 0) return <Empty>No closed trades by strategy yet.</Empty>;
  return (
    <table style={{ width: "100%", borderCollapse: "collapse" }}>
      <thead>
        <tr>
          <th style={cellHeadLeft}>STRATEGY</th>
          <th style={cellHead}>N</th>
          <th style={cellHead}>REALIZED</th>
          <th style={cellHead}>EXP. EDGE</th>
          <th style={cellHead}>COST DRAG</th>
          <th style={cellHead}>WIN RATE</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((r) => {
          const display = lookupStrategy(r.strategy_id)?.display ?? r.strategy_id;
          return (
            <tr key={r.strategy_id}>
              <td style={cellLeft} title={r.strategy_id}>{display}</td>
              <td style={cell}>{r.n}</td>
              <td style={cell} className={pnlClass(r.realized)}>
                {fmtMoney(r.realized)}
              </td>
              <td style={cell}>
                {r.expected_edge ? fmtMoney(r.expected_edge) : "—"}
              </td>
              <td style={cell}>{fmtMoney(-Math.abs(r.cost_drag_dollars))}</td>
              <td style={cell}>{fmtPct(r.win_rate)}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

function RegimeTable({ rows }: { rows: AttributionByRegime[] }) {
  if (rows.length === 0) return <Empty>No regime breakdown.</Empty>;
  return (
    <table style={{ width: "100%", borderCollapse: "collapse" }}>
      <thead>
        <tr>
          <th style={cellHeadLeft}>REGIME AT ENTRY</th>
          <th style={cellHead}>N</th>
          <th style={cellHead}>REALIZED</th>
          <th style={cellHead}>WIN RATE</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((r) => (
          <tr key={r.regime}>
            <td style={cellLeft}>{r.regime}</td>
            <td style={cell}>{r.n}</td>
            <td style={cell} className={pnlClass(r.realized)}>
              {fmtMoney(r.realized)}
            </td>
            <td style={cell}>{fmtPct(r.win_rate)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function ReasonTable({ rows }: { rows: AttributionByReason[] }) {
  if (rows.length === 0) return <Empty>No exit-reason breakdown.</Empty>;
  return (
    <table style={{ width: "100%", borderCollapse: "collapse" }}>
      <thead>
        <tr>
          <th style={cellHeadLeft}>EXIT REASON</th>
          <th style={cellHead}>N</th>
          <th style={cellHead}>REALIZED</th>
          <th style={cellHead}>SHARE</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((r) => (
          <tr key={r.reason}>
            <td style={cellLeft}>{r.reason}</td>
            <td style={cell}>{r.n}</td>
            <td style={cell} className={pnlClass(r.realized)}>
              {fmtMoney(r.realized)}
            </td>
            <td style={cell}>{fmtPct(r.share_pct)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

// ─────────────────────────── bar charts ───────────────────────────

function HourBars({ rows }: { rows: AttributionByHour[] }) {
  if (rows.length === 0) return <Empty>No hourly breakdown.</Empty>;
  // Build full 9–16 ET range so the chart axis is anchored to RTH.
  const byHour = new Map<number, AttributionByHour>();
  for (const r of rows) byHour.set(r.hour_et, r);
  const hours: number[] = [];
  for (let h = 9; h <= 16; h++) hours.push(h);
  // Include any out-of-RTH hours seen in the data (e.g. extended hours).
  for (const r of rows) if (!hours.includes(r.hour_et)) hours.push(r.hour_et);
  hours.sort((a, b) => a - b);

  const max = Math.max(
    1,
    ...rows.map((r) => Math.abs(r.realized)),
  );
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
      <div style={{ display: "flex", alignItems: "flex-end", gap: 4, height: 120 }}>
        {hours.map((h) => {
          const r = byHour.get(h);
          const val = r?.realized ?? 0;
          const heightPct = (Math.abs(val) / max) * 100;
          const barColor = val > 0 ? "var(--pos)" : val < 0 ? "var(--neg)" : "var(--text-tertiary)";
          return (
            <div
              key={h}
              title={r ? `${h}:00 ET · ${r.n} trades · ${fmtMoney(val)}` : `${h}:00 ET · no trades`}
              style={{
                flex: 1,
                display: "flex",
                flexDirection: "column",
                justifyContent: "flex-end",
                alignItems: "center",
                height: "100%",
                gap: 2,
              }}
            >
              <div
                style={{
                  width: "60%",
                  height: `${Math.max(2, heightPct)}%`,
                  background: barColor,
                  opacity: r ? 1 : 0.18,
                  borderRadius: "2px 2px 0 0",
                }}
              />
            </div>
          );
        })}
      </div>
      <div style={{ display: "flex", gap: 4 }}>
        {hours.map((h) => (
          <span
            key={h}
            style={{
              flex: 1,
              textAlign: "center",
              fontSize: "9px",
              color: "var(--text-tertiary)",
              fontFamily: "var(--font-mono)",
            }}
          >
            {h}
          </span>
        ))}
      </div>
    </div>
  );
}

function DailyBars({ rows }: { rows: AttributionDailyPoint[] }) {
  if (rows.length === 0) return <Empty>No daily series.</Empty>;
  const max = Math.max(
    1,
    ...rows.map((r) => Math.abs(r.realized)),
  );
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
      <div style={{ display: "flex", alignItems: "flex-end", gap: 2, height: 120 }}>
        {rows.map((r) => {
          const val = r.realized;
          const heightPct = (Math.abs(val) / max) * 100;
          const barColor = val > 0 ? "var(--pos)" : val < 0 ? "var(--neg)" : "var(--text-tertiary)";
          return (
            <div
              key={r.date}
              title={`${r.date} · realized ${fmtMoney(val)} · expected_edge ${fmtMoney(r.expected_edge)} · cost ${fmtMoney(-Math.abs(r.cost_drag_dollars))}`}
              style={{
                flex: 1,
                display: "flex",
                flexDirection: "column",
                justifyContent: "flex-end",
                alignItems: "center",
                height: "100%",
              }}
            >
              <div
                style={{
                  width: "100%",
                  height: `${Math.max(1, heightPct)}%`,
                  background: barColor,
                  opacity: val === 0 ? 0.2 : 1,
                }}
              />
            </div>
          );
        })}
      </div>
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          fontSize: "9px",
          color: "var(--text-tertiary)",
          fontFamily: "var(--font-mono)",
        }}
      >
        <span>{rows[0]?.date ?? ""}</span>
        <span>{rows[rows.length - 1]?.date ?? ""}</span>
      </div>
    </div>
  );
}

// ─────────────────────────── contributors footer ───────────────────────────

function Contributors({
  winners,
  losers,
  onSelect,
}: {
  winners: AttributionContributor[];
  losers: AttributionContributor[];
  onSelect: (c: AttributionContributor) => void;
}) {
  if (winners.length === 0 && losers.length === 0) return null;
  return (
    <div
      style={{
        display: "grid",
        gridTemplateColumns: "1fr 1fr",
        gap: "var(--sp-3)",
        borderTop: "1px solid var(--border-subtle)",
        paddingTop: "var(--sp-2)",
      }}
    >
      <ContribCol title="TOP WINNERS" rows={winners} tone="pos" onSelect={onSelect} />
      <ContribCol title="TOP LOSERS" rows={losers} tone="neg" onSelect={onSelect} />
    </div>
  );
}

function ContribCol({
  title,
  rows,
  tone,
  onSelect,
}: {
  title: string;
  rows: AttributionContributor[];
  tone: "pos" | "neg";
  onSelect: (c: AttributionContributor) => void;
}) {
  if (rows.length === 0) {
    return (
      <div>
        <ContribTitle title={title} />
        <Empty>None in window.</Empty>
      </div>
    );
  }
  return (
    <div>
      <ContribTitle title={title} />
      <ul style={{ margin: 0, padding: 0, listStyle: "none" }}>
        {rows.map((c, i) => (
          <li
            key={`${c.id}-${i}`}
            style={{
              display: "grid",
              gridTemplateColumns: "auto 1fr auto",
              gap: 6,
              padding: "5px 6px",
              borderBottom: "1px solid var(--border-subtle)",
              alignItems: "baseline",
              fontFamily: "var(--font-mono)",
              fontSize: "var(--fs-xs)",
            }}
          >
            <span style={{ color: "var(--text-primary)", fontWeight: 700, minWidth: 56 }}>
              {c.symbol ?? "—"}
            </span>
            <span
              style={{
                color: "var(--text-tertiary)",
                fontSize: "10px",
                overflow: "hidden",
                textOverflow: "ellipsis",
                whiteSpace: "nowrap",
              }}
              title={[c.strategy_id, c.regime_at_entry, c.reason]
                .filter(Boolean)
                .join(" · ")}
            >
              {[
                c.strategy_id ? (lookupStrategy(c.strategy_id)?.display ?? c.strategy_id) : null,
                c.regime_at_entry,
                c.reason,
              ]
                .filter(Boolean)
                .join(" · ")}
            </span>
            <span
              style={{
                display: "inline-flex",
                gap: 6,
                alignItems: "baseline",
              }}
            >
              <span
                className={tone === "pos" ? "num num-pos" : "num num-neg"}
                style={{ fontWeight: 600 }}
              >
                {fmtMoney(c.pnl)}
              </span>
              <button
                type="button"
                onClick={() => onSelect(c)}
                disabled={c.id == null}
                style={{
                  background: "transparent",
                  border: "1px solid var(--border-default)",
                  color: "var(--text-secondary)",
                  fontSize: "10px",
                  padding: "1px 6px",
                  fontFamily: "var(--font-mono)",
                  cursor: c.id != null ? "pointer" : "not-allowed",
                  borderRadius: "var(--r-sm)",
                }}
                title="Open trade chart + audit trail"
              >
                → Why
              </button>
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

function ContribTitle({ title }: { title: string }) {
  return (
    <div
      style={{
        fontFamily: "var(--font-mono)",
        fontSize: "10px",
        letterSpacing: "0.10em",
        color: "var(--text-tertiary)",
        textTransform: "uppercase",
        fontWeight: 700,
        marginBottom: 4,
      }}
    >
      {title}
    </div>
  );
}

// ─────────────────────────── empty ───────────────────────────

function Empty({ children }: { children: React.ReactNode }) {
  return (
    <div
      style={{
        padding: "var(--sp-3)",
        color: "var(--text-tertiary)",
        fontSize: "var(--fs-xs)",
        textAlign: "center",
      }}
    >
      {children}
    </div>
  );
}
