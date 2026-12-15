/**
 * PnlHeader — the top-right P&L.
 *
 * P.98 H — two scopes. "This system" (the default) shows this app's own total,
 * one bar per trading day and today's own result. "Whole account" is the
 * previous header; its cases below are unchanged except that they now select
 * that scope (and PnlHeader.account-parity.test.tsx pins its markup).
 *
 * P.99 — the system view gains a caption saying what its total counts from,
 * a plain "Today" line, faint bars for days before the P/L baseline, honest
 * loading / older-backend / backend-down states, and a today's bar that is
 * live only while the market is open.
 *
 * P.56 — the whole-account header shows the real account total P&L + today's
 * P&L + the account-equity sparkline (operator chose "Both").
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, render, screen } from "@testing-library/react";
import type { AccountPnl } from "../../lib/hooks/useAccount";
import type { OwnDailyDay, OwnDailyPnl } from "../../lib/hooks/useOwnDailyPnl";
import { PNL_SCOPE_KEY, writePnlScope } from "../../lib/hooks/usePnlScope";
import { fmtSessionDateLocal } from "../../lib/format";

let accountData: AccountPnl | undefined;
let accountExtra: Record<string, unknown> = {};
let kpiData: Record<string, unknown> | undefined;
let curveData: { ts: string; bot: number; spy: number; qqq: number }[] | undefined;
let dailyData: OwnDailyPnl | undefined;

vi.mock("../../lib/hooks/useAccount", () => ({
  useAccount: () => ({ data: accountData, ...accountExtra }),
}));
vi.mock("../../lib/hooks/useKpis", () => ({
  useKpis: () => ({ data: kpiData }),
}));
vi.mock("../../lib/hooks/useEquityCurve", () => ({
  useEquityCurve: () => ({ data: curveData }),
}));
vi.mock("../../lib/hooks/useOwnDailyPnl", () => ({
  useOwnDailyPnl: () => ({ data: dailyData }),
}));

import { PnlHeader } from "./PnlHeader";

/** Fri Sep 11 2026 — 11:00 ET (market open) and 17:30 ET (after the close). */
const MARKET_OPEN = new Date("2026-09-11T15:00:00Z");
const AFTER_CLOSE = new Date("2026-09-11T21:30:00Z");

function atTime(t: Date) {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(t);
}

