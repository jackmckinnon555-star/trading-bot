/**
 * P.103 (G3) — the live-trading quiz shows its questions.
 *
 * The backend sends each question as `{id, q}` (live_quiz.public_questions);
 * the panel rendered `x.question`, so all five questions were blank ("1. ",
 * "2. " …) and the quiz gate could not be passed from the app. The existing
 * panel tests mocked an EMPTY question list, which hid it.
 *
 * Fails on the pre-P.103 LiveReadinessPanel.tsx.
 */
import { describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";

import type { LiveReadiness } from "../../types/liveReadiness";

// The backend's own shape (not the frontend type), so a type/field drift
// cannot hide behind the fixture again.
const QUESTIONS = [
  { id: "q1", q: "What does arming for today allow?" },
  { id: "q2", q: "Who closes a position the kill switch did not open?" },
];

vi.mock("../../lib/hooks/useLiveReadiness", () => ({
  useLiveReadiness: () => ({ data: readiness(), isError: false }),
  useArmToday: () => ({ mutateAsync: vi.fn() }),
  useDisarm: () => ({ mutateAsync: vi.fn() }),
  useSetLiveTradingEnabled: () => ({ mutateAsync: vi.fn() }),
  useClearKillFlag: () => ({ mutateAsync: vi.fn() }),
  useStartEngine: () => ({ mutateAsync: vi.fn() }),
  useLiveQuiz: () => ({ data: { questions: QUESTIONS }, isError: false }),
  useSubmitQuiz: () => ({ mutateAsync: vi.fn() }),
}));

import { LiveReadinessPanel } from "./LiveReadinessPanel";

function readiness(): LiveReadiness {
  return {
    status: "ok",
    mode: "PAPER",
    now: "2026-09-22T14:00:00+00:00",
    cached: false,
    gates: [
      {
        key: "quiz",
        label: "Live-trading quiz passed within 30 days",
        passing: false,
        hint: "",
        required_for_connect: true,
      },
    ],
    connect_ready: false,
    orders_ready: false,
    blockers: ["Live-trading quiz passed within 30 days"],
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
    honesty_note: "",
  } as LiveReadiness;
}

describe("LiveReadinessPanel — the quiz", () => {
  it("shows each question's text", () => {
    render(<LiveReadinessPanel />);
    // P.106 — the panel leads with the numbered setup path; this
    // fixture is not on the quiz step, so reach it via the checks.
    fireEvent.click(screen.getByRole("button", { name: /safety checks/i }));
    fireEvent.click(screen.getByRole("button", { name: "Take the quiz" }));
    expect(screen.getByText("1. What does arming for today allow?")).toBeTruthy();
    expect(
      screen.getByText("2. Who closes a position the kill switch did not open?"),
    ).toBeTruthy();
  });
});
