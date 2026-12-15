/**
 * BotLogStream — virtualized log stream with module + level + free-text
 * filters and an auto-scroll-to-bottom toggle.
 *
 * Per Step 34 acceptance: 60 FPS at 5000 rows. We use react-virtual with a
 * fixed estimateSize of 18px (best perf at large counts).
 *
 * AI Lab events get a magenta left border (per LinkedIn screenshot).
 * The 10-rejection counter triggers a sticky red banner above the stream.
 */
import { useEffect, useMemo, useRef, useState } from "react";
import { useVirtualizer } from "@tanstack/react-virtual";
import type { LogEvent } from "../../types/ws";
import { levelColor } from "../../lib/colors";

const LEVELS: LogEvent["level"][] = [
  "DEBUG", "INFO", "WARN", "ERROR", "NOTIFY", "CRITICAL",
];

const LEVEL_RANK: Record<LogEvent["level"], number> = {
  DEBUG: 0, INFO: 1, WARN: 2, ERROR: 3, NOTIFY: 2, CRITICAL: 4,
};

export interface BotLogStreamProps {
  logs: LogEvent[];
  modules?: string[];                  // available module options
  height?: number;
  defaultLevel?: LogEvent["level"];
  rejectionBanner?: { count: number; onDismiss?: () => void } | null;
}

export function BotLogStream({
  logs,
  modules,
  height = 540,
  defaultLevel = "INFO",
  rejectionBanner,
}: BotLogStreamProps) {
  const [moduleFilter, setModuleFilter] = useState<string[]>([]);
  const [level, setLevel] = useState<LogEvent["level"]>(defaultLevel);
  const [q, setQ] = useState("");
  const [autoScroll, setAutoScroll] = useState(true);
  const scrollRef = useRef<HTMLDivElement>(null);

  const moduleOptions = useMemo(() => {
    if (modules) return modules;
    return Array.from(new Set(logs.map((l) => l.module))).sort();
  }, [logs, modules]);

  const filtered = useMemo(() => {
    const minRank = LEVEL_RANK[level];
    const moduleSet = new Set(moduleFilter);
    const ql = q.trim().toLowerCase();
    return logs.filter((l) => {
      if (LEVEL_RANK[l.level] < minRank) return false;
      if (moduleFilter.length > 0 && !moduleSet.has(l.module)) return false;
      if (ql && !l.message.toLowerCase().includes(ql) && !l.module.toLowerCase().includes(ql)) {
        return false;
      }
      return true;
    });
  }, [logs, level, moduleFilter, q]);

  const virtualizer = useVirtualizer({
    count: filtered.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => 18,
    overscan: 20,
  });

  useEffect(() => {
    if (!autoScroll) return;
    const el = scrollRef.current;
    if (!el) return;
    el.scrollTop = el.scrollHeight;
  }, [filtered.length, autoScroll]);

  return (
    <div
      style={{
        display: "flex",
        flexDirection: "column",
        gap: "var(--sp-2)",
      }}
    >
      <div
        style={{
          display: "flex",
          alignItems: "center",
          gap: "var(--sp-2)",
          padding: "var(--sp-2)",
          background: "var(--bg-panel-elevated)",
          border: "1px solid var(--border-subtle)",
          borderRadius: "var(--r-sm)",
          fontSize: "var(--fs-xs)",
        }}
      >
        <select
          value={level}
          onChange={(e) => setLevel(e.target.value as LogEvent["level"])}
          aria-label="min level"
          style={controlStyle}
        >
          {LEVELS.map((l) => (
            <option key={l} value={l}>
              {l}+
            </option>
          ))}
        </select>
        <select
          multiple
          value={moduleFilter}
          onChange={(e) =>
            setModuleFilter(
              Array.from(e.target.selectedOptions).map((o) => o.value),
            )
          }
          aria-label="modules"
          style={{ ...controlStyle, height: 26, minWidth: 140 }}
        >
          {moduleOptions.map((m) => (
            <option key={m} value={m}>
              {m}
            </option>
          ))}
        </select>
        <input
          aria-label="search"
          placeholder="search logs…"
          value={q}
          onChange={(e) => setQ(e.target.value)}
          style={{ ...controlStyle, flex: 1 }}
        />
        <label
          style={{
            display: "inline-flex",
            gap: 4,
            color: "var(--text-secondary)",
            cursor: "pointer",
          }}
        >
          <input
            type="checkbox"
            checked={autoScroll}
            onChange={(e) => setAutoScroll(e.target.checked)}
          />{" "}
          auto-scroll
        </label>
      </div>

      {rejectionBanner && rejectionBanner.count >= 10 && (
        <div
          role="alert"
          style={{
            padding: "var(--sp-2) var(--sp-3)",
            background: "rgba(255, 77, 77, 0.18)",
            border: "1px solid var(--neg)",
            color: "var(--neg-strong)",
            fontSize: "var(--fs-xs)",
            letterSpacing: "0.06em",
            textTransform: "uppercase",
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
          }}
        >
          <span>
            10-REJECTION GUARDRAIL FIRED — optimizer frozen ({rejectionBanner.count} rejections)
          </span>
          <button
            type="button"
            aria-label="dismiss"
            onClick={() => rejectionBanner.onDismiss?.()}
            style={{ color: "var(--neg-strong)" }}
          >
            ×
          </button>
        </div>
      )}

      <div
        ref={scrollRef}
        style={{
          height,
          overflow: "auto",
          background: "var(--bg-panel)",
          border: "1px solid var(--border-subtle)",
          borderRadius: "var(--r-sm)",
          fontFamily: "var(--font-mono)",
          fontSize: "var(--fs-xs)",
        }}
      >
        <div style={{ height: virtualizer.getTotalSize(), position: "relative" }}>
          {virtualizer.getVirtualItems().map((vi) => {
            const l = filtered[vi.index];
            if (!l) return null;
            const isAi = l.module.startsWith("ai_lab");
            return (
              <div
                key={vi.key}
                data-index={vi.index}
                style={{
                  position: "absolute",
                  top: 0,
                  left: 0,
                  right: 0,
                  height: vi.size,
                  transform: `translateY(${vi.start}px)`,
                  padding: "0 var(--sp-2)",
                  borderLeft: `2px solid ${isAi ? "var(--magenta)" : levelColor(l.level)}`,
                  whiteSpace: "nowrap",
                  overflow: "hidden",
                  textOverflow: "ellipsis",
                  color: "var(--text-secondary)",
                  lineHeight: "18px",
                }}
              >
                <span style={{ color: "var(--text-tertiary)" }}>
                  {l.ts.slice(11, 19)}
                </span>{" "}
                <span style={{ color: levelColor(l.level), fontWeight: 700 }}>
                  {l.level}
                </span>{" "}
                <span style={{ color: isAi ? "var(--magenta)" : "var(--cyan)" }}>
                  {l.module}
                </span>{" "}
                {l.message}
              </div>
            );
          })}
        </div>
      </div>

      <div
        style={{
          fontSize: "var(--fs-xs)",
          color: "var(--text-tertiary)",
          letterSpacing: "0.06em",
          textTransform: "uppercase",
        }}
      >
        showing {filtered.length} of {logs.length} entries
      </div>
    </div>
  );
}

const controlStyle: React.CSSProperties = {
  padding: "2px 6px",
  background: "var(--bg-panel)",
  border: "1px solid var(--border-default)",
  borderRadius: "var(--r-sm)",
  color: "var(--text-primary)",
  fontFamily: "var(--font-mono)",
  fontSize: "var(--fs-xs)",
};
