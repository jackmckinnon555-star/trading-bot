/**
 * NewsEventFeed — scrollable feed of recent EDGAR 8-Ks + Finnhub news.
 *
 * P.37 §B4 — even when LlmEventStrategy is gated, surfacing the raw
 * event stream gives the operator situational awareness. When neither
 * key is configured, falls back to ConnectButton(finnhub) +
 * ConnectButton(polygon_news).
 */
import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";

import { Panel, Pill } from "../primitives";
import { api } from "../../lib/api";


type EventKind = "8-K" | "news" | "earnings" | string;

interface NewsEvent {
  ts: string | null;
  source: string;
  kind: EventKind;
  symbol: string | null;
  title: string;
  url: string | null;
}

interface RecentEventsResponse {
  status: "ok" | "disabled" | "error";
  items: NewsEvent[];
  reason?: string;
}


export function NewsEventFeed() {
  const { data, error, isLoading } = useQuery({
    queryKey: ["events", "recent", 20],
    queryFn: () =>
      api.get<RecentEventsResponse>("/api/events/recent?limit=20"),
    staleTime: 15_000,
    refetchInterval: 30_000,
    // P.38 F6 — pause polling when tab is hidden so we don't burn the
    // operator's Finnhub quota / battery on a backgrounded dashboard.
    refetchIntervalInBackground: false,
    retry: 0,
  });

  const [filter, setFilter] = useState<"all" | "8-K" | "news" | "earnings">(
    "all",
  );

  const items = useMemo(() => {
    const all = data?.items ?? [];
    if (filter === "all") return all;
    return all.filter((ev) => {
      const k = (ev.kind || "").toLowerCase();
      if (filter === "8-K") return k === "8-k" || k === "filing";
      if (filter === "earnings") return k === "earnings";
      return k === "news";
    });
  }, [data, filter]);

  // P.38 F3 — treat backend "error" the same as "disabled" so the
  // ConnectButton fallback shows when event_router methods raise.
  const disabled = data?.status === "disabled" || data?.status === "error";
  const offline = !!error && !data;

  return (
    <Panel
      title="NEWS & EVENT FEED"
      meta={
        <Pill
          variant={disabled ? "warn" : offline ? "warn" : "ok"}
          dot
        >
          {disabled
            ? "NOT CONFIGURED"
            : offline
            ? "WAITING"
            : `${items.length} EVENTS`}
        </Pill>
      }
      flush
    >
      {disabled ? (
        <div
          style={{
            display: "flex",
            flexDirection: "column",
            gap: "var(--sp-3)",
            padding: "var(--sp-3)",
          }}
        >
          <p
            style={{
              margin: 0,
              color: "var(--text-secondary)",
              fontSize: "var(--fs-xs)",
              lineHeight: 1.5,
            }}
          >
            EventRouter not wired. Configure a news source (Finnhub or
            Polygon News) in Settings to see live 8-K filings + market
            news that drive LlmEventStrategy.
          </p>
          {/* P.41.G G3 — single CTA opens Settings drawer pre-focused on
              the news fields; one click instead of forcing operator to
              choose Finnhub vs Polygon at the empty-state step. */}
          <div style={{ display: "flex", gap: "var(--sp-2)" }}>
            <button
              type="button"
              onClick={() =>
                window.dispatchEvent(
                  new CustomEvent("tra:open-drawer", {
                    detail: { drawer: "settings", focusField: "finnhub_key" },
                  }),
                )
              }
              style={{
                background: "var(--bg-panel-elevated)",
                color: "var(--cyan)",
                border: "1px solid var(--cyan)",
                padding: "6px 12px",
                fontSize: "var(--fs-xs)",
                fontFamily: "var(--font-mono)",
                fontWeight: 600,
                letterSpacing: "0.06em",
                textTransform: "uppercase",
                borderRadius: "var(--r-sm)",
                cursor: "pointer",
              }}
            >
              Configure news source →
            </button>
          </div>
        </div>
      ) : offline ? (
        <div style={emptyStyle}>Waiting for backend…</div>
      ) : isLoading && items.length === 0 ? (
        <div style={emptyStyle}>Loading events…</div>
      ) : (
        <>
          {/* Filter chips */}
          <div
            style={{
              display: "flex",
              gap: "var(--sp-1)",
              padding: "var(--sp-2) var(--sp-3)",
              borderBottom: "1px solid var(--border-subtle)",
            }}
          >
            {(["all", "8-K", "news", "earnings"] as const).map((opt) => (
              <button
                key={opt}
                type="button"
                onClick={() => setFilter(opt)}
                aria-pressed={filter === opt}
                data-testid={`news-filter-${opt}`}
                style={{
                  padding: "2px 8px",
                  background:
                    filter === opt
                      ? "var(--cyan)"
                      : "transparent",
                  color:
                    filter === opt ? "var(--bg-app)" : "var(--text-tertiary)",
                  border: `1px solid ${
                    filter === opt ? "var(--cyan)" : "var(--border-default)"
                  }`,
                  fontSize: "var(--fs-xs)",
                  fontFamily: "var(--font-mono)",
                  fontWeight: 600,
                  letterSpacing: "0.04em",
                  textTransform: "uppercase",
                  borderRadius: "var(--r-sm)",
                  cursor: "pointer",
                }}
              >
                {opt}
              </button>
            ))}
          </div>

          {items.length === 0 ? (
            <div style={emptyStyle}>
              No events yet. The bot listens for 8-K filings + market
              news; new entries appear here as they arrive.
            </div>
          ) : (
            <ul
              style={{
                margin: 0,
                padding: 0,
                listStyle: "none",
                maxHeight: 360,
                overflowY: "auto",
              }}
            >
              {items.map((ev, i) => (
                <li
                  // P.38 F4 — stable composite key keeps scroll position
                  // and DOM identity sane across poll-driven re-orders.
                  key={`${ev.ts ?? "?"}|${ev.symbol ?? "?"}|${ev.title}|${i}`}
                  style={{
                    display: "grid",
                    gridTemplateColumns: "70px 60px 1fr",
                    gap: 8,
                    alignItems: "baseline",
                    padding: "5px var(--sp-3)",
                    borderTop:
                      i === 0 ? "none" : "1px solid var(--border-subtle)",
                    fontFamily: "var(--font-mono)",
                    fontSize: "var(--fs-xs)",
                  }}
                >
                  <span style={{ color: "var(--text-tertiary)" }}>
                    {fmtTs(ev.ts)}
                  </span>
                  <span
                    style={{
                      color: "var(--text-secondary)",
                      fontWeight: 600,
                    }}
                  >
                    {ev.symbol || ev.source.slice(0, 6).toUpperCase()}
                  </span>
                  <span style={{ color: "var(--text-secondary)" }}>
                    {sourceEmoji(ev.source, ev.kind)}{" "}
                    {ev.url ? (
                      <a
                        href={ev.url}
                        target="_blank"
                        rel="noopener noreferrer"
                        style={{ color: "inherit", textDecoration: "none" }}
                      >
                        {ev.title}
                      </a>
                    ) : (
                      ev.title
                    )}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </Panel>
  );
}

function sourceEmoji(source: string, kind: string): string {
  const k = (kind || "").toLowerCase();
  if (k === "8-k" || k === "filing") return "📋";
  if (k === "earnings") return "📊";
  if ((source || "").toLowerCase() === "polygon") return "📰";
  return "📰";
}

function fmtTs(ts: string | null): string {
  if (!ts) return "—";
  const d = new Date(ts);
  if (isNaN(d.getTime())) return "—";
  return d.toLocaleTimeString("en-US", { hour12: false });
}

const emptyStyle: React.CSSProperties = {
  padding: "var(--sp-3)",
  color: "var(--text-tertiary)",
  fontSize: "var(--fs-xs)",
  textAlign: "center",
};
