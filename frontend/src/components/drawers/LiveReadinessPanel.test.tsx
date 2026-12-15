/**
 * LiveReadinessPanel (P.91 Batch 6).
 *
 * The tests pin the two properties that make this surface trustworthy:
 *   1. It never renders readiness it cannot prove — a block the backend
 *      reported as unreadable shows "unknown" with the reason, not a number
 *      and not a green pill.
 *   2. The per-strategy verdict is labelled as the paper-consistency gate,
 *      never as an edge claim, and every Sharpe travels with its n.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";

import type { LiveReadiness } from "../../types/liveReadiness";

let data: LiveReadiness | undefined;
let isError = false;
const armMock = vi.fn();
const enableMock = vi.fn();
const clearKillMock = vi.fn();
const startEngineMock = vi.fn();

vi.mock("../../lib/hooks/useLiveReadiness", () => ({
  useLiveReadiness: () => ({ data, isError }),
  useArmToday: () => ({ mutateAsync: armMock }),
  useDisarm: () => ({ mutateAsync: vi.fn() }),
  useSetLiveTradingEnabled: () => ({ mutateAsync: enableMock }),
  useClearKillFlag: () => ({ mutateAsync: clearKillMock }),
  useStartEngine: () => ({ mutateAsync: startEngineMock }),
  useLiveQuiz: () => ({ data: { questions: [] }, isError: false }),
  useSubmitQuiz: () => ({ mutateAsync: vi.fn() }),
}));

import { LiveReadinessPanel } from "./LiveReadinessPanel";

const HONESTY =
  "The per-strategy verdict is a PAPER-CONSISTENCY gate (30 days, 30 " +
  "trades, realized Sharpe >= 0.5x backtest, backtest >= 0.5) — it is NOT " +
  "a claim that a strategy has an edge. Nothing here has cleared the DSR " +
  ">= 0.95 bar. Every Sharpe is shown with its n.";

function base(over: Partial<LiveReadiness> = {}): LiveReadiness {
  return {
    status: "ok",
    mode: "PAPER",
    now: "2026-08-18T18:00:00+00:00",
    cached: false,
    gates: [
      {
        key: "env",
        label: "LIVE trading enabled",
        passing: false,
        hint: "",
        required_for_connect: true,
      },
      {
        key: "key",
        label: "Live key verified",
        passing: false,
        hint: "",
        required_for_connect: true,
      },
      {
        key: "unlock_flag",
        label: "Armed for today",
        passing: false,
        hint: "",
        required_for_connect: false,
      },
    ],
    connect_ready: false,
    orders_ready: false,
    blockers: ["LIVE trading enabled"],
    gates_error: null,
    account: { profile: null, source: "none", as_of: null, error: null },
    limits: { config: null, dollars: null, equity: null, error: null },
    alerts: { ok: false, reason: "alert_channel_unverified" },
    pdt: {
      applies: false,
      rule_active: true,
      equity: null,
      under_25k: false,
      account_type: null,
      pattern_day_trader: false,
      count: null,
      count_source: "unknown",
      headroom: null,
      max_day_trades: 3,
      window: "5 rolling business days",
    },
    strategies: [],
    enabled_live_count: 0,
    migration_note: null,
    honesty_note: HONESTY,
    ...over,
  };
}

beforeEach(() => {
  data = base();
  isError = false;
  armMock.mockReset();
  enableMock.mockReset();
  clearKillMock.mockReset();
  startEngineMock.mockReset();
});

/**
 * P.106 — the panel leads with the numbered setup path; the seven raw
 * checks and the account/limits/PDT/alert blocks are one click away so the
 * path is what an operator sees first. These open them.
 */
function openAllChecks() {
  fireEvent.click(screen.getByRole("button", { name: /safety checks/i }));
}
function openDetails() {
  fireEvent.click(
    screen.getByRole("button", { name: /Account, limits and day-trade rules/i }),
  );
}

