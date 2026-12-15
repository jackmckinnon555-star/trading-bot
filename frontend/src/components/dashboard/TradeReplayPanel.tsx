/**
 * TradeReplayPanel (P.41.E E5) — forensic scrubber over a closed trade's
 * surrounding audit events.
 *
 * Replaces the static "Audit trail · why this fired" block in
 * `TradeChartModal`. Operator can:
 *   1. Drag a scrubber to step through every audit event in the trade's
 *      ±60s entry window.
 *   2. Press Play to auto-advance at 1×/4×/16× wall-clock speed.
 *   3. See a "decision at this moment" headline above the list, and the
 *      currently-scrubbed row highlighted + scrolled into view.
 *
 * Reuses the existing `useWhy(tradeId, enabled)` hook + `WhyResponse`
 * shape — no new backend surface needed.
 */
import { forwardRef, useEffect, useRef, useState } from "react";
import type { WhyAuditRow } from "../../types/api";
import { useWhy } from "../../lib/hooks/useAttribution";

const SPEEDS = [1, 4, 16] as const;
type Speed = typeof SPEEDS[number];

export function TradeReplayPanel({ tradeId }: { tradeId: number }) {
  const [open, setOpen] = useState(false);
  const { data, isLoading, error } = useWhy(tradeId, open);

  return (
    <div
      style={{
        border: "1px solid var(--border-subtle)",
        borderRadius: "var(--r-sm)",
      }}
    >
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        style={{
          width: "100%",
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          background: "transparent",
          border: "none",
          padding: "8px 12px",
          color: "var(--text-primary)",
          fontFamily: "var(--font-mono)",
          fontSize: "10px",
          letterSpacing: "0.10em",
          textTransform: "uppercase",
          fontWeight: 700,
          cursor: "pointer",
          textAlign: "left",
        }}
      >
        <span>Replay · scrub through decisions</span>
        <span style={{ color: "var(--text-tertiary)" }}>{open ? "−" : "+"}</span>
      </button>
      {open ? (
        <div style={{ padding: "0 12px 10px 12px" }}>
          {isLoading ? (
            <div
              style={{
                color: "var(--text-tertiary)",
                fontSize: "var(--fs-xs)",
              }}
            >
              Loading replay…
            </div>
          ) : error ? (
            <div style={{ color: "var(--neg)", fontSize: "var(--fs-xs)" }}>
              Failed to load: {(error as Error).message}
            </div>
          ) : !data || data.status !== "ok" ? (
            <div
              style={{
                color: "var(--text-tertiary)",
                fontSize: "var(--fs-xs)",
              }}
            >
              No audit context available for this trade.
            </div>
          ) : (
            <ReplayBody audit={data.audit_window ?? []} />
          )}
        </div>
      ) : null}
    </div>
  );
}

