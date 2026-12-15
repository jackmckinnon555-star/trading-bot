/**
 * P.98 H / P.99 — useSystemPnl composes every "This system" headline from the
 * account snapshot's own-total fields and the daily series.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { renderHook } from "@testing-library/react";
import type { AccountPnl } from "./useAccount";
import type { OwnDailyDay, OwnDailyPnl } from "./useOwnDailyPnl";

let accountData: AccountPnl | undefined;
let accountExtra: Record<string, unknown> = {};
let dailyData: OwnDailyPnl | undefined;

vi.mock("./useAccount", () => ({
  useAccount: () => ({ data: accountData, ...accountExtra }),
}));
vi.mock("./useOwnDailyPnl", () => ({
  useOwnDailyPnl: () => ({ data: dailyData }),
}));

import { describeSystemToday, useSystemPnl } from "./useSystemPnl";
import { fmtSessionDateLocal } from "../format";

/** Fri Sep 11 2026, 11:00 ET — the market is open. */
const MARKET_OPEN = new Date("2026-09-11T15:00:00Z");
/** Fri Sep 11 2026, 17:30 ET — after the close. */
const AFTER_CLOSE = new Date("2026-09-11T21:30:00Z");

function day(
  date: string,
  open: string,
  over: Partial<OwnDailyDay> = {},
): OwnDailyDay {
  return {
    date,
    session_open_utc: open,
    is_weekday: true,
    is_today: false,
    realized: null,
    estimated: 0,
    n_priced: 0,
    n_unpriced: 0,
    n_estimated: 0,
    ...over,
  };
}

const WED = day("2026-09-09", "2026-09-09T13:30:00+00:00", {
  realized: 12,
  n_priced: 2,
  n_estimated: 1,
  estimated: -3,
  n_unpriced: 1,
});
const THU = day("2026-09-10", "2026-09-10T13:30:00+00:00");
const FRI = day("2026-09-11", "2026-09-11T13:30:00+00:00", {
  is_today: true,
  realized: 5,
  n_priced: 1,
});
const SAT = day("2026-09-12", "2026-09-12T13:30:00+00:00", {
  is_weekday: false,
  realized: -4,
  n_priced: 1,
});

function live(over: Partial<AccountPnl> = {}): AccountPnl {
  return {
    available: true,
    equity: 100_500,
    baseline: 100_000,
    total_pnl: 500,
    today_pnl: 100,
    open_positions: 3,
    realized_today: 5,
    bot_today: 27.5,
    own_open_positions: 1,
    own_total_pnl: 95,
    own_realized_since: 25,
    own_estimated_since: -5,
    own_unrealized_lifetime: 70,
    own_total_since: "2026-09-08T12:00:00+00:00",
    own_total_anchor_source: "baseline_set",
    own_total_partial: false,
    own_closed_trades_since: 3,
    own_unpriced_closed_since: 1,
    own_estimated_closed_since: 1,
    own_entered_before_since: 2,
    today_unrealized_basis: "session_delta",
    ts: "x",
    ...over,
  };
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(MARKET_OPEN);
  accountData = undefined;
  accountExtra = {};
  dailyData = {
    available: true,
    mode: "PAPER",
    session_date_et: "2026-09-11",
    sessions: 5,
    days: [WED, THU, FRI],
  };
});

afterEach(() => {
  vi.useRealTimers();
});

