/**
 * Display formatters used by every primitive that renders numbers.
 *
 * Rules from the plan §8:
 *   - All percent / dollar / bps formatters return ASCII `+` / `-` (never the
 *     unicode minus) so screen readers + grep-based log searches behave.
 *   - Zero is rendered without a sign and styled neutral.
 *   - Non-finite values (NaN, ±Infinity, undefined, null) render as `—` so
 *     missing data is obvious in tables.
 */

const EM_DASH = "—";

function isFiniteNumber(v: unknown): v is number {
  return typeof v === "number" && Number.isFinite(v);
}

/**
 * P.86/P.87 — timestamps. Backend datetimes are UTC; before p47.9 they
 * were serialized WITHOUT an offset suffix, and every surface either
 * showed the raw UTC digits or fed them to `new Date()` (which parses
 * a bare ISO date-time as LOCAL time). Net effect: a 3:55pm ET close
 * rendered as "19:55" — the source of "trades outside trading hours"
 * reports. P.87 (operator choice): trade listings render in the PC's
 * LOCAL timezone (Intl default), with a per-row explanation whenever a
 * stamp genuinely falls outside market hours.
 */
const LOCAL_TIME = new Intl.DateTimeFormat("en-US", {
  hourCycle: "h23",
  hour: "2-digit", minute: "2-digit", second: "2-digit",
});
const LOCAL_TIME_LABELED = new Intl.DateTimeFormat("en-US", {
  hourCycle: "h23",
  hour: "2-digit", minute: "2-digit", second: "2-digit",
  timeZoneName: "short",
});
const LOCAL_DATETIME = new Intl.DateTimeFormat("en-US", {
  hourCycle: "h23",
  month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
  timeZoneName: "short",
});
// Market-hours probe stays ET regardless of the display timezone —
// "is this inside 9:30–16:00 ET?" is a property of the market.
const ET_PROBE = new Intl.DateTimeFormat("en-US", {
  timeZone: "America/New_York", hourCycle: "h23",
  weekday: "short", hour: "2-digit", minute: "2-digit",
});

function parseUtcIso(iso: string): Date | null {
  // Legacy payloads may still be bare naive-UTC ISO (no Z / offset);
  // stamp the true UTC suffix so `new Date()` can't misread it as
  // local time.
  const hasOffset = /(Z|[+-]\d{2}:?\d{2})$/.test(iso);
  const d = new Date(hasOffset ? iso : `${iso}Z`);
  return Number.isNaN(d.getTime()) ? null : d;
}

/** "HH:MM:SS" in the PC's local timezone; suffix=true appends the
 *  local zone abbreviation (e.g. "MDT"). */
export function fmtTimeLocal(
  iso: string | null | undefined, opts: { suffix?: boolean } = {},
): string {
  if (!iso) return EM_DASH;
  const d = parseUtcIso(iso);
  if (!d) return EM_DASH;
  return opts.suffix === false
    ? LOCAL_TIME.format(d)
    : LOCAL_TIME_LABELED.format(d);
}

/** "MM/DD, HH:MM TZ" in the PC's local timezone. */
export function fmtDateTimeLocal(iso: string | null | undefined): string {
  if (!iso) return EM_DASH;
  const d = parseUtcIso(iso);
  if (!d) return EM_DASH;
  return LOCAL_DATETIME.format(d);
}

const LOCAL_SESSION_DATE = new Intl.DateTimeFormat("en-US", {
  weekday: "short", month: "short", day: "numeric",
});

/** P.98 H — a trading session's date in the PC's local timezone
 *  ("Thu, Sep 10"), rendered from the session's 09:30 ET open instant.
 *  Which DAY a trade belongs to is the market's (ET); how the date reads
 *  follows the PC's clock (P.87). */
export function fmtSessionDateLocal(
  sessionOpenIso: string | null | undefined,
): string {
  if (!sessionOpenIso) return EM_DASH;
  const d = parseUtcIso(sessionOpenIso);
  if (!d) return EM_DASH;
  return LOCAL_SESSION_DATE.format(d);
}

