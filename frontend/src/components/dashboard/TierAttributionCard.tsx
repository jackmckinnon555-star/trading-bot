/**
 * TierAttributionCard (P.27.E / §P.27.6).
 *
 * The single most operator-facing surface in the maturity plan: when
 * the dashboard says "+$340 last month," show WHICH TIER did the work.
 *
 * Renders six horizontal bars (Tier 0 baseline + Tier 1-4 + REGIME)
 * with their per-tier P&L + decision counts. Window switcher supports
 * today / 1w / 30d / 90d / all.
 *
 * Important caveat surfaced to the operator: v1 uses
 * decision-counting attribution (pool split by audit-row counts).
 * Full counterfactual replay lands in P.27.E follow-up.
 */
import { useMemo, useState } from "react";
import { Panel, Pill, StatBlock } from "../primitives";
import { useTierAttribution } from "../../lib/hooks/useLearning";
import type { TierContribution } from "../../types/api";

const WINDOW_KEY = "tra:tier-attribution-window";

const WINDOW_OPTS: Array<{ key: string; label: string }> = [
  { key: "today", label: "TODAY" },
  { key: "1w", label: "1W" },
  { key: "30d", label: "1M" },
  { key: "90d", label: "3M" },
  { key: "all", label: "ALL" },
];

function readStoredWindow(): string {
  try {
    const v = localStorage.getItem(WINDOW_KEY);
    if (v && WINDOW_OPTS.some((o) => o.key === v)) return v;
  } catch {
    /* ignore */
  }
  return "30d";
}

export function TierAttributionCard() {
  const [windowKey, setWindowKey] = useState<string>(() => readStoredWindow());
  const { data, error, isLoading } = useTierAttribution(windowKey);

  const setWin = (w: string) => {
    setWindowKey(w);
    try {
      localStorage.setItem(WINDOW_KEY, w);
    } catch {
      /* ignore */
    }
  };

  const total = data?.total_pnl ?? 0;
  const tiers = data?.tiers ?? [];
  const maxAbs = useMemo(
    () => Math.max(0.01, ...tiers.map((t) => Math.abs(t.pnl))),
    [tiers],
  );

  return (
    <Panel
      title="P&L ATTRIBUTION · WHICH TIER DID THE WORK"
      subtitle="Which strategy tier is paying."
      meta={
        <div style={{ display: "inline-flex", gap: 6, alignItems: "center" }}>
          <WindowChips value={windowKey} onChange={setWin} />
          <Pill
            variant={
              error
                ? "err"
                : isLoading || !data
                ? "warn"
                : data?.status === "no_db"
                ? "neutral"
                : "ok"
            }
            dot
          >
            {data?.status === "ok" ? data.method ?? "ok" : data?.status ?? "…"}
          </Pill>
        </div>
      }
    >
      {!data ? (
        <Empty>{error ? "Waiting for backend…" : "Loading…"}</Empty>
      ) : data.status === "no_db" || tiers.length === 0 ? (
        <Empty>
          P&L attribution begins after the first trade closes. In DEMO,
          the first close usually happens within ~2 minutes of boot.
        </Empty>
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: "var(--sp-3)" }}>
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(3, minmax(0, 1fr))",
              gap: "var(--sp-3)",
            }}
          >
            <StatBlock
              label="TOTAL P&L"
              signal={total}
              value={`$${total.toFixed(2)}`}
              size="md"
            />
            <StatBlock
              label="N TRADES"
              value={String(data.n_trades ?? 0)}
              size="md"
            />
            <StatBlock
              label="WINDOW"
              value={data.window ?? windowKey}
              tone="info"
              size="md"
            />
          </div>
          <ul style={{ listStyle: "none", margin: 0, padding: 0 }}>
            {tiers.map((t) => (
              <TierBar key={t.name} tier={t} maxAbs={maxAbs} totalPnl={total} />
            ))}
          </ul>
          <div
            style={{
              fontSize: "10px",
              color: "var(--text-tertiary)",
              fontFamily: "var(--font-sans)",
              fontStyle: "italic",
              lineHeight: 1.5,
              borderTop: "1px solid var(--border-subtle)",
              paddingTop: 6,
            }}
          >
            v1 attribution uses decision-counting (pool split
            proportional to per-tier audit-row counts). Full
            counterfactual replay is forthcoming. Past performance is
            not indicative of future results.
          </div>
        </div>
      )}
    </Panel>
  );
}

function TierBar({
  tier,
  maxAbs,
  totalPnl,
}: {
  tier: TierContribution;
  maxAbs: number;
  totalPnl: number;
}) {
  const pct = Math.min(1, Math.abs(tier.pnl) / maxAbs);
  const isNeg = tier.pnl < 0;
  const color = isNeg
    ? "var(--neg)"
    : tier.pnl > 0
    ? "var(--pos)"
    : "var(--text-tertiary)";
  const sharePct =
    totalPnl !== 0 && tier.share_pct
      ? `${(tier.share_pct * 100).toFixed(1)}%`
      : "—";
  return (
    <li
      style={{
        display: "grid",
        gridTemplateColumns: "150px 1fr 90px 70px",
        alignItems: "center",
        gap: 8,
        padding: "5px 4px",
        fontFamily: "var(--font-mono)",
        fontSize: "var(--fs-xs)",
        borderBottom: "1px solid var(--border-subtle)",
      }}
      title={tier.label}
    >
      <span style={{ color: "var(--text-primary)", fontWeight: 700 }}>
        {tier.name}
      </span>
      <div
        style={{
          height: 14,
          background: "var(--bg-app)",
          borderRadius: 3,
          overflow: "hidden",
          position: "relative",
        }}
      >
        <div
          style={{
            position: "absolute",
            top: 0,
            bottom: 0,
            left: isNeg ? `${100 - pct * 100}%` : 0,
            width: `${pct * 100}%`,
            background: color,
            opacity: 0.85,
            transition: "width 250ms ease",
          }}
        />
      </div>
      <span
        className={tier.pnl > 0 ? "num num-pos" : tier.pnl < 0 ? "num num-neg" : "num"}
        style={{ textAlign: "right" }}
      >
        ${tier.pnl.toFixed(2)}
      </span>
      <span
        style={{
          color: "var(--text-tertiary)",
          textAlign: "right",
          fontSize: "10px",
        }}
        title={`${tier.n_decisions} audit rows for this tier in this window`}
      >
        {sharePct} · n={tier.n_decisions}
      </span>
    </li>
  );
}

function WindowChips({
  value,
  onChange,
}: {
  value: string;
  onChange: (v: string) => void;
}) {
  return (
    <div role="tablist" aria-label="Attribution window" style={{ display: "inline-flex", gap: 2 }}>
      {WINDOW_OPTS.map((o) => {
        const active = o.key === value;
        return (
          <button
            key={o.key}
            type="button"
            role="tab"
            aria-selected={active}
            onClick={() => onChange(o.key)}
            style={{
              padding: "2px 8px",
              fontFamily: "var(--font-mono)",
              fontSize: "10px",
              letterSpacing: "0.10em",
              background: active ? "var(--bg-app)" : "transparent",
              color: active ? "var(--text-primary)" : "var(--text-tertiary)",
              border: "1px solid",
              borderColor: active
                ? "var(--text-primary)"
                : "var(--border-subtle)",
              borderRadius: "var(--r-sm)",
              cursor: "pointer",
              fontWeight: 600,
            }}
          >
            {o.label}
          </button>
        );
      })}
    </div>
  );
}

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
