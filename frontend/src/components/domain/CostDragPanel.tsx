/**
 * CostDragPanel — surface friction breakdown for one strategy.
 *
 * Per pivot plan §P.11.34. Shows realized slippage p50/p95 + average cost
 * drag in bps. Helps operator answer: "is this strategy losing alpha to
 * friction?" before it shows up in the P&L line.
 *
 * Color rules:
 *   - cost_drag_bps_avg ≤ 15 bps → green (within budget)
 *   - 15–30 bps → amber (watch)
 *   - > 30 bps → red (strategy probably not viable retail; pivot plan §P.11.22 glossary)
 */
import type { StrategyTrackRecord } from "../../types/strategies";

interface Props {
  trackRecord: StrategyTrackRecord | null;
}

function dragColor(bps: number | null | undefined): string {
  if (bps == null) return "var(--text-tertiary)";
  if (bps <= 15) return "var(--pos)";
  if (bps <= 30) return "var(--amber)";
  return "var(--neg)";
}

export function CostDragPanel({ trackRecord }: Props) {
  if (!trackRecord) {
    return (
      <div
        style={{
          padding: "var(--sp-3)",
          color: "var(--text-tertiary)",
          fontSize: "var(--fs-xs)",
        }}
      >
        No realized cost data yet.
      </div>
    );
  }
  const drag = trackRecord.cost_drag_bps_avg ?? null;
  const slipP50 = trackRecord.realized_slippage_bps_p50 ?? null;
  const slipP95 = trackRecord.realized_slippage_bps_p95 ?? null;
  const color = dragColor(drag);

  return (
    <div
      style={{
        padding: "var(--sp-3)",
        display: "grid",
        gap: "var(--sp-2)",
      }}
    >
      <div className="label" style={{ color: "var(--text-tertiary)" }}>
        COST DRAG
      </div>
      <div
        style={{
          display: "grid",
          gridTemplateColumns: "1fr 1fr 1fr",
          gap: "var(--sp-2)",
        }}
      >
        <Stat
          label="AVG COST DRAG"
          value={drag != null ? `${drag.toFixed(1)} bps` : "—"}
          color={color}
        />
        <Stat
          label="SLIPPAGE p50"
          value={slipP50 != null ? `${slipP50.toFixed(1)} bps` : "—"}
        />
        <Stat
          label="SLIPPAGE p95"
          value={slipP95 != null ? `${slipP95.toFixed(1)} bps` : "—"}
        />
      </div>
      <div
        style={{
          fontSize: "var(--fs-xs)",
          color: "var(--text-tertiary)",
          lineHeight: 1.5,
        }}
      >
        Threshold per <code>CostModel</code> defaults: under 15 bps is
        within retail-realistic budget. 15–30 bps is borderline; review
        spread filter + universe. Over 30 bps means realized friction is
        eating alpha — strategy is not viable until fills improve.
      </div>
    </div>
  );
}

function Stat({
  label,
  value,
  color,
}: {
  label: string;
  value: string;
  color?: string;
}) {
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
          color: color ?? "inherit",
        }}
      >
        {value}
      </div>
    </div>
  );
}
