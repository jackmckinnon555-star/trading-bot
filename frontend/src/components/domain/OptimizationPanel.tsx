/**
 * OptimizationPanel — pixel-match to LinkedIn screenshot's right rail.
 *
 * Sections (top → bottom):
 *   INTRADAY ATM CONFIG   (3 numeric cells: stop / target / hold)
 *   HARD P&L GUARDRAILS   (per-tier table)
 *   OPTIMIZER PARAMETERS  (live combo + last-run summary + rejection counter)
 *   ADAPTIVE LEARNING     (progress bar 0/300)
 *   CONFIDENCE TIER       (large amber "TIER 1 — LEARNING")
 *   ACTIVE WEIGHT ADJUSTMENTS (top 5 buckets with non-1.0 multipliers)
 */
import { Panel, Pill, ProgressBar, StatBlock } from "../primitives";
import { useOptimizerState } from "../../lib/hooks/useOptimizerState";
import { useTrainingState } from "../../lib/hooks/useTrainingState";
import { tierColor } from "../../lib/colors";

const TIER_LABEL: Record<string, string> = {
  TIER_1_LEARNING: "TIER 1 — LEARNING",
  TIER_2_DEVELOPING: "TIER 2 — DEVELOPING",
  TIER_3_CONFIDENT: "TIER 3 — CONFIDENT",
  FULL: "FULL CONFIDENCE",
};

function PfChip({ pf }: { pf: number }) {
  if (pf >= 1.5) return <Pill variant="ok">STRONG</Pill>;
  if (pf >= 1.0) return <Pill variant="info">OK</Pill>;
  if (pf >= 0.85) return <Pill variant="warn">WEAK</Pill>;
  return <Pill variant="err">BELOW</Pill>;
}

const HARD_GUARDRAILS = [
  { tier: "CHEAP", stop: -2.5, target: 4.0, hold_min: 45 },
  { tier: "MID", stop: -2.5, target: 3.0, hold_min: 60 },
  { tier: "EXPENSIVE", stop: -1.0, target: 3.5, hold_min: 70 },
];

export interface OptimizationPanelProps {
  /** When true, render with reduced chrome — used inside a parent Tabs panel
   *  that already supplies a border/title. Sections still keep their own
   *  tiny header so the rail stays scannable. */
  chromeless?: boolean;
}

export function OptimizationPanel({ chromeless = false }: OptimizationPanelProps = {}) {
  const opt = useOptimizerState();
  const train = useTrainingState();

  const combo = opt.data?.current_combo ?? {
    atr_stop_mult: 2.0,
    atr_target_mult: 4.0,
    hold_mult: 2.0,
    min_score: 1.5,
  };
  const trainState = train.data;

  // Section wrapper: uses <Panel> when this component owns its chrome, or
  // a flush <div> with a tiny header label when nested in tabs.
  const Section = ({
    title,
    meta,
    children,
    flush,
  }: {
    title: string;
    meta?: React.ReactNode;
    children: React.ReactNode;
    flush?: boolean;
  }) =>
    chromeless ? (
      <div style={{ display: "flex", flexDirection: "column", gap: "var(--sp-1)" }}>
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "baseline",
            color: "var(--text-tertiary)",
            fontSize: "var(--fs-xs)",
            letterSpacing: "0.08em",
            textTransform: "uppercase",
          }}
        >
          <span>{title}</span>
          {meta}
        </div>
        <div style={{ paddingTop: 2 }}>{children}</div>
      </div>
    ) : (
      <Panel title={title} meta={meta} flush={flush}>
        {children}
      </Panel>
    );

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "var(--sp-3)" }}>
      <Section title="INTRADAY ATM CONFIG">
        <div
          style={{
            display: "grid",
            gridTemplateColumns: "repeat(3, 1fr)",
            gap: "var(--sp-3)",
          }}
        >
          <StatBlock
            label="ATR STOP"
            value={`${combo.atr_stop_mult.toFixed(2)}x`}
            tone="info"
            size="lg"
          />
          <StatBlock
            label="ATR TARGET"
            value={`${combo.atr_target_mult.toFixed(2)}x`}
            tone="info"
            size="lg"
          />
          <StatBlock
            label="HOLD MULT"
            value={`${combo.hold_mult.toFixed(1)}`}
            tone="info"
            size="lg"
          />
        </div>
      </Section>

      <Section title="HARD P&L GUARDRAILS">
        <table
          style={{
            width: "100%",
            fontSize: "var(--fs-xs)",
            color: "var(--text-secondary)",
          }}
        >
          <thead>
            <tr style={{ color: "var(--text-tertiary)" }}>
              <th style={{ textAlign: "left", padding: "2px 0" }}>TIER</th>
              <th style={{ textAlign: "right", padding: "2px 0" }}>STOP</th>
              <th style={{ textAlign: "right", padding: "2px 0" }}>TARGET</th>
              <th style={{ textAlign: "right", padding: "2px 0" }}>HOLD</th>
            </tr>
          </thead>
          <tbody>
            {HARD_GUARDRAILS.map((g) => (
              <tr key={g.tier}>
                <td style={{ padding: "3px 0" }}>{g.tier}</td>
                <td className="num num-neg">{g.stop.toFixed(1)}%</td>
                <td className="num num-pos">+{g.target.toFixed(1)}%</td>
                <td className="num">{g.hold_min}m</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Section>

      <Section
        title="OPTIMIZER PARAMETERS"
        meta={
          <span className="label">
            REJECT {opt.data?.consecutive_rejections ?? 0}/10
          </span>
        }
      >
        <div
          style={{
            display: "grid",
            gridTemplateColumns: "1fr 1fr",
            gap: "var(--sp-2) var(--sp-3)",
            fontSize: "var(--fs-xs)",
          }}
        >
          <span className="label">MIN SCORE</span>
          <span className="num" style={{ textAlign: "right" }}>
            {combo.min_score.toFixed(2)}
          </span>
          <span className="label">BEST FITNESS</span>
          <span className="num" style={{ textAlign: "right" }}>
            {opt.data?.best_fitness != null
              ? opt.data.best_fitness.toFixed(3)
              : "—"}
          </span>
          <span className="label">PF GRADE</span>
          <span style={{ textAlign: "right" }}>
            <PfChip pf={(opt.data?.best_fitness ?? 0) * 2} />
          </span>
        </div>
      </Section>

      <Section title="ADAPTIVE LEARNING">
        <ProgressBar
          value={trainState?.progress_to_full ?? 0}
          max={300}
          label="PROGRESS TO FULL"
          variant="warn"
          height={8}
        />
      </Section>

      <Section title="CONFIDENCE TIER" flush>
        <div
          style={{
            padding: "var(--sp-4)",
            textAlign: "center",
            fontSize: "var(--fs-xl)",
            fontWeight: 700,
            letterSpacing: "0.06em",
            color: tierColor(trainState?.tier ?? null),
          }}
        >
          {trainState ? TIER_LABEL[trainState.tier] ?? trainState.tier : "—"}
        </div>
      </Section>

      <Section title="ACTIVE WEIGHT ADJUSTMENTS">
        <div
          style={{
            color: "var(--text-tertiary)",
            fontSize: "var(--fs-xs)",
            letterSpacing: "0.06em",
            textTransform: "uppercase",
          }}
        >
          No bucket overrides yet
        </div>
      </Section>
    </div>
  );
}