function row(date: string, over: Partial<OwnDailyDay> = {}): OwnDailyDay {
  return {
    date,
    session_open_utc: `${date}T13:30:00+00:00`,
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

beforeEach(() => {
  accountData = undefined;
  accountExtra = {};
  kpiData = { realized_pnl: 0, unrealized_pnl: 0, trades: 0 };
  curveData = [];
  dailyData = undefined;
});

afterEach(() => {
  localStorage.removeItem(PNL_SCOPE_KEY);
  vi.useRealTimers();
});

describe("PnlHeader — This system scope (default)", () => {
  const ownAccount = (over: Partial<AccountPnl> = {}): AccountPnl => ({
    available: true,
    equity: 92_069.43,
    baseline: 92_620.22,
    total_pnl: -550.79,
    today_pnl: -113.24,
    open_positions: 3,
    realized_today: 40,
    unrealized_open: -12.5,
    bot_today: 27.5,
    own_open_positions: 1,
    shared_key: true,
    own_total_pnl: 1_234.5,
    own_realized_since: 1_200,
    own_estimated_since: -8,
    own_unrealized_lifetime: 34.5,
    own_total_since: "2026-09-03T14:00:00+00:00",
    own_total_anchor_source: "operator_reset",
    own_total_partial: false,
    own_closed_trades_since: 9,
    own_unpriced_closed_since: 1,
    own_estimated_closed_since: 2,
    own_entered_before_since: 1,
    today_unrealized_basis: "session_delta",
    ts: "x",
    ...over,
  });

  const threeDays = (): OwnDailyPnl => ({
    available: true,
    mode: "PAPER",
    session_date_et: "2026-09-11",
    sessions: 5,
    days: [
      row("2026-09-09", { realized: 12, n_priced: 1 }),
      row("2026-09-10"),
      row("2026-09-11", { is_today: true, realized: 5, n_priced: 1 }),
    ],
  });

  it("shows this system's own total, what it counts from and today, with no whole-account line", () => {
    accountData = ownAccount();
    const { container } = render(<PnlHeader />);
    expect(screen.getByTestId("pnl-header-system")).toBeInTheDocument();
    const text = container.textContent ?? "";
    const since = new Date("2026-09-03T14:00:00+00:00").toLocaleDateString([], {
      month: "short",
      day: "numeric",
    });
    expect(text).toContain("+$1,234.50");
    expect(screen.getByTestId("pnl-header-system-caption").textContent).toBe(
      `This system · since ${since}`,
    );
    expect(text).toContain("Today · +$27.50");
    expect(text).not.toContain("Account ·");
    expect(text).not.toContain("-$550.79");
  });

  it("the caption says all time when there is no P/L baseline anchor", () => {
    accountData = ownAccount({
      own_total_since: null,
      own_total_anchor_source: "all_time",
    });
    render(<PnlHeader />);
    expect(screen.getByTestId("pnl-header-system-caption").textContent).toBe(
      "This system · all time",
    );
  });

  it("the total's tooltip says what it counts and what it leaves out", () => {
    accountData = ownAccount();
    render(<PnlHeader />);
    const title = screen.getByText("+$1,234.50").getAttribute("title") ?? "";
    const since = new Date("2026-09-03T14:00:00+00:00").toLocaleDateString([], {
      month: "short",
      day: "numeric",
    });
    expect(title).toContain(`since your P/L reset on ${since}`);
    expect(title).toContain("from 8 trades");
    expect(title).toContain("from 2 closes at an estimated price");
    expect(title).toContain("Open positions: +$34.50 on 1 position");
    expect(title).toContain("1 closed trade had no P&L recorded and is not counted");
    expect(title).toContain("1 position in this figure was opened before that date");
    expect(title).toContain("other installs on a shared account are excluded");
  });

  it("draws one bar per trading day with local-date titles; today's bar is live while the market is open", () => {
    atTime(MARKET_OPEN);
    accountData = ownAccount();
    dailyData = threeDays();
    render(<PnlHeader />);
    const chart = screen.getByRole("img", {
      name: /^This system's P&L by trading day: 3 trading days shown, 2 with P&L, best /,
    });
    const titles = Array.from(chart.querySelectorAll("title")).map(
      (t) => t.textContent ?? "",
    );
    expect(titles).toHaveLength(3);
    expect(titles[0]).toContain(fmtSessionDateLocal("2026-09-09T13:30:00+00:00"));
    expect(titles[0]).toContain("+$12.00");
    expect(titles[0]).toContain("closed trades only");
    expect(titles[1]).toContain("nothing closed");
    expect(titles[2]).toContain("+$27.50");
    expect(titles[2]).toContain("live");
  });

  it("after the close, today's bar counts closed trades only; the today line keeps the day's result", () => {
    atTime(AFTER_CLOSE);
    accountData = ownAccount();
    dailyData = threeDays();
    const { container } = render(<PnlHeader />);
    const chart = screen.getByRole("img", { name: /^This system's P&L by trading day/ });
    const todayTitle = Array.from(chart.querySelectorAll("title"))[2]!.textContent ?? "";
    expect(todayTitle).toContain("+$5.00");
    expect(todayTitle).toContain("closed trades only");
    expect(todayTitle).not.toContain("live");
    expect(container.textContent).toContain("Today · +$27.50");
    expect(screen.getByText(/^Today ·/).getAttribute("title")).toContain(
      "market is closed",
    );
  });

  it("days before the P/L baseline are drawn faint and left out of the summary", () => {
    atTime(MARKET_OPEN);
    accountData = ownAccount();
    dailyData = {
      ...threeDays(),
      days: [
        row("2026-09-08", { realized: -900, n_priced: 3, before_anchor: true }),
        row("2026-09-09", {
          realized: -40,
          n_priced: 2,
          contains_anchor: true,
          realized_since_anchor: 12,
        }),
        row("2026-09-11", { is_today: true, realized: 5, n_priced: 1 }),
      ],
    };
    render(<PnlHeader />);
    const chart = screen.getByRole("img", {
      name: /1 earlier day before the P\/L baseline shown muted$/,
    });
    expect(chart.getAttribute("aria-label")).toContain("2 trading days shown");
    expect(chart.querySelectorAll("rect[data-muted]")).toHaveLength(1);
    expect(screen.getByText(/^Today ·/).getAttribute("title")).toContain(
      "Faint bars",
    );
  });

  it("shows a dash, not a number, when the own total can't be computed", () => {
    accountData = ownAccount({ own_total_pnl: null });
    render(<PnlHeader />);
    const dash = screen.getByText("—");
    expect(dash.getAttribute("title")).toContain("isn't available");
  });

  it("a partial total says it is closed trades only", () => {
    accountData = ownAccount({ own_total_partial: true, own_unrealized_lifetime: null });
    render(<PnlHeader />);
    const title = screen.getByText("+$1,234.50").getAttribute("title") ?? "";
    expect(title).toContain("closed trades only");
  });

  it("broker reconnecting: today is closed trades only and marked", () => {
    accountData = ownAccount({ stale: true, realized_today: 42, bot_today: 42 });
    const { container } = render(<PnlHeader />);
    expect(container.textContent).toContain("Today · +$42.00");
    expect(container.textContent).toContain("reconnecting");
  });

  it("no broker: today comes from today's daily row", () => {
    accountData = { ...ownAccount(), available: false };
    dailyData = {
      available: true,
      mode: "PAPER",
      session_date_et: "2026-09-11",
      sessions: 5,
      days: [row("2026-09-11", { is_today: true, realized: 7, n_priced: 1 })],
    };
    const { container } = render(<PnlHeader />);
    expect(container.textContent).toContain("Today · +$7.00");
  });

  it("an unknown today reads as a dash, never $0.00", () => {
    accountData = { ...ownAccount(), available: false };
    dailyData = undefined;
    const { container } = render(<PnlHeader />);
    expect(container.textContent).toContain("Today · —");
    expect(container.textContent).not.toContain("$0.00");
    const line = screen.getByText(/^Today ·/);
    expect(line.getAttribute("title")).toContain("isn't available");
  });

  it("while the first read is in flight it says it is loading", () => {
    accountExtra = { isLoading: true };
    const { container } = render(<PnlHeader />);
    expect(screen.getByTestId("pnl-header-system-caption").textContent).toBe(
      "This system · loading…",
    );
    expect(screen.getAllByText("—")[0]!.getAttribute("title")).toContain("Loading");
    expect(container.textContent).not.toContain("$0.00");
  });

  it("an older backend without these figures says to restart, not $0", () => {
    accountData = {
      available: true,
      equity: 100,
      baseline: 100,
      total_pnl: 0,
      today_pnl: 0,
      open_positions: 0,
      ts: "x",
    };
    render(<PnlHeader />);
    expect(screen.getByTestId("pnl-header-system-caption").textContent).toBe(
      "This system · restart to update",
    );
    expect(screen.getAllByText("—")[0]!.getAttribute("title")).toContain(
      "newer backend",
    );
  });

  it("the backend not answering keeps the last figures, marked with their time", () => {
    accountData = ownAccount();
    const at = Date.parse("2026-09-11T14:05:00Z");
    accountExtra = { isError: true, dataUpdatedAt: at };
    render(<PnlHeader />);
    const hhmm = new Date(at).toLocaleTimeString([], {
      hour: "2-digit",
      minute: "2-digit",
    });
    expect(screen.getByTestId("pnl-header-system-caption").textContent).toContain(
      `last known ${hhmm}`,
    );
    expect(screen.getByText("+$1,234.50").getAttribute("title")).toContain(
      "Last known figure",
    );
  });

  it("the total says when the app only recorded its baseline, not that it was set", () => {
    accountData = ownAccount({ own_total_anchor_source: "baseline_recorded" });
    render(<PnlHeader />);
    const title = screen.getByText("+$1,234.50").getAttribute("title") ?? "";
    expect(title).toContain("when this app first recorded the account's P/L baseline");
    expect(title).not.toContain("when this account's P/L baseline was set");
  });

  // P.106 — the line is shorter ("Virtual · $105.00 today"); the
  // since-date detail it used to repeat inline lives in the tooltip. What
  // must NOT change: this money is still labelled as not real.
  it("keeps the VIRTUAL validation-book line", () => {
    accountData = ownAccount({
      baseline_realized_today: 105,
      baseline_realized_total: 982,
    });
    const { container } = render(<PnlHeader />);
    expect(container.textContent).toContain("Virtual ·");
    expect(container.textContent).toContain("$105.00 today");
    // The honesty detail is still reachable, just not inline.
    const line = screen.getByTitle(/VIRTUAL — \$0 real risk/);
    expect(line).toBeInTheDocument();
  });

  it("switching the setting to whole account restores the previous header", () => {
    accountData = ownAccount();
    const { container } = render(<PnlHeader />);
    expect(screen.getByTestId("pnl-header-system")).toBeInTheDocument();
    act(() => writePnlScope("account"));
    expect(screen.queryByTestId("pnl-header-system")).not.toBeInTheDocument();
    expect(container.textContent).toContain("Account ·");
    expect(container.textContent).toContain("-$550.79");
  });
});

describe("PnlHeader — Whole account scope (previous view)", () => {
  beforeEach(() => {
    localStorage.setItem(PNL_SCOPE_KEY, "account");
  });

  it("shows account TOTAL as the headline + today's P&L when the broker is live", () => {
    accountData = {
      available: true,
      equity: 103_792.06,
      baseline: 100_000,
      total_pnl: 3_792.06,
      today_pnl: 292.06,
      open_positions: 1,
      ts: "2026-06-16T18:00:00Z",
    };
    render(<PnlHeader />);
    // Headline = total account P&L (+$3,792.06).
    expect(screen.getByText(/\$3,792\.06/)).toBeInTheDocument();
    // Secondary stat = today's P&L, account-framed.
    expect(screen.getByText(/Account ·/)).toBeInTheDocument();
    expect(screen.getByText(/\+\$292\.06 today/)).toBeInTheDocument();
  });

  it("shows a second 'Bot' line = realized + unrealized today, even when the account is flat", () => {
    // P.65 — paper account flat today ($0 equity delta) but the bot has a
    // nonzero realized+unrealized result.
    accountData = {
      available: true,
      equity: 92_620.22,
      baseline: 92_620.22,
      total_pnl: 0,
      today_pnl: 0,
      open_positions: 1,
      realized_today: 250,
      unrealized_open: 90,
      bot_today: 340,
      ts: "x",
    };
    const { container } = render(<PnlHeader />);
    expect(screen.getByText(/Account ·/)).toBeInTheDocument();
    expect(screen.getByText(/Bot ·/)).toBeInTheDocument();
    // fmtMoney owns the sign — exactly one "+", never "++" (P.65 review).
    expect(container.textContent).toContain("+$340.00 today");
    expect(container.textContent).not.toContain("++");
  });

  it("surfaces the VALIDATION book; the Combined line is GONE (P.96)", () => {
    // The operator's real paper account is flat/quiet, but the virtual
    // validation book has +$105 today — it must show, clearly separated.
    // P.96 D — the "Combined" line (real money + VIRTUAL validation money
    // in one figure) was a category error and is removed per the
    // operator's "only per-system" request.
    accountData = {
      available: true,
      equity: 92_069.43,
      baseline: 92_620.22,
      total_pnl: -550.79,
      today_pnl: 0,
      open_positions: 0,
      realized_today: 0,
      unrealized_open: 0,
      bot_today: 0,
      baseline_realized_today: 105,
      baseline_realized_total: 982,
      combined_today: 105,
      ts: "x",
    };
    const { container } = render(<PnlHeader />);
    // Real account headline is the honest −$550.79 (unchanged).
    expect(screen.getByText(/-\$550\.79/)).toBeInTheDocument();
    // The validation-book line surfaces the visible shadow-book trades.
    expect(screen.getByText(/Validation ·/)).toBeInTheDocument();
    expect(screen.getByText(/\(virtual\)/)).toBeInTheDocument();
    expect(container.textContent).toContain("+$105.00 today");
    // P.96 — Combined must NOT render even though the API field exists.
    expect(screen.queryByText(/Combined ·/)).not.toBeInTheDocument();
  });

  it("P.96 — the Bot's own line leads the daily lines; Account is secondary", () => {
    accountData = {
      available: true,
      equity: 84_887.71,
      baseline: 84_887.71,
      total_pnl: 0,
      today_pnl: -113.24,
      open_positions: 1,
      realized_today: 0,
      unrealized_open: 0,
      bot_today: 0,
      own_open_positions: 0,
      shared_key: true,
      ts: "x",
    };
    const { container } = render(<PnlHeader />);
    const text = container.textContent ?? "";
    // The operator's exact scenario: a foreign position on the shared key.
    // Bot reads $0.00 (it holds nothing); the account line still shows the
    // whole-account move, marked as shared.
    expect(text.indexOf("Bot ·")).toBeGreaterThanOrEqual(0);
    expect(text.indexOf("Bot ·")).toBeLessThan(text.indexOf("Account ·"));
    expect(screen.getByText(/\(shared\)/)).toBeInTheDocument();
  });

  it("labels the validation line 'since <date>' when the cutover stamp is present", () => {
    // P.90 C12 — the validation book only counts real-price rows (post the
    // P.73 cutover); the header must say so instead of implying all-time.
    accountData = {
      available: true,
      equity: 92_069.43,
      baseline: 92_620.22,
      total_pnl: -550.79,
      today_pnl: 0,
      open_positions: 0,
      realized_today: 0,
      unrealized_open: 0,
      bot_today: 0,
      baseline_realized_today: 105,
      baseline_realized_total: 982,
      combined_today: 105,
      baseline_since: "2026-07-08T14:00:00+00:00",
      ts: "x",
    };
    const { container } = render(<PnlHeader />);
    // Machine-independent: derive the expected local short date the same
    // way the hook does (P.87 lesson — never hardcode a locale rendering).
    const expected = new Date("2026-07-08T14:00:00+00:00").toLocaleDateString(
      [],
      { month: "short", day: "numeric" },
    );
    expect(container.textContent).toContain(`since ${expected}`);
  });

  it("hides the Validation/Combined lines when there's no baseline P&L", () => {
    accountData = {
      available: true, equity: 100_000, baseline: 100_000, total_pnl: 0,
      today_pnl: 0, open_positions: 0, realized_today: 0, unrealized_open: 0,
      bot_today: 0, ts: "x",
    };
    render(<PnlHeader />);
    expect(screen.queryByText(/Validation ·/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Combined ·/)).not.toBeInTheDocument();
  });

  it("renders the account-equity sparkline when ≥2 points", () => {
    accountData = {
      available: true, equity: 100, baseline: 0, total_pnl: 100,
      today_pnl: 5, open_positions: 0, ts: "x",
    };
    curveData = [
      { ts: "a", bot: 0, spy: 0, qqq: 0 },
      { ts: "b", bot: 50, spy: 0, qqq: 0 },
      { ts: "c", bot: 100, spy: 0, qqq: 0 },
    ];
    render(<PnlHeader />);
    expect(
      screen.getByLabelText("Account equity progression"),
    ).toBeInTheDocument();
  });

  it("falls back to today's KPI combined when no broker is wired", () => {
    accountData = {
      available: false, equity: 0, baseline: 0, total_pnl: 0,
      today_pnl: 0, open_positions: 0, ts: "x",
    };
    kpiData = { realized_pnl: 12.5, unrealized_pnl: 2.5, trades: 3 };
    render(<PnlHeader />);
    expect(screen.getByText(/\$15\.00/)).toBeInTheDocument();
    expect(screen.getByText(/P&L Today · 3 trades/)).toBeInTheDocument();
  });

  it("P.74 — on a transient broker outage shows last-known + reconnecting, NOT a $0 collapse", () => {
    // The confirmed bug: a DNS/network blip made the whole header read $0.
    // Now it keeps the last-known equity headline + a reconnecting marker,
    // and the DB-sourced Bot line stays accurate.
    accountData = {
      available: true,
      stale: true,
      equity: 101_500,
      baseline: 100_000,
      total_pnl: 1_500,
      today_pnl: 0,
      open_positions: 0,
      realized_today: 42,
      bot_today: 42,
      equity_as_of: "2026-07-08T12:39:00Z",
      equity_source: "last_known",
      ts: "2026-07-08T14:56:00Z",
    };
    render(<PnlHeader />);
    // Headline is the last-known total, NOT $0.
    expect(screen.getByText(/\+\$1,500\.00/)).toBeInTheDocument();
    // Reconnecting marker instead of a misleading "$0 today".
    expect(screen.getByText(/last known/)).toBeInTheDocument();
    expect(screen.getByText(/reconnecting/)).toBeInTheDocument();
    // The DB-sourced Bot line is still live + accurate.
    expect(screen.getByText(/\+\$42\.00 today/)).toBeInTheDocument();
  });
});
