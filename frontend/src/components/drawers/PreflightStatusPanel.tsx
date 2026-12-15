/**
 * PreflightStatusPanel (P.41.E E2) — DRY-RUN of the live-trading
 * pre-flight harness.
 *
 * `live_pre_flight()` runs all 8 safety checks (live lock, breaker
 * tier, intraday margin, wash sale, ceilings, equity sanity, bracket
 * sanity, position-size sanity) in fail-fast order. Pre-P.41.E it had
 * zero callers in production. This panel exercises it against current
 * state so every check is battle-tested before LIVE mode lands.
 *
 * Backend endpoint: GET /api/risk/preflight-dry-run?symbol=&qty=
 */
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Pill } from "../primitives";
import { api } from "../../lib/api";

interface PreflightReport {
  passed: boolean;
  failed: string[];
  notes: string[];
  inputs: {
    symbol: string;
    qty: number;
    entry_price: number;
    stop_price: number;
    position_value: number;
    dollar_risk: number;
    equity: number;
    open_positions: number;
    breaker_tier: string;
  };
  infra_ready: boolean;
}

// Eight named checks the backend can reject on; map each to a label.
// Failure codes are prefixed (e.g. "lock:env_var_..." or "ceilings:max_position_value")
// — we group by prefix to render eight checkbox-style rows.
const CHECK_GROUPS: { key: string; label: string; explainer: string }[] = [
  {
    key: "lock",
    label: "Live trading lock",
    explainer: "The live-trading lock: enabled, verified key, armed today, quiz, kill flag, engine kill, account.",
  },
  {
    key: "breaker",
    label: "Daily-loss breaker",
    explainer: "Current tier must be OK or WARN to allow new entries.",
  },
  {
    key: "intraday",
    label: "Intraday margin",
    explainer: "Proposed exposure ≤ broker max ratio (post-PDT 2026).",
  },
  {
    key: "wash",
    label: "Wash-sale check",
    explainer: "Informational — does NOT block; flagged for tax-lot adjustment.",
  },
  {
    key: "ceilings",
    label: "Hard ceilings",
    explainer:
      "Position $5k / qty 1k / 3 concurrent / $500 daily $-risk / 10 trades/day.",
  },
  {
    key: "equity",
    label: "Equity sanity",
    explainer: "Current account equity > zero, position fits within equity.",
  },
  {
    key: "bracket",
    label: "Bracket sanity",
    explainer: "Stop ≥ $0.01 from entry (Alpaca rejects otherwise).",
  },
  {
    key: "size",
    label: "Position-size sanity",
    explainer: "qty × entry ≤ ceilings.max_position_value.",
  },
];

function checkStatus(key: string, failed: string[]): "ok" | "fail" {
  // Backend returns failure codes prefixed by category (e.g. "lock:env_var_...")
  return failed.some((f) => f.startsWith(`${key}:`)) ? "fail" : "ok";
}

