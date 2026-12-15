/**
 * analytics_aggregations — pure Trade[] → chart-row reducers for the
 * Analytics page.
 *
 * P.78.A5 — HONESTY: these functions replace the synthetic fixtures the
 * Analytics page originally shipped with. Every function is a pure,
 * deterministic function of its input — no Date.now(), no randomness.
 * When a trade lacks the field an aggregation needs (null `pnl`, null
 * `exit_time`, no tags), the row is SKIPPED for that aggregation rather
 * than filled in with an invented value.
 */
import type { Trade } from "../types/api";

/**
 * P.78.A5 — trade timestamps arrive as NAIVE ISO strings (the backend
 * stores naive-UTC datetimes; see backend/app/api/trades.py which uses
 * `datetime.now(UTC).replace(tzinfo=None)` and TradeModel's zone-less
 * DateTime column). `new Date(iso)` would mis-read a zone-less string as
 * browser-local time, so treat it as UTC by appending "Z" — the same
 * precedent PendingReviewPanel uses for audit timestamps.
 */
export function parseTradeTime(iso: string): number {
  const hasZone = /(?:[zZ]|[+-]\d{2}:?\d{2})$/.test(iso);
  return Date.parse(hasZone ? iso : iso + "Z");
}

/** Finite realized P&L or null. Open/corrupt rows have pnl=null — skip. */
function realizedPnl(t: Trade): number | null {
  return typeof t.pnl === "number" && Number.isFinite(t.pnl) ? t.pnl : null;
}

/**
 * The realized P&L values that feed the P&L-distribution chart
 * (PnlDistribution bins internally). Null-pnl rows are skipped.
 */
export function closedTradePnls(trades: Trade[]): number[] {
  const out: number[] = [];
  for (const t of trades) {
    const p = realizedPnl(t);
    if (p !== null) out.push(p);
  }
  return out;
}

export interface PnlHistogramBucket {
  /** Lower edge of the bucket (dollars). */
  bin: number;
  /** Axis label — lower edge, whole dollars. */
  label: string;
  wins: number;
  losses: number;
}

/**
 * Histogram of realized P&L. Mirrors PnlDistribution's internal binning
 * (equal-width buckets between min and max, wins = pnl >= 0) so the math
 * feeding the chart is unit-testable here; the one intentional difference
 * is that the FINAL bucket is closed ([lo, hi]) so the max value is not
 * silently dropped. Null-pnl rows are skipped.
 */
export function pnlHistogram(trades: Trade[], binCount = 24): PnlHistogramBucket[] {
  const pnls = closedTradePnls(trades);
  if (!pnls.length) return [];
  const min = Math.min(...pnls);
  const max = Math.max(...pnls);
  const span = max - min || 1;
  const step = span / binCount;
  const out: PnlHistogramBucket[] = [];
  for (let i = 0; i < binCount; i++) {
    const lo = min + i * step;
    const hi = lo + step;
    const last = i === binCount - 1;
    let wins = 0;
    let losses = 0;
    for (const p of pnls) {
      if (p >= lo && (p < hi || (last && p <= hi))) {
        if (p >= 0) wins += 1;
        else losses += 1;
      }
    }
    out.push({ bin: lo, label: lo.toFixed(0), wins, losses });
  }
  return out;
}

export interface TagPerfRow {
  tag: string;
  pnl: number;
  trades: number;
  win_rate: number;
}

/**
 * Per-signal-tag performance (total pnl, trade count, win rate).
 *
 * P.78.A5 — a trade contributes its FULL pnl to each tag it carries
 * (tags are not mutually exclusive), so per-tag totals intentionally do
 * NOT sum to portfolio P&L. Rows with null pnl or no tags are skipped.
 * Sorted by net pnl descending (tag name breaks ties, deterministically).
 */
export function perfByTag(trades: Trade[]): TagPerfRow[] {
  const acc = new Map<string, { pnl: number; trades: number; wins: number }>();
  for (const t of trades) {
    const p = realizedPnl(t);
    if (p === null || !t.signal_tags?.length) continue;
    for (const tag of t.signal_tags) {
      const row = acc.get(tag) ?? { pnl: 0, trades: 0, wins: 0 };
      row.pnl += p;
      row.trades += 1;
      if (p > 0) row.wins += 1;
      acc.set(tag, row);
    }
  }
  return [...acc.entries()]
    .map(([tag, r]) => ({
      tag,
      pnl: r.pnl,
      trades: r.trades,
      win_rate: r.wins / r.trades,
    }))
    .sort((a, b) => b.pnl - a.pnl || a.tag.localeCompare(b.tag));
}

