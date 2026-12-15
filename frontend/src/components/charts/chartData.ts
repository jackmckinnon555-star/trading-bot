/**
 * Lightweight-Charts data guards (P.45.H).
 *
 * Lightweight-Charts requires every series' `time`s to be STRICTLY
 * ascending and unique, and `setMarkers` requires markers ascending by
 * time. A duplicate (e.g. two trades exiting in the same wall-clock
 * second — common with fast DEMO fills) or an out-of-order point
 * throws `Assertion failed: data must be asc ordered by time`, which
 * the dashboard's ErrorBoundary then escalates into a full-page
 * "RENDER ERROR" — the entire dashboard goes blank.
 *
 * These helpers make any caller's data safe regardless of how the
 * upstream rows were ordered.
 */

/**
 * Sort rows by `time` and collapse runs of equal `time` to a single
 * row (last value wins — correct for a cumulative equity curve, and
 * harmless for OHLC candles where the last bar in a second is the
 * freshest snapshot).
 */
export function dedupeByTime<T extends { time: number }>(rows: T[]): T[] {
  const sorted = [...rows].sort((a, b) => a.time - b.time);
  const out: T[] = [];
  for (const r of sorted) {
    const last = out.length > 0 ? out[out.length - 1] : undefined;
    if (last && last.time === r.time) {
      out[out.length - 1] = r;
    } else {
      out.push(r);
    }
  }
  return out;
}

/**
 * Sort markers ascending by `time`. `setMarkers` tolerates two markers
 * at the same time (e.g. a BUY and a SELL on one bar) but rejects an
 * out-of-order sequence — so sort only, do not dedupe.
 */
export function sortByTime<T extends { time: number }>(rows: T[]): T[] {
  return [...rows].sort((a, b) => a.time - b.time);
}