/** True when the timestamp falls outside regular market hours
 *  (weekday 9:30–16:00 ET) — an ET-anchored market property. */
export function isOutsideMarketHours(
  iso: string | null | undefined,
): boolean {
  if (!iso) return false;
  const d = parseUtcIso(iso);
  if (!d) return false;
  const parts: Record<string, string> = {};
  for (const p of ET_PROBE.formatToParts(d)) parts[p.type] = p.value;
  if (parts.weekday === "Sat" || parts.weekday === "Sun") return true;
  const mins = Number(parts.hour) * 60 + Number(parts.minute);
  return mins < 9 * 60 + 30 || mins > 16 * 60;
}

/** P.94 — minutes since ET midnight + the ET calendar date (YYYY-MM-DD)
 *  for an instant, or null when unparsable.
 *
 *  Timestamps are PRINTED in the operator's local timezone (P.87), but the
 *  trading SESSION is a property of the market: 9:30–16:00 ET. Anything
 *  positioned on a session axis must therefore be measured on the ET
 *  clock — a Mountain-time operator's 07:35 local IS 09:35 ET, and reading
 *  the local hour against ET session bounds drops every mark it should
 *  have plotted. The date key lets a caller keep only today's session. */
const ET_SESSION = new Intl.DateTimeFormat("en-CA", {
  timeZone: "America/New_York",
  hourCycle: "h23",
  year: "numeric", month: "2-digit", day: "2-digit",
  hour: "2-digit", minute: "2-digit",
});

export function etSessionStamp(
  iso: string | null | undefined,
): { minutes: number; date: string } | null {
  if (!iso) return null;
  const d = parseUtcIso(iso);
  if (!d) return null;
  const p: Record<string, string> = {};
  for (const part of ET_SESSION.formatToParts(d)) p[part.type] = part.value;
  const h = Number(p.hour);
  const m = Number(p.minute);
  if (!Number.isFinite(h) || !Number.isFinite(m)) return null;
  return {
    minutes: h * 60 + m,
    date: `${p.year}-${p.month}-${p.day}`,
  };
}

/** P.87 — the "why is this stamped out of hours?" explanation for a
 *  trade row, or null when the stamp is inside market hours. */
export function outOfHoursNote(
  iso: string | null | undefined,
  reason?: string | null,
): string | null {
  if (!isOutsideMarketHours(iso)) return null;
  const r = (reason ?? "").toUpperCase();
  if (r.includes("MAX_HOLD") || r.includes("EOD")) {
    return (
      "Recorded outside market hours: this position was closed by its " +
      "time limit, and the book settles that bookkeeping on the next " +
      "engine tick — which can fall after the close. Not an " +
      "after-hours market trade."
    );
  }
  if (r.includes("RECON") || r.includes("REPAIR") || r.includes("BACKFILL")) {
    return (
      "Recorded outside market hours: this row was restored from the " +
      "broker's own records during a sync, so the stamp is the sync " +
      "time — the underlying fill happened during market hours."
    );
  }
  return (
    "Recorded outside regular market hours (9:30am–4:00pm ET). This is " +
    "bookkeeping or record-sync activity on the books — new market " +
    "entries are only placed during market hours."
  );
}

