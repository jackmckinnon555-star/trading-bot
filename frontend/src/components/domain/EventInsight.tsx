/**
 * EventInsight — auto-rendered context panel inside AlgorithmLabPanel.
 *
 * Adapts to the selected strategy:
 *   - LLM_EVENT          → EDGAR + Finnhub stream health
 *   - EARNINGS_SHORT_VOL → upcoming earnings calendar (14 days)
 *   - other              → renders nothing
 *
 * Both paths degrade gracefully when API keys aren't set: instead of a
 * fetch error the panel shows what the operator needs to configure.
 */
import { useQuery } from "@tanstack/react-query";
import { Pill } from "../primitives";
import { ConnectButton } from "../primitives/ConnectButton";
import { api } from "../../lib/api";

interface EventSourceState {
  enabled: boolean;
  last_run_at: string | null;
  last_error: string | null;
  error_count: number;
  emitted_count: number;
}

interface EventHealthResponse {
  status: "ok" | "disabled";
  reason?: string;
  started?: boolean;
  edgar_wired: boolean;
  finnhub_wired: boolean;
  queue_size?: number;
  queue_max?: number;
  watchlist?: string[];
  sources?: Record<string, EventSourceState>;
}

interface EarningsItem {
  symbol: string;
  date: string | null;
  hour: string | null;
  eps_estimate: number | null;
  eps_actual: number | null;
  revenue_estimate: number | null;
  year: number | null;
  quarter: number | null;
}

interface EarningsResponse {
  status: "ok" | "disabled" | "error";
  reason?: string;
  items: EarningsItem[];
}

export interface EventInsightProps {
  strategyId: string | null;
}

export function EventInsight({ strategyId }: EventInsightProps) {
  const sid = (strategyId ?? "").toUpperCase();
  if (sid === "LLM_EVENT") return <EventStreamHealth />;
  if (sid === "EARNINGS_SHORT_VOL") return <EarningsCalendar />;
  return null;
}

function EventStreamHealth() {
  const { data, error } = useQuery({
    queryKey: ["events", "health"],
    queryFn: () => api.get<EventHealthResponse>("/api/events/health"),
    staleTime: 10_000,
    refetchInterval: 15_000,
    retry: 0,
  });

  if (!data) {
    return (
      <Wrap title="EVENT STREAM HEALTH">
        {error ? "Waiting for backend…" : "loading…"}
      </Wrap>
    );
  }

  if (data.status === "disabled") {
    return (
      <Wrap title="EVENT STREAM HEALTH" variant="warn">
        <div
          style={{
            display: "flex",
            flexDirection: "column",
            gap: "var(--sp-2)",
          }}
        >
          <span>
            <strong style={{ color: "var(--amber)" }}>
              EventRouter not wired.
            </strong>{" "}
            {data.reason}
          </span>
          <div style={{ display: "flex", gap: "var(--sp-2)", flexWrap: "wrap" }}>
            <ConnectButton service="finnhub" />
            <ConnectButton service="polygon_news" />
          </div>
        </div>
      </Wrap>
    );
  }

  const sources = Object.entries(data.sources ?? {});
  const totalEmitted = sources.reduce((acc, [, s]) => acc + s.emitted_count, 0);
  const allHealthy = sources.every((s) => s[1].enabled && s[1].error_count === 0);

  return (
    <Wrap
      title="EVENT STREAM HEALTH"
      meta={
        <Pill variant={allHealthy ? "ok" : "warn"} dot>
          {totalEmitted} EMITTED
        </Pill>
      }
    >
      <div
        style={{
          display: "grid",
          gridTemplateColumns: "auto 1fr",
          rowGap: 4,
          columnGap: "var(--sp-3)",
          fontFamily: "var(--font-mono)",
          fontSize: "var(--fs-xs)",
        }}
      >
        <span style={{ color: "var(--text-tertiary)" }}>QUEUE</span>
        <span>
          {data.queue_size ?? 0} / {data.queue_max ?? 0}
        </span>
        <span style={{ color: "var(--text-tertiary)" }}>WATCHLIST</span>
        <span style={{ color: "var(--text-secondary)" }}>
          {(data.watchlist ?? []).length || 0} symbols{" "}
          {(data.watchlist ?? []).slice(0, 8).join(", ")}
          {(data.watchlist ?? []).length > 8 ? "…" : ""}
        </span>
      </div>
      <div style={{ marginTop: 8 }}>
        <span
          className="label"
          style={{ color: "var(--text-tertiary)", fontSize: "10px" }}
        >
          SOURCES
        </span>
        <ul
          style={{
            margin: 0,
            padding: 0,
            listStyle: "none",
            display: "flex",
            flexDirection: "column",
            gap: 2,
            fontFamily: "var(--font-mono)",
            fontSize: "var(--fs-xs)",
          }}
        >
          {sources.length === 0 ? (
            <li style={{ color: "var(--text-tertiary)", padding: "4px 0" }}>
              No sources registered.
            </li>
          ) : (
            sources.map(([name, s]) => (
              <li
                key={name}
                style={{
                  display: "grid",
                  gridTemplateColumns: "auto 1fr auto auto",
                  gap: "var(--sp-2)",
                  alignItems: "baseline",
                  padding: "4px 0",
                  borderTop: "1px solid var(--border-subtle)",
                }}
              >
                <span style={{ color: s.enabled ? "var(--pos)" : "var(--text-tertiary)" }}>
                  {s.enabled ? "✓" : "·"}
                </span>
                <span style={{ color: "var(--text-primary)", fontWeight: 600 }}>
                  {name}
                </span>
                <span className="num" style={{ color: "var(--text-secondary)" }}>
                  {s.emitted_count}
                </span>
                <span
                  style={{
                    color: s.error_count > 0 ? "var(--neg)" : "var(--text-tertiary)",
                    fontSize: "10px",
                  }}
                  title={s.last_error ?? ""}
                >
                  {s.error_count > 0 ? `${s.error_count} err` : "ok"}
                </span>
              </li>
            ))
          )}
        </ul>
      </div>
    </Wrap>
  );
}

