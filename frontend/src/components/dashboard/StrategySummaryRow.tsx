/**
 * StrategySummaryRow — three small cards: WHAT'S RUNNING ·
 * WHAT'S GATED · WHAT'S RECOMMENDED.
 *
 * Replaces the wall-of-text DEMO disclosure with three glanceable
 * pieces of state the operator can act on.
 */
import { useState } from "react";
import { Link } from "react-router-dom";
import { Panel, Pill } from "../primitives";
import { useStrategies } from "../../lib/hooks/useStrategies";
import {
  displayNameFor,
  isScoredStrategyId,
  literatureSharpeText,
  LITERATURE_SHARPE_LABEL,
  LITERATURE_SHARPE_TOOLTIP,
  STRATEGY_CATALOG,
} from "../../lib/strategy_catalog";
import { fmtHoldSpan } from "../../lib/format";
import { EnableStrategyConfirm } from "./EnableStrategyConfirm";
import { StrategyDetail } from "./StrategyDetail";

export function StrategySummaryRow() {
  const { data, error, isLoading, refetch } = useStrategies();
  const strategies = data?.strategies ?? [];
  const initialLoad = isLoading && !data && !error;
  const [enableTarget, setEnableTarget] = useState<{ id: string; gated: boolean } | null>(null);
  const [detailId, setDetailId] = useState<string | null>(null);

  // P.78.A4 — ONE shared definition of "armed" = enabled AND scored. The
  // HELLO_WORLD smoke test and MOMENTUM_DEMO visual heartbeat never place
  // orders, so they neither count in the pill nor clutter the roster —
  // matching /api/health/summary's strategies_armed and DemoLiveStatus.
  const enabled = strategies.filter(
    (s) => s.enabled && isScoredStrategyId(s.id),
  );
  const gated = strategies.filter(
    (s) => !s.enabled && (s.last_error ?? "").startsWith("promotion_gate"),
  );
  // P.77.B4 — capability-blocked strategies (never registered; e.g.
  // EARNINGS_SHORT_VOL without a Finnhub key). Shown, not hidden — the
  // operator chose blocked-visible with the plain "needs X key" reason.
  const blocked = strategies.filter((s) => !!s.blocked_reason);

  // Recommended = highest-ranked (lowest rank number) catalog entry that
  // is NOT currently enabled. `rank` is a curated starter-pick order
  // (readiness + operational simplicity) — NOT an expected-edge ordering;
  // nothing here has a measured edge to rank by.
  const enabledIds = new Set(enabled.map((s) => s.id));
  const recommended = [...STRATEGY_CATALOG]
    .filter((s) => !enabledIds.has(s.id) && s.rank < 90)
    .sort((a, b) => a.rank - b.rank)[0];

  // Determine whether the recommended strategy is currently gated so the
  // confirm modal shows the right warning.
  const recommendedIsGated =
    recommended != null
      ? gated.some((g) => g.id === recommended.id)
      : false;

  return (
    <>
    <EnableStrategyConfirm
      strategyId={enableTarget?.id ?? null}
      isGated={enableTarget?.gated}
      onClose={() => setEnableTarget(null)}
      onSuccess={() => refetch()}
    />
    <StrategyDetail
      open={detailId !== null}
      strategyId={detailId}
      onClose={() => setDetailId(null)}
    />
    <div
      data-strategy-summary-row
      style={{
        display: "grid",
        gridTemplateColumns: "minmax(0, 1fr) minmax(0, 1fr) minmax(0, 1fr)",
        gap: "var(--sp-3)",
        alignItems: "stretch",
      }}
    >
      <Panel
        title="WHAT'S RUNNING"
        meta={
          <Pill variant={enabled.length > 0 ? "ok" : "neutral"}>
            {enabled.length}
          </Pill>
        }
      >
        {initialLoad ? (
          <SkeletonList rows={3} />
        ) : enabled.length === 0 ? (
          <Empty>{error ? "Waiting for backend…" : "No strategies are enabled."}</Empty>
        ) : (
          <ul style={listStyle}>
            {enabled.map((s) => {
              return (
                <li key={s.id} style={rowStyle}>
                  <div>
                    <Link
                      to={`/strategy/${s.id}`}
                      style={{
                        color: "var(--text-primary)",
                        fontWeight: 600,
                        textDecoration: "none",
                      }}
                    >
                      {displayNameFor(s.id)}
                    </Link>
                    <div
                      style={{
                        color: "var(--text-tertiary)",
                        fontSize: "10px",
                      }}
                    >
                      {s.health?.n_emitted ?? 0} proposals ·{" "}
                      {s.open_trades ?? 0} open
                      <HoldHorizonNote strategy={s} />
                    </div>
                    {/* P.63.A / P.76 — for a not-yet-PROVEN strategy (LOCKED at
                        $0, or UNLOCKED on probation) show the plain-English
                        gap-to-PROVEN inline so the operator sees where it stands
                        without hunting the audit log. */}
                    {(s.conviction?.status === "LOCKED" ||
                      s.conviction?.status === "UNLOCKED") &&
                      s.conviction.readiness?.summary && (
                        <div
                          style={{
                            color: "var(--amber)",
                            fontSize: "10px",
                            lineHeight: 1.35,
                            marginTop: 2,
                            fontStyle: "italic",
                            fontFamily: "var(--font-sans)",
                          }}
                          title={s.conviction.readiness.summary}
                        >
                          {s.conviction.readiness.summary}
                        </div>
                      )}
                  </div>
                  <ConvictionPill conviction={s.conviction} />
                </li>
              );
            })}
          </ul>
        )}
      </Panel>

      <Panel
        title="WHAT'S GATED"
        meta={
          <Pill variant={gated.length + blocked.length > 0 ? "warn" : "neutral"}>
            {gated.length + blocked.length}
          </Pill>
        }
      >
        {initialLoad ? (
          <SkeletonList rows={2} />
        ) : gated.length + blocked.length === 0 ? (
          <Empty>{error ? "Waiting for backend…" : "No strategies gated."}</Empty>
        ) : (
          <ul style={listStyle}>
            {gated.map((s) => {
              return (
                <li key={s.id} style={rowStyle}>
                  <div>
                    <Link
                      to={`/strategy/${s.id}`}
                      style={{
                        color: "var(--text-primary)",
                        fontWeight: 600,
                        textDecoration: "none",
                      }}
                    >
                      {displayNameFor(s.id)}
                    </Link>
                    <div
                      style={{
                        color: "var(--text-tertiary)",
                        fontSize: "10px",
                        lineHeight: 1.35,
                      }}
                    >
                      Needs 30 paper days · open Strategy Lab to override
                    </div>
                  </div>
                  <Pill variant="warn">GATED</Pill>
                </li>
              );
            })}
            {blocked.map((s) => {
              // P.77.B4 — capability-blocked (never registered): no detail
              // link (the /strategy/{id} endpoint 404s for unregistered
              // ids); show the plain "needs X key" reason instead.
              return (
                <li key={s.id} style={rowStyle}>
                  <div>
                    <span
                      style={{ color: "var(--text-primary)", fontWeight: 600 }}
                    >
                      {displayNameFor(s.id)}
                    </span>
                    <div
                      style={{
                        color: "var(--text-tertiary)",
                        fontSize: "10px",
                        lineHeight: 1.35,
                      }}
                    >
                      {s.blocked_reason}
                    </div>
                  </div>
                  <Pill variant="warn">BLOCKED</Pill>
                </li>
              );
            })}
          </ul>
        )}
      </Panel>

      <Panel
        title="WHAT'S RECOMMENDED"
        meta={recommended ? <Pill variant="info">{recommended.requirement}</Pill> : null}
      >
        {!recommended ? (
          <Empty>All cited strategies enabled. Nice.</Empty>
        ) : (
          <div
            style={{
              display: "flex",
              flexDirection: "column",
              gap: 4,
              fontSize: "var(--fs-xs)",
              padding: "0 var(--sp-2)",
            }}
          >
            <div
              style={{
                color: "var(--text-primary)",
                fontWeight: 700,
                fontSize: "var(--fs-sm)",
                letterSpacing: "0.04em",
              }}
            >
              {recommended.display}
            </div>
            {/* P.98 — no dollar projection, ever. The only number here is a
                literature figure for the strategy CLASS, and it renders at
                all only when this entry can source it to one of its own
                references. */}
            {literatureSharpeText(recommended) ? (
              <div
                style={{
                  color: "var(--text-tertiary)",
                  fontSize: "10px",
                  lineHeight: 1.4,
                }}
                title={LITERATURE_SHARPE_TOOLTIP}
              >
                {LITERATURE_SHARPE_LABEL}{" "}
                <span className="num" style={{ fontWeight: 600 }}>
                  {literatureSharpeText(recommended)}
                </span>
              </div>
            ) : null}
            <div
              style={{
                color: "var(--text-secondary)",
                fontSize: "11px",
                lineHeight: 1.5,
                marginTop: 4,
              }}
            >
              {recommended.description}
            </div>
            <div
              style={{
                color: "var(--text-tertiary)",
                fontSize: "10px",
                marginTop: 4,
                fontFamily: "var(--font-sans)",
                fontStyle: "italic",
              }}
            >
              {recommended.citation}
            </div>
            <div
              style={{
                display: "flex",
                gap: 6,
                marginTop: 8,
                alignItems: "center",
                flexWrap: "wrap",
              }}
            >
              <button
                type="button"
                onClick={() =>
                  setEnableTarget({
                    id: recommended.id,
                    gated: recommendedIsGated,
                  })
                }
                style={{
                  padding: "6px 10px",
                  background: recommendedIsGated ? "var(--amber)" : "var(--cyan)",
                  color: "var(--bg-app)",
                  border: "1px solid",
                  borderColor: recommendedIsGated ? "var(--amber)" : "var(--cyan)",
                  fontSize: "var(--fs-xs)",
                  letterSpacing: "0.08em",
                  fontWeight: 700,
                  fontFamily: "var(--font-mono)",
                  borderRadius: "var(--r-sm)",
                  cursor: "pointer",
                  textTransform: "uppercase",
                }}
              >
                {recommendedIsGated ? "Override gate & enable" : "Enable in PAPER"}
              </button>
              <button
                type="button"
                onClick={() => setDetailId(recommended.id)}
                style={{
                  padding: "6px 10px",
                  background: "transparent",
                  color: "var(--text-secondary)",
                  border: "1px solid var(--border-default)",
                  fontSize: "var(--fs-xs)",
                  letterSpacing: "0.08em",
                  fontWeight: 600,
                  fontFamily: "var(--font-mono)",
                  borderRadius: "var(--r-sm)",
                  cursor: "pointer",
                  textTransform: "uppercase",
                }}
                title="Mechanism, citations, capacity, drawdowns"
              >
                Read more →
              </button>
            </div>
          </div>
        )}
      </Panel>
    </div>
    </>
  );
}

