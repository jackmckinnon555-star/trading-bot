/**
 * useSystemPnl (P.98 H, P.99) — the numbers behind every "This system" P&L
 * headline: the top-right header, the hero card, the quick rundown tile, the
 * browser tab title and the instrument view.
 *
 * The own book is this app's trades in the current mode (the P.96 D rule):
 * fills from other installs on a shared key, and RECONCILED rows, are not in
 * it. Which trading day a trade belongs to is the market's
 * (America/New_York); every date shown follows this PC's clock (P.87).
 *
 *   total — own trades closed since the account's P/L baseline anchor, plus
 *           the own book's open P&L now. null when it can't be computed.
 *   today — broker live: closed today + today's move on own open positions
 *           (closed today only when those positions couldn't be read).
 *           Broker reconnecting: closed today only. No broker: today's row
 *           from the daily series. null when it isn't known (never $0 for
 *           "unknown").
 *   bars  — one per trading day in the window. Past days count closed
 *           trades only. Today's bar tracks `today` while the market is open
 *           and the broker is live, then counts closed trades only like the
 *           rest. A day wholly before the P/L baseline is `muted` (not in the
 *           total, the scale or the summary); the day the baseline falls on
 *           counts only what closed after it.
 */
import { useMemo } from "react";

import { fmtMoney, fmtSessionDateLocal, isOutsideMarketHours } from "../format";
import { useAccount } from "./useAccount";
import { useOwnDailyPnl, type OwnDailyDay } from "./useOwnDailyPnl";

export type SystemTodaySource =
  | "live"
  | "closed_only"
  | "realized_only"
  | "daily_row"
  | "none";

export interface SystemBar {
  key: string;
  /** Local date, e.g. "Thu, Sep 10". */
  label: string;
  value: number | null;
  title: string;
  highlight: boolean;
  /** Before the P/L baseline: drawn faint, left out of the scale and summary. */
  muted: boolean;
}

export interface SystemPnl {
  total: number | null;
  /** The open P&L couldn't be read: `total` is closed trades only. */
  partial: boolean;
  realizedSince: number;
  estimatedSince: number;
  unrealizedNow: number | null;
  /** Short local date the total counts from, or null for all time. */
  sinceLabel: string | null;
  anchorSource: string | null;
  closedSince: number;
  unpricedSince: number;
  estimatedClosedSince: number;
  enteredBeforeSince: number;
  ownOpenPositions: number;
  /** null = not known right now. */
  today: number | null;
  todaySource: SystemTodaySource;
  /** How the backend counted open positions in `today` ("session_delta",
   *  "lifetime_no_session_marks", "no_open_positions", "unavailable"). */
  todayBasis: string | null;
  /** Closes today with no P&L recorded (from the daily series). */
  todayUnpriced: number;
  /** Closes today, priced or not (from the daily series). */
  todayClosedCount: number;
  /** Today's bar is still moving: the market is open and the broker live. */
  todayBarLive: boolean;
  /** Broker read failed this poll. */
  stale: boolean;
  /** The first read is still in flight. */
  loading: boolean;
  /** The last read of the backend failed; figures, if any, are older. */
  error: boolean;
  /** Local "HH:MM" of the last good read, when `error`. */
  lastReadLabel: string | null;
  /** The backend predates these figures (no own-total fields at all). */
  unsupported: boolean;
  bars: SystemBar[];
  /** Plain-language summary of the bars, for assistive technology. */
  barsSummary: string;
}

function plural(n: number, word: string): string {
  return `${n} ${word}${n === 1 ? "" : "s"}`;
}

function barTitle(
  label: string,
  day: OwnDailyDay,
  value: number | null,
  live: boolean,
): string {
  const parts = [day.is_weekday ? label : `${label} (weekend)`];
  if (day.before_anchor === true) {
    parts.push("before your P/L baseline, not in the total");
  }
  const sinceAnchor = day.contains_anchor === true && !live;
  if (value === null) {
    parts.push(
      sinceAnchor ? "nothing closed after the P/L baseline" : "nothing closed",
    );
  } else {
    parts.push(fmtMoney(value));
  }
  if (day.n_priced > 0) {
    parts.push(
      plural(day.n_priced, "closed trade") +
        (day.n_estimated > 0
          ? ` (${day.n_estimated} at an estimated price)`
          : ""),
    );
  }
  if (day.n_unpriced > 0) {
    parts.push(
      `${plural(day.n_unpriced, "close")} with no P&L recorded, not counted`,
    );
  }
  if (sinceAnchor) {
    parts.push(
      "the P/L baseline falls on this day, so only trades closed after it count" +
        (day.realized !== null ? ` (whole day ${fmtMoney(day.realized)})` : ""),
    );
  }
  if (live) {
    parts.push("live: closed trades plus today's move on open positions");
    if (day.contains_anchor === true) {
      parts.push("includes trades closed before your P/L baseline today");
    }
  } else if (value !== null) {
    parts.push("closed trades only");
  }
  return parts.join(" · ");
}

