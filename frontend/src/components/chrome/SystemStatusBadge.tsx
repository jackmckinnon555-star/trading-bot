/**
 * SystemStatusBadge (P.46.A) — single aggregated header indicator.
 *
 * Polls `/api/health/summary` every 5 seconds and renders a colored
 * pill: green = all OK, amber = degraded but trading, red = something
 * is broken. Click expands a popover with each sub-indicator + a
 * jump-to-source link.
 *
 * Lives next to ModeSwitcher in the AppFrame header.
 */
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Pill } from "../primitives";
import { api } from "../../lib/api";
import { OpenIncidentsList } from "../domain/OpenIncidentsList";
import { explainHealth } from "../../lib/healthReasons";

interface HealthSummary {
  status: "ok";
  ts: string;
  overall: "green" | "amber" | "red";
  reasons: string[];
  engine_running: boolean;
  paused: boolean;
  kill_switch_engaged: boolean;
  kill_reason?: string | null;
  kill_reason_decoded?: string | null;
  breaker_tier: string;
  breaker_loss_pct: number | null;
  strategies_armed: number;
  errors_1h: number;
  warnings_1h: number;
  last_trade_ago_s: number | null;
  data_source: string | null;
  most_recent_bar_age_s: number | null;
  // P.101 review 20 — the websocket stream's own state (absent on older
  // backends; null off a real broker).
  feed_degraded?: boolean | null;
  core_stream_stopped?: boolean | null;
  core_symbols_rest_rescued?: number | null;
  core_rest_rescue_failing?: boolean | null;
  clock_skew_s: number | null;
  internet_ok: boolean | null;
  internet_last_check: string | null;
  db_size_mb: number | null;
  // P.92 — wiring self-check + incident ledger (see useHealthSummary.ts).
  wiring?: {
    status: string | null;
    gaps: number;
    acknowledged: number;
  } | null;
  open_incidents?: number | null;
  // P.98 C — the platform hold ceiling in force for MULTI_DAY plans (days)
  // and the operator toggle that selects it. Both absent on older backends.
  hold_cap_multi_day_days?: number | null;
  honor_registered_holds_multi_day?: boolean | null;
}

/**
 * P.101 review 20 — the popover's Data feed value. The broker's source reads
 * "live" whenever any REST fetch refreshed its stamp (the small-cap poll, the
 * REST rescue of the core symbols), so a stopped websocket stream showed
 * "live" under an amber badge. Only symbols the rescue is actually keeping
 * current are counted; a lapsed rescue reads "REST rescue failing".
 */
export function dataFeedLabel(d: {
  data_source: string | null;
  core_stream_stopped?: boolean | null;
  core_symbols_rest_rescued?: number | null;
  core_rest_rescue_failing?: boolean | null;
}): string {
  if (d.core_stream_stopped !== true) return d.data_source ?? "—";
  if (d.core_rest_rescue_failing === true) {
    return "websocket stopped · REST rescue failing";
  }
  const n = d.core_symbols_rest_rescued ?? 0;
  return n
    ? `websocket stopped · REST rescue on ${n} symbol${n === 1 ? "" : "s"}`
    : "websocket stopped";
}

/** P.98 C — "35 d (registered holds honored)" / "7 d (flat platform cap)". */
export function holdCapLabel(
  days: number | null | undefined,
  honored: boolean | null | undefined,
): string {
  if (days == null) return "—";
  return `${days} d (${
    honored ? "registered holds honored" : "flat platform cap"
  })`;
}