/**
 * P.98 C — the strategy's holding horizon: DESIGNED vs APPLIED.
 *
 * A MULTI_DAY strategy now keeps its registered horizon (up to the 35-day
 * platform ceiling); the flat 7-day cap that used to bind was forcing
 * QUALITY / CROSS_ASSET / PAIRS into a weekly round-trip. The inline chip
 * shows what is APPLIED; the tooltip shows the pair, so a truncation is
 * one hover away. Renders nothing at all when the design isn't discoverable
 * from the registered strategy — an unknown horizon is not a number.
 */
function HoldHorizonNote({
  strategy: s,
}: {
  strategy: import("../../types/strategies").StrategySummary;
}) {
  const designed = s.registered_hold_days;
  const applied = s.applied_hold_cap_days;
  if (designed == null || applied == null) return null;
  const truncated = s.hold_truncated === true;
  const pair =
    `designed ${fmtHoldSpan(designed * 86_400)} → ` +
    `applied ${fmtHoldSpan(applied * 86_400)}`;
  return (
    <>
      {" · "}
      <span
        data-testid={`hold-horizon-${s.id}`}
        title={
          truncated
            ? `${pair} — the platform hold cap is shorter than this strategy's designed horizon, so positions exit early.`
            : `${pair} — positions run the strategy's designed horizon.`
        }
        style={{ color: truncated ? "var(--amber)" : undefined }}
      >
        hold {fmtHoldSpan(applied * 86_400)}
        {truncated ? " (capped)" : ""}
      </span>
    </>
  );
}