export function PreflightStatusPanel() {
  const [symbol, setSymbol] = useState("AAPL");
  const [qty, setQty] = useState(10);
  const [autoRun, setAutoRun] = useState(false);

  const { data, refetch, isFetching, error } = useQuery<PreflightReport>({
    queryKey: ["risk", "preflight-dry-run", symbol, qty],
    queryFn: () =>
      api.get<PreflightReport>(
        `/api/risk/preflight-dry-run?symbol=${encodeURIComponent(symbol)}&qty=${qty}`,
      ),
    enabled: autoRun,
    staleTime: 30_000,
    refetchInterval: autoRun ? 60_000 : false,
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: false,
    retry: 0,
  });

  const handleRun = () => {
    setAutoRun(true);
    refetch();
  };

  const failed = data?.failed ?? [];
  const passed = data?.passed ?? false;

  return (
    <div
      style={{
        marginTop: "var(--sp-3)",
        padding: "var(--sp-3)",
        border: "1px solid var(--border-subtle)",
        borderRadius: "var(--r-sm)",
        background: "var(--bg-app)",
      }}
    >
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          marginBottom: "var(--sp-2)",
        }}
      >
        <span
          style={{
            color: "var(--text-tertiary)",
            fontSize: "var(--fs-xs)",
            letterSpacing: "0.06em",
            textTransform: "uppercase",
          }}
        >
          Live pre-flight (DRY-RUN)
        </span>
        {data && (
          <Pill variant={passed ? "ok" : "err"} dot>
            {passed ? "ALL PASS" : `${failed.length} FAIL`}
          </Pill>
        )}
      </div>

      <p
        style={{
          color: "var(--text-tertiary)",
          fontSize: "var(--fs-xs)",
          margin: "0 0 var(--sp-2) 0",
          lineHeight: 1.5,
        }}
      >
        Validates the 8-check harness against current state. No real
        order is submitted; this is a battle-test before LIVE mode.
      </p>

      {/* P.91 Batch 6 — this is a diagnostic, not the checklist. The gates
          that actually decide whether real money can move live in the
          "Go LIVE" panel above; point there so an operator doesn't mistake
          a green dry-run for being ready to connect. */}
      <p
        style={{
          color: "var(--text-tertiary)",
          fontSize: "10px",
          margin: "0 0 var(--sp-2) 0",
          lineHeight: 1.5,
        }}
      >
        This does NOT decide whether you can go live — the gates that do
        are in <strong>Settings → Go LIVE</strong> (Ctrl-K →{" "}
        <em>Live readiness</em>). A passing dry-run with a failing gate still
        means no real-money order.
      </p>

      <div
        style={{
          display: "grid",
          gridTemplateColumns: "1fr 100px 80px",
          gap: "8px",
          marginBottom: "var(--sp-2)",
          alignItems: "end",
        }}
      >
        <label style={fieldLabel}>
          Symbol
          <input
            type="text"
            value={symbol}
            onChange={(e) => setSymbol(e.target.value.toUpperCase())}
            maxLength={10}
            style={inputStyle}
          />
        </label>
        <label style={fieldLabel}>
          Qty
          <input
            type="number"
            min={1}
            max={10000}
            value={qty}
            onChange={(e) => setQty(Math.max(1, Number(e.target.value) || 1))}
            style={inputStyle}
          />
        </label>
        <button
          type="button"
          onClick={handleRun}
          disabled={isFetching}
          style={runBtn}
        >
          {isFetching ? "…" : "Run"}
        </button>
      </div>

      {error && (
        <div
          style={{
            color: "var(--neg)",
            fontSize: "var(--fs-xs)",
            marginBottom: "var(--sp-2)",
          }}
        >
          Error running dry-run.
        </div>
      )}

      {data && data.infra_ready === false && (
        <div
          style={{
            color: "var(--amber)",
            fontSize: "var(--fs-xs)",
            marginBottom: "var(--sp-2)",
          }}
        >
          Safety primitives not yet wired on app.state. See plan §P.41.E.S2.
        </div>
      )}

      {data && (
        <div
          role="list"
          style={{
            display: "flex",
            flexDirection: "column",
            gap: 4,
            fontSize: "var(--fs-xs)",
            fontFamily: "var(--font-mono)",
          }}
        >
          {CHECK_GROUPS.map((g) => {
            const status = checkStatus(g.key, failed);
            const accent =
              status === "ok" ? "var(--pos)" : "var(--neg)";
            return (
              <div
                role="listitem"
                key={g.key}
                style={{
                  display: "grid",
                  gridTemplateColumns: "12px 1fr",
                  gap: 8,
                  alignItems: "center",
                  padding: "3px 0",
                }}
                title={g.explainer}
              >
                <span
                  aria-label={status}
                  style={{
                    width: 8,
                    height: 8,
                    borderRadius: "50%",
                    background: accent,
                  }}
                />
                <span style={{ color: "var(--text-secondary)" }}>
                  {g.label}
                </span>
              </div>
            );
          })}
          {data.notes.length > 0 && (
            <div
              style={{
                marginTop: 6,
                paddingTop: 6,
                borderTop: "1px dashed var(--border-subtle)",
                color: "var(--text-tertiary)",
                fontSize: "11px",
              }}
            >
              <strong>notes:</strong> {data.notes.join("; ")}
            </div>
          )}
          {failed.length > 0 && (
            <div
              style={{
                marginTop: 4,
                color: "var(--neg)",
                fontSize: "11px",
              }}
            >
              <strong>failed:</strong> {failed.join("; ")}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

const fieldLabel: React.CSSProperties = {
  display: "flex",
  flexDirection: "column",
  gap: 2,
  fontSize: "11px",
  color: "var(--text-tertiary)",
  textTransform: "uppercase",
  letterSpacing: "0.05em",
};

const inputStyle: React.CSSProperties = {
  background: "var(--bg-panel-elevated)",
  border: "1px solid var(--border-default)",
  color: "var(--text-primary)",
  padding: "4px 8px",
  fontFamily: "var(--font-mono)",
  fontSize: "var(--fs-xs)",
  borderRadius: "var(--r-sm)",
};

const runBtn: React.CSSProperties = {
  background: "var(--cyan)",
  border: "1px solid var(--cyan)",
  color: "var(--bg-app)",
  padding: "6px 12px",
  fontFamily: "var(--font-mono)",
  fontSize: "var(--fs-xs)",
  fontWeight: 700,
  letterSpacing: "0.05em",
  borderRadius: "var(--r-sm)",
  cursor: "pointer",
};
