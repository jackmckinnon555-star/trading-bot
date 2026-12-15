/**
 * StepperPage — full Step 33 layout.
 *
 * Layout (matches the LinkedIn STEPPER screenshot):
 *   ┌─ status row: STEPPER chip · regime · countdown · equity · KILL/PAUSE ─┐
 *   │                                                                        │
 *   │ ┌─ scanner feed ─┐  ┌─ positions table ─────────────────────────────┐ │
 *   │ │  (left rail)    │  │                                                │ │
 *   │ │   marquee       │  └─ ExecutionLog ───────────────────────────────┘ │
 *   │ └─────────────────┘                                                   │
 *   └────────────────────────────────────────────────────────────────────────┘
 *
 * Countdown is RED in the last 15 minutes before close.
 */
import { useMemo, useState } from "react";
import { Panel, Pill, StatBlock } from "../components/primitives";
import { ScannerFeed } from "../components/domain/ScannerFeed";
import { PositionsTable } from "../components/domain/PositionsTable";
import { ExecutionLog } from "../components/domain/ExecutionLog";
import { useStore, selectRegime, selectHealth } from "../lib/store";
import { useCountdown, nextRthClose } from "../lib/hooks/useCountdown";
import { regimeColor } from "../lib/colors";
import { fmtMoney, fmtRegime } from "../lib/format";
import { api } from "../lib/api";

