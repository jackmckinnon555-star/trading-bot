/**
 * P.45 — DecisionFeed ("LIVE DECISIONS") tests.
 *
 * Regression guard for the bug where the panel showed nothing in DEMO:
 * the bot's actual activity is logged as `BASELINE_STRATEGY_TRADE_*`
 * (the virtual-book runner), but the feed's relevant-prefix list only
 * matched `STRATEGY_` etc. — so every baseline trade was invisible.
 *
 * NOTE: the mock returns a STABLE object reference (the real
 * React-Query hook does too). A fresh object per call would change
 * `audit.data` identity every render → DecisionFeed's effect re-runs
 * → infinite render loop.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen } from "@testing-library/react";

interface AuditItem {
  id: number;
  ts: string;
  action: string;
  user: string;
  payload: Record<string, unknown>;
}

let mockReturn: {
  data: { items: AuditItem[] };
  error: null;
  isLoading: boolean;
};

vi.mock("../../lib/hooks/useAudit", () => ({
  useAuditRecent: () => mockReturn,
}));

import { DecisionFeed, RELEVANT_PREFIXES } from "./DecisionFeed";

function setItems(items: AuditItem[]) {
  // One stable object per test — see file header.
  mockReturn = { data: { items }, error: null, isLoading: false };
}

beforeEach(() => {
  try {
    localStorage.clear();
  } catch {
    /* ignore */
  }
  setItems([]);
});