export function fmtMoney(v: number | null | undefined, digits = 2): string {
  if (!isFiniteNumber(v)) return EM_DASH;
  const abs = Math.abs(v).toLocaleString("en-US", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
  if (v === 0) return `$${abs}`;
  return v > 0 ? `+$${abs}` : `-$${abs}`;
}

/**
 * P.91 Batch 6 — UNSIGNED currency, for amounts that are not a P&L: caps,
 * limits, thresholds, account equity.
 *
 * `fmtMoney` is deliberately SIGNED (it renders gains/losses), so using it
 * for a cap produces "+$500.00 max position" — which reads as a gain and is
 * simply wrong for a limit. Both live here so neither drifts into a bespoke
 * per-component formatter (the P.41.L rule).
 */
export function fmtAmount(v: number | null | undefined, digits = 2): string {
  if (!isFiniteNumber(v)) return EM_DASH;
  return `$${Math.abs(v).toLocaleString("en-US", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  })}`;
}

export function fmtPct(v: number | null | undefined, digits = 2): string {
  if (!isFiniteNumber(v)) return EM_DASH;
  if (v === 0) return `0.${"0".repeat(digits)}%`;
  const sign = v > 0 ? "+" : "-";
  return `${sign}${Math.abs(v).toFixed(digits)}%`;
}

export function fmtBps(v: number | null | undefined, digits = 1): string {
  if (!isFiniteNumber(v)) return EM_DASH;
  if (v === 0) return `0${digits > 0 ? `.${"0".repeat(digits)}` : ""} bps`;
  const sign = v > 0 ? "+" : "-";
  return `${sign}${Math.abs(v).toFixed(digits)} bps`;
}

export function fmtCount(v: number | null | undefined): string {
  if (!isFiniteNumber(v)) return EM_DASH;
  return Math.trunc(v).toLocaleString("en-US");
}

export function fmtPrice(v: number | null | undefined, digits = 2): string {
  if (!isFiniteNumber(v)) return EM_DASH;
  return v.toLocaleString("en-US", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

export function fmtDuration(seconds: number | null | undefined): string {
  if (!isFiniteNumber(seconds)) return EM_DASH;
  const s = Math.max(0, Math.trunc(seconds));
  if (s < 60) return `${s}s`;
  const m = Math.trunc(s / 60);
  if (m < 60) return `${m}m ${s % 60}s`;
  const h = Math.trunc(m / 60);
  return `${h}h ${m % 60}m`;
}

/**
 * P.98 C — a DAY-aware span, for holding horizons.
 *
 * `fmtDuration` above tops out at hours ("744h 0m" for a 31-day hold), which
 * is unreadable for the multi-day strategies the platform now lets run their
 * registered horizon (QUALITY 30 d, CROSS_ASSET 35 d, PAIRS 10 d). Two units
 * max — the operator wants "12d 3h", not a stopwatch.
 */
export function fmtHoldSpan(seconds: number | null | undefined): string {
  if (!isFiniteNumber(seconds)) return EM_DASH;
  const s = Math.max(0, Math.trunc(seconds));
  const d = Math.trunc(s / 86_400);
  const h = Math.trunc((s % 86_400) / 3600);
  const m = Math.trunc((s % 3600) / 60);
  if (d > 0) return h > 0 ? `${d}d ${h}h` : `${d}d`;
  if (h > 0) return m > 0 ? `${h}h ${m}m` : `${h}h`;
  return `${m}m`;
}

/**
 * P.98 C — "12d 3h left of 30d" for an open position, from the two additive
 * `/api/trades` fields (`hold_deadline` + `max_hold_seconds`).
 *
 * Returns null when the row carries no deadline — a position with no time
 * horizon, or a baseline row (its table has no max_hold column). Null means
 * "render nothing", never a zero. Once the deadline has passed the label says
 * so plainly: the max-hold sweep closes the position on the next engine tick,
 * which can be minutes later (or the next open, outside market hours).
 */
export function holdRemainingLabel(
  holdDeadline: string | null | undefined,
  maxHoldSeconds: number | null | undefined,
  now: Date = new Date(),
): string | null {
  if (!holdDeadline) return null;
  const end = parseUtcIso(holdDeadline);
  if (!end) return null;
  const total = isFiniteNumber(maxHoldSeconds) && maxHoldSeconds > 0
    ? ` of ${fmtHoldSpan(maxHoldSeconds)}`
    : "";
  const leftSec = Math.trunc((end.getTime() - now.getTime()) / 1000);
  if (leftSec <= 0) return `past due${total}`;
  return `${fmtHoldSpan(leftSec)} left${total}`;
}

/** Sign-of class for tabular cells. Pass through React's className= prop. */
export function signClass(v: number | null | undefined): string {
  if (!isFiniteNumber(v) || v === 0) return "num-neutral";
  if (v >= 1) return "num-pos-strong";
  if (v > 0) return "num-pos";
  if (v <= -1) return "num-neg-strong";
  return "num-neg";
}

/**
 * P.78.C3 — regime display. The detector legitimately returns "UNKNOWN" when
 * its VIX/SPY/breadth inputs are unavailable (normal in DEMO without data
 * keys, and outside market hours) — a bold "UNKNOWN" reads as an error, so
 * render it as a calm not-yet-computed state instead. The backend string is
 * unchanged (API contract); this is display-only.
 */
export function fmtRegime(regime: string | null | undefined): {
  label: string;
  known: boolean;
  title: string;
} {
  const r = (regime ?? "").trim().toUpperCase();
  if (!r || r === "UNKNOWN") {
    return {
      label: "Not yet classified",
      known: false,
      title:
        "Market regime needs live VIX + SPY inputs to classify — " +
        "normal in DEMO without data keys, and outside market hours.",
    };
  }
  return { label: r, known: true, title: `Market regime: ${r}` };
}

/**
 * P.78.C5 — plain-English exit reasons. Backend `reason` values are internal
 * enums (TARGET_HIT, STOP_ATR, …); null means the close recorded no reason
 * (manual closes / broker-reconciled positions from older builds). An `_EST`
 * suffix marks an ESTIMATED exit mark (no real fill price was resolvable —
 * P.56/P.71 honesty labeling), which we keep visible.
 */
const EXIT_REASON_LABELS: Record<string, string> = {
  TARGET_HIT: "target hit",
  TARGET: "target hit",
  STOP_ATR: "stop hit",
  STOP: "stop hit",
  STOP_LOSS: "stop hit",
  // P.86 — a max-hold exit can stamp minutes after the close (the
  // virtual book settles bookkeeping on the next tick) — normal.
  TIME_MAX_HOLD: "max hold time",
  TIME_FORCED_EOD: "end-of-day close",
  EOD_FLAT: "end-of-day close",
  MANUAL: "closed manually",
  CLOSE: "closed manually",
  HUMAN_SELL: "closed manually",
  MAX_HOLD: "max hold time",
  RECON: "reconciled with broker",
  RECONCILED: "reconciled with broker",
  RECONCILED_EXTERNAL: "closed at broker (reconciled)",
  ORDER_REJECTED: "order rejected (never filled)",
  NEVER_FILLED: "order never filled",
  // P.90 — a position the book had lost and the reconciler recovered,
  // then closed; NOT a routine time exit (excluded from strategy stats).
  ORPHAN_RECOVERED: "recovered orphan closed",
  // P.90 — an entry order still unfilled at the end-of-day pass.
  EOD_UNFILLED: "unfilled at end of day (canceled)",
};

export function exitReasonLabel(reason: string | null | undefined): string {
  if (reason == null || String(reason).trim() === "") {
    return "no reason recorded";
  }
  let key = String(reason).trim().toUpperCase();
  let estimated = false;
  let repaired = false;
  if (key.endsWith("_EST")) {
    estimated = true;
    key = key.slice(0, -4);
  }
  // P.80 — rows restored from broker order history by the repair script
  // (TARGET_REPAIRED / STOP_REPAIRED) carry the real fill, honestly tagged.
  if (key.endsWith("_REPAIRED")) {
    repaired = true;
    key = key.slice(0, -"_REPAIRED".length);
  }
  const label =
    EXIT_REASON_LABELS[key] ?? key.toLowerCase().replaceAll("_", " ");
  if (estimated) return `${label} (estimated mark)`;
  if (repaired) return `${label} (restored from broker record)`;
  return label;
}

export const __test__ = { EM_DASH };
