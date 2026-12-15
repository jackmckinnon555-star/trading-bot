/**
 * P.98 (C9) — WelcomeCard literature-figure honesty guard.
 *
 * Step 3 of the first-run card used to print a literature Sharpe range for
 * the recommended starter, typed straight into the component and called
 * "cited". P.98 established there is no paper behind that figure:
 * CALENDAR_SEASONALITY carries 0/0 in the catalog and literatureSharpeText()
 * renders nothing for it, yet the card kept printing the number directly
 * above the button that arms the strategy.
 *
 * These tests pin that the card DERIVES the note from the catalog: no Sharpe
 * literal ships in the component source, nothing is rendered while the entry
 * cannot source a figure, and a figure that can be sourced carries the shared
 * LITERATURE_SHARPE_LABEL (mirrors ROIForecast.test.tsx's catalog guard).
 */
import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";

import welcomeCardSource from "./WelcomeCard.tsx?raw";
import { WelcomeCard, recommendedStarterNote } from "./WelcomeCard";
import {
  LITERATURE_SHARPE_LABEL,
  lookupStrategy,
} from "../../lib/strategy_catalog";

vi.mock("../../lib/hooks/useStrategies", () => ({
  useStrategies: () => ({
    data: { status: "ok", strategies: [] },
    error: null,
    isLoading: false,
    refetch: () => {},
  }),
}));
vi.mock("../../lib/hooks/useSettings", () => ({
  useCredentials: () => ({ data: { credentials: [] } }),
}));
vi.mock("../../lib/hooks/useAudit", () => ({
  useAuditRecent: () => ({
    data: { items: [] },
    error: null,
    isLoading: false,
  }),
}));
vi.mock("../../lib/hooks/useMode", () => ({
  useMode: () => ({ data: { current: "PAPER" } }),
}));
// The confirm modal runs its own queries; it is closed here and not under test.
vi.mock("./EnableStrategyConfirm", () => ({
  EnableStrategyConfirm: () => null,
}));

describe("WelcomeCard · P.98 literature-figure honesty (C9)", () => {
  it("ships no hardcoded Sharpe figure in its source", () => {
    // "Sharpe 0.3", "Sharpe ~0.5" …
    expect(welcomeCardSource).not.toMatch(/Sharpe\s*[~≈]?\s*[+-]?\d/i);
    // … and any bare decimal RANGE such as "0.3–0.6".
    expect(welcomeCardSource).not.toMatch(/\d\.\d+\s*[–—-]\s*\d\.\d+/);
  });

  it("renders no Sharpe for the starter while the catalog cannot source one", () => {
    // Precondition: the real catalog entry is unsourceable (0/0).
    const cal = lookupStrategy("CALENDAR_SEASONALITY");
    expect(cal?.sharpeLow).toBe(0);
    expect(cal?.sharpeHigh).toBe(0);

    render(<WelcomeCard onOpenSettings={() => {}} />);
    const card = screen.getByRole("region", { name: "welcome quick-start" });
    const text = card.textContent ?? "";
    expect(text).toMatch(/Calendar Seasonality is the recommended starter/);
    expect(text).not.toMatch(/Sharpe/i);
    expect(text).not.toMatch(/\d\.\d+\s*[–—-]\s*\d\.\d+/);
    // The CTA itself is unchanged.
    expect(
      screen.getByRole("button", { name: /Enable Calendar Seasonality/i }),
    ).toBeInTheDocument();
  });

  it("labels a sourceable figure as literature and omits an unsourceable one", () => {
    const cal = lookupStrategy("CALENDAR_SEASONALITY");
    expect(cal).toBeTruthy();
    if (!cal) return;

    const unsourced = recommendedStarterNote(cal);
    expect(unsourced).not.toMatch(/Sharpe/i);
    expect(unsourced).not.toMatch(/\d/);

    const sourced = recommendedStarterNote({
      ...cal,
      sharpeLow: 0.85,
      sharpeHigh: 0.85,
    });
    expect(sourced).toContain(`${LITERATURE_SHARPE_LABEL} 0.85`);

    expect(recommendedStarterNote(undefined)).toBe("");
  });
});