describe("DecisionFeed", () => {
  it("renders PROCESS_DUPLICATE_LAUNCH as amber, not as a crash", () => {
    // P.104 — a second copy launched on top of a healthy one. The running
    // instance was unaffected, so this must NOT read like the red
    // PROCESS_RESTART_UNEXPECTED row it used to be misreported as.
    setItems([
      {
        id: 99,
        ts: "2026-09-22T20:55:09",
        action: "PROCESS_DUPLICATE_LAUNCH",
        user: "system",
        payload: { cause: "previous_instance_still_running" },
      },
    ]);
    render(<DecisionFeed />);
    expect(screen.getByText(/Duplicate app launch/)).toBeInTheDocument();
    expect(screen.queryByText(/restarted unexpectedly/i)).toBeNull();
  });

  it("matches PROCESS_DUPLICATE_ against the relevant-prefix list", () => {
    // The feed filters on prefixes; PROCESS_RESTART_ would not have matched
    // this action, so it needed its own entry or it would be invisible.
    expect(
      RELEVANT_PREFIXES.some((p) => "PROCESS_DUPLICATE_LAUNCH".startsWith(p)),
    ).toBe(true);
  });

  it("renders STATE_REDIRECTED with the env var that caused it", () => {
    // P.105 C — the app is reading a different machine's database, so the
    // settings on screen (the LIVE toggle included) are not the operator's.
    // Without its own prefix entry this row was invisible entirely.
    expect(
      RELEVANT_PREFIXES.some((p) => "STATE_REDIRECTED".startsWith(p)),
    ).toBe(true);
    setItems([
      {
        id: 101,
        ts: "2026-09-22T12:00:00",
        action: "STATE_REDIRECTED",
        user: "system",
        payload: { env: ["TRA_DATA_DIR"] },
      },
    ]);
    render(<DecisionFeed />);
    expect(screen.getByText(/Running against redirected state/)).toBeInTheDocument();
    expect(screen.getByText(/TRA_DATA_DIR is set/)).toBeInTheDocument();
  });

  it("says an unreadable LIVE toggle is not the operator turning it off", () => {
    // P.105 D — gate 1 fails CLOSED when the persisted toggle cannot be
    // read. That posture is correct; reading like "you disabled LIVE" is not.
    setItems([
      {
        id: 102,
        ts: "2026-09-22T12:01:00",
        action: "LIVE_TRADING_TOGGLE_UNREADABLE",
        user: "system",
        payload: { err: "OperationalError" },
      },
    ]);
    render(<DecisionFeed />);
    expect(screen.getByText(/LIVE toggle unreadable/)).toBeInTheDocument();
    expect(
      screen.getByText(/your saved setting has not been changed/),
    ).toBeInTheDocument();
  });

  it("renders BASELINE_STRATEGY_TRADE_SUBMITTED rows — the DEMO activity", () => {
    setItems([
      {
        id: 1,
        ts: "2026-05-22T13:56:48",
        action: "BASELINE_STRATEGY_TRADE_SUBMITTED",
        user: "system",
        payload: {
          source: "BASELINE",
          strategy_id: "MOMENTUM_DEMO",
          symbol: "NVDA",
          side: "BUY",
          confidence: 0.54,
        },
      },
    ]);
    render(<DecisionFeed />);
    expect(screen.getByText(/Bought NVDA/)).toBeInTheDocument();
    expect(screen.getByText(/baseline book/)).toBeInTheDocument();
  });

  it("renders a BASELINE_BOOK_PAUSED row", () => {
    setItems([
      {
        id: 3,
        ts: "2026-05-22T13:58:53",
        action: "BASELINE_BOOK_PAUSED",
        user: "system",
        payload: { source: "BASELINE", strategy_id: "MOMENTUM_DEMO", dd_pct: 0.2556 },
      },
    ]);
    render(<DecisionFeed />);
    expect(screen.getByText(/Baseline book paused/)).toBeInTheDocument();
  });

  it("renders the ACCOUNT_PNL_BASELINE_RESET row (P.66)", () => {
    setItems([
      {
        id: 9,
        ts: "2026-06-30T15:40:00",
        action: "ACCOUNT_PNL_BASELINE_RESET",
        user: "operator",
        payload: { new_baseline: 92620.22 },
      },
    ]);
    render(<DecisionFeed />);
    expect(screen.getByText(/Total P\/L reset/)).toBeInTheDocument();
    expect(screen.getByText(/new baseline \$92620\.22/)).toBeInTheDocument();
  });

  it("renders a TRADE_OVERRIDE row — executed (P.68.B)", () => {
    setItems([
      {
        id: 11,
        ts: "2026-06-30T16:00:00",
        action: "TRADE_OVERRIDE",
        user: "operator",
        payload: { kind: "HUMAN_SELL", status: "executed", trade_id: 42 },
      },
    ]);
    render(<DecisionFeed />);
    expect(screen.getByText(/Override HUMAN_SELL/)).toBeInTheDocument();
    expect(screen.getByText(/trade #42/)).toBeInTheDocument();
    expect(screen.getByText(/executed/)).toBeInTheDocument();
  });

  it("renders a TRADE_OVERRIDE row — recorded-pending (not executed)", () => {
    setItems([
      {
        id: 12,
        ts: "2026-06-30T16:01:00",
        action: "TRADE_OVERRIDE",
        user: "operator",
        payload: { kind: "STOP_ADJUST", status: "recorded_pending", trade_id: 7 },
      },
    ]);
    render(<DecisionFeed />);
    expect(screen.getByText(/not executed/)).toBeInTheDocument();
  });

  // P.80 — broker-truth fill sync rows. These actions come from the
  // Reconciler recovering fills the dead trade-updates stream never
  // delivered; without the RECONCILED_/TRADE_MARKED_ prefixes + cases the
  // book changes that move the account were invisible in LIVE DECISIONS.
  it("renders RECONCILED_TRADE_CLOSED with the recovered pnl + reason", () => {
    setItems([
      {
        id: 21,
        ts: "2026-07-17T13:51:16",
        action: "RECONCILED_TRADE_CLOSED",
        user: "reconciler",
        payload: {
          trade_id: 123,
          symbol: "AAPL",
          side: "BUY",
          qty: 223,
          entry_price: 333.91,
          exit_price: 331.77,
          pnl: -477.22,
          reason: "STOP",
        },
      },
    ]);
    render(<DecisionFeed />);
    expect(screen.getByText(/Closed AAPL -\$477\.22/)).toBeInTheDocument();
    expect(
      screen.getByText(/recovered from broker order history/)
    ).toBeInTheDocument();
  });

  it("renders RECONCILED_ENTRY_FILL with the real entry price", () => {
    setItems([
      {
        id: 22,
        ts: "2026-07-17T13:45:30",
        action: "RECONCILED_ENTRY_FILL",
        user: "reconciler",
        payload: {
          trade_id: 123,
          symbol: "AAPL",
          side: "BUY",
          qty: 223,
          entry_price: 333.91,
        },
      },
    ]);
    render(<DecisionFeed />);
    expect(
      screen.getByText(/Entry fill confirmed: BUY AAPL @ \$333\.91/)
    ).toBeInTheDocument();
  });

  it("renders RECONCILED_EXTERNAL_FILL as external account activity", () => {
    setItems([
      {
        id: 23,
        ts: "2026-07-13T14:36:52",
        action: "RECONCILED_EXTERNAL_FILL",
        user: "reconciler",
        payload: {
          symbol: "SPY",
          side: "BUY",
          qty: 122,
          price: 752.3,
          order_id: "bot-x",
        },
      },
    ]);
    render(<DecisionFeed />);
    expect(
      screen.getByText(/External account activity: BUY 122 SPY @ \$752\.30/)
    ).toBeInTheDocument();
    expect(
      screen.getByText(/not this bot's decision/)
    ).toBeInTheDocument();
  });

  it("renders RECONCILED_EXTERNAL_FILL with the placing system when known", () => {
    setItems([
      {
        id: 27,
        ts: "2026-08-13T14:10:00",
        action: "RECONCILED_EXTERNAL_FILL",
        user: "reconciler",
        payload: {
          symbol: "MSFT",
          side: "BUY",
          qty: 10,
          price: 500.0,
          order_id: "tra-ab12cd34-x",
          origin_system: "TRA-ab12cd34",
        },
      },
    ]);
    render(<DecisionFeed />);
    expect(screen.getByText(/placed by TRA-ab12cd34/)).toBeInTheDocument();
  });

  it("renders RECONCILED_ORPHAN_READOPTED as a re-adoption warning", () => {
    setItems([
      {
        id: 25,
        ts: "2026-08-13T13:30:00",
        action: "RECONCILED_ORPHAN_READOPTED",
        user: "reconciler",
        payload: {
          trade_id: 152,
          symbol: "LUNR",
          qty: 1055,
        },
      },
    ]);
    render(<DecisionFeed />);
    expect(
      screen.getByText(/Re-adopted 1055 LUNR — broker still held it after a failed close/)
    ).toBeInTheDocument();
    expect(screen.getByText(/will retry the close/)).toBeInTheDocument();
  });

  it("renders TRADE_CLOSE_FAILED as a red failure row", () => {
    setItems([
      {
        id: 26,
        ts: "2026-08-13T13:32:00",
        action: "TRADE_CLOSE_FAILED",
        user: "orchestrator",
        payload: {
          trade_id: 160,
          symbol: "QQQ",
          reason: "MAX_HOLD",
        },
      },
    ]);
    render(<DecisionFeed />);
    expect(
      screen.getByText(/Close FAILED for QQQ — position still live/)
    ).toBeInTheDocument();
    expect(screen.getByText(/retrying every tick · trade #160/)).toBeInTheDocument();
  });

  // P.99 — the alarm for an entry cancel the broker has not confirmed must not
  // claim a live position, and a re-adoption says which door it came through.
  it("renders an unconfirmed entry cancel as an amber row, not a live position", () => {
    setItems([
      {
        id: 27,
        ts: "2026-09-11T19:57:00",
        action: "TRADE_CLOSE_FAILED",
        user: "system",
        payload: {
          trade_id: 181,
          symbol: "IWM",
          reason: "EOD_UNFILLED",
          pending_entry: true,
          note: "check the order at the broker",
        },
      },
    ]);
    render(<DecisionFeed />);
    expect(
      screen.getByText(/Entry cancel unconfirmed for IWM — no fill booked/),
    ).toBeInTheDocument();
    expect(screen.queryByText(/position still live/)).toBeNull();
    expect(screen.getByText(/check the order at the broker · trade #181/)).toBeInTheDocument();
  });

  it("renders a re-adoption from a canceled row as a late entry fill", () => {
    setItems([
      {
        id: 28,
        ts: "2026-09-10T14:05:00",
        action: "RECONCILED_ORPHAN_READOPTED",
        user: "reconciler",
        payload: { trade_id: 173, symbol: "SPY", qty: 173, prior_status: "CANCELED" },
      },
    ]);
    render(<DecisionFeed />);
    expect(
      screen.getByText(/Re-adopted 173 SPY — the entry filled after the book marked it canceled/),
    ).toBeInTheDocument();
  });

  // P.98 C (K4) — a max-hold close from the primary orchestrator names the
  // hold the strategy DESIGNED next to the hold APPLIED to the row, so a
  // horizon the platform (not the design) chose is visible in LIVE DECISIONS.
  it("renders STRATEGY_MAX_HOLD_CLOSED with the designed vs applied hold", () => {
    setItems([
      {
        id: 60,
        ts: "2026-10-01T14:00:00",
        action: "STRATEGY_MAX_HOLD_CLOSED",
        user: "orchestrator",
        payload: {
          trade_id: 42,
          symbol: "SPY",
          strategy_id: "QUALITY_LARGECAP_TILT",
          reason: "MAX_HOLD",
          age_seconds: 31 * 86_400,
          max_hold_seconds_registered: 30 * 86_400,
          max_hold_seconds_applied: 30 * 86_400,
          hold_cap_source: "registered",
          hold_truncated: false,
        },
      },
    ]);
    render(<DecisionFeed />);
    expect(
      screen.getByText("Closed SPY — max hold reached (designed 30d, applied 30d)"),
    ).toBeInTheDocument();
    expect(screen.getByText(/held 31d/)).toBeInTheDocument();
    expect(screen.getByText(/trade #42/)).toBeInTheDocument();
    expect(screen.queryByText(/CAPPED/)).toBeNull();
    expect(screen.queryByText(/System event/)).toBeNull();
  });

  it("notes CAPPED on a max-hold close whose applied hold truncated the design", () => {
    setItems([
      {
        id: 61,
        ts: "2026-10-01T14:05:00",
        action: "STRATEGY_MAX_HOLD_CLOSED",
        user: "orchestrator",
        payload: {
          trade_id: 43,
          symbol: "META",
          strategy_id: "FIFTY_TWO_WEEK_HIGH_XS",
          reason: "MAX_HOLD",
          age_seconds: 35 * 86_400 + 600,
          max_hold_seconds_registered: 126 * 86_400,
          max_hold_seconds_applied: 35 * 86_400,
          hold_cap_source: "platform_cap_multi_day",
          hold_truncated: true,
        },
      },
    ]);
    render(<DecisionFeed />);
    expect(
      screen.getByText("Closed META — max hold reached (designed 126d, applied 35d)"),
    ).toBeInTheDocument();
    expect(screen.getByText(/CAPPED/)).toBeInTheDocument();
  });

  it("renders an unknown registered hold as — on a max-hold close (never the cap)", () => {
    setItems([
      {
        id: 62,
        ts: "2026-10-01T14:10:00",
        action: "STRATEGY_MAX_HOLD_CLOSED",
        user: "orchestrator",
        payload: {
          trade_id: 44,
          symbol: "QQQ",
          strategy_id: "ORB_BREAKOUT",
          reason: "MAX_HOLD",
          age_seconds: 7 * 86_400 + 60,
          max_hold_seconds_registered: null,
          max_hold_seconds_applied: 7 * 86_400,
          hold_cap_source: "tier_default",
          hold_truncated: null,
        },
      },
    ]);
    render(<DecisionFeed />);
    expect(
      screen.getByText("Closed QQQ — max hold reached (designed —, applied 7d)"),
    ).toBeInTheDocument();
    expect(screen.queryByText(/CAPPED/)).toBeNull();
  });

  it("renders TRADE_MARKED_NEVER_FILLED with the broker evidence", () => {
    setItems([
      {
        id: 24,
        ts: "2026-07-17T14:00:00",
        action: "TRADE_MARKED_NEVER_FILLED",
        user: "reconciler",
        payload: {
          trade_id: 130,
          symbol: "LCID",
          order_status: "expired",
          reason: "NEVER_FILLED",
        },
      },
    ]);
    render(<DecisionFeed />);
    expect(
      screen.getByText(/LCID order never filled — canceled/)
    ).toBeInTheDocument();
    expect(screen.getByText(/broker status: expired/)).toBeInTheDocument();
  });

  it("shows the empty state when no relevant rows exist", () => {
    setItems([
      {
        id: 2,
        ts: "2026-05-22T13:00:00",
        action: "ENGINE_START",
        user: "system",
        payload: {},
      },
    ]);
    render(<DecisionFeed />);
    // P.75 (B2) — mode-agnostic, OBSERVING-aware empty state (was a
    // DEMO-specific "First decision within ~30 seconds in DEMO mode").
    expect(screen.getByText(/No decisions logged yet/)).toBeInTheDocument();
  });

  // P.75 (B5) — a strategy self-disabling deserves a real row, not the grey
  // generic default that dropped the reason.
  it("renders STRATEGY_AUTO_DISABLED with the strategy + reason", () => {
    setItems([
      {
        id: 30,
        ts: "2026-07-08T15:00:00",
        action: "STRATEGY_AUTO_DISABLED",
        user: "lifecycle_manager",
        payload: {
          strategy_id: "PAIRS_STAT_ARB",
          reason: "consecutive_loser_kill: 5 losers",
        },
      },
    ]);
    render(<DecisionFeed />);
    // P.78.C4 — strategy ids render via displayNameFor (human name).
    expect(
      screen.getByText(/Pairs Stat-Arb auto-disabled/),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/consecutive_loser_kill: 5 losers/),
    ).toBeInTheDocument();
  });

  // P.99 — the audit logger re-links its chain when another program wrote
  // to the file; the operator sees that as a plain warning row.
  it("renders AUDIT_CHAIN_FOREIGN_WRITE_DETECTED as a warning row", () => {
    setItems([
      {
        id: 31,
        ts: "2026-09-11T15:00:00",
        action: "AUDIT_CHAIN_FOREIGN_WRITE_DETECTED",
        user: "system",
        payload: {
          file: "2026-09.jsonl",
          expected_prev_hash: "a".repeat(64),
          found_file_tail_hash: "b".repeat(64),
        },
      },
    ]);
    render(<DecisionFeed />);
    expect(
      screen.getByText(/Another program wrote to the audit log/),
    ).toBeInTheDocument();
    expect(screen.getByText(/2026-09\.jsonl/)).toBeInTheDocument();
  });

  // P.99 INC-4/5 — restart verdicts and incident resolutions.
  it("renders a Windows-session restart with the outage length", () => {
    setItems([
      {
        id: 32,
        ts: "2026-09-11T15:00:00",
        action: "PROCESS_RESTART_AFTER_OS_SESSION_END",
        user: "system",
        payload: {
          cause: "windows_session_ended",
          outage_s: 11520,
          session_end_kind: "shut down or restart",
        },
      },
    ]);
    render(<DecisionFeed />);
    expect(
      screen.getByText(/Restarted after Windows ended the session/),
    ).toBeInTheDocument();
    expect(screen.getByText(/down 3h 12m/)).toBeInTheDocument();
  });

  it("renders an unexpected restart's cause and an auto-resolved incident", () => {
    setItems([
      {
        id: 33,
        ts: "2026-09-11T15:01:00",
        action: "PROCESS_RESTART_UNEXPECTED",
        user: "system",
        payload: { cause: "pc_restarted_or_lost_power", outage_s: 600 },
      },
      {
        id: 34,
        ts: "2026-09-11T15:02:00",
        action: "INCIDENT_AUTO_RESOLVED",
        user: "system",
        payload: { incident_id: 4, incident_action: "TRADE_CLOSE_FAILED" },
      },
    ]);
    render(<DecisionFeed />);
    expect(screen.getByText(/App restarted unexpectedly/)).toBeInTheDocument();
    expect(
      screen.getByText(/the PC restarted or lost power · down 10m/),
    ).toBeInTheDocument();
    expect(screen.getByText(/Incident closed automatically/)).toBeInTheDocument();
    expect(
      screen.getByText(/trade close failed — the condition cleared/),
    ).toBeInTheDocument();
  });

  it("renders BASELINE_STRATEGY_TRADE_CLOSED — win (green ✓)", () => {
    setItems([
      {
        id: 10,
        ts: "2026-05-26T13:25:53",
        action: "BASELINE_STRATEGY_TRADE_CLOSED",
        user: "baseline",
        payload: {
          source: "BASELINE",
          strategy_id: "MOMENTUM_DEMO",
          symbol: "AAPL",
          side: "BUY",
          pnl: 74.43,
          reason: "TARGET",
        },
      },
    ]);
    render(<DecisionFeed />);
    // P.78.C5 — exit reasons render in plain English (TARGET → "target hit").
    expect(
      screen.getByText(/Closed AAPL \+\$74\.43 \(target hit\)/),
    ).toBeInTheDocument();
  });

  it("renders BASELINE_STRATEGY_TRADE_CLOSED — loss (red ✗)", () => {
    setItems([
      {
        id: 11,
        ts: "2026-05-26T13:26:13",
        action: "BASELINE_STRATEGY_TRADE_CLOSED",
        user: "baseline",
        payload: {
          source: "BASELINE",
          strategy_id: "MOMENTUM_DEMO",
          symbol: "NVDA",
          side: "BUY",
          pnl: -43.61,
          reason: "STOP",
        },
      },
    ]);
    render(<DecisionFeed />);
    expect(
      screen.getByText(/Closed NVDA -\$43\.61 \(stop hit\)/),
    ).toBeInTheDocument();
  });

  it("a baseline trade survives the BUY filter", () => {
    localStorage.setItem("tra:decision-feed-filter", "BUY");
    setItems([
      {
        id: 4,
        ts: "2026-05-22T14:00:00",
        action: "BASELINE_STRATEGY_TRADE_SUBMITTED",
        user: "system",
        payload: { strategy_id: "MOMENTUM_DEMO", symbol: "AAPL", side: "BUY" },
      },
    ]);
    render(<DecisionFeed />);
    expect(screen.getByText(/Bought AAPL/)).toBeInTheDocument();
  });

  // P.48 — the unified report scheduler wrote a cadence's HTML file.
  it("renders REPORT_FILE_WRITTEN with the cadence + filename (📄)", () => {
    setItems([
      {
        id: 5,
        ts: "2026-06-10T17:00:00",
        action: "REPORT_FILE_WRITTEN",
        user: "system",
        payload: {
          cadence: "monthly",
          period_label: "2026-05",
          path: "C:\\Users\\you\\Desktop\\TRA Trading Reports\\monthly\\monthly_2026-05.html",
        },
      },
    ]);
    render(<DecisionFeed />);
    expect(
      screen.getByText(/Report written → monthly 2026-05/),
    ).toBeInTheDocument();
    expect(screen.getByText(/monthly_2026-05\.html/)).toBeInTheDocument();
  });

  // P.74 — "every decision, logged": a placed trade surfaces its own entry
  // rationale (the "why it entered"), not just "via STRAT · conf".
  it("shows the strategy's entry rationale on a placed trade (P.74)", () => {
    setItems([
      {
        id: 20,
        ts: "2026-07-08T14:00:00",
        action: "STRATEGY_TRADE_SUBMITTED",
        user: "system",
        payload: {
          strategy_id: "ORB_BREAKOUT",
          symbol: "SPY",
          side: "BUY",
          trade_id: 501,
          confidence: 0.62,
          rationale: "ORB BUY SPY close=747.77 OR=[746.1,748.9] target=2R",
        },
      },
    ]);
    render(<DecisionFeed />);
    expect(screen.getByText(/Bought SPY/)).toBeInTheDocument();
    expect(
      screen.getByText(/ORB BUY SPY close=747\.77/),
    ).toBeInTheDocument();
  });

  // P.74 / P.76 — a conviction-gate skip means the strategy is LOCKED ($0). It
  // must read as plain English.
  it("humanizes a conviction-gate hold (LOCKED $0)", () => {
    setItems([
      {
        id: 21,
        ts: "2026-07-08T14:01:00",
        action: "STRATEGY_PROPOSAL_SKIPPED",
        user: "system",
        payload: {
          strategy_id: "IBS_REVERSION",
          symbol: "QQQ",
          side: "BUY",
          reason: "conviction_gate: locked — $0 until it (re)proves an edge",
          confidence: 0.55,
        },
      },
    ]);
    render(<DecisionFeed />);
    expect(screen.getByText(/held at \$0/)).toBeInTheDocument();
    expect(screen.getByText(/LOCKED/)).toBeInTheDocument();
  });

  // P.76 — the one-time start-unlocked seed surfaces in the feed.
  it("renders CONVICTION_UNLOCK_SEEDED (strategies unlocked to start trading)", () => {
    setItems([
      {
        id: 40,
        ts: "2026-07-08T15:00:00",
        action: "CONVICTION_UNLOCK_SEEDED",
        user: "system",
        payload: { unlocked: ["MOMENTUM_V2", "PAIRS_STAT_ARB", "IBS_REVERSION"] },
      },
    ]);
    render(<DecisionFeed />);
    expect(
      screen.getByText(/3 strategies unlocked to start trading paper capital/),
    ).toBeInTheDocument();
  });

  it("humanizes superseded-by even with the P.63.D cost suffix (P.74)", () => {
    setItems([
      {
        id: 23,
        ts: "2026-07-08T14:03:00",
        action: "STRATEGY_PROPOSAL_SKIPPED",
        user: "system",
        payload: {
          strategy_id: "MOMENTUM_V2",
          symbol: "NVDA",
          side: "BUY",
          reason: "superseded_by_ORB_BREAKOUT_conf_0.71_cost12bps",
        },
      },
    ]);
    render(<DecisionFeed />);
    expect(
      screen.getByText(/higher conf \(ORB_BREAKOUT @ 0\.71\)/),
    ).toBeInTheDocument();
    expect(screen.getByText(/symbol cost ~12bps/)).toBeInTheDocument();
  });

  // P.78.C4 — an unhandled in-family action must read as a labeled system
  // event, not a bare lowercased enum.
  it("renders an unhandled action as 'System event: …' (title-cased)", () => {
    setItems([
      {
        id: 50,
        ts: "2026-07-14T14:00:00",
        action: "STRATEGY_SOMETHING_NEW",
        user: "system",
        payload: { strategy_id: "MOMENTUM_V2", symbol: "AAPL" },
      },
    ]);
    render(<DecisionFeed />);
    expect(
      screen.getByText(/System event: Strategy Something New/),
    ).toBeInTheDocument();
  });

  // P.78.C5 — a close row with no recorded reason says so in plain English
  // instead of a bare "—".
  it("renders a null close reason as 'no reason recorded'", () => {
    setItems([
      {
        id: 51,
        ts: "2026-07-14T14:01:00",
        action: "BASELINE_STRATEGY_TRADE_CLOSED",
        user: "baseline",
        payload: {
          source: "BASELINE",
          strategy_id: "MOMENTUM_DEMO",
          symbol: "TSLA",
          side: "BUY",
          pnl: 12.5,
          reason: null,
        },
      },
    ]);
    render(<DecisionFeed />);
    expect(
      screen.getByText(/Closed TSLA \+\$12\.50 \(no reason recorded\)/),
    ).toBeInTheDocument();
  });

  it("humanizes a symbol-already-open skip", () => {
    setItems([
      {
        id: 22,
        ts: "2026-07-08T14:02:00",
        action: "STRATEGY_PROPOSAL_SKIPPED",
        user: "system",
        payload: {
          strategy_id: "MOMENTUM_V2",
          symbol: "META",
          side: "BUY",
          reason: "symbol_already_open",
        },
      },
    ]);
    render(<DecisionFeed />);
    expect(
      screen.getByText(/already holding this symbol/),
    ).toBeInTheDocument();
  });
});

describe("DecisionFeed — P.100 real-money rows", () => {
  it("renders an incomplete kill as a failure, not a clean kill", () => {
    setItems([
      {
        id: 90,
        ts: "2026-09-13T14:02:00",
        action: "KILL_SWITCH_INCOMPLETE",
        user: "operator",
        payload: {
          unverified: 2,
          timeouts: 1,
          not_attempted: 1,
          budget_expired: true,
        },
      },
    ]);
    render(<DecisionFeed />);
    expect(screen.getByText(/NOT confirmed flat/)).toBeInTheDocument();
    expect(screen.getByText(/2 unconfirmed/)).toBeInTheDocument();
  });

  it("renders unreadable LIVE daily counters", () => {
    setItems([
      {
        id: 91,
        ts: "2026-09-13T14:03:00",
        action: "LIVE_DAILY_COUNTERS_UNAVAILABLE",
        user: "system",
        payload: { error: "OperationalError", date: "2026-09-13" },
      },
    ]);
    render(<DecisionFeed />);
    expect(screen.getByText(/counters unreadable/)).toBeInTheDocument();
    expect(screen.getByText(/OperationalError/)).toBeInTheDocument();
  });

  it("renders a boot that re-armed real money on a typed override", () => {
    setItems([
      {
        id: 92,
        ts: "2026-09-13T14:04:00",
        action: "LIVE_PROMOTION_OVERRIDE_REPLAYED",
        user: "system",
        payload: { strategy_id: "PAIRS_STAT_ARB" },
      },
    ]);
    render(<DecisionFeed />);
    expect(
      screen.getByText(/PAIRS_STAT_ARB re-armed on a typed override/),
    ).toBeInTheDocument();
  });

  it("renders an override that lapsed while the app was running", () => {
    setItems([
      {
        id: 93,
        ts: "2026-09-13T14:05:00",
        action: "LIVE_PROMOTION_OVERRIDE_EXPIRED",
        user: "system",
        payload: { strategy_id: "PAIRS_STAT_ARB", reasons: ["no_paper_start_date"] },
      },
    ]);
    render(<DecisionFeed />);
    expect(
      screen.getByText(/PAIRS_STAT_ARB stood down — typed override expired/),
    ).toBeInTheDocument();
  });

  it("renders an order and a close whose outcome is unknown", () => {
    setItems([
      {
        id: 94,
        ts: "2026-09-13T14:06:00",
        action: "LIVE_SUBMIT_OUTCOME_UNKNOWN",
        user: "system",
        payload: { symbol: "AAPL", side: "BUY", qty: 12, client_order_id: "tra-x" },
      },
      {
        id: 95,
        ts: "2026-09-13T14:07:00",
        action: "TRADE_CLOSE_OUTCOME_UNKNOWN",
        user: "system",
        payload: { symbol: "MSFT", trade_id: 7, qty: 5 },
      },
    ]);
    render(<DecisionFeed />);
    expect(screen.getByText(/BUY 12 AAPL — order outcome unknown/)).toBeInTheDocument();
    expect(screen.getByText(/Close of MSFT — outcome unknown/)).toBeInTheDocument();
  });

  it("renders a recovered close and a missing arming record (P.100 verification)", () => {
    setItems([
      {
        id: 96,
        ts: "2026-09-14T14:07:00",
        action: "TRADE_CLOSE_OUTCOME_RECOVERED",
        user: "system",
        payload: { symbol: "XYZ", trade_id: 9, qty: 50, exit_price: 20.5, pnl: -12.5 },
      },
      {
        id: 97,
        ts: "2026-09-14T14:08:00",
        action: "LIVE_ARMING_RECORD_MISSING",
        user: "system",
        payload: { strategy_id: "RSI2_REVERSION", reasons: ["paper_days_short"] },
      },
      {
        id: 98,
        ts: "2026-09-14T14:09:00",
        action: "LIVE_SUBMIT_OUTCOME_UNKNOWN",
        user: "system",
        payload: { symbol: "AAPL", side: "BUY", qty: 3 },
      },
    ]);
    render(<DecisionFeed />);
    expect(screen.getByText(/Close of XYZ confirmed at the broker -\$12.50/)).toBeInTheDocument();
    expect(
      screen.getByText(/RSI2_REVERSION stood down — no arming record on file/),
    ).toBeInTheDocument();
    expect(screen.getByText(/held for up to 15 minutes/)).toBeInTheDocument();
  });

  it("surfaces a PAPER submit whose outcome is unknown", () => {
    expect(
      RELEVANT_PREFIXES.some((p) => "SUBMIT_OUTCOME_UNKNOWN".startsWith(p)),
    ).toBe(true);
  });

  it("surfaces LIVE_ rows at all (they matched no prefix before)", () => {
    for (const a of [
      "LIVE_ACCOUNT_BLOCKED",
      "LIVE_BROKER_READ_STALLED",
      "LIVE_VENUE_MISMATCH",
      "LIVE_DAILY_COUNTERS_UNAVAILABLE",
    ]) {
      expect(RELEVANT_PREFIXES.some((p) => a.startsWith(p))).toBe(true);
    }
  });
});