function EarningsCalendar() {
  const { data, error } = useQuery({
    queryKey: ["earnings", "upcoming", 14],
    queryFn: () =>
      api.get<EarningsResponse>("/api/earnings/upcoming?days=14"),
    staleTime: 5 * 60_000,
    refetchInterval: 15 * 60_000,
    retry: 0,
  });

  if (!data) {
    return (
      <Wrap title="UPCOMING EARNINGS · 14 DAYS">
        {error ? "Waiting for backend (Finnhub key needed for live data)…" : "loading…"}
      </Wrap>
    );
  }

  if (data.status === "disabled") {
    return (
      <Wrap title="UPCOMING EARNINGS · 14 DAYS" variant="warn">
        <strong style={{ color: "var(--amber)" }}>Finnhub key missing.</strong>{" "}
        {data.reason}
      </Wrap>
    );
  }
  if (data.status === "error") {
    return <Wrap title="UPCOMING EARNINGS · 14 DAYS">{data.reason}</Wrap>;
  }
  if (data.items.length === 0) {
    return (
      <Wrap title="UPCOMING EARNINGS · 14 DAYS">
        No earnings reports scheduled in the next 14 days.
      </Wrap>
    );
  }

  return (
    <Wrap
      title="UPCOMING EARNINGS · 14 DAYS"
      meta={<Pill variant="info">{data.items.length}</Pill>}
    >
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
            <th style={th("left")}>DATE</th>
            <th style={th("left")}>SYM</th>
            <th style={th("left")}>WHEN</th>
            <th style={th("right")}>EPS EST</th>
            <th style={th("right")}>REV EST</th>
          </tr>
        </thead>
        <tbody>
          {data.items.slice(0, 30).map((row, i) => (
            <tr
              key={`${row.symbol}-${row.date}-${i}`}
              style={{ borderTop: "1px solid var(--border-subtle)" }}
            >
              <td style={td("left", "var(--text-secondary)")}>{row.date ?? "—"}</td>
              <td style={td("left")}>
                <span style={{ color: "var(--text-primary)", fontWeight: 600 }}>
                  {row.symbol}
                </span>
              </td>
              <td style={td("left", "var(--text-tertiary)")}>
                {row.hour ?? "—"}
              </td>
              <td style={td("right")}>
                {row.eps_estimate != null ? row.eps_estimate.toFixed(2) : "—"}
              </td>
              <td style={td("right", "var(--text-tertiary)")}>
                {row.revenue_estimate != null
                  ? `$${(row.revenue_estimate / 1e6).toFixed(0)}M`
                  : "—"}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {data.items.length > 30 ? (
        <div
          style={{
            color: "var(--text-tertiary)",
            fontSize: "10px",
            marginTop: 4,
          }}
        >
          showing 30 of {data.items.length}
        </div>
      ) : null}
    </Wrap>
  );
}

function Wrap({
  title,
  children,
  meta,
  variant,
}: {
  title: string;
  children: React.ReactNode;
  meta?: React.ReactNode;
  variant?: "warn";
}) {
  const borderColor =
    variant === "warn" ? "var(--amber)" : "var(--border-subtle)";
  return (
    <div
      style={{
        border: `1px solid ${borderColor}`,
        borderRadius: "var(--r-sm)",
        padding: "var(--sp-2)",
        background: "var(--bg-panel-elevated)",
      }}
    >
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "baseline",
          marginBottom: 6,
        }}
      >
        <span
          className="label"
          style={{
            color: "var(--text-tertiary)",
            letterSpacing: "0.08em",
            fontSize: "11px",
            textTransform: "uppercase",
          }}
        >
          {title}
        </span>
        {meta}
      </div>
      <div
        style={{
          fontSize: "var(--fs-xs)",
          color: "var(--text-secondary)",
          lineHeight: 1.55,
        }}
      >
        {children}
      </div>
    </div>
  );
}

const th = (align: "left" | "right"): React.CSSProperties => ({
  textAlign: align,
  padding: "4px var(--sp-2)",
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
  padding: "4px var(--sp-2)",
  color,
});
