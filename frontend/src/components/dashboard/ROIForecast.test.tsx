/**
 * P.98 — honesty guard for the strategy catalog + the panel that used to
 * render a forecast from it.
 *
 * Background: `STRATEGY_CATALOG` used to carry a per-strategy annual-dollar
 * low/high pair, and this panel ("EXPECTED ANNUAL P&L · CITED") summed them
 * across enabled strategies, applied an invented 25% "diversification
 * haircut", and printed "$X – $Y / yr" plus "N% – M% annualized". None of it
 * was ever measured — the doc that sourced it
 * (`docs/strategies/expected_performance.md`) was retired for that reason.
 *
 * These tests exist so the numbers cannot come back silently: no annual-$
 * field on any catalog entry, and no "/ yr" anywhere in the panel's output.
 */
import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { ROIForecast } from "./ROIForecast";
import {
  STRATEGY_CATALOG,
  literatureSharpeText,
} from "../../lib/strategy_catalog";
import type { StrategySummary } from "../../types/strategies";

function mkStrategy(over: Partial<StrategySummary>): StrategySummary {
  return {
    id: "X",
    sleeve_pct: 0.1,
    timeframe: "INTRADAY",
    enabled: true,
    open_trades: 0,
    last_emit_at: null,
    error_count: 0,
    last_error: null,
    health: { id: "X", last_emit_at: null, n_emitted: 3, n_open: 0, errors_24h: 0 },
    track_record: null,
    ...over,
  };
}

vi.mock("../../lib/hooks/useStrategies", () => ({
  useStrategies: () => ({
    data: {
      status: "ok",
      strategies: [
        mkStrategy({
          id: "PAIRS_STAT_ARB",
          conviction: {
            status: "UNLOCKED",
            holds_capital: true,
            sample_n: 8,
            realized_expectancy: 0.4,
            realized_sharpe: 0.05,
            source: "combined",
          },
        }),
        mkStrategy({
          id: "RSI2_REVERSION",
          conviction: {
            status: "LOCKED",
            holds_capital: false,
            sample_n: 8,
            realized_expectancy: -1.2,
            realized_sharpe: -0.1,
            source: "combined",
          },
        }),
        // Never-scored heartbeat: must not count as an armed strategy.
        mkStrategy({ id: "MOMENTUM_DEMO" }),
      ],
    },
    error: null,
    isLoading: false,
  }),
}));

/**
 * P.98 (C13/C16) — forward-return phrasing in the catalog's FREE TEXT.
 *
 * The first sweep checked only the removed numeric keys, so an invented
 * "~600–1500 bps/yr expected gross" survived inside a prose field
 * (CALENDAR_SEASONALITY.costStructure) and rendered verbatim in Strategy
 * Detail. Each pattern names a forward return / P&L claim — not a cost, and
 * not a literature statistic — and the guard is measured in both directions
 * below so it neither goes blind nor cries wolf on honest cost prose.
 */
const FORWARD_RETURN_PHRASES: ReadonlyArray<RegExp> = [
  // "… bps/yr expected gross"
  /expected\s+gross/i,
  // "bps/yr expected", "%/yr expected"
  /\/\s*(?:yr|year)\s+expected/i,
  // "12% – 18% annualized" (a % return; "30-80 bps annualized" vol spread is not one)
  /\d\s*%\s*annuali[sz]ed/i,
  // "expected annual P&L"
  /expected\s+annual\s+(?:p&l|pnl|returns?|gains?|profits?)/i,
  // "expected return of 12%", "projected returns ~8%"
  /(?:expected|projected|forecast)\s+(?:annual\s+)?returns?\s+(?:of\s+)?[~≈]?\s*[+-]?\$?\d/i,
  // "$4,000 – $9,000 / yr"
  /\$\s?\d[\d,.]*\s*k?\s*(?:–|—|-|to)\s*\$?\s?\d[\d,.]*\s*k?\s*\/\s*(?:yr|year)\b/i,
];

/** Every string reachable from a catalog entry, with its field path. */
function freeTextFields(
  value: unknown,
  path: string,
  out: Array<[string, string]> = [],
): Array<[string, string]> {
  if (typeof value === "string") {
    out.push([path, value]);
  } else if (Array.isArray(value)) {
    value.forEach((v, i) => freeTextFields(v, `${path}[${i}]`, out));
  } else if (value !== null && typeof value === "object") {
    for (const [k, v] of Object.entries(value)) {
      freeTextFields(v, `${path}.${k}`, out);
    }
  }
  return out;
}

function forwardReturnHits(text: string): string[] {
  return FORWARD_RETURN_PHRASES.flatMap((re) => {
    const m = text.match(re);
    return m ? [m[0]] : [];
  });
}

