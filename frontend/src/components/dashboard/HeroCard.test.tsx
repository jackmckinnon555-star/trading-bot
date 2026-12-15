/**
 * P.77.C1 — the money-first hero: "This system is up/down $X today · Bot is OK".
 *
 * P.99 — the hero follows the header's scope switch: this system by default,
 * the whole account when Settings → Header P/L says so. The old fallback that
 * put the bot's own result under a whole-account "today" is gone.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, fireEvent } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { PNL_SCOPE_KEY } from "../../lib/hooks/usePnlScope";
import { HeroCard } from "./HeroCard";

let originalFetch: typeof fetch;

function mockFetch(overrides: {
  account?: Record<string, unknown>;
  health?: Record<string, unknown>;
  accountPending?: boolean;
}) {
  global.fetch = vi.fn((input: RequestInfo | URL) => {
    const url = typeof input === "string" ? input : input.toString();
    let body: unknown = {};
    if (url.includes("/api/analytics/account")) {
      if (overrides.accountPending) return new Promise<Response>(() => {});
      body = {
        available: true,
        equity: 92000,
        baseline: 92620.22,
        total_pnl: -620.22,
        today_pnl: 145.5,
        open_positions: 1,
        realized_today: 100,
        bot_today: 145.5,
        own_open_positions: 1,
        own_total_pnl: 1234.5,
        own_realized_since: 1200,
        own_unrealized_lifetime: 34.5,
        own_total_since: "2026-09-03T14:00:00+00:00",
        own_total_anchor_source: "operator_reset",
        own_total_partial: false,
        own_closed_trades_since: 9,
        today_unrealized_basis: "session_delta",
        ts: new Date().toISOString(),
        ...overrides.account,
      };
    } else if (url.includes("/api/analytics/own-daily-pnl")) {
      body = {
        available: false,
        mode: null,
        session_date_et: "2026-09-11",
        sessions: 20,
        days: [],
      };
    } else if (url.includes("/api/health/summary")) {
      body = {
        status: "ok",
        ts: new Date().toISOString(),
        overall: "green",
        reasons: [],
        engine_running: true,
        paused: false,
        kill_switch_engaged: false,
        breaker_tier: "OK",
        breaker_loss_pct: null,
        strategies_armed: 11,
        errors_1h: 0,
        warnings_1h: 0,
        last_trade_ago_s: null,
        data_source: "live",
        most_recent_bar_age_s: null,
        clock_skew_s: null,
        internet_ok: true,
        internet_last_check: null,
        db_size_mb: 1,
        idle_reason: null,
        idle_detail: null,
        ...overrides.health,
      };
    } else if (url.includes("/api/analytics/kpis")) {
      body = {
        trades: 0,
        wins: 0,
        losses: 0,
        win_rate: 0,
        total_pnl: 0,
        realized_pnl: 0,
        unrealized_pnl: 0,
        avg_win: 0,
        avg_loss: 0,
        profit_factor: 0,
        sharpe: 0,
        max_drawdown_pct: 0,
        avg_slippage_bps: 0,
      };
    }
    return Promise.resolve(
      new Response(JSON.stringify(body), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
  }) as unknown as typeof fetch;
}

beforeEach(() => {
  originalFetch = global.fetch;
});
afterEach(() => {
  global.fetch = originalFetch;
  localStorage.removeItem(PNL_SCOPE_KEY);
});

function withClient(ui: React.ReactNode) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity } },
  });
  return <QueryClientProvider client={qc}>{ui}</QueryClientProvider>;
}

describe("HeroCard — this system (the default)", () => {
  it("says this system is up $X today, with its total since the P/L baseline", async () => {
    mockFetch({});
    render(withClient(<HeroCard />));
    await waitFor(() => {
      const money = screen.getByTestId("hero-money");
      expect(money.textContent).toMatch(/This system is up/);
      expect(money.textContent).toContain("145.50");
    });
    const since = new Date("2026-09-03T14:00:00+00:00").toLocaleDateString([], {
      month: "short",
      day: "numeric",
    });
    const total = screen.getByTestId("hero-total").textContent ?? "";
    expect(total).toContain(`This system since ${since}`);
    expect(total).toContain("+$1,234.50");
    // Never the whole-account figures in this scope.
    expect(total).not.toContain("620.22");
  });

  it("says flat when this system hasn't moved today", async () => {
    mockFetch({ account: { bot_today: 0, today_pnl: 250 } });
    render(withClient(<HeroCard />));
    await waitFor(() => {
      expect(screen.getByTestId("hero-money").textContent).toContain(
        "This system is flat today",
      );
    });
  });

  it("an unknown result reads —, never $0", async () => {
    mockFetch({ account: { available: false } });
    render(withClient(<HeroCard />));
    await waitFor(() => {
      expect(screen.getByTestId("hero-money").textContent).toContain(
        "This system today: —",
      );
    });
    expect(screen.getByTestId("hero-money").getAttribute("title")).toContain(
      "isn't available",
    );
  });

  it("while the first read is in flight it says it is checking", () => {
    mockFetch({ accountPending: true });
    render(withClient(<HeroCard />));
    expect(screen.getByTestId("hero-money").textContent).toContain(
      "Checking this system's P&L",
    );
  });
});

describe("HeroCard — bot health", () => {
  it("says Bot is OK on a green health summary", async () => {
    mockFetch({});
    render(withClient(<HeroCard />));
    await waitFor(() => {
      expect(screen.getByTestId("hero-health").textContent).toContain(
        "Bot is OK",
      );
    });
  });

  it("surfaces the plain-English attention reason when not green", async () => {
    mockFetch({
      health: {
        overall: "amber",
        idle_reason: "market_closed",
        idle_detail: "The market is closed (9:30–16:00 ET weekdays).",
      },
    });
    render(withClient(<HeroCard />));
    await waitFor(() => {
      const health = screen.getByTestId("hero-health");
      expect(health.textContent).toContain("Bot needs attention");
      expect(health.textContent).toContain("market is closed");
    });
  });

  // P.106 — the card used to end at "check the SYSTEM badge", which told the
  // operator to go hunting for a reason the backend had already written.
  it("names the wiring gap instead of pointing at the SYSTEM badge", async () => {
    mockFetch({
      health: {
        overall: "amber",
        reasons: ["wiring_gaps_1"],
        wiring: {
          status: "gaps",
          gaps: 1,
          acknowledged: 2,
          detail: [
            {
              key: "alert_channel_verified",
              label: "a verified alert channel can reach the operator",
              reason:
                "no alert channel has been verified - CRITICAL events reach the dashboard and the audit log only. Settings -> Alerts, then press Test.",
              severity: "amber",
            },
          ],
        },
      },
    });
    render(withClient(<HeroCard />));
    await waitFor(() => {
      const health = screen.getByTestId("hero-health");
      expect(health.textContent).toContain("No alert channel is verified");
      expect(health.textContent).not.toContain("SYSTEM badge");
    });
  });

  it("offers a one-click route to the thing that fixes it", async () => {
    mockFetch({
      health: {
        overall: "amber",
        reasons: ["wiring_gaps_1"],
        wiring: {
          status: "gaps",
          gaps: 1,
          acknowledged: 0,
          detail: [
            {
              key: "alert_channel_verified",
              label: "l",
              reason: "no alert channel has been verified",
              severity: "amber",
            },
          ],
        },
      },
    });
    const opened: unknown[] = [];
    const onOpen = (e: Event) => opened.push((e as CustomEvent).detail);
    window.addEventListener("tra:open-drawer", onOpen);
    render(withClient(<HeroCard />));
    const btn = await screen.findByTestId("hero-health-fix");
    expect(btn.textContent).toBe("Set up alerts");
    fireEvent.click(btn);
    window.removeEventListener("tra:open-drawer", onOpen);
    // P.107 — one event carries BOTH the drawer and the field it should
    // land on; AppFrame re-broadcasts the focus itself. The old form
    // dispatched the drawer, then a 120 ms setTimeout for the focus,
    // which could fire after unmount.
    expect(opened).toEqual([
      { drawer: "settings", focusField: "ntfy_topic" },
    ]);
  });

  it("does not offer a fix button when the bot is healthy", async () => {
    mockFetch({ health: { overall: "green" } });
    render(withClient(<HeroCard />));
    await waitFor(() => {
      expect(screen.getByTestId("hero-health").textContent).toContain(
        "Bot is OK",
      );
    });
    expect(screen.queryByTestId("hero-health-fix")).toBeNull();
  });
});

describe("HeroCard — whole account scope", () => {
  beforeEach(() => {
    localStorage.setItem(PNL_SCOPE_KEY, "account");
  });

  it("says the whole account is up $X today, with the account total", async () => {
    mockFetch({});
    render(withClient(<HeroCard />));
    await waitFor(() => {
      const money = screen.getByTestId("hero-money");
      expect(money.textContent).toMatch(/The whole account is up/);
      expect(money.textContent).toContain("145.50");
    });
    const total = screen.getByTestId("hero-total").textContent ?? "";
    expect(total).toContain("Whole account total");
    expect(total).toContain("-$620.22");
  });

  it("never shows this system's result in the account's place, and marks a shared key", async () => {
    mockFetch({ account: { today_pnl: 0, bot_today: -52.25, shared_key: true } });
    render(withClient(<HeroCard />));
    await waitFor(() => {
      expect(screen.getByTestId("hero-money").textContent).toContain(
        "The whole account is flat today",
      );
    });
    expect(screen.getByTestId("hero-money").textContent).not.toContain("52.25");
    expect(screen.getByTestId("hero-total").textContent).toContain(
      "shared key, includes other installs",
    );
  });
});
