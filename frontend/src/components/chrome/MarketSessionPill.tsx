/**
 * MarketSessionPill — header pill showing current US market session.
 *
 * P.37 §B5 — operator-glance answer to "is the market actually open
 * right now?" Sessions (US Eastern):
 *
 *   PRE-MARKET   04:00 – 09:30
 *   RTH          09:30 – 16:00
 *   AFTER-HOURS  16:00 – 20:00
 *   CLOSED       20:00 – 04:00, weekends, US market holidays
 *
 * Reads the system clock + a hardcoded 2026 NYSE-holiday list. Uses
 * `Intl.DateTimeFormat` with `timeZone: "America/New_York"` so DST
 * transitions are correct without manual offset math.
 */
import { useEffect, useState } from "react";

export type MarketSession = "PRE-MARKET" | "RTH" | "AFTER-HOURS" | "CLOSED";

// 2026 NYSE holidays (full closure days). Source:
// https://www.nyse.com/markets/hours-calendars  Format: YYYY-MM-DD ET.
const NYSE_HOLIDAYS_2026 = new Set<string>([
  "2026-01-01", // New Year's Day (Thu)
  "2026-01-19", // MLK Day (Mon)
  "2026-02-16", // Presidents' Day (Mon)
  "2026-04-03", // Good Friday
  "2026-05-25", // Memorial Day (Mon)
  "2026-06-19", // Juneteenth (Fri)
  "2026-07-03", // Independence Day observed (Fri; July 4 is Sat)
  "2026-09-07", // Labor Day (Mon)
  "2026-11-26", // Thanksgiving (Thu)
  "2026-12-25", // Christmas Day (Fri)
]);

export interface MarketSessionResult {
  session: MarketSession;
  /** ET Date that produced this classification (for testing). */
  etNow: Date;
}

/**
 * Pure function: given a UTC timestamp, return the current market
 * session. Exported for unit testing.
 */
export function classifySession(now: Date): MarketSessionResult {
  // Convert `now` into an "ET clock" by reading its New_York time
  // components. This handles DST automatically — no offset math.
  const fmt = new Intl.DateTimeFormat("en-US", {
    timeZone: "America/New_York",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
    weekday: "short",
  });
  const parts = Object.fromEntries(
    fmt.formatToParts(now).map((p) => [p.type, p.value]),
  );
  const yyyy = parts.year;
  const mm = parts.month;
  const dd = parts.day;
  const dateStr = `${yyyy}-${mm}-${dd}`;
  const hh = Number(parts.hour);
  const mn = Number(parts.minute);
  const minutes = hh * 60 + mn;
  // Construct an ET date for diagnostics / tests.
  const etNow = new Date(`${dateStr}T${parts.hour}:${parts.minute}:00`);

  const weekday = (parts.weekday || "").toLowerCase();
  const isWeekend = weekday === "sat" || weekday === "sun";
  const isHoliday = NYSE_HOLIDAYS_2026.has(dateStr);

  if (isWeekend || isHoliday) {
    return { session: "CLOSED", etNow };
  }

  if (minutes < 4 * 60) {
    return { session: "CLOSED", etNow };
  }
  if (minutes < 9 * 60 + 30) {
    return { session: "PRE-MARKET", etNow };
  }
  if (minutes < 16 * 60) {
    return { session: "RTH", etNow };
  }
  if (minutes < 20 * 60) {
    return { session: "AFTER-HOURS", etNow };
  }
  return { session: "CLOSED", etNow };
}

const TONE: Record<
  MarketSession,
  { color: string; bg: string; abbrev: string }
> = {
  "PRE-MARKET": { color: "var(--amber)", bg: "rgba(231,167,33,0.10)", abbrev: "PRE" },
  RTH: { color: "var(--pos)", bg: "rgba(46,204,113,0.10)", abbrev: "RTH" },
  "AFTER-HOURS": { color: "var(--amber)", bg: "rgba(231,167,33,0.10)", abbrev: "AH" },
  CLOSED: { color: "var(--text-tertiary)", bg: "transparent", abbrev: "—" },
};

export function MarketSessionPill() {
  const [now, setNow] = useState<Date>(() => new Date());

  useEffect(() => {
    const id = setInterval(() => setNow(new Date()), 60_000);
    return () => clearInterval(id);
  }, []);

  const { session } = classifySession(now);
  const tone = TONE[session];

  return (
    <span
      title={`US market session: ${session}`}
      aria-label={`US market session ${session}`}
      style={{
        display: "inline-flex",
        alignItems: "center",
        gap: 4,
        padding: "2px 8px",
        background: tone.bg,
        border: `1px solid ${tone.color}`,
        color: tone.color,
        fontSize: "var(--fs-xs)",
        fontFamily: "var(--font-mono)",
        fontWeight: 600,
        letterSpacing: "0.06em",
        borderRadius: "var(--r-sm)",
      }}
    >
      <span style={{ fontSize: 9 }}>●</span>
      {session}
    </span>
  );
}