export function useSystemPnl(sessions = 20): SystemPnl {
  const accountQuery = useAccount();
  const account = accountQuery.data;
  const { data: daily } = useOwnDailyPnl(sessions);

  const accountLive = account?.available === true;
  const stale = accountLive && account?.stale === true;
  const loading = account === undefined && accountQuery.isLoading === true;
  const error = accountQuery.isError === true;
  // Every backend since P.98 H sends the key (null when not computable).
  const unsupported = account !== undefined && !("own_total_pnl" in account);
  const updatedAt = accountQuery.dataUpdatedAt ?? 0;
  const lastReadLabel = useMemo<string | null>(() => {
    if (!error || !updatedAt) return null;
    return new Date(updatedAt).toLocaleTimeString([], {
      hour: "2-digit",
      minute: "2-digit",
    });
  }, [error, updatedAt]);

  const days = useMemo<OwnDailyDay[]>(
    () => (daily?.available ? daily.days : []),
    [daily],
  );
  const todayRow = days.find((d) => d.is_today) ?? null;
  const todayUnpriced = todayRow?.n_unpriced ?? 0;
  const todayClosedCount = todayRow ? todayRow.n_priced + todayRow.n_unpriced : 0;
  const todayBasis = account?.today_unrealized_basis ?? null;

  let today: number | null = null;
  let todaySource: SystemTodaySource = "none";
  if (accountLive && !stale) {
    if (todayBasis === "unavailable") {
      // The broker answered but its positions couldn't be read: the figure
      // holds closed trades only, and must not be labelled as including them.
      today = account?.realized_today ?? account?.bot_today ?? null;
      todaySource = "closed_only";
    } else {
      today = account?.bot_today ?? null;
      todaySource = "live";
    }
  } else if (accountLive) {
    today = account?.realized_today ?? account?.bot_today ?? null;
    todaySource = "realized_only";
  } else if (todayRow) {
    todaySource = "daily_row";
    // Nothing priced closed today: $0 is true only if nothing closed at all.
    today = todayRow.realized ?? (todayRow.n_unpriced > 0 ? null : 0);
  }

  // The market clock, read on every render (the account polls every 5 s).
  const marketOpen = !isOutsideMarketHours(new Date().toISOString());
  const todayBarLive = todaySource === "live" && todayRow !== null && marketOpen;

  // Tolerant of a bare-naive ISO (treated as UTC, the storage convention).
  const sinceLabel = useMemo<string | null>(() => {
    const raw = account?.own_total_since;
    if (!raw) return null;
    const iso = /Z|[+-]\d{2}:?\d{2}$/.test(raw) ? raw : `${raw}Z`;
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return null;
    return d.toLocaleDateString([], { month: "short", day: "numeric" });
  }, [account?.own_total_since]);

  const bars = useMemo<SystemBar[]>(
    () =>
      days.map((d) => {
        const live = d.is_today && todayBarLive;
        const value = live
          ? today
          : d.contains_anchor === true
            ? (d.realized_since_anchor ?? null)
            : d.realized;
        const label = fmtSessionDateLocal(d.session_open_utc);
        return {
          key: d.date,
          label,
          value,
          title: barTitle(label, d, value, live),
          highlight: d.is_today,
          muted: d.before_anchor === true,
        };
      }),
    [days, today, todayBarLive],
  );

  const barsSummary = useMemo<string>(() => {
    if (bars.length === 0) return "no daily figures to show";
    const shown = bars.filter((b) => !b.muted);
    const mutedCount = bars.length - shown.length;
    const valued = shown.filter(
      (b): b is SystemBar & { value: number } => b.value !== null,
    );
    const parts = [
      `${plural(shown.length, "trading day")} shown`,
      `${valued.length} with P&L`,
    ];
    if (valued.length > 0) {
      const best = valued.reduce((a, b) => (b.value > a.value ? b : a));
      const worst = valued.reduce((a, b) => (b.value < a.value ? b : a));
      parts.push(`best ${best.label} ${fmtMoney(best.value)}`);
      parts.push(`worst ${worst.label} ${fmtMoney(worst.value)}`);
    }
    if (mutedCount > 0) {
      parts.push(
        `${plural(mutedCount, "earlier day")} before the P/L baseline shown muted`,
      );
    }
    return parts.join(", ");
  }, [bars]);

  return {
    total: account?.own_total_pnl ?? null,
    partial: account?.own_total_partial === true,
    realizedSince: account?.own_realized_since ?? 0,
    estimatedSince: account?.own_estimated_since ?? 0,
    unrealizedNow: account?.own_unrealized_lifetime ?? null,
    sinceLabel,
    anchorSource: account?.own_total_anchor_source ?? null,
    closedSince: account?.own_closed_trades_since ?? 0,
    unpricedSince: account?.own_unpriced_closed_since ?? 0,
    estimatedClosedSince: account?.own_estimated_closed_since ?? 0,
    enteredBeforeSince: account?.own_entered_before_since ?? 0,
    ownOpenPositions: account?.own_open_positions ?? 0,
    today,
    todaySource,
    todayBasis,
    todayUnpriced,
    todayClosedCount,
    todayBarLive,
    stale,
    loading,
    error,
    lastReadLabel,
    unsupported,
    bars,
    barsSummary,
  };
}

