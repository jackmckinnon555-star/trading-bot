/**
 * BotThinking (P.51) — the operator's live window into the bot's
 * thought process, pinned at the top of the dashboard.
 *
 * Two sections:
 *   1. Per-strategy lines — one always-visible "current thought" per
 *      strategy (its latest per-tick summary), with age. Even when a
 *      strategy chooses NOT to trade, this says why ("scanned 18 ·
 *      spread ×3 · best score 3.1 < 4.5 · no entry").
 *   2. Stream — newest-first full per-symbol gate detail ("AAPL spread
 *      12.3bps > 10 cap"), filterable per strategy, pause-on-hover.
 *
 * Data: GET /api/thoughts polled every 2s (in-memory ThoughtTrace on
 * the backend; the durable record stays the audit log / DecisionFeed).
 */
import React, { useEffect, useMemo, useState } from "react";
import { useThoughts } from "../../lib/hooks/useThoughts";
import { Pill } from "../primitives/Pill";
import type { Thought, ThoughtKind } from "../../types/thoughts";

const FILTER_KEY = "tra:bot-thinking-filter";
const ENGINE_KEY = "tra:bot-thinking-engine";
const STREAM_DISPLAY_LIMIT = 120;

function kindGlyph(kind: ThoughtKind): { glyph: string; color: string } {
  switch (kind) {
    case "emit":
      return { glyph: "✓", color: "var(--pos)" };
    case "candidate":
      return { glyph: "◌", color: "var(--cyan)" };
    case "gate":
      return { glyph: "■", color: "var(--amber)" };
    case "skip":
      return { glyph: "·", color: "var(--text-tertiary)" };
    case "summary":
      return { glyph: "Σ", color: "var(--text-secondary)" };
    default:
      return { glyph: "·", color: "var(--text-tertiary)" };
  }
}

function fmtAge(s: number | null): string {
  if (s === null || s === undefined) return "";
  if (s < 60) return `${Math.round(s)}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m`;
  return `${(s / 3600).toFixed(1)}h`;
}

function fmtTime(ts: string): string {
  try {
    const d = new Date(ts);
    const p = (n: number) => String(n).padStart(2, "0");
    return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
  } catch {
    return "";
  }
}

const ThoughtRow = React.memo(function ThoughtRow({ t }: { t: Thought }) {
  const { glyph, color } = kindGlyph(t.kind);
  return (
    <div
      style={{
        display: "grid",
        gridTemplateColumns: "62px 14px auto 1fr",
        columnGap: 6,
        alignItems: "baseline",
        padding: "1px 0",
      }}
    >
      <span style={{ opacity: 0.55 }}>{fmtTime(t.ts)}</span>
      <span aria-hidden style={{ color, textAlign: "center" }}>
        {glyph}
      </span>
      <span style={{ color: "var(--text-secondary)", whiteSpace: "nowrap" }}>
        {t.strategy_id}
        {t.engine === "baseline" ? (
          <span style={{ opacity: 0.5 }} title="baseline virtual book">
            {" "}
            (B)
          </span>
        ) : null}
      </span>
      <span
        style={{
          color: t.kind === "emit" ? "var(--pos)" : "var(--text-tertiary)",
          overflowWrap: "anywhere",
        }}
      >
        {t.text}
      </span>
    </div>
  );
});

