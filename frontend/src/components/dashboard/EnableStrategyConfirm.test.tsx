/**
 * P.91 Batch 4 — EnableStrategyConfirm in LIVE is THE real-money arming
 * surface: it renders the paper-consistency verdict (criteria pass/fail
 * with `n`), the ramp week-1 size in $, requires the operator to TYPE the
 * strategy id to override a failing gate, and POSTs `{confirm, override,
 * typed}`. Outside LIVE it keeps its historical one-click behaviour.
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";

import type { PromotionVerdict } from "../../types/strategies";

const state = vi.hoisted(() => ({
  mode: "LIVE" as string,
  verdict: null as PromotionVerdict | null,
  loading: false,
  equity: 12_000 as number | null,
  posts: [] as Array<{ path: string; body: unknown }>,
  postImpl: null as null | ((path: string, body: unknown) => Promise<unknown>),
}));

vi.mock("../../lib/hooks/useMode", () => ({
  useMode: () => ({ data: { current: state.mode } }),
}));
vi.mock("../../lib/hooks/useAccount", () => ({
  useAccount: () => ({ data: state.equity == null ? undefined : { equity: state.equity } }),
}));
vi.mock("../../lib/hooks/useStrategies", () => ({
  usePromotionVerdict: (_id: string | null, enabled: boolean) => ({
    data: enabled ? state.verdict : undefined,
    isLoading: enabled ? state.loading : false,
    error: null,
  }),
}));
vi.mock("../../lib/api", async () => {
  const actual = await vi.importActual<typeof import("../../lib/api")>("../../lib/api");
  return {
    ...actual,
    api: {
      ...actual.api,
      post: async (path: string, body?: unknown) => {
        state.posts.push({ path, body });
        if (state.postImpl) return state.postImpl(path, body);
        return { ok: true };
      },
    },
  };
});

import { EnableStrategyConfirm } from "./EnableStrategyConfirm";
import { ApiClientError } from "../../lib/api";

function mkVerdict(over: Partial<PromotionVerdict> = {}): PromotionVerdict {
  return {
    strategy_id: "RSI2_REVERSION",
    mode: "LIVE",
    registered: true,
    enabled: false,
    structural_blockers: [],
    alert: {
      ok: true, channel: "slack", verified_at: "2026-08-17T00:00:00+00:00", age_days: 1.0,
      configured: { slack: true, email: false, ntfy: false }, reason: null, max_age_days: 7,
    },
    gate: {
      allowed: false,
      // P.100 P0.6 — the REAL reason format: detail after ": ", never in
      // parentheses. The old fixture used "(12<30)", which is why the
      // browser's split-on-"(" looked like it worked.
      reasons: ["insufficient_paper_trades: 12 < 30", "no_backtest_sharpe_recorded"],
      reason_codes: ["insufficient_paper_trades", "no_backtest_sharpe_recorded"],
      criteria: [
        { key: "paper_days", label: "At least 30 days of paper trading",
          status: "pass", code: null, detail: null, blocking: false },
        { key: "paper_trades", label: "At least 30 closed paper trades",
          status: "fail", code: "insufficient_paper_trades",
          detail: "insufficient_paper_trades: 12 < 30", blocking: true },
        { key: "backtest_sharpe", label: "A recorded backtest Sharpe of 0.5 or better, net of costs",
          status: "fail", code: "no_backtest_sharpe_recorded",
          detail: "no_backtest_sharpe_recorded", blocking: true },
        { key: "realized_vs_backtest", label: "Realized results hold up against the backtest (at least half)",
          status: "not_evaluated", code: null, detail: "not evaluated (no data)", blocking: false },
        { key: "slippage", label: "Realized slippage within 1.25x the backtest estimate",
          status: "not_evaluated", code: null, detail: "not evaluated (no data)", blocking: false },
        { key: "no_breaker_fires", label: "No daily-loss breaker fires in the last 30 days",
          status: "pass", code: null, detail: null, blocking: false },
        { key: "record_recency", label: "The paper record is recent (last exit within 45 days)",
          status: "not_evaluated", code: null, detail: "not evaluated (no data)", blocking: false },
      ],
      realized_sharpe: 0.31, backtest_sharpe: null, paper_days: 41, paper_trades: 12,
    },
    gate_label: "paper-consistency gate (30d / 30 trades / realized ≥ 0.5× backtest / backtest ≥ 0.5) — not an edge claim",
    record: {
      paper: { n: 12, first_entry: null, last_exit: null, total_pnl: 88.1,
               realized_sharpe_per_trade: 0.31, realized_slippage_bps_p50: 4.0 },
      backtest: null,
    },
    ramp: { week1_pct: 0.0025, current_pct: 0.0 },
    inputs: {
      paper_start_date: "2026-07-07T14:00:00+00:00", paper_trades_count: 12,
      realized_sharpe: 0.31, realized_slippage_bps_p50: 4.0, backtest_sharpe: null,
      backtest_slippage_bps_estimate: null, breaker_fires_in_window: 0,
      realized_sharpe_annualized: null, paper_last_exit: null,
    },
    can_enable_without_override: false,
    ...over,
  };
}

beforeEach(() => {
  state.mode = "LIVE";
  state.verdict = mkVerdict();
  state.loading = false;
  state.equity = 12_000;
  state.posts = [];
  state.postImpl = null;
});

describe("EnableStrategyConfirm — LIVE", () => {
  it("renders the verdict criteria with n, the honest gate label, and the week-1 $", () => {
    render(<EnableStrategyConfirm strategyId="RSI2_REVERSION" onClose={() => {}} />);
    expect(screen.getByTestId("live-verdict")).toBeTruthy();
    expect(screen.getByText(/NOT MET/)).toBeTruthy();
    expect(screen.getByText(/not an edge claim/)).toBeTruthy();
    // n next to the realized figure + the trade count
    expect(screen.getByText(/\(n=12\)/)).toBeTruthy();
    expect(screen.getByText(/n=12$/)).toBeTruthy();
    // P.100 P0.6 — THE regression: a FAILING criterion must render as a
    // failure. Before this, every detailed reason missed its lookup and
    // drew a green tick beside the "NOT MET" banner.
    expect(screen.getByTestId("criterion-paper_trades").dataset.status).toBe("fail");
    expect(screen.getByTestId("criterion-backtest_sharpe").dataset.status).toBe("fail");
    // ...and a criterion that CANNOT be judged is neither tick nor cross.
    expect(screen.getByTestId("criterion-slippage").dataset.status).toBe("not_evaluated");
    expect(screen.getByTestId("criterion-record_recency").dataset.status).toBe("not_evaluated");
    // All seven are shown (the old screen rendered six).
    expect(screen.getAllByTestId(/^criterion-/).length).toBe(7);
    // week-1 = 0.25% × $12,000 = $30 per trade
    expect(screen.getByText(/0\.25%/)).toBeTruthy();
    expect(screen.getByText(/\$30\.00/)).toBeTruthy();
    // failing gate → override block with the typed input, primary disabled
    expect(screen.getByTestId("override-block")).toBeTruthy();
    const btn = screen.getByRole("button", { name: /OVERRIDE GATE & ARM REAL MONEY/i });
    expect((btn as HTMLButtonElement).disabled).toBe(true);
    // never says "proven"
    expect(screen.queryByText(/proven/i)).toBeNull();
  });

  it("failing gate: typing the exact id enables the override and POSTs {confirm, override, typed}", async () => {
    const onSuccess = vi.fn();
    const onClose = vi.fn();
    render(<EnableStrategyConfirm strategyId="RSI2_REVERSION" onClose={onClose} onSuccess={onSuccess} />);
    const input = screen.getByLabelText(/Type RSI2_REVERSION to override/i) as HTMLInputElement;
    fireEvent.change(input, { target: { value: "rsi2" } });
    const btn = screen.getByRole("button", { name: /OVERRIDE GATE & ARM REAL MONEY/i }) as HTMLButtonElement;
    expect(btn.disabled).toBe(true);
    fireEvent.change(input, { target: { value: "RSI2_REVERSION" } });
    expect(btn.disabled).toBe(false);
    fireEvent.change(screen.getByLabelText(/Override note/i), { target: { value: "ok" } });
    fireEvent.click(btn);
    await waitFor(() => expect(state.posts.length).toBe(1));
    expect(state.posts[0]?.path).toBe("/api/strategies/RSI2_REVERSION/enable");
    expect(state.posts[0]?.body).toEqual({
      confirm: true, override: true, typed: "RSI2_REVERSION", note: "ok",
    });
    await waitFor(() => expect(onSuccess).toHaveBeenCalled());
    expect(onClose).toHaveBeenCalled();
  });

  it("gate allowed: no override block, POSTs {confirm:true, override:false}", async () => {
    state.verdict = mkVerdict({
      gate: { allowed: true, reasons: [], realized_sharpe: 0.6, backtest_sharpe: 0.8,
              paper_days: 45, paper_trades: 40 },
      can_enable_without_override: true,
    });
    render(<EnableStrategyConfirm strategyId="RSI2_REVERSION" onClose={() => {}} />);
    expect(screen.getByText(/WOULD ALLOW/)).toBeTruthy();
    expect(screen.queryByTestId("override-block")).toBeNull();
    const btn = screen.getByRole("button", { name: /^ARM FOR REAL MONEY$/i }) as HTMLButtonElement;
    expect(btn.disabled).toBe(false);
    fireEvent.click(btn);
    await waitFor(() => expect(state.posts.length).toBe(1));
    expect(state.posts[0]?.body).toEqual({ confirm: true, override: false, typed: null, note: null });
  });

  it("structural blocker / unverified alert: primary stays disabled and the reason is shown", () => {
    state.verdict = mkVerdict({ structural_blockers: ["requires_options_routing"] });
    const { unmount } = render(<EnableStrategyConfirm strategyId="RSI2_REVERSION" onClose={() => {}} />);
    expect(screen.getByText(/needs OPTIONS routing/i)).toBeTruthy();
    expect((screen.getByRole("button", { name: /ARM FOR REAL MONEY/i }) as HTMLButtonElement).disabled).toBe(true);
    unmount();
    state.verdict = mkVerdict({
      alert: { ok: false, channel: null, verified_at: null, age_days: null,
               configured: { slack: false, email: false, ntfy: false }, reason: "alert_channel_unverified", max_age_days: 7 },
    });
    render(<EnableStrategyConfirm strategyId="RSI2_REVERSION" onClose={() => {}} />);
    expect(screen.getByText(/no alert channel has been verified/i)).toBeTruthy();
    // P.103 (G4) — the hint names the phone channel (ntfy) too.
    // P.103 round 22 — and where e-mail is tested (the Reports card).
    expect(screen.getByText(/test the ntfy or Slack alert, or "Send test email" on the Reports card/i)).toBeTruthy();
    expect((screen.getByRole("button", { name: /ARM FOR REAL MONEY/i }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("renders the backend's structured 409 refusal verbatim", async () => {
    state.verdict = mkVerdict({
      gate: { allowed: true, reasons: [], realized_sharpe: 0.6, backtest_sharpe: 0.8,
              paper_days: 45, paper_trades: 40 },
    });
    state.postImpl = async () => {
      throw new ApiClientError(409, "needs_override", {
        ok: false, status: "needs_override",
        reasons: ["needs_override", "breaker_fires_in_window: 3"],
        override_used: false, verdict: null,
      });
    };
    render(<EnableStrategyConfirm strategyId="RSI2_REVERSION" onClose={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: /^ARM FOR REAL MONEY$/i }));
    await waitFor(() => expect(screen.getByTestId("enable-refusal")).toBeTruthy());
    expect(screen.getByText(/Paper-consistency gate not met/)).toBeTruthy();
    expect(screen.getByText(/risk breaker fired in the last 30 days/)).toBeTruthy();
  });

  it("while the verdict is loading, real-money enable is blocked", () => {
    state.verdict = null;
    state.loading = true;
    render(<EnableStrategyConfirm strategyId="RSI2_REVERSION" onClose={() => {}} />);
    expect(screen.getByTestId("verdict-loading")).toBeTruthy();
    expect((screen.getByRole("button", { name: /ARM FOR REAL MONEY/i }) as HTMLButtonElement).disabled).toBe(true);
  });
  it("keeps the modal open and warns when the arming did not persist", async () => {
    // P.91 Batch 7 — a successful enable whose RECORD failed to write comes
    // back DISABLED after a restart. Closing silently would leave the
    // operator believing a real-money strategy is armed for good, then
    // wondering later why it quietly stopped trading.
    state.verdict = mkVerdict({
      gate: { allowed: true, reasons: [], realized_sharpe: 0.6, backtest_sharpe: 0.8,
              paper_days: 45, paper_trades: 40 },
      can_enable_without_override: true,
    });
    state.postImpl = async () => ({
      ok: true,
      status: "enabled",
      reasons: [],
      override_used: false,
      persisted: false,
      verdict: null,
    });
    const onClose = vi.fn();
    render(<EnableStrategyConfirm strategyId="RSI2_REVERSION" onClose={onClose} />);
    fireEvent.click(screen.getByRole("button", { name: /^ARM FOR REAL MONEY$/i }));
    await waitFor(() =>
      expect(screen.getByText(/arming record could NOT be saved/i)).toBeTruthy(),
    );
    expect(onClose).not.toHaveBeenCalled();
  });

  it("closes normally when the arming DID persist", async () => {
    state.verdict = mkVerdict({
      gate: { allowed: true, reasons: [], realized_sharpe: 0.6, backtest_sharpe: 0.8,
              paper_days: 45, paper_trades: 40 },
      can_enable_without_override: true,
    });
    state.postImpl = async () => ({ ok: true, status: "enabled", persisted: true });
    const onClose = vi.fn();
    render(<EnableStrategyConfirm strategyId="RSI2_REVERSION" onClose={onClose} />);
    fireEvent.click(screen.getByRole("button", { name: /^ARM FOR REAL MONEY$/i }));
    await waitFor(() => expect(onClose).toHaveBeenCalled());
  });

  it("one-click enable with no body; no verdict block", async () => {
    state.mode = "PAPER";
    render(<EnableStrategyConfirm strategyId="RSI2_REVERSION" isGated onClose={() => {}} />);
    expect(screen.queryByTestId("live-verdict")).toBeNull();
    expect(screen.getByText(/OVERRIDING GATE/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /OVERRIDE GATE & ENABLE/i }));
    await waitFor(() => expect(state.posts.length).toBe(1));
    expect(state.posts[0]?.body).toBeUndefined();
  });
});