describe("useSystemPnl", () => {
  it("broker live, market open: today and today's bar are the live own result", () => {
    accountData = live();
    const { result } = renderHook(() => useSystemPnl());
    const s = result.current;
    expect(s.today).toBe(27.5);
    expect(s.todaySource).toBe("live");
    expect(s.todayBarLive).toBe(true);
    const todayBar = s.bars.find((b) => b.key === "2026-09-11")!;
    expect(todayBar.value).toBe(27.5);
    expect(todayBar.highlight).toBe(true);
    expect(todayBar.title).toContain("live");
    // Past days keep the closed-trade figure.
    expect(s.bars.find((b) => b.key === "2026-09-09")!.value).toBe(12);
  });

  it("after the close, today's bar counts closed trades only like the other days", () => {
    vi.setSystemTime(AFTER_CLOSE);
    accountData = live();
    const s = renderHook(() => useSystemPnl()).result.current;
    // The today figure is still the day's full result...
    expect(s.today).toBe(27.5);
    expect(s.todaySource).toBe("live");
    // ...but the bar now matches what it will be tomorrow as a past day.
    expect(s.todayBarLive).toBe(false);
    const todayBar = s.bars.find((b) => b.key === "2026-09-11")!;
    expect(todayBar.value).toBe(5);
    expect(todayBar.title).toContain("closed trades only");
    expect(todayBar.title).not.toContain("live");
  });

  it("passes the own total and its disclosures through", () => {
    accountData = live();
    const s = renderHook(() => useSystemPnl()).result.current;
    expect(s.total).toBe(95);
    expect(s.partial).toBe(false);
    expect(s.realizedSince).toBe(25);
    expect(s.unrealizedNow).toBe(70);
    expect(s.unpricedSince).toBe(1);
    expect(s.estimatedClosedSince).toBe(1);
    expect(s.enteredBeforeSince).toBe(2);
    expect(s.anchorSource).toBe("baseline_set");
    expect(s.sinceLabel).toBe(
      new Date("2026-09-08T12:00:00+00:00").toLocaleDateString([], {
        month: "short",
        day: "numeric",
      }),
    );
  });

  it("broker reconnecting: today is closed trades only", () => {
    accountData = live({ stale: true, realized_today: 5, bot_today: 5 });
    const s = renderHook(() => useSystemPnl()).result.current;
    expect(s.stale).toBe(true);
    expect(s.todaySource).toBe("realized_only");
    expect(s.today).toBe(5);
    // The bar is not presented as live.
    expect(s.bars.find((b) => b.key === "2026-09-11")!.title).not.toContain(
      "live",
    );
  });

  it("P.99 — open positions unreadable: today is closed trades only, and says so", () => {
    accountData = live({
      today_unrealized_basis: "unavailable",
      realized_today: 5,
      bot_today: 5,
    });
    const s = renderHook(() => useSystemPnl()).result.current;
    expect(s.todaySource).toBe("closed_only");
    expect(s.today).toBe(5);
    expect(s.todayBarLive).toBe(false);
    expect(describeSystemToday(s)).toContain("couldn't be read");
    expect(describeSystemToday(s)).not.toContain("move on its own open positions");
  });

  it("P.99 — no session-open mark yet: the explanation says open P&L counts in full", () => {
    accountData = live({ today_unrealized_basis: "lifetime_no_session_marks" });
    const s = renderHook(() => useSystemPnl()).result.current;
    expect(s.todaySource).toBe("live");
    expect(describeSystemToday(s)).toContain("No session-open mark");
  });

  it("no broker: today comes from today's daily row", () => {
    accountData = { ...live(), available: false };
    const s = renderHook(() => useSystemPnl()).result.current;
    expect(s.todaySource).toBe("daily_row");
    expect(s.today).toBe(5);
  });

  it("a missing own total is null, never zero", () => {
    accountData = live({ own_total_pnl: undefined });
    expect(renderHook(() => useSystemPnl()).result.current.total).toBeNull();
    accountData = undefined;
    const s = renderHook(() => useSystemPnl()).result.current;
    expect(s.total).toBeNull();
    expect(s.todaySource).toBe("daily_row");
  });

  it("bar titles name the local date, the amount and what was counted", () => {
    accountData = live();
    dailyData = { ...dailyData!, days: [WED, THU, SAT] };
    const s = renderHook(() => useSystemPnl()).result.current;
    const wed = s.bars[0]!;
    const thu = s.bars[1]!;
    const sat = s.bars[2]!;
    expect(wed.title).toBe(
      `${fmtSessionDateLocal(WED.session_open_utc)} · +$12.00 · 2 closed trades (1 at an estimated price) · 1 close with no P&L recorded, not counted · closed trades only`,
    );
    expect(thu.value).toBeNull();
    expect(thu.title).toBe(
      `${fmtSessionDateLocal(THU.session_open_utc)} · nothing closed`,
    );
    expect(sat.title).toContain("(weekend)");
  });

  it("no broker and a today row with only unpriced closes: today is unknown, not $0", () => {
    accountData = { ...live(), available: false };
    dailyData = {
      ...dailyData!,
      days: [
        WED,
        day("2026-09-11", "2026-09-11T13:30:00+00:00", {
          is_today: true,
          n_unpriced: 2,
        }),
      ],
    };
    const s = renderHook(() => useSystemPnl()).result.current;
    expect(s.todaySource).toBe("daily_row");
    expect(s.today).toBeNull();
    expect(s.todayUnpriced).toBe(2);
  });

  it("no broker and nothing closed today is a true $0", () => {
    accountData = { ...live(), available: false };
    dailyData = {
      ...dailyData!,
      days: [WED, day("2026-09-11", "2026-09-11T13:30:00+00:00", { is_today: true })],
    };
    expect(renderHook(() => useSystemPnl()).result.current.today).toBe(0);
  });

  it("nothing readable at all: today is unknown", () => {
    accountData = { ...live(), available: false };
    dailyData = { ...dailyData!, available: false, days: [] };
    const s = renderHook(() => useSystemPnl()).result.current;
    expect(s.todaySource).toBe("none");
    expect(s.today).toBeNull();
  });

  it("summarises the bars for assistive technology", () => {
    accountData = live();
    const s = renderHook(() => useSystemPnl()).result.current;
    const wed = fmtSessionDateLocal(WED.session_open_utc);
    const fri = fmtSessionDateLocal(FRI.session_open_utc);
    expect(s.barsSummary).toBe(
      `3 trading days shown, 2 with P&L, best ${fri} +$27.50, worst ${wed} +$12.00`,
    );
  });

  it("an unavailable daily series draws no bars", () => {
    accountData = live();
    dailyData = { ...dailyData!, available: false, days: [] };
    expect(renderHook(() => useSystemPnl()).result.current.bars).toEqual([]);
  });

  it("P.99 — days before the P/L baseline are muted and left out of the summary; the baseline day counts what closed after it", () => {
    accountData = live();
    const anchorOpen = "2026-09-09T13:30:00+00:00";
    dailyData = {
      ...dailyData!,
      days: [
        day("2026-09-08", "2026-09-08T13:30:00+00:00", {
          realized: -900,
          n_priced: 3,
          before_anchor: true,
        }),
        day("2026-09-09", anchorOpen, {
          realized: -40,
          n_priced: 2,
          contains_anchor: true,
          realized_since_anchor: 12,
        }),
        FRI,
      ],
    };
    const s = renderHook(() => useSystemPnl()).result.current;
    expect(s.bars.map((b) => b.muted)).toEqual([true, false, false]);
    expect(s.bars[0]!.title).toContain("before your P/L baseline");
    expect(s.bars[1]!.value).toBe(12);
    expect(s.bars[1]!.title).toContain("only trades closed after it count");
    expect(s.bars[1]!.title).toContain("whole day -$40.00");
    const anchorDay = fmtSessionDateLocal(anchorOpen);
    const fri = fmtSessionDateLocal(FRI.session_open_utc);
    expect(s.barsSummary).toBe(
      `2 trading days shown, 2 with P&L, best ${fri} +$27.50, worst ${anchorDay} +$12.00, 1 earlier day before the P/L baseline shown muted`,
    );
  });

  it("P.99 — a baseline day with nothing closed after the baseline shows nothing, not the whole day", () => {
    accountData = live();
    dailyData = {
      ...dailyData!,
      days: [
        day("2026-09-09", "2026-09-09T13:30:00+00:00", {
          realized: -40,
          n_priced: 2,
          contains_anchor: true,
          realized_since_anchor: null,
        }),
        FRI,
      ],
    };
    const bar = renderHook(() => useSystemPnl()).result.current.bars[0]!;
    expect(bar.value).toBeNull();
    expect(bar.title).toContain("nothing closed after the P/L baseline");
  });

  it("P.99 — counts today's closes for the rundown", () => {
    accountData = live();
    dailyData = {
      ...dailyData!,
      days: [WED, { ...FRI, n_priced: 1, n_unpriced: 2 }],
    };
    expect(renderHook(() => useSystemPnl()).result.current.todayClosedCount).toBe(3);
  });

  it("P.99 — the first read in flight is loading, not unknown", () => {
    accountExtra = { isLoading: true };
    dailyData = undefined;
    const s = renderHook(() => useSystemPnl()).result.current;
    expect(s.loading).toBe(true);
    expect(s.total).toBeNull();
    expect(describeSystemToday(s)).toContain("Loading");
  });

  it("P.99 — an older backend without the own-total fields is unsupported", () => {
    accountData = {
      available: true,
      equity: 100,
      baseline: 100,
      total_pnl: 0,
      today_pnl: 0,
      open_positions: 0,
      ts: "x",
    };
    const s = renderHook(() => useSystemPnl()).result.current;
    expect(s.unsupported).toBe(true);
  });

  it("P.99 — a failed read keeps the last figures and says when they're from", () => {
    accountData = live();
    accountExtra = { isError: true, dataUpdatedAt: MARKET_OPEN.getTime() };
    const s = renderHook(() => useSystemPnl()).result.current;
    expect(s.error).toBe(true);
    expect(s.total).toBe(95);
    expect(s.lastReadLabel).toBe(
      MARKET_OPEN.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
    );
  });
});
