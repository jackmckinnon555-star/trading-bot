/**
 * SessionTrack (P.94) — the trading day as a track, not a list.
 *
 * The F1 track-map idiom: a static path for the session, one small mark
 * per event coloured by IDENTITY (which strategy), detail on hover rather
 * than on the mark, and shaded regions for the parts of the day that
 * behave differently (the opening auction, the closing hour).
 *
 * Identity colours (--id0..7) are deliberately disjoint from the
 * performance colours (pos/neg/warn/purple). Two colour systems that never
 * collide — a green mark means "this strategy", never "this made money".
 *
 * The classic decision feed is the twin, and it reuses DecisionFeed's own
 * prefix list so the two views can never show different events.
 */
import { useMemo } from "react";

import { useAuditRecent } from "../../lib/hooks/useAudit";
import { etSessionStamp } from "../../lib/format";
import { RELEVANT_PREFIXES } from "../../components/dashboard/DecisionFeed";
import { InstrumentCard } from "../shared";
import type { AuditEntry } from "../../types/audit";

const X0 = 30;
const H = 132;
const Y_TRACK = 76;
const OPEN_MIN = 9 * 60 + 30;
const CLOSE_MIN = 16 * 60;
const DAY_MIN = CLOSE_MIN - OPEN_MIN;

type Kind = "fill" | "close" | "skip" | "warn" | "report" | "info";

function kindOf(action: string): Kind {
  if (action.includes("SKIPPED") || action.includes("VETOED")) return "skip";
  if (
    action.includes("KILL") ||
    action.includes("BREAKER") ||
    action.includes("DEGRADED") ||
    action.includes("FAILED") ||
    action.includes("DRAWDOWN")
  ) {
    return "warn";
  }
  if (action.includes("CLOSED") || action.includes("CLOSE")) return "close";
  if (action.includes("SUBMITTED") || action.includes("FILL")) return "fill";
  if (action.startsWith("REPORT_")) return "report";
  return "info";
}

const GLYPH: Record<Kind, string> = {
  fill: "▲",
  close: "●",
  skip: "○",
  warn: "⚠",
  report: "▤",
  info: "✱",
};

function strategyIndex(payload: Record<string, unknown>): number {
  const sid = payload?.strategy_id;
  if (typeof sid !== "string" || !sid) return -1;
  let h = 0;
  for (let i = 0; i < sid.length; i++) h = (h * 31 + sid.charCodeAt(i)) >>> 0;
  return h % 8;
}

export function SessionTrack() {
  const { data } = useAuditRecent({ limit: 250, refetchIntervalMs: 5_000 });

  const rows = useMemo(() => {
    const items = data?.items ?? [];
    return items.filter((r) =>
      RELEVANT_PREFIXES.some((p: string) => r.action.startsWith(p)),
    );
  }, [data]);

  // The twin list is a feed of RECENT decisions (any day). The TRACK is
  // one session, so it only carries marks stamped on today's ET date -
  // otherwise an overnight or weekend view plots yesterday's decisions on
  // today's axis and calls them today. That filter lives in `Track`.

  // The now-cursor rides the same ET clock as the marks and the axis.
  const nowStamp = etSessionStamp(new Date().toISOString());
  const nowMin = nowStamp?.minutes ?? 0;
  const todayEt = nowStamp?.date ?? null;

  const twin = (
    <div className="ins-feed">
      {rows.length === 0 ? (
        <div className="ins-empty">No decisions recorded yet.</div>
      ) : (
        rows.slice(0, 120).map((r) => {
          const k = kindOf(r.action);
          const idx = strategyIndex(r.payload ?? {});
          const colour =
            k === "warn"
              ? "var(--amber)"
              : idx >= 0
                ? `var(--id${idx})`
                : "var(--text-secondary)";
          const sym = (r.payload as { symbol?: string })?.symbol;
          return (
            <div className="row" key={r.id}>
              <span className="t">{shortTime(r.ts)}</span>
              <span className="g" style={{ color: colour }}>
                {GLYPH[k]}
              </span>
              <span style={{ color: "var(--text-secondary)" }}>
                {r.action}
                {sym ? ` · ${sym}` : ""}
              </span>
            </div>
          );
        })
      )}
    </div>
  );

  return (
    <InstrumentCard
      sectionId="status"
      title="Session · 9:30–16:00 ET"
      twinLabel="LIST"
      twin={twin}
    >
      <Track rows={rows} nowMin={nowMin} todayEt={todayEt} />
    </InstrumentCard>
  );
}

