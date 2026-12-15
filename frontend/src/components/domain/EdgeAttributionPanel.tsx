/**
 * EdgeAttributionPanel — surface backtest-vs-live deltas for one strategy.
 *
 * Per pivot plan §P.11.34. Operator MUST see this when reviewing whether
 * a strategy is honoring its backtest claim. Three numbers + a verdict:
 *
 *   - backtest Sharpe (the claim)
 *   - realized Sharpe (the reality)
 *   - ratio realized / backtest    (target ≥ 0.5 — gate from PromotionGate)
 *
 * Verdict colors mirror EdgeDecayMonitor levels: OK (green), WATCH (amber),
 * DECAY_FLAG (orange), AUTO_DISABLE (red).
 */
import type { StrategyTrackRecord } from "../../types/strategies";

interface Props {
  trackRecord: StrategyTrackRecord | null;
}

type Level = "OK" | "WATCH" | "DECAY_FLAG" | "AUTO_DISABLE" | "UNKNOWN";

function level(realized: number | null | undefined, backtest: number | null | undefined): Level {
  if (realized == null || backtest == null || backtest <= 0) return "UNKNOWN";
  const ratio = realized / backtest;
  if (ratio < 0.30) return "AUTO_DISABLE";
  if (ratio < 0.50) return "DECAY_FLAG";
  if (ratio < 0.75) return "WATCH";
  return "OK";
}

function levelColor(l: Level): string {
  switch (l) {
    case "OK": return "var(--pos)";
    case "WATCH": return "var(--amber)";
    case "DECAY_FLAG": return "var(--amber-strong, var(--amber))";
    case "AUTO_DISABLE": return "var(--neg)";
    default: return "var(--text-tertiary)";
  }
}

export function EdgeAttributionPanel({ trackRecord }: Props) {
  if (!trackRecord) {
    return (
      <div
        style={{
          padding: "var(--sp-3)",
          color: "var(--text-tertiary)",
          fontSize: "var(--fs-xs)",
        }}
      >
        No track record yet.
      </div>
    );
  }
  const realized = trackRecord.sharpe;
  const backtest = trackRecord.backtest_sharpe ?? null;
  const ratio = trackRecord.expected_vs_realized_sharpe_ratio ?? (
    realized != null && backtest != null && backtest > 0
      ? realized / backtest
      : null
  );
  const lvl = level(realized, backtest);
  const color = levelColor(lvl);

  return (
    <div
      style={{
        padding: "var(--sp-3)",
        display: "grid",
        gap: "var(--sp-2)",
      }}
    >
      <div className="label" style={{ color: "var(--text-tertiary)" }}>
        EDGE ATTRIBUTION
      </div>
      <div
        style={{
          display: "grid",
          gridTemplateColumns: "1fr 1fr 1fr",
          gap: "var(--sp-2)",
        }}
      >
        <Stat label="BACKTEST SHARPE" value={fmt(backtest)} />
        <Stat label="REALIZED SHARPE" value={fmt(realized)} />
        <Stat label="REALIZED / BACKTEST" value={ratio != null ? `${(ratio * 100).toFixed(0)}%` : "—"} />
      </div>
      <div
        style={{
          padding: "var(--sp-2)",
          background: "var(--bg-panel-elevated)",
          border: `1px solid ${color}`,
          color,
          fontSize: "var(--fs-xs)",
          letterSpacing: "0.08em",
          textTransform: "uppercase",
          textAlign: "center",
          fontWeight: 600,
          borderRadius: "var(--r-sm)",
        }}
      >
        {lvl === "UNKNOWN" ? "INSUFFICIENT DATA" : lvl}
      </div>
      <div
        style={{
          fontSize: "var(--fs-xs)",
          color: "var(--text-tertiary)",
          lineHeight: 1.5,
        }}
      >
        Per <code>EdgeDecayMonitor</code>: realized within 75% of backtest is
        OK. 50–75% triggers WATCH. Below 50% flags decay. Below 30% with 60+
        days of decay history triggers AUTO_DISABLE.
      </div>
    </div>
  );
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <div
        className="label"
        style={{ color: "var(--text-tertiary)", marginBottom: 2 }}
      >
        {label}
      </div>
      <div
        style={{
          fontSize: "var(--fs-lg)",
          fontWeight: 600,
          fontFamily: "var(--font-mono)",
          fontVariantNumeric: "tabular-nums",
        }}
      >
        {value}
      </div>
    </div>
  );
}

function fmt(v: number | null | undefined): string {
  if (v == null) return "—";
  return v.toFixed(2);
}