function ReplayBody({ audit }: { audit: WhyAuditRow[] }) {
  const n = audit.length;
  const [idx, setIdx] = useState(Math.max(0, n - 1));
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState<Speed>(4);
  const listRef = useRef<HTMLOListElement | null>(null);
  const rowRefs = useRef<Array<HTMLLIElement | null>>([]);

  // Reset index when audit data changes
  useEffect(() => {
    setIdx(Math.max(0, n - 1));
    setPlaying(false);
  }, [n]);

  // Scroll the active row into view on idx change
  useEffect(() => {
    const row = rowRefs.current[idx];
    if (row && row.scrollIntoView) {
      row.scrollIntoView({ block: "nearest", behavior: "smooth" });
    }
  }, [idx]);

  // Auto-advance during playback
  useEffect(() => {
    if (!playing) return;
    const tickMs = 1000 / speed;
    const id = window.setInterval(() => {
      setIdx((cur) => {
        if (cur >= n - 1) {
          setPlaying(false);
          return cur;
        }
        return cur + 1;
      });
    }, tickMs);
    return () => window.clearInterval(id);
  }, [playing, speed, n]);

  if (n === 0) {
    return (
      <div
        style={{
          color: "var(--text-tertiary)",
          fontSize: "var(--fs-xs)",
        }}
      >
        No audit rows in the ±60s window around this entry.
      </div>
    );
  }

  const cur = audit[Math.min(idx, n - 1)];

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
      <CurrentDecisionBar row={cur} idx={idx} total={n} />
      <ScrubberControls
        idx={idx}
        total={n}
        playing={playing}
        speed={speed}
        onScrub={(i) => {
          setIdx(i);
          if (playing) setPlaying(false);
        }}
        onTogglePlay={() => {
          if (idx >= n - 1) {
            setIdx(0);
          }
          setPlaying((p) => !p);
        }}
        onSpeed={setSpeed}
      />
      <ol
        ref={listRef}
        style={{
          margin: 0,
          padding: "4px 6px",
          listStyle: "none",
          display: "flex",
          flexDirection: "column",
          gap: 2,
          maxHeight: 180,
          overflowY: "auto",
          background: "var(--bg-app)",
          borderRadius: "var(--r-sm)",
        }}
      >
        {audit.map((a, i) => (
          <ReplayRow
            key={a.id}
            ref={(el) => {
              rowRefs.current[i] = el;
            }}
            a={a}
            active={i === idx}
            past={i < idx}
            onClick={() => {
              setIdx(i);
              if (playing) setPlaying(false);
            }}
          />
        ))}
      </ol>
    </div>
  );
}

function CurrentDecisionBar({
  row,
  idx,
  total,
}: {
  row: WhyAuditRow | undefined;
  idx: number;
  total: number;
}) {
  const ts = row?.ts ? row.ts.slice(11, 19) : "—";
  const action = row?.action ?? "—";
  return (
    <div
      style={{
        display: "grid",
        gridTemplateColumns: "auto 1fr auto",
        gap: 8,
        padding: "6px 8px",
        background: "var(--bg-panel-elevated)",
        border: "1px solid var(--border-subtle)",
        borderRadius: "var(--r-sm)",
        fontFamily: "var(--font-mono)",
        fontSize: "var(--fs-xs)",
        alignItems: "baseline",
      }}
    >
      <span style={{ color: "var(--text-tertiary)" }}>{ts}</span>
      <span style={{ color: colorForAction(action), fontWeight: 700 }}>
        {action}
      </span>
      <span style={{ color: "var(--text-tertiary)" }}>
        {idx + 1}/{total}
      </span>
    </div>
  );
}

function ScrubberControls({
  idx,
  total,
  playing,
  speed,
  onScrub,
  onTogglePlay,
  onSpeed,
}: {
  idx: number;
  total: number;
  playing: boolean;
  speed: Speed;
  onScrub: (i: number) => void;
  onTogglePlay: () => void;
  onSpeed: (s: Speed) => void;
}) {
  const max = Math.max(0, total - 1);
  return (
    <div
      style={{
        display: "grid",
        gridTemplateColumns: "auto 1fr auto auto",
        gap: 8,
        alignItems: "center",
      }}
    >
      <button
        type="button"
        onClick={onTogglePlay}
        aria-label={playing ? "Pause replay" : "Play replay"}
        title={playing ? "Pause" : "Play"}
        disabled={total === 0}
        style={{
          ...btnStyle,
          width: 32,
          padding: "4px 0",
          textAlign: "center",
        }}
      >
        {playing ? "⏸" : "▶"}
      </button>
      <input
        type="range"
        min={0}
        max={max}
        value={Math.min(idx, max)}
        onChange={(e) => onScrub(Number(e.target.value))}
        style={{ width: "100%" }}
        aria-label="Scrub through audit events"
      />
      <div
        role="group"
        aria-label="Playback speed"
        style={{ display: "inline-flex", gap: 2 }}
      >
        {SPEEDS.map((s) => (
          <button
            key={s}
            type="button"
            onClick={() => onSpeed(s)}
            aria-pressed={speed === s}
            style={{
              ...btnStyle,
              padding: "4px 8px",
              background:
                speed === s ? "var(--cyan)" : "transparent",
              color: speed === s ? "var(--bg-app)" : "var(--text-secondary)",
              borderColor: speed === s ? "var(--cyan)" : "var(--border-default)",
              fontWeight: 700,
            }}
          >
            {s}×
          </button>
        ))}
      </div>
      <span
        style={{
          fontFamily: "var(--font-mono)",
          fontSize: "10px",
          color: "var(--text-tertiary)",
          minWidth: 40,
          textAlign: "right",
        }}
      >
        {idx + 1}/{total}
      </span>
    </div>
  );
}

