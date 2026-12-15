/**
 * TrainingFeedbackPanel — right-rail TRAINING tab on PaperTradingPage.
 *
 * Mirrors the LinkedIn screenshot:
 *   ┌─ TRAINING & FEEDBACK ──────────────────────────────┐
 *   │ TODAY  N           TOTAL  N                         │
 *   │                                                       │
 *   │ WIN RATE COMPARISON                                  │
 *   │   Bot Only      62.4%                                │
 *   │   With Override 71.2%                                │
 *   │                                                       │
 *   │ OVERRIDE BREAKDOWN                                   │
 *   │   HUMAN_SELL     N                                   │
 *   │   TARGET_ADJUST  N                                   │
 *   │   STOP_ADJUST    N                                   │
 *   │   MANUAL_ENTRY   N                                   │
 *   │                                                       │
 *   │ RECENT ACTIVITY                                      │
 *   │   ts  kind  symbol  label                            │
 *   └────────────────────────────────────────────────────┘
 */
import { Panel, StatBlock } from "../primitives";
import { useTrainingState } from "../../lib/hooks/useTrainingState";
import { fmtPct } from "../../lib/format";

export interface TrainingFeedbackPanelProps {
  /** When true, drop the outer <Panel> chrome — used inside a Tabs panel
   *  that already supplies the title border. */
  chromeless?: boolean;
}

export function TrainingFeedbackPanel({
  chromeless = false,
}: TrainingFeedbackPanelProps = {}) {
  const { data } = useTrainingState();

  const today = data?.trades_today ?? 0;
  const total = data?.trades_total ?? 0;
  const bot = (data?.bot_only_win_rate ?? 0) * 100;
  const ovr = (data?.with_override_win_rate ?? 0) * 100;
  const breakdown = data?.override_breakdown ?? {
    HUMAN_SELL: 0, TARGET_ADJUST: 0, STOP_ADJUST: 0, MANUAL_ENTRY: 0,
  };

  const Wrap = chromeless
    ? ({ children }: { children: React.ReactNode }) => <>{children}</>
    : ({ children }: { children: React.ReactNode }) => (
        <Panel title="TRAINING & FEEDBACK">{children}</Panel>
      );

  return (
    <Wrap>
      <div
        style={{
          display: "grid",
          gridTemplateColumns: "1fr 1fr",
          gap: "var(--sp-3)",
          marginBottom: "var(--sp-3)",
        }}
      >
        <StatBlock label="TODAY" value={today} size="lg" />
        <StatBlock label="TOTAL" value={total} size="lg" />
      </div>

      <div className="label" style={{ color: "var(--text-tertiary)", marginBottom: 6 }}>
        WIN RATE COMPARISON
      </div>
      <div
        style={{
          display: "grid",
          gridTemplateColumns: "1fr auto",
          rowGap: 4,
          fontSize: "var(--fs-sm)",
          marginBottom: "var(--sp-3)",
        }}
      >
        <span>Bot Only</span>
        <span className="num">{fmtPct(bot, 1)}</span>
        <span>With Override</span>
        <span className="num num-pos">{fmtPct(ovr, 1)}</span>
      </div>

      <div className="label" style={{ color: "var(--text-tertiary)", marginBottom: 6 }}>
        OVERRIDE BREAKDOWN
      </div>
      <div
        style={{
          display: "grid",
          gridTemplateColumns: "1fr auto",
          rowGap: 4,
          fontSize: "var(--fs-sm)",
        }}
      >
        {Object.entries(breakdown).map(([k, v]) => (
          <span key={k} style={{ display: "contents" }}>
            <span style={{ color: "var(--text-secondary)" }}>{k}</span>
            <span className="num">{v}</span>
          </span>
        ))}
      </div>
    </Wrap>
  );
}