describe("LiveReadinessPanel", () => {
  // P.107 — the pills are SCOPED by mode. In a PAPER session an
  // unscoped green "ORDERS ARMED" is the most misreadable string on
  // this surface, and an unscoped red "CANNOT CONNECT" makes a
  // healthy paper session look broken. Both now name what they judge.
  it("scopes the readiness pills to LIVE while running PAPER", () => {
    render(<LiveReadinessPanel />);
    expect(screen.getByText("LIVE: NOT READY")).toBeTruthy();
    expect(screen.getByText("LIVE: ORDERS BLOCKED")).toBeTruthy();
    expect(
      screen.getByTestId("readiness-mode-scope").textContent,
    ).toMatch(/nothing on this panel is trading real money yet/i);
  });

  it("keeps connect-ready and orders-armed as separate answers", () => {
    data = base({
      gates: base().gates.map((g) =>
        g.key === "unlock_flag" ? g : { ...g, passing: true },
      ),
      connect_ready: true,
      orders_ready: false,
    });
    render(<LiveReadinessPanel />);
    openAllChecks();
    expect(screen.getByText("LIVE: READY TO CONNECT")).toBeTruthy();
    expect(screen.getByText("LIVE: ORDERS BLOCKED")).toBeTruthy();
    // and says why the daily gate is different
    expect(
      screen.getByText(/Needed for every real-money order — not to connect/i),
    ).toBeTruthy();
  });

  it("renders an unreadable account as unknown with the reason, not zero", () => {
    data = base({
      account: {
        profile: null,
        source: "none",
        as_of: null,
        error: "TimeoutError",
      },
    });
    render(<LiveReadinessPanel />);
    openDetails();
    expect(screen.getByText(/broker read failed \(TimeoutError\)/i)).toBeTruthy();
    expect(screen.queryByText("$0.00")).toBeNull();
  });

  it("labels a persisted profile as a snapshot, not a live read", () => {
    data = base({
      account: {
        profile: {
          account_last4: "9911",
          status: "ACTIVE",
          equity: 9812.44,
          pattern_day_trader: false,
          daytrade_count: 1,
          multiplier: 2,
          account_type: "margin",
          shorting_enabled: true,
          options_approved_level: null,
          options_trading_level: null,
        },
        source: "verified_snapshot",
        as_of: "2026-08-01T10:00:00+00:00",
        error: null,
      },
    });
    render(<LiveReadinessPanel />);
    openDetails();
    expect(screen.getByText(/not a live read/i)).toBeTruthy();
  });

  it("shows limits in dollars when equity is known", () => {
    data = base({
      limits: {
        config: {},
        dollars: {
          equity: 10_000,
          max_position_value: 500,
          max_daily_dollar_risk: 100,
        },
        equity: 10_000,
        error: null,
      },
    });
    render(<LiveReadinessPanel />);
    openDetails();
    // A CAP is not a P&L: it must render unsigned ("$500.00"), never the
    // signed "+$500.00" that fmtMoney produces for gains.
    const { textContent } = document.body;
    expect(textContent).toContain("Max position $500.00");
    expect(textContent).toContain("max daily risk $100.00");
    expect(textContent).not.toContain("+$500.00");
  });

  it("reports PDT headroom only when the rule actually binds", () => {
    data = base({
      pdt: {
        ...base().pdt,
        applies: true,
        under_25k: true,
        account_type: "margin",
        equity: 9_000,
        count: 2,
        count_source: "broker",
        headroom: 1,
      },
    });
    render(<LiveReadinessPanel />);
    openDetails();
    expect(screen.getByText(/1 of 3 day trades left/i)).toBeTruthy();
  });

  it("says the alert channel is unverified rather than implying it is fine", () => {
    render(<LiveReadinessPanel />);
    openDetails();
    expect(screen.getByText(/Not verified/i)).toBeTruthy();
    expect(
      screen.getByText(/cannot be enabled in LIVE until an alert channel/i),
    ).toBeTruthy();
  });

  it("carries the honesty note with the strategy list", () => {
    data = base({
      strategies: [
        {
          strategy_id: "ORB_BREAKOUT",
          timeframe: "INTRADAY",
          sleeve_pct: 0.08,
          requires_shorting: false,
          requires_options_routing: false,
          enabled: false,
          ramp: null,
          verdict: {
            strategy_id: "ORB_BREAKOUT",
            structural_blockers: [],
            gate: { allowed: false, reasons: ["insufficient_paper_days: 4"] },
            // Mirrors promotion_inputs.record_summary() EXACTLY. The old
            // fixture invented a flat shape, which is why the panel's
            // "no record" false negative survived review.
            record: {
              paper: { n: 31, realized_sharpe_per_trade: 0.41, total_pnl: 812.5 },
              backtest: { sharpe_net: 1.2, dsr: 0.42, verdict: "NO_EDGE" },
            },
            can_enable_without_override: false,
          },
        },
      ],
    });
    render(<LiveReadinessPanel />);
    fireEvent.click(screen.getByRole("button", { name: /Strategies/i }));
    expect(screen.getByText(/n=31/)).toBeTruthy();
    // the per-trade Sharpe must not be relabelled as annualized
    expect(screen.getByText(/per trade, n=31/)).toBeTruthy();
    expect(document.body.textContent).not.toContain("annualized, n=31");
    // P.107 — the raw identifier used to be printed at the operator.
    // It now goes through the shared plain-English table.
    expect(screen.queryByText(/insufficient_paper_days/)).toBeNull();
    expect(
      screen.getByText(/fewer than 30 days of PAPER history/i),
    ).toBeTruthy();
    expect(screen.getByText(/PAPER-CONSISTENCY gate/i)).toBeTruthy();
    expect(screen.getByText(/NOT a claim that a strategy has an edge/i)).toBeTruthy();
  });

  it("marks a structurally refused strategy REFUSED with the reason", () => {
    data = base({
      strategies: [
        {
          strategy_id: "PAIRS_STAT_ARB",
          timeframe: "MULTI_DAY",
          sleeve_pct: 0.08,
          requires_shorting: true,
          requires_options_routing: false,
          enabled: false,
          ramp: null,
          verdict: {
            strategy_id: "PAIRS_STAT_ARB",
            structural_blockers: ["requires_shorting: LIVE is long-only"],
            gate: {},
            record: {},
          },
        },
      ],
    });
    render(<LiveReadinessPanel />);
    fireEvent.click(screen.getByRole("button", { name: /Strategies/i }));
    expect(screen.getByText("REFUSED")).toBeTruthy();
    expect(screen.getByText(/LIVE is long-only/)).toBeTruthy();
  });

  it("never claims readiness when the report itself failed", () => {
    data = undefined;
    isError = true;
    render(<LiveReadinessPanel />);
    expect(screen.getByRole("alert").textContent).toMatch(
      /Nothing is armed while this is unknown/i,
    );
    expect(screen.queryByText(/READY TO CONNECT/)).toBeNull();
  });

  // ─────────────────────────── P.105 ───────────────────────────

  it("keeps the gates on screen when a LATER poll fails", () => {
    // P.105 E — a transient 503 used to replace the whole checklist (and
    // therefore the Enable button) with one red sentence. Losing the ability
    // to enable LIVE because one poll failed is the opposite of "activatable
    // in-app"; the last known answer plus a staleness marker is honest.
    isError = true; // data still present from beforeEach
    render(<LiveReadinessPanel />);
    // P.106 — the setup path (and therefore the way forward) must still be
    // on screen; before, one failed poll replaced the whole panel.
    expect(screen.getByTestId("setup-step-enable")).toBeTruthy();
    expect(screen.getByRole("button", { name: /Turn on/i })).toBeTruthy();
    expect(screen.getByText(/showing the last known readiness/i)).toBeTruthy();
    expect(document.body.textContent).not.toContain(
      "Nothing is armed while this is unknown",
    );
  });

  it("renders an unreadable gate as an ERROR, not as a TODO", () => {
    // P.105 D — "the toggle could not be read" and "you never enabled it"
    // both fail closed, and rendering them identically is how an operator
    // concludes the setting reverted itself.
    data = base({
      gates: base().gates.map((g) =>
        g.key === "env"
          ? { ...g, unreadable: true, detail: "could not be read (OperationalError)" }
          : g,
      ),
      live_toggle_unreadable: { err: "OperationalError", at: "2026-09-22T12:00:00Z" },
    });
    render(<LiveReadinessPanel />);
    openAllChecks();
    expect(screen.getByText("ERROR")).toBeTruthy();
    expect(
      screen.getByTestId("readiness-toggle-unreadable").textContent,
    ).toMatch(/has not been changed/i);
  });

  it("warns when the app is reading redirected state", () => {
    // P.105 C — TRA_DATA_DIR / DATABASE_URL detach a packaged build from the
    // database the operator saved their LIVE settings in. The resulting
    // virgin gates must not be presented as the truth.
    data = base({
      state_redirect_note:
        "Running against redirected state — TRA_DATA_DIR is set, so all app " +
        "state is being read from somewhere other than this machine's " +
        "normal location.",
    });
    render(<LiveReadinessPanel />);
    expect(
      screen.getByTestId("readiness-state-redirect").textContent,
    ).toMatch(/redirected state/i);
  });

  it("does not offer Turn off when something outside the app enabled LIVE", () => {
    // P.105 review (critic) — `settings.live_trading_enabled` is filled from
    // the environment or a .env file, and writing the in-app toggle off
    // leaves the gate green. A button that silently fails to close the
    // real-money master switch is worse than no button.
    data = base({
      gates: base().gates.map((g) =>
        g.key === "env"
          ? { ...g, passing: true, source: "env", detail: "enabled outside the app (environment)" }
          : g,
      ),
    });
    render(<LiveReadinessPanel />);
    openAllChecks();
    expect(screen.queryByRole("button", { name: /Turn off/i })).toBeNull();
    expect(screen.getByText(/enabled outside the app/i)).toBeTruthy();
  });

  it("does offer Turn off when the in-app toggle is what enabled LIVE", () => {
    data = base({
      gates: base().gates.map((g) =>
        g.key === "env" ? { ...g, passing: true, source: "toggle" } : g,
      ),
    });
    render(<LiveReadinessPanel />);
    openAllChecks();
    expect(screen.getByRole("button", { name: /Turn off/i })).toBeTruthy();
  });

  it("offers a fix action for an engaged engine kill, behind a confirm", () => {
    // P.105 F — gate 7 was the one gate that rendered with no button.
    data = base({
      gates: [
        ...base().gates,
        {
          key: "engine_kill",
          label: "Engine kill switch not engaged",
          passing: false,
          hint: "",
          required_for_connect: false,
        },
      ],
    });
    render(<LiveReadinessPanel />);
    openAllChecks();
    fireEvent.click(screen.getByRole("button", { name: /Start engine/i }));
    expect(startEngineMock).not.toHaveBeenCalled();
    expect(screen.getByText(/Start the engine\?/i)).toBeTruthy();
  });

  it("arms for today from the gate row", () => {
    render(<LiveReadinessPanel />);
    openAllChecks();
    fireEvent.click(screen.getByRole("button", { name: /Arm for today/i }));
    expect(armMock).toHaveBeenCalled();
  });

  it("offers to clear a failing kill flag, behind a confirm", () => {
    // P.91 Batch 6 — folded in from the deleted LiveLockStatus panel: the
    // readiness surface is now the only place this flag is cleared, and the
    // clear must not fire straight off the gate row.
    data = base({
      gates: [
        ...base().gates,
        {
          key: "kill_flag",
          label: "No active kill flag",
          passing: false,
          hint: "",
          required_for_connect: true,
        },
      ],
    });
    render(<LiveReadinessPanel />);
    openAllChecks();
    fireEvent.click(screen.getByRole("button", { name: /Clear kill flag/i }));
    expect(clearKillMock).not.toHaveBeenCalled();
    expect(screen.getByText(/Clear the kill flag\?/i)).toBeTruthy();
  });

  it("requires the typed phrase before enabling real-money trading", () => {
    render(<LiveReadinessPanel />);
    // P.106 — step 1 of the setup path is the primary route now.
    fireEvent.click(screen.getByRole("button", { name: /Turn on/i }));
    // The confirm modal is open but must NOT have fired the mutation yet.
    expect(screen.getByText(/Enable real-money trading/i)).toBeTruthy();
    expect(enableMock).not.toHaveBeenCalled();
  });

  // ─────────────────────────── P.96 B2 ───────────────────────────

  it("P.96 — renders the blockers summary line while orders are blocked", () => {
    // `blockers` was fetched, typed, and thrown away; the operator had to
    // reconstruct "what is stopping me" by eye from six gate rows.
    data = base({
      blockers: ["LIVE trading enabled", "LIVE account key saved + verified"],
    });
    render(<LiveReadinessPanel />);
    openAllChecks();
    const line = screen.getByTestId("readiness-blockers");
    expect(line.textContent).toContain("Blocking:");
    expect(line.textContent).toContain("LIVE trading enabled");
    expect(line.textContent).toContain("LIVE account key saved + verified");
  });

  it("P.96 — hides the blockers line once orders are armed", () => {
    data = base({
      gates: base().gates.map((g) => ({ ...g, passing: true })),
      connect_ready: true,
      orders_ready: true,
      blockers: [],
    });
    render(<LiveReadinessPanel />);
    openAllChecks();
    expect(screen.queryByTestId("readiness-blockers")).toBeNull();
  });

  it("P.107 — the account gate waits on the LIVE key instead of offering a re-test", () => {
    // "Re-test the LIVE key" asserts there is something to re-test. With
    // no LIVE key ever saved, pressing it scrolled to an empty password
    // field — a button that looks broken. This gate is ANSWERED BY THE
    // BROKER when the key is verified; until then there is nothing to do.
    data = base({
      gates: [
        ...base().gates,
        {
          key: "account",
          label: "Live account usable (ACTIVE, not blocked)",
          passing: false,
          hint: "The broker must report the live account ACTIVE.",
          required_for_connect: true,
        },
      ],
    });
    render(<LiveReadinessPanel />);
    openAllChecks();
    expect(screen.getByTestId("account-waits-on-key").textContent).toMatch(
      /Waiting on the LIVE key check above/i,
    );
    expect(
      screen.queryByRole("button", { name: /Re-test the LIVE key/i }),
    ).toBeNull();
    // ...and the hint stops describing broker conditions the operator
    // cannot influence.
    expect(
      screen.getByText(/answered by your broker when the LIVE key above is verified/i),
    ).toBeTruthy();
  });

  it("P.96 — once the LIVE key passes, the account gate offers the re-test", () => {
    // The probe stamp expires after 24h, so a setup done yesterday shows
    // this gate red with no operator mistake. THEN "Re-test" is the honest
    // action, and it focuses the LIVE key field.
    data = base({
      gates: [
        ...base().gates.map((g) => (g.key === "key" ? { ...g, passing: true } : g)),
        {
          key: "account",
          label: "Live account usable (ACTIVE, not blocked)",
          passing: false,
          hint: "",
          required_for_connect: true,
        },
      ],
    });
    const seen: string[] = [];
    const onFocus = (e: Event) => seen.push(String((e as CustomEvent).detail));
    window.addEventListener("tra:settings-focus", onFocus);
    try {
      render(<LiveReadinessPanel />);
      openAllChecks();
      fireEvent.click(
        screen.getByRole("button", { name: /Re-test the LIVE key/i }),
      );
      expect(seen).toContain("alpaca_live_key");
    } finally {
      window.removeEventListener("tra:settings-focus", onFocus);
    }
  });
});