interface ReplayRowProps {
  a: WhyAuditRow;
  active: boolean;
  past: boolean;
  onClick: () => void;
}

const ReplayRow = forwardRef<HTMLLIElement, ReplayRowProps>(
  function ReplayRow({ a, active, past, onClick }, ref) {
    const ts = a.ts ? a.ts.slice(11, 19) : "—";
    const headlineColor = colorForAction(a.action);
    const detail = summarizePayload(a.action, a.payload);
    return (
      <li
        ref={ref}
        onClick={onClick}
        style={{
          display: "grid",
          gridTemplateColumns: "70px 1fr",
          gap: 6,
          fontFamily: "var(--font-mono)",
          fontSize: "10px",
          padding: "3px 6px",
          alignItems: "baseline",
          background: active ? "rgba(74, 214, 255, 0.14)" : "transparent",
          opacity: past || active ? 1 : 0.55,
          borderLeft: active
            ? "2px solid var(--cyan)"
            : "2px solid transparent",
          cursor: "pointer",
          borderRadius: 2,
        }}
      >
        <span style={{ color: "var(--text-tertiary)" }}>{ts}</span>
        <span>
          <span
            style={{
              color: headlineColor,
              fontWeight: active ? 700 : 600,
            }}
          >
            {a.action}
          </span>
          {detail ? (
            <span
              style={{ color: "var(--text-tertiary)", marginLeft: 6 }}
            >
              {detail}
            </span>
          ) : null}
        </span>
      </li>
    );
  },
);

function colorForAction(action: string): string {
  if (action === "STRATEGY_TRADE_SUBMITTED") return "var(--pos)";
  if (action === "STRATEGY_PROPOSAL_SKIPPED") return "var(--text-secondary)";
  if (action.startsWith("BREAKER") || action.startsWith("KILL")) return "var(--neg)";
  if (action.startsWith("HITL_")) return "var(--cyan)";
  if (action.startsWith("LLM_")) return "var(--cyan)";
  if (action.startsWith("REGIME_")) return "var(--amber)";
  return "var(--text-secondary)";
}

function summarizePayload(
  action: string,
  payload: Record<string, unknown>,
): string {
  if (!payload) return "";
  const parts: string[] = [];
  const sym = payload.symbol;
  const side = payload.side;
  const reason = payload.reason;
  const conf = payload.confidence;
  const strat = payload.strategy_id;
  if (typeof sym === "string") parts.push(sym);
  if (typeof side === "string") parts.push(side);
  if (typeof strat === "string") parts.push(`via ${strat}`);
  if (typeof conf === "number") parts.push(`conf ${(conf * 100).toFixed(0)}%`);
  if (typeof reason === "string") parts.push(reason);
  if (action === "REGIME_CHANGED") {
    const from = payload.from;
    const to = payload.to;
    if (typeof from === "string" && typeof to === "string") {
      parts.push(`${from} → ${to}`);
    }
  }
  return parts.join(" · ");
}

const btnStyle: React.CSSProperties = {
  background: "transparent",
  border: "1px solid var(--border-default)",
  color: "var(--text-secondary)",
  padding: "4px 8px",
  fontFamily: "var(--font-mono)",
  fontSize: "10px",
  borderRadius: "var(--r-sm)",
  cursor: "pointer",
};