/** What the total counts from: "since Sep 3", or "all time". */
export function systemSinceCaption(s: SystemPnl): string {
  return s.sinceLabel === null ? "all time" : `since ${s.sinceLabel}`;
}

/** Why the total reads what it reads — the tooltip wherever it is shown. */
export function describeSystemTotal(s: SystemPnl): string {
  if (s.unsupported) {
    return (
      "This system's P&L needs a newer backend than the one answering. " +
      "Restart TRA Trading to finish updating; until then Settings → Header " +
      "P/L can switch every P/L headline to the whole account."
    );
  }
  if (s.loading) return "Loading this system's P&L…";
  if (s.total === null) {
    if (s.error) {
      return (
        "The app's backend isn't answering, so this system's total isn't " +
        "available right now."
      );
    }
    return (
      "This system's total isn't available: its trade history couldn't be " +
      "read. Settings → Header P/L can switch every P/L headline to the " +
      "whole account."
    );
  }
  let since: string;
  if (s.sinceLabel === null) {
    since = "over its whole history";
  } else if (s.anchorSource === "operator_reset") {
    since = `since your P/L reset on ${s.sinceLabel}`;
  } else if (s.anchorSource === "baseline_set") {
    since = `since ${s.sinceLabel}, when this account's P/L baseline was set`;
  } else {
    since =
      `since ${s.sinceLabel}, when this app first recorded the account's P/L ` +
      "baseline (earlier trades aren't in this figure, though the whole-account " +
      "total may count from before then)";
  }
  const priced = Math.max(0, s.closedSince - s.unpricedSince);
  const lines: string[] = [];
  if (s.error) {
    lines.push(
      `Last known figure${s.lastReadLabel ? ` from ${s.lastReadLabel}` : ""}: ` +
        "the backend isn't answering right now.",
    );
  }
  lines.push(
    `This system's own P&L ${since}.`,
    `Closed trades: ${fmtMoney(s.realizedSince)} from ${plural(priced, "trade")}` +
      (s.estimatedClosedSince > 0
        ? ` (${fmtMoney(s.estimatedSince)} of it from ${plural(
            s.estimatedClosedSince,
            "close",
          )} at an estimated price)`
        : "") +
      ".",
    s.partial
      ? "Open positions couldn't be read right now, so this is closed trades only."
      : `Open positions: ${fmtMoney(s.unrealizedNow ?? 0)} on ${plural(
          s.ownOpenPositions,
          "position",
        )}.`,
  );
  if (s.unpricedSince > 0) {
    lines.push(
      `${plural(s.unpricedSince, "closed trade")} had no P&L recorded and ${
        s.unpricedSince === 1 ? "is" : "are"
      } not counted.`,
    );
  }
  if (s.enteredBeforeSince > 0) {
    lines.push(
      `${plural(s.enteredBeforeSince, "position")} in this figure ${
        s.enteredBeforeSince === 1 ? "was" : "were"
      } opened before that date, so part of ${
        s.enteredBeforeSince === 1 ? "its" : "their"
      } P&L predates it.`,
    );
  }
  lines.push(
    "Only trades this app placed count; other installs on a shared account are excluded.",
  );
  return lines.join(" ");
}

/** What today's figure counts — the tooltip wherever it is shown. */
export function describeSystemToday(s: SystemPnl): string {
  switch (s.todaySource) {
    case "live": {
      let text =
        "This system today: trades closed today plus today's move on its own " +
        `open positions (${plural(s.ownOpenPositions, "open position")}).`;
      if (s.todayBasis === "lifetime_no_session_marks") {
        text +=
          " No session-open mark has been recorded for them yet today, so each " +
          "open position counts its whole open P&L here until the next risk " +
          "check records one.";
      }
      return text;
    }
    case "closed_only":
      return (
        "The broker's open positions couldn't be read, so this shows only " +
        "trades this system closed today."
      );
    case "realized_only":
      return (
        "The broker is reconnecting, so this shows only trades closed today. " +
        "Today's move on open positions returns when it reconnects."
      );
    case "daily_row":
      if (s.today === null) {
        return (
          `No broker connected, and ${plural(s.todayUnpriced, "close")} today ` +
          `${s.todayUnpriced === 1 ? "has" : "have"} no P&L recorded, so today's figure isn't known.`
        );
      }
      return (
        "No broker connected: trades this system closed today, from its trade history." +
        (s.todayUnpriced > 0
          ? ` ${plural(s.todayUnpriced, "close")} with no P&L recorded ${
              s.todayUnpriced === 1 ? "is" : "are"
            } not counted.`
          : "")
      );
    default:
      if (s.unsupported) {
        return "Today's figure needs a newer backend: restart TRA Trading to finish updating.";
      }
      if (s.loading) return "Loading today's figure…";
      return (
        "Today's figure isn't available: neither the broker nor this system's " +
        "trade history could be read."
      );
  }
}