/**
 * P.106 — the setup PATH.
 *
 * The seven checks are evaluated in a fixed order that has nothing to do
 * with the order a person does them in, two of them are satisfied by a
 * single action, two are "nothing is wrong" states rather than tasks, and
 * the one thing that stops you at the very end — a verified alert channel —
 * is not a check at all. As a flat list of seven equal rows the operator
 * could not tell what to do first. These pin that the path stays honest:
 * a step is done ONLY when the evaluator says its check passes, and the
 * two safety gates never appear as tasks to tick off.
 *
 * (Restored in P.107 after an editing mistake deleted the block — the
 * component's `setup-progress` / `setup-blocked-*` / `setup-complete-note`
 * surfaces were left with no coverage.)
 */
describe("LiveReadinessPanel — the setup path", () => {
  const ALL_STEPS = ["enable", "quiz", "key", "alerts", "mode", "arm"];

  function gatesAllPassing() {
    return [
      "env",
      "key",
      "quiz",
      "kill_flag",
      "account",
      "engine_kill",
      "unlock_flag",
    ].map((key) => ({
      key,
      label: key,
      passing: true,
      hint: "",
      required_for_connect: key !== "unlock_flag",
    }));
  }

  it("renders every step, with progress counted from the gates", () => {
    render(<LiveReadinessPanel />);
    for (const id of ALL_STEPS) {
      expect(screen.getByTestId(`setup-step-${id}`)).toBeTruthy();
    }
    // base(): nothing passes, so nothing is done.
    expect(screen.getByTestId("setup-progress").textContent).toMatch(
      new RegExp(`0 of ${ALL_STEPS.length} done`),
    );
  });

  it("shows exactly one current step — the first unfinished one", () => {
    data = base({
      gates: base().gates.map((g) =>
        g.key === "env" ? { ...g, passing: true } : g,
      ),
    });
    render(<LiveReadinessPanel />);
    expect(screen.getByTestId("setup-step-enable")).toHaveAttribute(
      "data-state",
      "done",
    );
    const current = ALL_STEPS.filter(
      (id) =>
        screen.getByTestId(`setup-step-${id}`).getAttribute("data-state") ===
        "current",
    );
    expect(current).toEqual(["quiz"]);
  });

  it("marks the key step done only when the ACCOUNT check passes too", () => {
    // One press of "Test connection" satisfies two checks; the step is not
    // finished until the broker has actually answered.
    data = base({
      gates: [
        ...base().gates.map((g) => (g.key === "key" ? { ...g, passing: true } : g)),
        {
          key: "account",
          label: "Live account usable",
          passing: false,
          hint: "",
          required_for_connect: true,
        },
      ],
    });
    render(<LiveReadinessPanel />);
    expect(screen.getByTestId("setup-step-key")).not.toHaveAttribute(
      "data-state",
      "done",
    );
  });

  it("drives the alerts step from the alert channel, not from a gate", () => {
    // It is not one of the seven checks — but no strategy can be armed in
    // LIVE without it, so leaving it out stops the operator at the end.
    data = base({ alerts: { ok: true, channel: "ntfy" } });
    render(<LiveReadinessPanel />);
    expect(screen.getByTestId("setup-step-alerts")).toHaveAttribute(
      "data-state",
      "done",
    );
  });

  it("renders a failing safety gate as a STOP, never as a step", () => {
    // kill_flag and engine_kill are "nothing has gone wrong" states. A
    // numbered step implies an action to take; the honest rendering is a
    // banner saying trading is stopped.
    data = base({
      gates: [
        ...base().gates,
        {
          key: "kill_flag",
          label: "No daily-loss kill flag",
          passing: false,
          detail: "tier=KILL_24H reason=daily loss -7.2%",
          hint: "",
          required_for_connect: true,
        },
      ],
    });
    render(<LiveReadinessPanel />);
    const stop = screen.getByTestId("setup-blocked-kill_flag");
    expect(stop.textContent).toMatch(/Stopped/i);
    expect(stop.textContent).toMatch(/KILL_24H/);
    // and it is NOT one of the numbered steps
    expect(screen.queryByTestId("setup-step-kill_flag")).toBeNull();
  });

  it("marks the mode step done from the running mode, not a gate", () => {
    // Switching to LIVE is the step that connects the real account,
    // and no gate reports it — the readiness payload's own `mode` does.
    data = base({ mode: "LIVE" });
    render(<LiveReadinessPanel />);
    expect(screen.getByTestId("setup-step-mode")).toHaveAttribute(
      "data-state",
      "done",
    );
  });

  it("ends with an honest terminal note once every step is done", () => {
    // A checklist with no ending leaves the operator unsure they finished —
    // and "setup complete" must not read as "it is trading".
    data = base({
      mode: "LIVE",
      gates: gatesAllPassing(),
      connect_ready: true,
      orders_ready: true,
      blockers: [],
      alerts: { ok: true, channel: "ntfy" },
    });
    render(<LiveReadinessPanel />);
    expect(screen.getByTestId("setup-progress").textContent).toMatch(
      new RegExp(`${ALL_STEPS.length} of ${ALL_STEPS.length} done`),
    );
    const note = screen.getByTestId("setup-complete-note").textContent ?? "";
    expect(note).toMatch(/every strategy starts switched off in LIVE/i);
    expect(note).toMatch(/typed override/i);
  });
});