function Track({
  rows,
  nowMin,
  todayEt,
}: {
  rows: AuditEntry[];
  nowMin: number;
  todayEt: string | null;
}) {
  const W = 1180;
  const X1 = W - 30;
  const x = (m: number) =>
    X0 + (Math.max(0, Math.min(DAY_MIN, m - OPEN_MIN)) / DAY_MIN) * (X1 - X0);

  const lanes = new Map<number, number>();
  const marks: JSX.Element[] = [];

  for (const r of rows) {
    const stamp = etSessionStamp(r.ts);
    if (!stamp) continue;
    // One session per track: drop anything not stamped today (ET).
    if (todayEt && stamp.date !== todayEt) continue;
    const m = stamp.minutes;
    if (m < OPEN_MIN - 30 || m > CLOSE_MIN + 30) continue;
    const px = x(m);
    const laneKey = Math.round(px / 14);
    const n = (lanes.get(laneKey) ?? 0) + 1;
    lanes.set(laneKey, n);
    const lift = ((n - 1) % 3) * 15;
    const k = kindOf(r.action);
    const up = k !== "skip";
    const y = up ? Y_TRACK - 14 - lift : Y_TRACK + 32 + lift * 0.6;
    const idx = strategyIndex(r.payload ?? {});
    const colour =
      k === "warn"
        ? "var(--amber)"
        : idx >= 0
          ? `var(--id${idx})`
          : "var(--text-secondary)";
    const sym = (r.payload as { symbol?: string })?.symbol;
    marks.push(
      <g key={r.id}>
        <line
          x1={px}
          y1={up ? y + 3 : y - 9}
          x2={px}
          y2={Y_TRACK}
          stroke={colour}
          strokeWidth={0.7}
          opacity={0.5}
        />
        <text
          x={px}
          y={y}
          textAnchor="middle"
          fontSize={k === "warn" ? 12 : 11}
          fill={colour}
          fontFamily="var(--font-sans)"
        >
          {GLYPH[k]}
          <title>{`${shortTime(r.ts)} · ${r.action}${sym ? ` · ${sym}` : ""}`}</title>
        </text>
      </g>,
    );
  }

  const xNow = x(nowMin);
  const inSession = nowMin >= OPEN_MIN && nowMin <= CLOSE_MIN;

  return (
    <svg className="ins-track-svg" viewBox={`0 0 ${W} ${H}`} aria-hidden="true">
      {/* session regions that behave differently */}
      <rect x={x(OPEN_MIN)} y={Y_TRACK - 26} width={x(OPEN_MIN + 30) - x(OPEN_MIN)} height={52} fill="var(--flash)" />
      <rect x={x(CLOSE_MIN - 60)} y={Y_TRACK - 26} width={x(CLOSE_MIN) - x(CLOSE_MIN - 60)} height={52} fill="var(--flash)" />

      <line x1={X0} y1={Y_TRACK} x2={X1} y2={Y_TRACK} stroke="var(--text-primary)" strokeWidth={2} />

      {Array.from({ length: 14 }, (_, i) => {
        const m = OPEN_MIN + i * 30;
        if (m > CLOSE_MIN) return null;
        const px = x(m);
        const major = m % 60 === 0 || m === CLOSE_MIN;
        return (
          <g key={m}>
            <line x1={px} y1={Y_TRACK} x2={px} y2={Y_TRACK + (major ? 10 : 5)} stroke="var(--text-secondary)" strokeWidth={major ? 1.3 : 0.8} />
            {major ? (
              <text x={px} y={Y_TRACK + 24} textAnchor="middle" fontFamily="var(--font-mono)" fontSize={10} fill="var(--text-tertiary)">
                {`${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`}
              </text>
            ) : null}
          </g>
        );
      })}

      <text x={X0} y={16} fontFamily="var(--font-mono)" fontSize={9} letterSpacing="1.5" fill="var(--text-tertiary)">
        OPEN
      </text>
      <text x={x(CLOSE_MIN - 60)} y={16} fontFamily="var(--font-mono)" fontSize={9} letterSpacing="1.5" fill="var(--text-tertiary)">
        POWER HOUR
      </text>

      {marks}

      {inSession ? (
        <g>
          <line x1={xNow} y1={Y_TRACK - 30} x2={xNow} y2={Y_TRACK + 12} stroke="var(--commit)" strokeWidth={2} />
          <path d={`M ${xNow - 5} ${Y_TRACK - 36} L ${xNow + 5} ${Y_TRACK - 36} L ${xNow} ${Y_TRACK - 29} Z`} fill="var(--commit)" />
        </g>
      ) : (
        <text x={X1} y={Y_TRACK - 34} textAnchor="end" fontFamily="var(--font-mono)" fontSize={10} fill="var(--text-tertiary)">
          market closed
        </text>
      )}
    </svg>
  );
}

function shortTime(iso: string | null): string {
  if (!iso) return "--:--";
  const d = new Date(/Z|[+-]\d{2}:?\d{2}$/.test(iso) ? iso : `${iso}Z`);
  if (Number.isNaN(d.getTime())) return "--:--";
  return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}
