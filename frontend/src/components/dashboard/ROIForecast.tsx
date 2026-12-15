/**
 * StrategyEvidence (section id `roi`, component still exported as
 * `ROIForecast` so the Dashboard + InstrumentDashboard imports and the
 * `lib/sections.ts` registry entry stay stable).
 *
 * P.98 — this panel used to be "EXPECTED ANNUAL P&L · CITED": it summed a
 * per-strategy annual-dollar range out of the catalog, applied an invented
 * 25% "diversification haircut", and printed a dollar range and an
 * annualized percentage as if the platform had measured them. It had not.
 * Those catalog fields were deleted and the doc that sourced them
 * (`docs/strategies/expected_performance.md`) was retired, for the same
 * reason P.95 deleted the "$5–10k/yr" line from SHARE.md.
 *
 * What replaces it is the truth: this project has NO validated forward
 * return estimate. Every recorded research verdict is NO_EDGE or
 * INSUFFICIENT_SAMPLE — nothing has ever come back EDGE_DETECTED on real
 * bars. So the panel shows FACTS it can actually stand behind: how many
 * scored strategies are enabled, how many of those hold capital vs are
 * observing at $0, and where the recorded verdicts and the realized record
 * live. No projection, no Sharpe, no dollar figure nobody measured.
 */
import { Panel, Pill } from "../primitives";
import { useStrategies } from "../../lib/hooks/useStrategies";
import { isScoredStrategyId, displayNameFor } from "../../lib/strategy_catalog";

export function ROIForecast() {
  const { data, error } = useStrategies();
  const strategies = data?.strategies ?? [];

  // "Armed" everywhere in this UI = enabled AND scored. The HELLO_WORLD
  // smoke test and the MOMENTUM_DEMO heartbeat never place orders.
  const enabled = strategies.filter((s) => s.enabled && isScoredStrategyId(s.id));
  const demoOnly =
    strategies.some((s) => s.enabled && !isScoredStrategyId(s.id)) &&
    enabled.length === 0;

  // Honest split of the armed roster: LOCKED risks $0 (observing only),
  // anything else is holding capital. Both come from the backend's own
  // conviction overlay — not from this file.
  const observing = enabled.filter((s) => s.conviction?.status === "LOCKED");
  const holdingCapital = enabled.length - observing.length;
  const proven = enabled.filter((s) => s.conviction?.status === "PROVEN");

  return (
    <Panel
      title="STRATEGY EVIDENCE"
      meta={
        <Pill variant={demoOnly ? "warn" : enabled.length > 0 ? "ok" : "neutral"}>
          {demoOnly
            ? "DEMO ONLY"
            : enabled.length > 0
            ? `${enabled.length} ENABLED`
            : "NONE ENABLED"}
        </Pill>
      }
    >
      {error && strategies.length === 0 ? (
        <div
          style={{
            color: "var(--text-tertiary)",
            fontSize: "var(--fs-xs)",
            padding: "var(--sp-2)",
          }}
        >
          Waiting for backend…
        </div>
      ) : (
        <div
          style={{
            display: "flex",
            flexDirection: "column",
            gap: "var(--sp-2)",
            fontFamily: "var(--font-mono)",
            fontSize: "var(--fs-xs)",
          }}
        >
          <div
            data-testid="no-forward-estimate"
            style={{
              color: "var(--text-secondary)",
              fontFamily: "var(--font-sans)",
              fontSize: "var(--fs-xs)",
              lineHeight: 1.55,
            }}
          >
            <strong style={{ color: "var(--text-primary)" }}>
              This platform has no validated forward return estimate.
            </strong>{" "}
            No strategy here has produced an{" "}
            <span className="num">EDGE_DETECTED</span> verdict on real bars —
            every recorded verdict is <span className="num">NO_EDGE</span> or{" "}
            <span className="num">INSUFFICIENT_SAMPLE</span>. So no expected
            annual P&amp;L is shown, and none should be inferred. The evidence
            that does exist is each strategy&apos;s realized record and its
            conviction status.
          </div>

          <div
            style={{
              display: "grid",
              gridTemplateColumns: "auto 1fr",
              rowGap: 4,
              columnGap: "var(--sp-3)",
            }}
          >
            <span style={{ color: "var(--text-tertiary)" }}>ENABLED</span>
            <span style={{ color: "var(--text-primary)" }}>
              {enabled.length} scored{" "}
              {enabled.length === 1 ? "strategy" : "strategies"}
            </span>
            <span style={{ color: "var(--text-tertiary)" }}>HOLDING CAPITAL</span>
            <span style={{ color: "var(--text-primary)" }}>
              {holdingCapital}
            </span>
            <span style={{ color: "var(--text-tertiary)" }}>OBSERVING ($0)</span>
            <span style={{ color: "var(--text-primary)" }}>
              {observing.length}
              {observing.length > 0 ? (
                <span
                  style={{ color: "var(--text-tertiary)" }}
                  title={observing.map((s) => displayNameFor(s.id)).join(", ")}
                >
                  {" "}
                  — LOCKED, risking $0
                </span>
              ) : null}
            </span>
            <span style={{ color: "var(--text-tertiary)" }}>PROVEN EDGE</span>
            <span
              style={{
                color: proven.length > 0 ? "var(--pos)" : "var(--text-tertiary)",
              }}
            >
              {proven.length === 0
                ? "none — no strategy has earned it yet"
                : `${proven.length} on realized record`}
            </span>
          </div>

          {demoOnly ? (
            <div
              style={{
                marginTop: 6,
                padding: "var(--sp-2)",
                background: "rgba(231, 167, 33, 0.06)",
                border: "1px solid var(--amber)",
                borderRadius: "var(--r-sm)",
                color: "var(--text-secondary)",
                fontSize: "var(--fs-xs)",
                lineHeight: 1.5,
              }}
            >
              <strong style={{ color: "var(--amber)" }}>Heads up:</strong> only
              the demo heartbeat is running — that&apos;s not a profit strategy,
              it&apos;s a visualization on a synthetic price feed. Nothing it
              shows is evidence of anything.
            </div>
          ) : null}

          <div
            style={{
              marginTop: 6,
              color: "var(--text-tertiary)",
              fontSize: "10px",
              lineHeight: 1.5,
              fontFamily: "var(--font-sans)",
            }}
          >
            Recorded research verdicts live in{" "}
            <code style={{ fontFamily: "var(--font-mono)" }}>
              docs/RESEARCH_LOG.md
            </code>
            ; the live realized record per strategy comes from the backend on{" "}
            <code style={{ fontFamily: "var(--font-mono)" }}>
              /api/strategies
            </code>
            . Past performance ≠ future results.
          </div>
        </div>
      )}
    </Panel>
  );
}