export default function StepperPage() {
  const regime = useStore(selectRegime);
  const regimeDisplay = fmtRegime(regime?.regime);
  const health = useStore(selectHealth);
  const target = useMemo(() => nextRthClose(new Date()), []);
  const cd = useCountdown(target);
  const [confirming, setConfirming] = useState<"kill" | "pause" | null>(null);

  const isLastFifteen = cd.totalSeconds < 15 * 60 && !cd.expired;
  // Equity sourced from the live /api/health hint when wired; otherwise 0
  // so the page degrades gracefully on a fresh boot. The backend reports
  // `cached_equity` via the broker account-cache when Alpaca creds are
  // configured. TODO: surface this as a typed field on HealthEvent.
  const equity =
    Number((health as unknown as { cached_equity?: number })?.cached_equity) || 0;

  const onKill = async () => {
    try {
      await api.post("/api/control/kill");
    } catch {
      /* swallow — endpoint lands in Step 16+ admin wiring */
    }
    setConfirming(null);
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "var(--sp-3)" }}>
      <Panel flush>
        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: "var(--sp-4)",
            padding: "var(--sp-3) var(--sp-4)",
          }}
        >
          <Pill variant="info" dot>
            STEPPER
          </Pill>
          <StatBlock
            label="REGIME"
            // P.78.C3 — unclassified regime renders muted with an explanatory
            // tooltip instead of a bold "UNKNOWN" (a normal state, not an error).
            value={
              regimeDisplay.known ? (
                <span title={regimeDisplay.title}>{regimeDisplay.label}</span>
              ) : (
                <span
                  style={{ color: "var(--text-tertiary)", fontWeight: 400 }}
                  title={regimeDisplay.title}
                >
                  {regimeDisplay.label}
                </span>
              )
            }
            tone="info"
            size="sm"
            sub={regime?.reason as never}
          />
          <StatBlock
            label="REGIME COUNTDOWN"
            value={
              cd.expired
                ? "EXPIRED"
                : `${String(cd.hours).padStart(2, "0")}:${String(cd.minutes).padStart(2, "0")}:${String(cd.seconds).padStart(2, "0")}`
            }
            tone={isLastFifteen ? "neg" : "info"}
            size="sm"
          />
          <StatBlock
            label="WS CLIENTS"
            value={health?.ws_clients ?? "—"}
            size="sm"
          />
          <StatBlock
            label="EQUITY"
            value={fmtMoney(equity)}
            size="sm"
          />
          <div style={{ marginLeft: "auto", display: "inline-flex", gap: 6 }}>
            <button
              type="button"
              onClick={() => setConfirming("kill")}
              style={{
                padding: "var(--sp-1) var(--sp-3)",
                background: "var(--neg)",
                color: "white",
                fontWeight: 700,
                letterSpacing: "0.08em",
                fontSize: "var(--fs-xs)",
                borderRadius: "var(--r-sm)",
              }}
            >
              KILL
            </button>
            <button
              type="button"
              onClick={() => setConfirming("pause")}
              style={{
                padding: "var(--sp-1) var(--sp-3)",
                background: "var(--bg-panel-elevated)",
                border: "1px solid var(--border-default)",
                color: "var(--amber)",
                fontWeight: 700,
                letterSpacing: "0.08em",
                fontSize: "var(--fs-xs)",
                borderRadius: "var(--r-sm)",
              }}
            >
              PAUSE
            </button>
            <button
              type="button"
              onClick={() => api.get("/api/reports/daily").catch(() => {})}
              style={{
                padding: "var(--sp-1) var(--sp-3)",
                background: "var(--bg-panel-elevated)",
                border: "1px solid var(--border-default)",
                color: "var(--text-secondary)",
                fontWeight: 700,
                letterSpacing: "0.08em",
                fontSize: "var(--fs-xs)",
                borderRadius: "var(--r-sm)",
              }}
            >
              REPORT
            </button>
          </div>
        </div>
        {regime && (
          <div
            style={{
              padding: "0 var(--sp-4) var(--sp-3)",
              fontSize: "var(--fs-xs)",
              color: regimeColor(regime.regime),
              letterSpacing: "0.06em",
              textTransform: "uppercase",
            }}
          >
            {regime.reason}
          </div>
        )}
      </Panel>

      <div
        style={{
          display: "grid",
          gridTemplateColumns: "260px minmax(0, 1fr)",
          gap: "var(--sp-3)",
        }}
      >
        <Panel title="SCANNER FEED" meta={<span className="label">live</span>} flush>
          <div style={{ height: 480, overflow: "auto" }}>
            <ScannerFeed />
          </div>
        </Panel>

        <div
          style={{
            display: "flex",
            flexDirection: "column",
            gap: "var(--sp-3)",
          }}
        >
          <Panel title="POSITIONS" flush>
            <PositionsTable height={220} />
          </Panel>
          <ExecutionLog />
        </div>
      </div>

      {confirming && (
        <div
          role="dialog"
          aria-modal
          style={{
            position: "fixed",
            inset: 0,
            background: "rgba(0,0,0,0.55)",
            display: "grid",
            placeItems: "center",
            zIndex: 100,
          }}
          onClick={() => setConfirming(null)}
        >
          <div
            onClick={(e) => e.stopPropagation()}
            style={{
              minWidth: 340,
              padding: "var(--sp-5)",
              background: "var(--bg-panel)",
              border: "1px solid var(--border-default)",
              borderRadius: "var(--r-md)",
              boxShadow: "var(--shadow-overlay)",
            }}
          >
            <div
              style={{
                fontSize: "var(--fs-md)",
                fontWeight: 700,
                color: confirming === "kill" ? "var(--neg)" : "var(--amber)",
                letterSpacing: "0.08em",
                textTransform: "uppercase",
                marginBottom: "var(--sp-3)",
              }}
            >
              CONFIRM {confirming.toUpperCase()}
            </div>
            <p
              style={{
                color: "var(--text-secondary)",
                fontSize: "var(--fs-sm)",
                marginBottom: "var(--sp-4)",
              }}
            >
              {confirming === "kill"
                ? "This will cancel ALL open orders and CLOSE all positions immediately."
                : "Pause new entries. Existing positions and exits continue to run."}
            </p>
            <div style={{ display: "flex", gap: "var(--sp-2)", justifyContent: "flex-end" }}>
              <button
                type="button"
                onClick={() => setConfirming(null)}
                style={{
                  padding: "var(--sp-1) var(--sp-3)",
                  background: "var(--bg-panel-elevated)",
                  border: "1px solid var(--border-default)",
                  color: "var(--text-secondary)",
                  fontSize: "var(--fs-xs)",
                  letterSpacing: "0.06em",
                  borderRadius: "var(--r-sm)",
                }}
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={onKill}
                style={{
                  padding: "var(--sp-1) var(--sp-3)",
                  background: confirming === "kill" ? "var(--neg)" : "var(--amber)",
                  color: "white",
                  fontWeight: 700,
                  fontSize: "var(--fs-xs)",
                  letterSpacing: "0.06em",
                  borderRadius: "var(--r-sm)",
                }}
              >
                {confirming === "kill" ? "KILL EVERYTHING" : "PAUSE"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
