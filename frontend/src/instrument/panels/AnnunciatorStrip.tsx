/**
 * AnnunciatorStrip + ModeBar (P.94).
 *
 * The strip is the flight-deck annunciator: abbreviated, high-urgency
 * state in a fixed order so its shape is memorised. The mode bar directly
 * below carries the AFCS armed/engaged grammar for the strategy roster —
 * white = armed, green = engaged — which is the distinction the classic
 * "N strategies armed" counter flattens away.
 */
import { useHealthSummary } from "../../lib/hooks/useHealthSummary";
import { useMode } from "../../lib/hooks/useMode";
import { useStrategies } from "../../lib/hooks/useStrategies";

export function AnnunciatorStrip() {
  const { data: health } = useHealthSummary();
  const { data: mode } = useMode();

  // P.94 review fix - every one of these defaulted OPTIMISTIC, so a health
  // query that had not landed (or had failed) painted a full green
  // all-clear: green lamp, "SYSTEM GREEN", "DATA LIVE", "BREAKER OK",
  // "KILL OFF". That inverts the three-state degradation ladder this strip
  // exists to implement - absent data must read as UNKNOWN, never as good.
  const known = health != null;
  const overall = health?.overall ?? "unknown";
  const feedLost = health?.data_source === "simulated";
  const degraded = health?.feed_degraded === true;
  const tier = health?.breaker_tier ?? "—";
  const killed = health?.kill_switch_engaged === true;

  return (
    <div
      className="ins-card"
      style={{
        display: "flex",
        alignItems: "center",
        gap: "var(--sp-3)",
        flexWrap: "wrap",
        padding: "var(--sp-2) var(--sp-3)",
      }}
      aria-label="System annunciator"
    >
      <Lamp
        tone={
          !known
            ? "unknown"
            : overall === "green"
              ? "ok"
              : overall === "amber"
                ? "warn"
                : "err"
        }
      />
      <Pill strong>{mode?.current ?? "—"}</Pill>
      <Pill tone={known ? undefined : "warn"}>
        SYSTEM {known ? overall.toUpperCase() : "UNKNOWN"}
      </Pill>
      <Pill
        tone={!known ? "warn" : feedLost ? "err" : degraded ? "warn" : undefined}
      >
        DATA{" "}
        {!known ? "UNKNOWN" : feedLost ? "LOST" : degraded ? "DEGRADED" : "LIVE"}
      </Pill>
      <Pill tone={!known ? "warn" : tier === "OK" ? undefined : "err"}>
        BREAKER {tier}
      </Pill>
      <Pill tone={!known ? "warn" : killed ? "err" : undefined}>
        KILL {!known ? "—" : killed ? "ON" : "OFF"}
      </Pill>
      {health?.open_incidents ? (
        <Pill tone="warn">{health.open_incidents} INCIDENT</Pill>
      ) : null}
      {health?.wiring && health.wiring.gaps > 0 ? (
        <Pill tone="warn">WIRING {health.wiring.gaps} GAP</Pill>
      ) : null}
      <span style={{ flex: 1 }} />
      {health?.idle_reason ? (
        <span
          style={{
            fontFamily: "var(--font-mono)",
            fontSize: "var(--fs-xs)",
            color: "var(--amber)",
          }}
          title={health.idle_detail ?? undefined}
        >
          IDLE — {health.idle_reason}
        </span>
      ) : null}
      {health?.app_version ? <Pill>{health.app_version}</Pill> : null}
    </div>
  );
}

export function ModeBar() {
  const { data } = useStrategies();
  const rows = data?.strategies ?? [];
  const engaged = rows.filter((s) => s.registered !== false && s.enabled);
  const armed = rows.filter((s) => s.registered !== false && !s.enabled);
  const blocked = rows.filter((s) => s.registered === false);

  if (rows.length === 0) return null;

  return (
    <div
      className="ins-card"
      style={{
        display: "flex",
        alignItems: "center",
        gap: "var(--sp-2)",
        flexWrap: "wrap",
        padding: "var(--sp-2) var(--sp-3)",
      }}
      aria-label="Strategy arming state"
    >
      <span
        style={{
          fontFamily: "var(--font-mono)",
          fontSize: 10,
          letterSpacing: "0.14em",
          color: "var(--text-tertiary)",
        }}
      >
        STRATEGIES
      </span>
      {rows.map((s) => {
        const cls =
          s.registered === false ? "blocked" : s.enabled ? "engaged" : "armed";
        return (
          <span
            key={s.id}
            className={`ins-chip ${cls}`}
            title={`${s.id} — ${cls.toUpperCase()}${
              s.conviction?.status ? ` · ${s.conviction.status}` : ""
            }${s.blocked_reason ? ` · ${s.blocked_reason}` : ""}`}
          >
            <span className="ins-lamp" />
            {abbrev(s.id)}
          </span>
        );
      })}
      <span
        style={{
          marginLeft: "auto",
          fontFamily: "var(--font-mono)",
          fontSize: 10,
          letterSpacing: "0.14em",
          color: "var(--text-tertiary)",
        }}
      >
        {engaged.length} ENGAGED · {armed.length} ARMED
        {blocked.length ? ` · ${blocked.length} BLOCKED` : ""}
      </span>
    </div>
  );
}

function Pill({
  children,
  tone,
  strong,
}: {
  children: React.ReactNode;
  tone?: "ok" | "warn" | "err";
  strong?: boolean;
}) {
  const colour =
    tone === "err"
      ? "var(--neg)"
      : tone === "warn"
        ? "var(--amber)"
        : strong
          ? "var(--text-primary)"
          : "var(--text-secondary)";
  return (
    <span
      style={{
        fontFamily: "var(--font-mono)",
        fontSize: "var(--fs-xs)",
        letterSpacing: "0.08em",
        padding: "2px 8px",
        border: `1px solid ${tone ? colour : "var(--border-default)"}`,
        borderRadius: 999,
        color: colour,
        fontWeight: strong || tone ? 600 : 400,
        whiteSpace: "nowrap",
      }}
    >
      {children}
    </span>
  );
}

function Lamp({ tone }: { tone: "ok" | "warn" | "err" | "unknown" }) {
  const c =
    tone === "err"
      ? "var(--neg)"
      : tone === "warn"
        ? "var(--amber)"
        : tone === "unknown"
          ? "var(--text-tertiary)"
          : "var(--pos)";
  return (
    <span
      aria-hidden="true"
      style={{
        width: 10,
        height: 10,
        borderRadius: "50%",
        background: c,
        flex: "0 0 10px",
      }}
    />
  );
}

function abbrev(id: string): string {
  const parts = id.split("_");
  if (parts.length === 1) return id.slice(0, 6);
  return parts.map((p) => p.slice(0, 3)).join("");
}