/**
 * P.61 / P.76 — conviction-aware status pill for the WHAT'S RUNNING panel.
 * Three honest tiers: LOCKED (amber, risks $0 — not yet unlocked or locked out
 * after a poor record), UNLOCKED (cyan, holds paper capital but edge NOT yet
 * proven — trading on probation), PROVEN (green, holds paper capital AND earned
 * the strict edge bar). LIVE / no-overlay falls back to green "LIVE".
 */
function ConvictionPill({
  conviction,
}: {
  conviction?: import("../../types/strategies").StrategyConviction | null;
}) {
  const withReadiness = (base: string) =>
    conviction?.readiness?.summary
      ? `${base}\n\n${conviction.readiness.summary}`
      : base;
  if (conviction?.status === "LOCKED") {
    return (
      <Pill
        variant="warn"
        title={withReadiness(
          "Locked — risking $0 of primary capital. Either not yet unlocked or locked out after a poor realized record. It keeps shadow-trading the validation book and re-unlocks by proving a positive edge.",
        )}
      >
        LOCKED $0
      </Pill>
    );
  }
  if (conviction?.status === "UNLOCKED") {
    return (
      <Pill
        variant="info"
        dot
        title={withReadiness(
          "Unlocked — trading paper capital, but its edge is NOT yet proven (on probation). It's marked PROVEN once its realized record earns a positive edge, and LOCKED if it performs poorly.",
        )}
      >
        UNLOCKED
      </Pill>
    );
  }
  if (conviction?.status === "PROVEN") {
    return (
      <Pill
        variant="ok"
        dot
        title="Proven — earned a positive realized edge (holds paper capital)."
      >
        PROVEN
      </Pill>
    );
  }
  return (
    <Pill variant="ok" dot>
      LIVE
    </Pill>
  );
}