function fmtAge(s: number | null): string {
  if (s === null) return "—";
  if (s < 0) return "—";
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86_400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86_400)}d ago`;
}

function fmtSkew(s: number | null): string {
  if (s === null) return "—";
  const abs = Math.abs(s);
  if (abs < 60) return `${s}s`;
  if (abs < 3600) return `${(s / 60).toFixed(1)}m`;
  return `${(s / 3600).toFixed(1)}h`;
}

function fmtDb(mb: number | null): string {
  if (mb === null) return "—";
  if (mb < 1) return `${(mb * 1024).toFixed(0)} KB`;
  if (mb < 1024) return `${mb.toFixed(0)} MB`;
  return `${(mb / 1024).toFixed(2)} GB`;
}

const OVERALL_VARIANT: Record<
  "green" | "amber" | "red",
  "ok" | "warn" | "err"
> = {
  green: "ok",
  amber: "warn",
  red: "err",
};

export function SystemStatusBadge() {
  const [open, setOpen] = useState(false);
  const { data } = useQuery<HealthSummary>({
    queryKey: ["health", "summary"],
    queryFn: () => api.get<HealthSummary>("/api/health/summary"),
    refetchInterval: 5_000,
    // P.46.D fix — keep the badge fresh while the operator has the
    // dashboard in a background tab. Without this, polling pauses on
    // focus-loss and the operator returns to a stale color.
    refetchIntervalInBackground: true,
    staleTime: 0,
    retry: 1,
  });
  // P.106 — plain-English sentences for the popover's reason list. Safe on
  // undefined data (returns []), so it can be computed before the early
  // return keeps hook order stable.
  const explanations = explainHealth(data);

  if (!data) {
    return (
      <span
        data-testid="system-status-badge-loading"
        style={{
          padding: "4px 8px",
          fontSize: "var(--fs-xs)",
          color: "var(--text-tertiary)",
        }}
      >
        SYSTEM …
      </span>
    );
  }

  const variant = OVERALL_VARIANT[data.overall];
  const dotPulse = data.overall === "red";
  const subLabel = `${data.strategies_armed} strat · ${data.errors_1h} err/hr`;

  return (
    <div style={{ position: "relative" }} data-testid="system-status-badge">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-label="Open system status details"
        style={{
          padding: 0,
          background: "transparent",
          border: "none",
          cursor: "pointer",
          display: "flex",
          alignItems: "center",
          gap: 6,
          flexShrink: 0,
        }}
      >
        <Pill variant={variant} dot={dotPulse}>
          SYSTEM
        </Pill>
        <span
          style={{
            fontFamily: "var(--font-mono)",
            fontSize: "10px",
            color: "var(--text-tertiary)",
            whiteSpace: "nowrap",
          }}
        >
          {subLabel}
        </span>
      </button>

      {open ? (
        <div
          role="dialog"
          aria-label="System status detail"
          style={{
            position: "absolute",
            top: "100%",
            left: 0,
            marginTop: 6,
            minWidth: 280,
            maxWidth: "calc(100vw - 32px)",
            zIndex: 110,
            background: "var(--bg-panel-elevated)",
            border: `1px solid ${
              data.overall === "red"
                ? "var(--neg)"
                : data.overall === "amber"
                ? "var(--amber, #e7a721)"
                : "var(--border-default)"
            }`,
            borderRadius: "var(--r-sm)",
            padding: "var(--sp-3)",
            fontFamily: "var(--font-mono)",
            fontSize: "var(--fs-xs)",
            boxShadow: "var(--shadow-overlay)",
          }}
        >
          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              alignItems: "baseline",
              marginBottom: 8,
            }}
          >
            <strong
              style={{
                color:
                  data.overall === "red"
                    ? "var(--neg)"
                    : data.overall === "amber"
                    ? "var(--amber, #e7a721)"
                    : "var(--pos)",
                letterSpacing: "0.06em",
                textTransform: "uppercase",
              }}
            >
              {data.overall === "green"
                ? "All systems OK"
                : data.overall === "amber"
                ? "Degraded"
                : "Action required"}
            </strong>
            <button
              type="button"
              onClick={() => setOpen(false)}
              aria-label="Close"
              style={{
                background: "transparent",
                border: "none",
                color: "var(--text-tertiary)",
                cursor: "pointer",
                fontSize: "14px",
                padding: 0,
              }}
            >
              ×
            </button>
          </div>

          <StatusRow
            label="Engine"
            value={
              data.kill_switch_engaged
                ? "KILLED"
                : data.paused
                ? "PAUSED"
                : data.engine_running
                ? "RUNNING"
                : "STOPPED"
            }
            ok={data.engine_running && !data.kill_switch_engaged && !data.paused}
          />
          {/* P.46.G — when killed, surface the decoded reason inline
              so the operator doesn't need to open StatusCard or the
              audit feed to understand why. */}
          {data.kill_switch_engaged && data.kill_reason_decoded ? (
            <div
              style={{
                marginTop: 4,
                marginBottom: 4,
                paddingLeft: 24,
                color: "var(--neg)",
                fontSize: "10px",
                lineHeight: 1.4,
              }}
            >
              {data.kill_reason_decoded}
            </div>
          ) : null}
          <StatusRow
            label="Breaker"
            value={data.breaker_tier}
            ok={data.breaker_tier === "OK"}
          />
          <StatusRow
            label="Strategies"
            value={`${data.strategies_armed} armed`}
            ok={data.strategies_armed > 0}
          />
          <StatusRow
            label="Last trade"
            value={fmtAge(data.last_trade_ago_s)}
            ok={
              data.last_trade_ago_s === null
                ? null
                : data.last_trade_ago_s < 3600
            }
          />
          <StatusRow
            label="Data feed"
            value={dataFeedLabel(data)}
            ok={data.data_source === "live" && data.feed_degraded !== true}
          />
          <StatusRow
            label="Internet"
            value={
              data.internet_ok === null
                ? "checking…"
                : data.internet_ok
                ? "OK"
                : "OFFLINE"
            }
            ok={data.internet_ok === null ? null : data.internet_ok}
          />
          <StatusRow
            label="Clock skew"
            value={fmtSkew(data.clock_skew_s)}
            ok={
              data.clock_skew_s === null
                ? null
                : Math.abs(data.clock_skew_s) < 300
            }
          />
          <StatusRow
            label="DB size"
            value={fmtDb(data.db_size_mb)}
            ok={
              data.db_size_mb === null
                ? null
                : data.db_size_mb < 1000
            }
          />
          <StatusRow
            label="Errors (1h)"
            value={String(data.errors_1h)}
            ok={data.errors_1h <= 5}
          />
          {/* P.92 — the wiring self-check: "unknown" is an honest state
              (before the first run), never rendered as OK. */}
          <StatusRow
            label="Wiring"
            value={
              data.wiring == null || data.wiring.status === "unknown"
                ? "unknown"
                : data.wiring.gaps > 0
                ? `${data.wiring.gaps} gap${data.wiring.gaps === 1 ? "" : "s"}`
                : data.wiring.acknowledged > 0
                ? `OK · ${data.wiring.acknowledged} acknowledged`
                : "OK"
            }
            ok={
              data.wiring == null || data.wiring.status === "unknown"
                ? null
                : data.wiring.gaps === 0
            }
          />
          {/* P.98 C — the longest a MULTI_DAY position can ride, and
              whether registered designs are being honored. Informational
              (ok=null): neither setting is a fault. */}
          <StatusRow
            label="Hold cap"
            value={holdCapLabel(
              data.hold_cap_multi_day_days,
              data.honor_registered_holds_multi_day,
            )}
            ok={null}
          />
          <StatusRow
            label="Incidents"
            value={
              data.open_incidents == null
                ? "—"
                : `${data.open_incidents} open`
            }
            ok={
              data.open_incidents == null ? null : data.open_incidents === 0
            }
          />
          {/* P.99 INC-5 — the open incidents themselves, each with a
              Resolve action. Until now this row was only a count and no
              screen could resolve an incident. */}
          {data.open_incidents ? (
            <div style={{ marginTop: 4, paddingLeft: 24 }}>
              <OpenIncidentsList limit={10} compact />
            </div>
          ) : null}
          {/* P.106 — this used to print the raw machine codes ("· wiring
              gaps 1"), which named no actual problem: the operator clicked
              through from "check the SYSTEM badge" and the trail dead-ended
              here. It now shows the same plain-English sentences the hero
              card does — including the wiring gap's own backend-authored
              reason — with the raw codes kept on hover for debugging. */}
          {explanations.length > 0 ? (
            <div
              data-testid="system-badge-reasons"
              title={data.reasons.join(", ")}
              style={{
                marginTop: 10,
                paddingTop: 8,
                borderTop: "1px solid var(--border-subtle)",
                color: "var(--text-tertiary)",
                fontSize: "10px",
                display: "flex",
                flexDirection: "column",
                gap: 3,
              }}
            >
              {explanations.map((e) => (
                <div key={e.key} title={e.text}>
                  · {e.short}
                </div>
              ))}
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

function StatusRow({
  label,
  value,
  ok,
}: {
  label: string;
  value: string;
  ok: boolean | null;
}) {
  const dot =
    ok === null
      ? "·"
      : ok
      ? "✓"
      : "✗";
  const color =
    ok === null
      ? "var(--text-tertiary)"
      : ok
      ? "var(--pos)"
      : "var(--neg)";
  return (
    <div
      style={{
        display: "grid",
        gridTemplateColumns: "16px 100px 1fr",
        gap: 6,
        padding: "3px 0",
        alignItems: "baseline",
      }}
    >
      <span style={{ color, fontSize: "13px" }}>{dot}</span>
      <span style={{ color: "var(--text-tertiary)" }}>{label}</span>
      <span style={{ color: "var(--text-primary)" }}>{value}</span>
    </div>
  );
}
