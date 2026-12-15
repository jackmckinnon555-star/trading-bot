/**
 * RiskLimits — the risk surface in the Settings drawer.
 *
 * Two halves, and the split matters:
 *   - The LIVE caps at the top are LIVE and EDITABLE (P.91 Batch 6). They
 *     are read from and written to the running engine, so what is shown is
 *     what will actually be enforced on the next real-money order.
 *   - Everything below is DOCUMENTATION of behaviour that is compiled in:
 *     the DailyLossBreaker tier ladder and the sizing defaults. Those still
 *     require a source change + restart, and the copy says so rather than
 *     implying the numbers are settings.
 */
import { LiveLimitsEditor } from "./LiveLimitsEditor";
import { Pill } from "../primitives";

interface Tier {
  pct: number;          // signed: -0.02 = -2%
  action: string;
  detail: string;
  variant: "warn" | "err" | "ok";
}

const BREAKER_TIERS: Tier[] = [
  { pct: -0.02, action: "WARN", detail: "Soft warning logged + alert dispatched", variant: "warn" },
  { pct: -0.03, action: "PAUSE", detail: "Stop opening new positions; existing exits keep firing", variant: "warn" },
  { pct: -0.05, action: "FLATTEN", detail: "Cancel all + close all + halt the rest of the day", variant: "err" },
  { pct: -0.07, action: "KILL 24h", detail: "Flatten + lock the bot for 24 hours", variant: "err" },
  { pct: -0.10, action: "KILL 7d", detail: "Flatten + lock for 7 days; manual override required", variant: "err" },
];

interface Cap {
  label: string;
  value: string;
  detail: string;
}

const PAPER_CAPS: Cap[] = [
  { label: "Per-trade risk (PAPER)", value: "1.0% of equity", detail: "Default — scaled per trade by SmartSizer's vol-target multiplier." },
  { label: "Per-trade risk (LIVE start)", value: "0.25% of equity", detail: "Week-1 of the LIVE ramp; it widens to 0.50/0.75/1.0% over four weeks only if no breaker fires. The ramp caps the per-trade risk; the caps above cap the position." },
  { label: "Max concurrent (PAPER)", value: "5", detail: "Hard cap from settings. The LIVE equivalent is editable above." },
  { label: "Sector concurrent cap", value: "not enforced", detail: "The entry gates have a 3-per-sector rule, but no sector data is wired to it, so it never refuses a trade. Diversification comes from the correlation kill below." },
  { label: "Correlation kill", value: "ρ > 0.85", detail: "SmartSizer refuses entries above this against the open book." },
  { label: "Cooldown per symbol", value: "300 s", detail: "Prevents rapid-fire re-entry on the same name." },
];

export function RiskLimits() {
  return (
    <div style={{ display: "grid", gap: "var(--sp-3)" }}>
      <LiveLimitsEditor />
      <RiskDocumentation />
    </div>
  );
}

function RiskDocumentation() {
  return (
    <div
      style={{
        border: "1px solid var(--border-subtle)",
        borderRadius: "var(--r-sm)",
        padding: "var(--sp-3)",
        background: "var(--bg-panel-elevated)",
      }}
    >
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "baseline",
          marginBottom: "var(--sp-2)",
        }}
      >
        <span
          className="label"
          style={{
            color: "var(--text-tertiary)",
            letterSpacing: "0.08em",
            fontSize: "var(--fs-xs)",
            textTransform: "uppercase",
          }}
        >
          Risk limits · DailyLossBreaker
        </span>
        <Pill variant="info">5 TIERS</Pill>
      </div>

      <table
        style={{
          width: "100%",
          fontFamily: "var(--font-mono)",
          fontSize: "var(--fs-xs)",
          borderCollapse: "collapse",
        }}
      >
        <thead>
          <tr style={{ color: "var(--text-tertiary)" }}>
            <th style={th("right")}>DD</th>
            <th style={th("left")}>ACTION</th>
            <th style={th("left")}>DETAIL</th>
          </tr>
        </thead>
        <tbody>
          {BREAKER_TIERS.map((t) => (
            <tr
              key={t.action}
              style={{ borderTop: "1px solid var(--border-subtle)" }}
            >
              <td className="num num-neg" style={td("right", "var(--neg)")}>
                {(t.pct * 100).toFixed(0)}%
              </td>
              <td style={td("left")}>
                <Pill variant={t.variant} dot={t.variant === "err"}>
                  {t.action}
                </Pill>
              </td>
              <td style={td("left", "var(--text-secondary)")}>{t.detail}</td>
            </tr>
          ))}
        </tbody>
      </table>

      <div
        style={{
          marginTop: "var(--sp-3)",
          color: "var(--text-tertiary)",
          fontSize: "10px",
          letterSpacing: "0.08em",
          textTransform: "uppercase",
        }}
      >
        Hard ceilings · per-trade
      </div>
      <ul
        style={{
          margin: "4px 0 0",
          padding: 0,
          listStyle: "none",
          display: "flex",
          flexDirection: "column",
          gap: 2,
          fontFamily: "var(--font-mono)",
          fontSize: "var(--fs-xs)",
        }}
      >
        {PAPER_CAPS.map((c) => (
          <li
            key={c.label}
            style={{
              display: "grid",
              gridTemplateColumns: "1fr auto",
              gap: 8,
              padding: "3px 0",
              borderTop: "1px solid var(--border-subtle)",
            }}
          >
            <div>
              <div style={{ color: "var(--text-primary)" }}>{c.label}</div>
              <div
                style={{
                  color: "var(--text-tertiary)",
                  fontSize: "10px",
                  lineHeight: 1.35,
                }}
              >
                {c.detail}
              </div>
            </div>
            <span className="num" style={{ color: "var(--text-secondary)" }}>
              {c.value}
            </span>
          </li>
        ))}
      </ul>

      <div
        style={{
          marginTop: "var(--sp-2)",
          fontSize: "10px",
          color: "var(--text-tertiary)",
          lineHeight: 1.4,
        }}
      >
        These are compiled in (<code>app/config.py</code> +{" "}
        <code>app/modules/risk/</code>) and change only with a new build or
        an .env override — unlike the LIVE caps above, which this screen
        writes straight to the running engine.
      </div>
    </div>
  );
}

const th = (align: "left" | "right"): React.CSSProperties => ({
  textAlign: align,
  padding: "4px 6px",
  fontSize: "10px",
  letterSpacing: "0.06em",
  textTransform: "uppercase",
  fontWeight: 500,
});
const td = (
  align: "left" | "right",
  color: string = "var(--text-secondary)",
): React.CSSProperties => ({
  textAlign: align,
  padding: "4px 6px",
  color,
});