export interface DurationPnlPoint {
  duration_min: number;
  pnl: number;
  reason: string;
}

/**
 * Hold-time vs realized P&L scatter points. Rows missing pnl or
 * exit_time are skipped. `reason` falls back to "UNKNOWN" (the scatter
 * colors unrecognized reasons with its neutral default).
 */
export function durationVsPnl(trades: Trade[]): DurationPnlPoint[] {
  const out: DurationPnlPoint[] = [];
  for (const t of trades) {
    const p = realizedPnl(t);
    if (p === null || !t.exit_time) continue;
    const entry = parseTradeTime(t.entry_time);
    const exit = parseTradeTime(t.exit_time);
    if (!Number.isFinite(entry) || !Number.isFinite(exit)) continue;
    out.push({
      duration_min: Math.round(((exit - entry) / 60_000) * 10) / 10,
      pnl: p,
      reason: t.reason ?? "UNKNOWN",
    });
  }
  return out;
}

export interface RegimePnlRow {
  /** RAW backend regime key ("CHOPPY", "UNKNOWN", …) — display mapping
   *  (e.g. fmtRegime) is the caller's job. */
  regime: string;
  pnl: number;
  trades: number;
  win_rate: number;
}

/**
 * Total realized P&L + trade count + win rate per market regime.
 * Null/blank regime buckets under the raw "UNKNOWN" key (same key the
 * regime detector emits when it cannot classify). Null-pnl rows skipped.
 * Sorted by net pnl descending, deterministic tie-break on key.
 */
export function pnlByRegime(trades: Trade[]): RegimePnlRow[] {
  const acc = new Map<string, { pnl: number; trades: number; wins: number }>();
  for (const t of trades) {
    const p = realizedPnl(t);
    if (p === null) continue;
    const key = t.regime?.trim() || "UNKNOWN";
    const row = acc.get(key) ?? { pnl: 0, trades: 0, wins: 0 };
    row.pnl += p;
    row.trades += 1;
    if (p > 0) row.wins += 1;
    acc.set(key, row);
  }
  return [...acc.entries()]
    .map(([regime, r]) => ({
      regime,
      pnl: r.pnl,
      trades: r.trades,
      win_rate: r.wins / r.trades,
    }))
    .sort((a, b) => b.pnl - a.pnl || a.regime.localeCompare(b.regime));
}

export interface HourPnlRow {
  /** Entry-hour bucket label, e.g. "09:00" — Eastern Time. */
  hour: string;
  pnl: number;
  trades: number;
}

// P.78.A5 — timezone decision: entry_time is stored as naive UTC (see
// parseTradeTime), and the operator thinks in exchange time, so bucket
// by the ENTRY HOUR IN America/New_York (DST-correct via Intl — the
// same approach MarketSessionPill uses). Only hours that actually have
// trades appear; no zero-filled placeholder bars.
const ET_HOUR_FMT = new Intl.DateTimeFormat("en-US", {
  timeZone: "America/New_York",
  hour: "2-digit",
  hourCycle: "h23",
});

/**
 * Total realized P&L + trade count per ET entry hour. Null-pnl rows and
 * unparseable timestamps are skipped. Sorted ascending by hour.
 */
export function pnlByHour(trades: Trade[]): HourPnlRow[] {
  const acc = new Map<string, { pnl: number; trades: number }>();
  for (const t of trades) {
    const p = realizedPnl(t);
    if (p === null) continue;
    const entry = parseTradeTime(t.entry_time);
    if (!Number.isFinite(entry)) continue;
    const hour = `${ET_HOUR_FMT.format(entry)}:00`;
    const row = acc.get(hour) ?? { pnl: 0, trades: 0 };
    row.pnl += p;
    row.trades += 1;
    acc.set(hour, row);
  }
  return [...acc.entries()]
    .map(([hour, r]) => ({ hour, pnl: r.pnl, trades: r.trades }))
    .sort((a, b) => a.hour.localeCompare(b.hour));
}