function withClient(ui: React.ReactNode) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity } },
  });
  return <QueryClientProvider client={qc}>{ui}</QueryClientProvider>;
}

describe("P.98 catalog honesty guard", () => {
  it("no catalog entry exposes an annual-P&L projection field", () => {
    for (const entry of STRATEGY_CATALOG) {
      const keys = Object.keys(entry);
      expect(keys).not.toContain("annualLow");
      expect(keys).not.toContain("annualHigh");
      // Belt and braces: nothing shaped like a $/yr projection either.
      const projectionish = keys.filter((k) => /^annual/i.test(k));
      expect(projectionish).toEqual([]);
    }
  });

  it("a Sharpe range renders only when the entry can source it", () => {
    for (const entry of STRATEGY_CATALOG) {
      const text = literatureSharpeText(entry);
      if (entry.sharpeLow === 0 && entry.sharpeHigh === 0) {
        // Unsourceable ⇒ render NOTHING, never a number.
        expect(text).toBeNull();
      } else {
        expect(text).toBeTruthy();
        // Anything with a figure must carry the papers it came from.
        expect(entry.references?.length ?? 0).toBeGreaterThan(0);
      }
    }
  });

  it("no free-text catalog field carries a forward-return projection", () => {
    const offenders: string[] = [];
    for (const entry of STRATEGY_CATALOG) {
      for (const [path, text] of freeTextFields(entry, entry.id)) {
        for (const hit of forwardReturnHits(text)) {
          offenders.push(`${path}: "${hit}"`);
        }
      }
    }
    expect(offenders).toEqual([]);
  });

  it("the free-text guard catches retired phrasings and spares honest cost prose", () => {
    // Must fire: the string C13/C16 found, and the shapes the panel retired.
    for (const bad of [
      "Annual cost drag ~30–50 bps × 6–8 FOMC trades = 200–400 bps/yr against ~600–1500 bps/yr expected gross.",
      "~150 bps/yr expected net of costs",
      "$4,000 – $9,000 / yr",
      "12% – 18% annualized",
      "expected annual P&L on $50k",
      "expected return of 12%",
    ]) {
      expect(forwardReturnHits(bad), bad).not.toEqual([]);
    }
    // Must NOT fire: costs, a vol spread, a literature drift, an institution's
    // spend — all prose that legitimately ships in the catalog.
    for (const ok of [
      "Round-trip slippage ~3 bps SPY / ~5 bps QQQ. Commission $0 on Alpaca. Annual cost drag ~30–50 bps × 6–8 FOMC trades = 200–400 bps/yr.",
      "Annual cost drag 80–150 bps depending on trade frequency.",
      "Implied volatility typically exceeds realized volatility by 30-80 bps annualized",
      "~$5M/year for a 100-analyst desk running real-time inference",
      "per-trade stop at -2× expected return mitigates",
      "Daily $5–10. Finnhub Personal $9/mo. Polygon News $49/mo.",
      "S&P 500 averages +49 bps in the 24h pre-FOMC announcement (1994-2011), p < 0.001.",
    ]) {
      expect(forwardReturnHits(ok), ok).toEqual([]);
    }
  });
});

describe("ROIForecast (STRATEGY EVIDENCE panel)", () => {
  it("renders no dollar-per-year projection", () => {
    const { container } = render(withClient(<ROIForecast />));
    const text = container.textContent ?? "";
    expect(text).not.toContain("/ yr");
    expect(text).not.toContain("/yr");
    expect(text).not.toMatch(/annualized/i);
    expect(text).not.toMatch(/forecast/i);
    // No non-zero dollar amount anywhere. The only "$0" allowed is the
    // literal describing a LOCKED strategy risking nothing.
    expect(text).not.toMatch(/\$\s?[1-9]/);
  });

  it("states plainly that there is no validated forward estimate", () => {
    render(withClient(<ROIForecast />));
    expect(screen.getByText("STRATEGY EVIDENCE")).toBeInTheDocument();
    expect(
      screen.getByTestId("no-forward-estimate").textContent,
    ).toMatch(/no validated forward return estimate/i);
    expect(
      screen.getByTestId("no-forward-estimate").textContent,
    ).toMatch(/EDGE_DETECTED/);
  });

  it("counts only scored strategies, split into capital-holding vs observing", () => {
    render(withClient(<ROIForecast />));
    // MOMENTUM_DEMO is enabled but never scored, so 2 — not 3.
    expect(screen.getByText("2 scored strategies")).toBeInTheDocument();
    expect(screen.getByText(/LOCKED, risking \$0/)).toBeInTheDocument();
    expect(
      screen.getByText("none — no strategy has earned it yet"),
    ).toBeInTheDocument();
  });
});
