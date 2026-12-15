/**
 * NewsPanel — filterable news stream.
 *
 * Bound to a future store slice (Step 36 wires the NEWS WS topic). For
 * Step 25 it accepts a `news` prop directly so SectorNewsPage owns the
 * filtering + symbol search.
 */
import { useState } from "react";
import { Panel } from "../primitives";

export interface NewsItem {
  id: string;
  symbol: string | null;
  ts: string;
  headline: string;
  source: string;
  url?: string;
  sentiment?: number | null;
}

export interface NewsPanelProps {
  news: NewsItem[];
  onSymbolClick?: (symbol: string) => void;
  height?: number;
}

export function NewsPanel({ news, onSymbolClick, height = 520 }: NewsPanelProps) {
  const [q, setQ] = useState("");
  const filtered = q
    ? news.filter(
        (n) =>
          n.symbol?.toLowerCase().includes(q.toLowerCase()) ||
          n.headline.toLowerCase().includes(q.toLowerCase()),
      )
    : news;

  return (
    <Panel
      title="NEWS"
      meta={
        <input
          aria-label="filter news"
          placeholder="filter…"
          value={q}
          onChange={(e) => setQ(e.target.value)}
          style={{
            width: 140,
            padding: "2px 6px",
            background: "var(--bg-panel-elevated)",
            border: "1px solid var(--border-default)",
            borderRadius: "var(--r-sm)",
            color: "var(--text-primary)",
            fontSize: "var(--fs-xs)",
            fontFamily: "var(--font-mono)",
          }}
        />
      }
      flush
    >
      <div
        style={{
          height,
          overflow: "auto",
          fontSize: "var(--fs-xs)",
        }}
      >
        {filtered.length === 0 ? (
          <div
            style={{
              padding: "var(--sp-6)",
              color: "var(--text-tertiary)",
              letterSpacing: "0.08em",
              textTransform: "uppercase",
              textAlign: "center",
              animation: "blink 2s ease-in-out infinite",
            }}
          >
            Awaiting news data
            <style>{`
              @keyframes blink {
                0%, 100% { opacity: 0.55; }
                50% { opacity: 1.0; }
              }
            `}</style>
          </div>
        ) : (
          filtered.map((n) => (
            <a
              key={n.id}
              href={n.url ?? "#"}
              target="_blank"
              rel="noreferrer"
              style={{
                display: "block",
                padding: "var(--sp-2) var(--sp-3)",
                borderBottom: "1px solid var(--border-subtle)",
                color: "var(--text-secondary)",
                lineHeight: "var(--lh-relaxed)",
              }}
            >
              <span style={{ color: "var(--text-tertiary)", marginRight: 6 }}>
                {new Date(n.ts).toLocaleTimeString("en-US", { hour12: false })}
              </span>
              {n.symbol && (
                <span
                  onClick={(e) => {
                    if (onSymbolClick) {
                      e.preventDefault();
                      onSymbolClick(n.symbol!);
                    }
                  }}
                  style={{
                    color: "var(--cyan)",
                    marginRight: 6,
                    cursor: onSymbolClick ? "pointer" : "default",
                  }}
                >
                  {n.symbol}
                </span>
              )}
              <span style={{ color: "var(--text-primary)" }}>{n.headline}</span>
              <span
                style={{
                  display: "block",
                  fontSize: "var(--fs-xs)",
                  color: "var(--text-tertiary)",
                  marginTop: 2,
                }}
              >
                {n.source}
              </span>
            </a>
          ))
        )}
      </div>
    </Panel>
  );
}