const listStyle: React.CSSProperties = {
  margin: 0,
  padding: 0,
  listStyle: "none",
  display: "flex",
  flexDirection: "column",
  gap: 2,
};

const rowStyle: React.CSSProperties = {
  display: "flex",
  justifyContent: "space-between",
  alignItems: "center",
  padding: "6px var(--sp-2)",
  fontSize: "var(--fs-xs)",
  fontFamily: "var(--font-mono)",
  borderTop: "1px solid var(--border-subtle)",
};

function Empty({ children }: { children: React.ReactNode }) {
  return (
    <div
      style={{
        padding: "var(--sp-3)",
        color: "var(--text-tertiary)",
        fontSize: "var(--fs-xs)",
        textAlign: "center",
      }}
    >
      {children}
    </div>
  );
}

/**
 * P.33 — `SkeletonList` placeholder rows shown while the initial
 * `/api/strategies` fetch is in flight. Avoids the brief flash of
 * "No strategies enabled" copy on cold boot before the first response
 * lands.
 */
function SkeletonList({ rows }: { rows: number }) {
  return (
    <ul style={listStyle} aria-label="loading strategies">
      {Array.from({ length: rows }, (_, i) => (
        <li
          key={i}
          style={{
            ...rowStyle,
            opacity: 0.5,
            background:
              "linear-gradient(90deg, transparent 0%, var(--border-subtle) 50%, transparent 100%)",
            backgroundSize: "200% 100%",
            animation: "skeleton-shimmer 1.6s ease-in-out infinite",
          }}
        >
          <div
            style={{
              flex: 1,
              height: 12,
              background: "var(--border-subtle)",
              borderRadius: 2,
            }}
          />
          <div
            style={{
              width: 40,
              height: 12,
              background: "var(--border-subtle)",
              borderRadius: 2,
            }}
          />
        </li>
      ))}
    </ul>
  );
}