export function BotThinking() {
  const { data } = useThoughts({ limit: 250 });
  const [filter, setFilter] = useState<string | null>(() => {
    try {
      return localStorage.getItem(FILTER_KEY) || null;
    } catch {
      return null;
    }
  });
  const [includeBaseline, setIncludeBaseline] = useState<boolean>(() => {
    try {
      return localStorage.getItem(ENGINE_KEY) === "all";
    } catch {
      return false;
    }
  });
  // Pause-on-hover: snapshot the stream into state on mouseEnter so
  // rows don't scroll out from under the cursor; null = live. (P.52 —
  // state-based, render stays pure.)
  const [pausedStream, setPausedStream] = useState<Thought[] | null>(null);

  useEffect(() => {
    try {
      if (filter) localStorage.setItem(FILTER_KEY, filter);
      else localStorage.removeItem(FILTER_KEY);
    } catch {
      /* private mode */
    }
  }, [filter]);
  useEffect(() => {
    try {
      localStorage.setItem(ENGINE_KEY, includeBaseline ? "all" : "primary");
    } catch {
      /* private mode */
    }
  }, [includeBaseline]);

  const strategies = data?.strategies ?? [];
  const stream = useMemo(() => {
    let rows = data?.stream ?? [];
    if (!includeBaseline) rows = rows.filter((t) => t.engine !== "baseline");
    if (filter) rows = rows.filter((t) => t.strategy_id === filter);
    return rows.slice(0, STREAM_DISPLAY_LIMIT);
  }, [data?.stream, filter, includeBaseline]);

  const shownStream = pausedStream ?? stream;

  const filterIds = useMemo(() => {
    const ids = new Set<string>(strategies.map((s) => s.strategy_id));
    for (const t of data?.stream ?? []) ids.add(t.strategy_id);
    return [...ids].sort();
  }, [strategies, data?.stream]);

  const anyThoughts =
    strategies.some((s) => s.thought !== null) || (data?.stream.length ?? 0) > 0;

  return (
    <div
      data-testid="bot-thinking"
      style={{
        display: "flex",
        flexDirection: "column",
        gap: 4,
        // P.106 — the SectionTOC offset moved to `.app-main` in
        // globals.css, so the WHOLE page clears the fixed sidebar rather
        // than this one strip. Keeping it here as well double-indented it.
        padding: "6px 12px 8px",
        background: "var(--bg-panel-elevated)",
        border: "1px solid var(--border-subtle)",
        borderRadius: "var(--r-sm)",
        fontFamily: "var(--font-mono)",
        fontSize: "var(--fs-xs)",
        color: "var(--text-tertiary)",
      }}
    >
      {/* ── header ── */}
      <div
        style={{
          display: "flex",
          alignItems: "center",
          flexWrap: "wrap",
          columnGap: "var(--sp-2)",
          rowGap: 2,
        }}
      >
        <span
          className="tra-live-dot"
          aria-hidden
          style={{
            width: 8,
            height: 8,
            borderRadius: "50%",
            background: "var(--cyan)",
            boxShadow: "0 0 6px var(--cyan)",
            flexShrink: 0,
          }}
        />
        <span
          style={{
            color: "var(--text-secondary)",
            fontWeight: 700,
            letterSpacing: "0.10em",
          }}
        >
          BOT THINKING
        </span>
        <span style={{ opacity: 0.4 }}>·</span>
        <span>live thought process — updates every 2s</span>
        <button
          type="button"
          onClick={() => {
            setIncludeBaseline((v) => !v);
            setPausedStream(null); // engine toggle exits hover-pause
          }}
          aria-pressed={includeBaseline}
          aria-label={
            includeBaseline
              ? "Showing primary and baseline engine thoughts"
              : "Showing primary engine thoughts only"
          }
          title="The baseline subsystem runs the same strategies on virtual $10k books — toggle to include its thinking too"
          style={{
            marginLeft: "auto",
            background: "transparent",
            border: "1px solid var(--border-subtle)",
            borderRadius: "var(--r-sm)",
            color: includeBaseline ? "var(--cyan)" : "var(--text-tertiary)",
            fontFamily: "var(--font-mono)",
            fontSize: "var(--fs-xs)",
            padding: "1px 8px",
            cursor: "pointer",
          }}
        >
          {includeBaseline ? "primary + baseline" : "primary only"}
        </button>
      </div>

      {/* ── per-strategy current-thought lines ── */}
      {strategies.length > 0 ? (
        <div
          data-testid="bot-thinking-strategies"
          style={{ display: "flex", flexDirection: "column", gap: 1 }}
        >
          {strategies.map((s) => {
            const stale = s.stale_s !== null && s.stale_s > 30;
            return (
              <div
                key={s.strategy_id}
                style={{
                  display: "grid",
                  gridTemplateColumns: "auto 1fr auto",
                  columnGap: 8,
                  alignItems: "baseline",
                  opacity: s.enabled ? 1 : 0.45,
                }}
              >
                <Pill
                  variant={
                    !s.enabled
                      ? "neutral"
                      : s.thought?.kind === "summary" &&
                          s.thought.text.includes("emitted")
                        ? "ok"
                        : "info"
                  }
                  title={
                    s.blocked_reason
                      ? "strategy not running"
                      : s.enabled
                        ? undefined
                        : "strategy disabled"
                  }
                >
                  {s.strategy_id}
                </Pill>
                {s.blocked_reason ? (
                  // P.55 — capability-blocked (e.g. LLM_EVENT without an
                  // Anthropic key) or promotion-disabled: say WHY instead
                  // of silently omitting the strategy.
                  <span
                    style={{ color: "var(--amber)", overflowWrap: "anywhere" }}
                  >
                    blocked — {s.blocked_reason}
                  </span>
                ) : (
                  <span
                    style={{
                      color: "var(--text-secondary)",
                      overflowWrap: "anywhere",
                    }}
                  >
                    {s.thought
                      ? s.thought.text
                      : s.enabled
                        ? "no thoughts yet — waiting for first evaluation"
                        : "disabled"}
                    {s.thought?.engine === "baseline" ? (
                      <span
                        style={{ opacity: 0.5 }}
                        title="baseline virtual book"
                      >
                        {" "}
                        (B)
                      </span>
                    ) : null}
                  </span>
                )}
                <span
                  style={{
                    color: stale ? "var(--amber)" : "var(--text-tertiary)",
                    opacity: 0.8,
                  }}
                >
                  {s.blocked_reason ? "" : fmtAge(s.stale_s)}
                </span>
              </div>
            );
          })}
        </div>
      ) : null}

      {/* ── filter chips ── */}
      {filterIds.length > 1 ? (
        <div
          style={{
            display: "flex",
            flexWrap: "wrap",
            gap: 4,
            alignItems: "center",
          }}
        >
          <button
            type="button"
            onClick={() => {
              setFilter(null);
              setPausedStream(null); // filter change exits hover-pause
            }}
            style={chipStyle(filter === null)}
          >
            ALL
          </button>
          {filterIds.map((id) => (
            <button
              key={id}
              type="button"
              onClick={() => {
                setFilter(filter === id ? null : id);
                setPausedStream(null); // filter change exits hover-pause
              }}
              style={chipStyle(filter === id)}
            >
              {id}
            </button>
          ))}
        </div>
      ) : null}

      {/* ── stream ── */}
      <div
        data-testid="bot-thinking-stream"
        role="log"
        aria-label="Live thought stream"
        onMouseEnter={() => setPausedStream(stream)}
        onMouseLeave={() => setPausedStream(null)}
        title={pausedStream !== null ? "paused while hovering" : undefined}
        style={{
          maxHeight: 180,
          overflowY: "auto",
          borderTop: "1px solid var(--border-subtle)",
          paddingTop: 4,
        }}
      >
        {shownStream.length > 0 ? (
          shownStream.map((t) => <ThoughtRow key={t.seq} t={t} />)
        ) : (
          <span style={{ opacity: 0.7 }}>
            {anyThoughts
              ? "no thoughts match the current filter"
              : "waiting for the engine's first evaluation cycle…"}
          </span>
        )}
      </div>
    </div>
  );
}

function chipStyle(active: boolean): React.CSSProperties {
  return {
    background: active ? "var(--bg-panel)" : "transparent",
    border: `1px solid ${active ? "var(--cyan)" : "var(--border-subtle)"}`,
    borderRadius: "var(--r-sm)",
    color: active ? "var(--cyan)" : "var(--text-tertiary)",
    fontFamily: "var(--font-mono)",
    fontSize: "var(--fs-xs)",
    padding: "0 6px",
    cursor: "pointer",
  };
}
