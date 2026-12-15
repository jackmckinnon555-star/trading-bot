/**
 * LearningCard — P.26.
 *
 * The headline visualisation of the bot's self-improvement work. Sits
 * just under StrategySummaryRow on the dashboard so the operator can
 * see at a glance:
 *
 *   1. Per-factor IC trend with active/muted state (Tier 1).
 *   2. Tunable params with their current vs default value (Tier 2).
 *   3. Recent auto-adjustments by tier (Tier 1/2/3 audit roll-up).
 *   4. The "what learning can/can't do" bound matrix from the plan.
 *
 * The point: when the operator complained that "the first buy was
 * straight Nvidia," the response is no longer "we have machinery for
 * that, you just can't see it" — it's *visible* now.
 */
import { useMemo, useState } from "react";
import { fmtTimeLocal } from "../../lib/format";
import { Panel, Pill } from "../primitives";
import { ConnectButton } from "../primitives/ConnectButton";
import { EmptyHint } from "../primitives/EmptyHint";
import {
  useAddFreezeWindow,
  useBacktestValidationHistory,
  useBucketCis,
  useCounterfactualForks,
  useDeleteFreezeWindow,
  useFreezeWindows,
  useLearning,
  useLlmCost,
  useRefineHistory,
  useRevertParam,
  useWalkForwardHistory,
} from "../../lib/hooks/useLearning";
import {
  usePendingReview,
  useDecideReview,
} from "../../lib/hooks/usePendingReview";
import { lookupStrategy } from "../../lib/strategy_catalog";
import type {
  FactorIc,
  LearningAdjustment,
  SelfRefineLastRun,
  TunableParam,
} from "../../types/api";
import type { PendingReviewItem } from "../../types/pendingReview";

export function LearningCard() {
  const { data, error, isLoading } = useLearning();
  const pending = usePendingReview();
  const proposals = useMemo(() => {
    const items = pending.data?.items ?? [];
    return items.filter(
      (p) => p.proposal_type && p.proposal_type !== "TRADE",
    );
  }, [pending.data]);

  return (
    <Panel
      title="LEARNING · LIVE ADAPTATION"
      subtitle="What the bot has learned from its own trades."
      meta={
        <div style={{ display: "inline-flex", gap: 6, alignItems: "center" }}>
          {data?.self_refine_last_run ? (
            <SelfRefinePill data={data.self_refine_last_run} />
          ) : null}
          {proposals.length > 0 ? (
            <Pill variant="warn" dot>
              {proposals.length} PROPOSAL{proposals.length === 1 ? "" : "S"}
            </Pill>
          ) : null}
          <Pill
            variant={
              error ? "err" : isLoading || !data ? "warn" : "ok"
            }
            dot
          >
            {error
              ? "WAITING"
              : isLoading || !data
              ? "…"
              : `${(data.factor_ic ?? []).length} FACTORS`}
          </Pill>
        </div>
      }
    >
      {!data ? (
        error ? (
          <Empty>Waiting for backend…</Empty>
        ) : (
          <EmptyHint
            summary="No learning state to render yet."
            ctaKey="e"
            ctaLabel="Open Learn drawer"
            trailing="— see how the four-tier learning architecture works while data accumulates."
          />
        )
      ) : (
        <div
          style={{
            display: "flex",
            flexDirection: "column",
            gap: "var(--sp-3)",
          }}
        >
          {proposals.length > 0 ? (
            <ProposalsSection
              rows={proposals}
              onRefetch={() => pending.refetch()}
            />
          ) : null}
          {/* P.45.V — `data-stack="auto"` so this 2-col grid collapses
              to a single column at <=900px (globals.css media query).
              Without it, each column shrank to ~192px on a narrow
              viewport while the inner promotion table keeps its
              ~258px intrinsic min-width — overflowing the panel and
              forcing a horizontal scroll below ~530px. */}
          <div
            data-stack="auto"
            style={{
              display: "grid",
              gridTemplateColumns: "minmax(0, 1fr) minmax(0, 1fr)",
              gap: "var(--sp-3)",
            }}
          >
            <FactorIcSection rows={data.factor_ic} />
            <TunableParamsSection rows={data.tunable_params} />
            <RecentAdjustments rows={data.recent_adjustments} />
            <BoundsTable bounds={data.tier_bounds} />
          </div>
          <Tier5VerdictsSection />
          <WalkForwardHistorySection />
          <RefineHistorySection />
          <FreezeWindowsSection />
          <BucketCisSection />
          <CounterfactualForksSection />
          <LlmCostSection />
        </div>
      )}
    </Panel>
  );
}

// ─────────────────────────── Tier 5 verdicts (P.27.B) ──────────────────

function Tier5VerdictsSection() {
  const { data, error } = useBacktestValidationHistory(20);
  if (error || !data || data.status !== "ok") return null;
  const items = data.items.slice(0, 10);
  return (
    <Section
      title={`TIER 5 BACKTEST VERDICTS · PASS ${data.summary.n_pass} · FAIL ${data.summary.n_fail} · INSUF ${data.summary.n_insufficient} · NEEDS-BARS ${data.summary.n_needs_bars}`}
    >
      {items.length === 0 ? (
        <FineEmpty>
          No Tier-5 validations yet. Once the daily Tier-2 tuner runs,
          every proposal lands here with its empirical verdict.
        </FineEmpty>
      ) : (
        <ul style={{ ...listStyle, gap: 4 }}>
          {items.map((v, i) => {
            const sid =
              lookupStrategy(v.strategy_id)?.display ?? v.strategy_id;
            const tone =
              v.verdict === "PASS"
                ? "ok"
                : v.verdict === "FAIL"
                ? "err"
                : v.verdict === "NEEDS_BAR_REPLAY"
                ? "neutral"
                : "warn";
            const sharpeStr =
              v.sharpe_current != null && v.sharpe_proposed != null
                ? `${v.sharpe_current.toFixed(2)}→${v.sharpe_proposed.toFixed(2)}`
                : "—";
            const ts = fmtTimeLocal(v.ts, { suffix: false });
            return (
              <li
                key={`${v.strategy_id}-${v.param}-${v.ts}-${i}`}
                style={{
                  display: "grid",
                  gridTemplateColumns: "60px 80px 1fr auto",
                  gap: 6,
                  padding: "3px 4px",
                  fontFamily: "var(--font-mono)",
                  fontSize: "10px",
                }}
                title={(v.reasons || []).join(" · ")}
              >
                <span
                  style={{
                    color: "var(--text-tertiary)",
                  }}
                >
                  {ts}
                </span>
                <Pill variant={tone}>{v.verdict}</Pill>
                <span
                  style={{
                    color: "var(--text-secondary)",
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                    whiteSpace: "nowrap",
                  }}
                >
                  <span
                    style={{
                      color: "var(--text-primary)",
                      fontWeight: 600,
                    }}
                  >
                    {sid}.{v.param}
                  </span>{" "}
                  {v.current_value.toFixed(2)} →{" "}
                  {v.proposed_value.toFixed(2)} · sharpe {sharpeStr}
                </span>
                <span
                  style={{
                    color: "var(--text-tertiary)",
                    fontSize: "9px",
                  }}
                >
                  n={v.n_trades_proposed}
                </span>
              </li>
            );
          })}
        </ul>
      )}
    </Section>
  );
}

// ─────────────────────────── LLM cost section (P.27.A) ─────────────────

function LlmCostSection() {
  const { data, error } = useLlmCost();
  // P.34 — when Anthropic isn't configured, surface a Connect CTA
  // instead of silently rendering nothing. Operator now knows the
  // feature exists + how to enable it.
  if (error) return null;
  if (data && data.status !== "ok") {
    return (
      <Section title="LLM SPEND · NOT CONFIGURED">
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            padding: "var(--sp-2) 0",
            gap: "var(--sp-2)",
            flexWrap: "wrap",
          }}
        >
          <span
            style={{
              color: "var(--text-tertiary)",
              fontSize: "var(--fs-xs)",
              flex: 1,
              minWidth: 200,
            }}
          >
            Connect Anthropic to enable LLM event-driven theses + Tier-4
            self-refine + daily report narrative. PAYG (~$0.17/mo for daily
            reports; usage metered, capped at $250 / 30 days).
          </span>
          <ConnectButton service="anthropic" />
        </div>
      </Section>
    );
  }
  if (!data) return null;
  const features = data.per_feature ?? {};
  const featureRows = Object.entries(features)
    .filter(([_, v]) => v.cap > 0)
    .sort((a, b) => b[1].pct - a[1].pct);
  return (
    <Section title={`LLM SPEND · ${data.action ?? "OK"} · GLOBAL ${
      data.cumulative_usd != null && data.budget_usd != null
        ? `$${data.cumulative_usd.toFixed(2)} / $${data.budget_usd.toFixed(2)}`
        : "—"
    }`}>
      {featureRows.length === 0 ? (
        <FineEmpty>
          No per-feature spend yet. First Anthropic call populates this.
        </FineEmpty>
      ) : (
        <ul style={{ ...listStyle, gap: 4 }}>
          {featureRows.map(([feat, c]) => (
            <li
              key={feat}
              style={{
                display: "grid",
                gridTemplateColumns: "1fr auto auto",
                gap: 8,
                padding: "3px 4px",
                fontFamily: "var(--font-mono)",
                fontSize: "10px",
              }}
            >
              <span
                style={{
                  color: "var(--text-secondary)",
                  fontWeight: 600,
                }}
              >
                {feat}
              </span>
              <span
                className="num"
                style={{
                  color:
                    c.pct >= 1
                      ? "var(--neg)"
                      : c.pct >= 0.8
                      ? "var(--amber)"
                      : "var(--text-secondary)",
                  minWidth: 90,
                  textAlign: "right",
                }}
              >
                ${c.spend.toFixed(2)} / ${c.cap.toFixed(2)}
              </span>
              <CostBar pct={c.pct} />
            </li>
          ))}
        </ul>
      )}
    </Section>
  );
}

function CostBar({ pct }: { pct: number }) {
  const clamped = Math.max(0, Math.min(1, pct));
  const color = pct >= 1 ? "var(--neg)" : pct >= 0.8 ? "var(--amber)" : "var(--pos)";
  return (
    <div
      style={{
        width: 80,
        height: 6,
        background: "var(--border-subtle)",
        borderRadius: 3,
        overflow: "hidden",
        alignSelf: "center",
      }}
    >
      <div
        style={{
          width: `${clamped * 100}%`,
          height: "100%",
          background: color,
        }}
      />
    </div>
  );
}

// ─────────────────────────── self-refine pill ───────────────────────────

function SelfRefinePill({ data }: { data: SelfRefineLastRun }) {
  const ts = data.ts ? new Date(data.ts).getTime() : 0;
  const ageMin = ts ? Math.floor((Date.now() - ts) / 60_000) : 0;
  const ageStr = ageMin < 60 ? `${ageMin}m` : `${Math.floor(ageMin / 60)}h`;
  return (
    <Pill
      variant="info"
      dot
      title={`Last critique ${ageStr} ago — ${data.summary}`}
    >
      CRITIQUE {ageStr} AGO
    </Pill>
  );
}

// ─────────────────────────── proposals ───────────────────────────

function ProposalsSection({
  rows,
  onRefetch,
}: {
  rows: PendingReviewItem[];
  onRefetch: () => void;
}) {
  return (
    <div
      style={{
        border: "1px solid var(--amber)",
        borderLeftWidth: 3,
        borderRadius: "var(--r-sm)",
        padding: "var(--sp-2)",
        background: "rgba(231,167,33,0.06)",
        display: "flex",
        flexDirection: "column",
        gap: 6,
      }}
    >
      <div
        style={{
          fontFamily: "var(--font-mono)",
          fontSize: "10px",
          letterSpacing: "0.10em",
          color: "var(--amber)",
          textTransform: "uppercase",
          fontWeight: 700,
        }}
      >
        Tier 4 · Pending operator review
      </div>
      <ul style={{ ...listStyle, gap: 4 }}>
        {rows.map((r) => (
          <ProposalRow key={r.id} row={r} onRefetch={onRefetch} />
        ))}
      </ul>
    </div>
  );
}

function ProposalRow({
  row,
  onRefetch,
}: {
  row: PendingReviewItem;
  onRefetch: () => void;
}) {
  const decide = useDecideReview();
  const extra = (row.extra ?? {}) as Record<string, unknown>;
  const display = lookupStrategy(row.strategy_id)?.display ?? row.strategy_id;
  const summary = summarizeProposal(row.proposal_type, extra, display);
  const conf = row.confidence != null ? `${(row.confidence * 100).toFixed(0)}%` : "—";

  const handle = (decision: "APPROVE" | "REJECT") => {
    if (decide.isPending) return;
    decide
      .mutateAsync({ id: row.id, decision })
      .then(() => onRefetch())
      .catch(() => {
        /* surface via mutation state */
      });
  };

  return (
    <li
      style={{
        display: "grid",
        gridTemplateColumns: "auto 1fr auto auto auto",
        gap: 8,
        alignItems: "center",
        padding: "5px 6px",
        borderTop: "1px solid var(--border-subtle)",
        fontFamily: "var(--font-mono)",
        fontSize: "var(--fs-xs)",
      }}
    >
      <Pill variant="info">{labelForType(row.proposal_type)}</Pill>
      <span
        style={{
          color: "var(--text-secondary)",
          overflow: "hidden",
          textOverflow: "ellipsis",
          whiteSpace: "nowrap",
        }}
        title={row.rationale ?? ""}
      >
        <span style={{ color: "var(--text-primary)", fontWeight: 700 }}>
          {summary}
        </span>
        {row.rationale ? (
          <span style={{ color: "var(--text-tertiary)", marginLeft: 6 }}>
            · {row.rationale}
          </span>
        ) : null}
      </span>
      <span style={{ color: "var(--text-tertiary)", fontSize: "10px" }}>
        conf {conf}
      </span>
      <button
        type="button"
        onClick={() => handle("REJECT")}
        disabled={decide.isPending}
        style={btnStyle("var(--neg)")}
      >
        Reject
      </button>
      <button
        type="button"
        onClick={() => handle("APPROVE")}
        disabled={decide.isPending}
        style={btnStyle("var(--pos)")}
      >
        Approve
      </button>
    </li>
  );
}

function labelForType(t: string): string {
  if (t === "PARAM_ADJUSTMENT") return "TUNE";
  if (t === "STRATEGY_DISABLE") return "DISABLE";
  if (t === "STRATEGY_ENABLE") return "ENABLE";
  return t;
}

function summarizeProposal(
  ptype: string,
  extra: Record<string, unknown>,
  strategyDisplay: string,
): string {
  if (ptype === "PARAM_ADJUSTMENT") {
    const param = String(extra.param ?? "?");
    const fromV = extra.from_value;
    const toV = extra.to_value;
    if (typeof fromV === "number" && typeof toV === "number") {
      return `${strategyDisplay} · ${param} ${fromV.toFixed(2)} → ${toV.toFixed(2)}`;
    }
    return `${strategyDisplay} · ${param}`;
  }
  if (ptype === "STRATEGY_DISABLE") return `${strategyDisplay} · disable`;
  if (ptype === "STRATEGY_ENABLE") return `${strategyDisplay} · enable`;
  return strategyDisplay;
}

function btnStyle(color: string): React.CSSProperties {
  return {
    background: "transparent",
    border: `1px solid ${color}`,
    color,
    padding: "2px 8px",
    fontSize: "10px",
    letterSpacing: "0.06em",
    fontFamily: "var(--font-mono)",
    cursor: "pointer",
    borderRadius: "var(--r-sm)",
    fontWeight: 700,
    textTransform: "uppercase",
  };
}

// ─────────────────────────── factor IC ───────────────────────────

function FactorIcSection({ rows }: { rows: FactorIc[] }) {
  const visible = useMemo(() => rows.slice(0, 8), [rows]);
  return (
    <Section title="PER-FACTOR IC · TIER 1">
      {rows.length === 0 ? (
        <FineEmpty>
          No closed-trade observations yet. IC populates after the first
          ~30 closes.
        </FineEmpty>
      ) : (
        <ul style={listStyle}>
          {visible.map((f) => (
            <li
              key={f.factor_id}
              style={{
                ...rowStyle,
                color: f.muted ? "var(--text-tertiary)" : "var(--text-secondary)",
              }}
              title={`n=${f.n_trades} · IC=${f.rolling_ic.toFixed(4)}`}
            >
              <span style={{ flex: 1, fontWeight: 600 }}>{f.factor_id}</span>
              <span
                className={
                  f.rolling_ic > 0
                    ? "num num-pos"
                    : f.rolling_ic < 0
                    ? "num num-neg"
                    : "num"
                }
                style={{ minWidth: 64, textAlign: "right" }}
              >
                {f.rolling_ic >= 0 ? "+" : ""}
                {f.rolling_ic.toFixed(3)}
              </span>
              <span
                style={{
                  marginLeft: 6,
                  fontSize: "9px",
                  color: "var(--text-tertiary)",
                }}
              >
                n={f.n_trades}
              </span>
              {f.muted ? (
                <Pill variant="warn">MUTED</Pill>
              ) : (
                <Pill variant="ok">ACTIVE</Pill>
              )}
            </li>
          ))}
        </ul>
      )}
    </Section>
  );
}

// ─────────────────────────── tunable params ───────────────────────────

function TunableParamsSection({ rows }: { rows: TunableParam[] }) {
  const groupedByStrategy = useMemo(() => {
    const m = new Map<string, TunableParam[]>();
    for (const p of rows) {
      if (!m.has(p.strategy_id)) m.set(p.strategy_id, []);
      m.get(p.strategy_id)!.push(p);
    }
    return Array.from(m.entries());
  }, [rows]);

  return (
    <Section title="TUNABLE PARAMS · TIER 2 BANDS">
      {rows.length === 0 ? (
        <FineEmpty>No tunable params registered.</FineEmpty>
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
          {groupedByStrategy.map(([strategyId, params]) => {
            const display = lookupStrategy(strategyId)?.display ?? strategyId;
            return (
              <div key={strategyId}>
                <div
                  style={{
                    color: "var(--text-tertiary)",
                    fontSize: "10px",
                    letterSpacing: "0.06em",
                    textTransform: "uppercase",
                    fontFamily: "var(--font-mono)",
                    fontWeight: 700,
                    marginTop: 2,
                  }}
                >
                  {display}
                </div>
                <ul style={listStyle}>
                  {params.map((p) => (
                    <ParamRow key={p.name} param={p} />
                  ))}
                </ul>
              </div>
            );
          })}
        </div>
      )}
    </Section>
  );
}

function ParamRow({ param }: { param: TunableParam }) {
  const tuned = Math.abs(param.current - param.default) > 1e-9;
  const revert = useRevertParam();
  const onRevert = () => {
    if (revert.isPending) return;
    if (
      !window.confirm(
        `Revert ${param.strategy_id}.${param.name} from ${param.current.toFixed(2)} back to its prior value?`,
      )
    ) {
      return;
    }
    revert.mutate({
      strategy_id: param.strategy_id,
      param: param.name,
    });
  };
  return (
    <li
      style={rowStyle}
      title={`${param.desc}\nband [${param.band_lo.toFixed(2)}, ${param.band_hi.toFixed(2)}]`}
    >
      <span style={{ flex: 1 }}>{param.name}</span>
      <span
        className="num"
        style={{
          color: tuned ? "var(--cyan)" : "var(--text-secondary)",
          minWidth: 72,
          textAlign: "right",
          fontWeight: tuned ? 700 : 500,
        }}
      >
        {tuned
          ? `${param.default.toFixed(2)} → ${param.current.toFixed(2)}`
          : param.default.toFixed(2)}
      </span>
      {tuned ? (
        <button
          type="button"
          onClick={onRevert}
          disabled={revert.isPending}
          style={{
            background: "transparent",
            border: "1px solid var(--border-default)",
            color: "var(--text-secondary)",
            padding: "1px 6px",
            fontSize: "9px",
            letterSpacing: "0.06em",
            fontFamily: "var(--font-mono)",
            cursor: "pointer",
            borderRadius: "var(--r-sm)",
            textTransform: "uppercase",
          }}
          title="Revert to prior value"
        >
          {revert.isPending ? "…" : "Revert"}
        </button>
      ) : (
        <span style={{ width: 50 }} />
      )}
    </li>
  );
}

// ─────────────────────────── recent adjustments ───────────────────────────

function RecentAdjustments({ rows }: { rows: LearningAdjustment[] }) {
  return (
    <Section title="AUTO-ADJUSTMENTS · LAST 30">
      {rows.length === 0 ? (
        <FineEmpty>
          No auto-adjustments yet. Tier 1 will mute a factor when its
          rolling IC drops below -0.02 over 50+ obs.
        </FineEmpty>
      ) : (
        <ul style={{ ...listStyle, maxHeight: 220, overflowY: "auto" }}>
          {rows.map((r) => (
            <AdjustmentRow key={r.id} row={r} />
          ))}
        </ul>
      )}
    </Section>
  );
}

function AdjustmentRow({ row }: { row: LearningAdjustment }) {
  const ts = fmtTimeLocal(row.ts, { suffix: false });
  const tier = tierForAction(row.action);
  const summary = summarizeAdjustment(row);
  return (
    <li
      style={{
        ...rowStyle,
        gridTemplateColumns: "60px 80px 1fr",
        display: "grid",
      }}
    >
      <span style={{ color: "var(--text-tertiary)", fontSize: "10px" }}>
        {ts}
      </span>
      <Pill
        variant={
          tier === "TIER_1"
            ? "ok"
            : tier === "TIER_2"
            ? "info"
            : tier === "TIER_3"
            ? "warn"
            : "neutral"
        }
      >
        {tier.replace("TIER_", "T")}
      </Pill>
      <span
        style={{
          color: "var(--text-secondary)",
          fontSize: "var(--fs-xs)",
          overflow: "hidden",
          textOverflow: "ellipsis",
          whiteSpace: "nowrap",
        }}
        title={summary}
      >
        {summary}
      </span>
    </li>
  );
}

function tierForAction(action: string): string {
  if (action.startsWith("FACTOR_AUTO_")) return "TIER_1";
  if (action === "PARAM_TUNED_TIER2" || action === "PARAM_ADJUSTMENT_APPLIED")
    return "TIER_2";
  if (action.startsWith("STRATEGY_AUTO_") || action === "PARAM_TUNED_TIER3")
    return "TIER_3";
  return "TIER_?";
}

function summarizeAdjustment(row: LearningAdjustment): string {
  const p = row.payload || {};
  if (row.action === "PARAM_TUNED_TIER2" || row.action === "PARAM_ADJUSTMENT_APPLIED") {
    const sid = p.strategy_id ?? "?";
    const name = p.param ?? "?";
    const from = typeof p.from_value === "number" ? p.from_value : null;
    const to = typeof p.to_value === "number" ? p.to_value : null;
    if (from != null && to != null) {
      return `${sid}.${name}: ${from.toFixed(2)} → ${to.toFixed(2)} · ${p.reason ?? ""}`;
    }
    return `${sid}.${name} (no values)`;
  }
  if (row.action === "FACTOR_AUTO_MUTED") {
    return `${p.factor ?? "?"} muted · IC=${(p.ic as number)?.toFixed?.(3) ?? "?"}`;
  }
  if (row.action === "FACTOR_AUTO_UNMUTED") {
    return `${p.factor ?? "?"} unmuted · IC=${(p.ic as number)?.toFixed?.(3) ?? "?"}`;
  }
  if (row.action === "STRATEGY_AUTO_DISABLED") {
    return `${p.strategy_id ?? "?"} auto-disabled · ${p.reason ?? ""}`;
  }
  return row.action;
}

// ─────────────────────────── bounds matrix ───────────────────────────

function BoundsTable({
  bounds,
}: {
  bounds: import("../../types/api").LearningStateResponse["tier_bounds"];
}) {
  const rows: Array<[string, import("../../types/api").TierBoundsPayload]> = [
    ["TIER 1", bounds.TIER_1],
    ["TIER 2", bounds.TIER_2],
    ["TIER 3", bounds.TIER_3],
    ["TIER 4", bounds.TIER_4],
  ];
  return (
    <Section title="WHAT LEARNING CAN DO · BOUNDS">
      <table
        style={{
          width: "100%",
          borderCollapse: "collapse",
          fontFamily: "var(--font-mono)",
          fontSize: "10px",
        }}
      >
        <thead>
          <tr style={{ color: "var(--text-tertiary)" }}>
            <th style={tdHead}>TIER</th>
            <th style={tdHead}>PARAM</th>
            <th style={tdHead}>SLEEVE</th>
            <th style={tdHead}>DISABLE</th>
            <th style={tdHead}>PROMOTE→LIVE</th>
          </tr>
        </thead>
        <tbody>
          {rows.map(([label, b]) => (
            <tr key={label} style={{ borderTop: "1px solid var(--border-subtle)" }}>
              <td style={tdCell}>{label}</td>
              <td style={tdCell}>
                {b.max_param_change_pct === 0
                  ? "—"
                  : `±${(b.max_param_change_pct * 100).toFixed(0)}%`}
              </td>
              <td style={tdCell}>
                {b.max_sleeve_change_pct === 0
                  ? "—"
                  : `±${(b.max_sleeve_change_pct * 100).toFixed(0)}%`}
              </td>
              <td style={tdCell}>{b.can_disable_strategy ? "✓" : "—"}</td>
              <td style={tdCell}>{b.can_promote_to_live ? "✓" : "✗"}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <div
        style={{
          color: "var(--text-tertiary)",
          fontSize: "10px",
          marginTop: 4,
          fontFamily: "var(--font-sans)",
          fontStyle: "italic",
          lineHeight: 1.4,
        }}
      >
        Past performance is not indicative of future results. Learning
        compounds noise as well as signal.
      </div>
    </Section>
  );
}

// ─────────────────────────── building blocks ───────────────────────────

function Section({
  title,
  children,
}: {
  title: string;
  children: React.ReactNode;
}) {
  return (
    <div
      style={{
        display: "flex",
        flexDirection: "column",
        gap: 4,
        border: "1px solid var(--border-subtle)",
        borderRadius: "var(--r-sm)",
        padding: "var(--sp-2)",
      }}
    >
      <div
        style={{
          fontFamily: "var(--font-mono)",
          fontSize: "10px",
          letterSpacing: "0.10em",
          color: "var(--text-tertiary)",
          textTransform: "uppercase",
          fontWeight: 700,
          marginBottom: 2,
        }}
      >
        {title}
      </div>
      {children}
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

function FineEmpty({ children }: { children: React.ReactNode }) {
  return (
    <div
      style={{
        color: "var(--text-tertiary)",
        fontSize: "10px",
        fontFamily: "var(--font-sans)",
        fontStyle: "italic",
        padding: "4px 0",
      }}
    >
      {children}
    </div>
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
  alignItems: "center",
  gap: 6,
  padding: "3px 4px",
  fontFamily: "var(--font-mono)",
  fontSize: "var(--fs-xs)",
};

const tdHead: React.CSSProperties = {
  textAlign: "left",
  padding: "4px 6px",
  fontSize: "9px",
  letterSpacing: "0.06em",
  color: "var(--text-tertiary)",
  fontWeight: 500,
};

const tdCell: React.CSSProperties = {
  padding: "4px 6px",
  fontSize: "10px",
  color: "var(--text-secondary)",
};


// ─────────────────────────── P.29 / §P.28.C UI sections ───────────────────────────


function WalkForwardHistorySection() {
  const { data, error } = useWalkForwardHistory(30);
  if (error || !data || data.status !== "ok") return null;
  const items = data.items.slice(0, 10);
  return (
    <Section
      title={`WALK-FORWARD CV · KEPT ${data.summary.n_kept} · REVERTED ${data.summary.n_reverted}`}
    >
      {items.length === 0 ? (
        <FineEmpty>
          No walk-forward CV outcomes yet. Weekly cron runs against
          tuned params; reverts here when held-out data fails.
        </FineEmpty>
      ) : (
        <ul style={listStyle}>
          {items.map((it, i) => (
            <li
              key={`${it.ts}-${i}`}
              style={{
                display: "grid",
                gridTemplateColumns: "120px 90px 1fr 80px",
                gap: 8,
                padding: "4px 6px",
                fontFamily: "var(--font-mono)",
                fontSize: "var(--fs-xs)",
                borderBottom: "1px solid var(--border-subtle)",
              }}
            >
              <span style={{ color: "var(--text-tertiary)" }}>
                {it.ts ? new Date(it.ts).toLocaleString() : "—"}
              </span>
              <Pill
                variant={
                  it.action === "WALK_FORWARD_REVERTED" ? "warn" : "ok"
                }
                dot
              >
                {it.action === "WALK_FORWARD_REVERTED" ? "REVERTED" : "KEPT"}
              </Pill>
              <span style={{ color: "var(--text-primary)" }}>
                {it.strategy_id}.{it.param}
              </span>
              <span
                style={{
                  textAlign: "right",
                  color: "var(--text-secondary)",
                  fontSize: "10px",
                }}
              >
                {it.tuned_value !== null
                  ? `→ ${it.tuned_value.toFixed(2)}`
                  : ""}
              </span>
            </li>
          ))}
        </ul>
      )}
    </Section>
  );
}


function RefineHistorySection() {
  const { data, error } = useRefineHistory(8);
  if (error || !data || data.status !== "ok") return null;
  const items = data.items;
  return (
    <Section
      title={`SELF-REFINE HISTORY · LAST ${items.length}`}
    >
      {items.length === 0 ? (
        <FineEmpty>
          No Tier-4 critiques yet. Self-refine runs every 6h when an
          Anthropic key is configured.
        </FineEmpty>
      ) : (
        <ul style={listStyle}>
          {items.map((it, i) => (
            <li
              key={`${it.ts}-${i}`}
              style={{
                display: "flex",
                flexDirection: "column",
                gap: 2,
                padding: "6px 6px",
                borderBottom: "1px solid var(--border-subtle)",
              }}
            >
              <div
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  fontFamily: "var(--font-mono)",
                  fontSize: "10px",
                  color: "var(--text-tertiary)",
                }}
              >
                <span>{it.ts ? new Date(it.ts).toLocaleString() : "—"}</span>
                <span>
                  {it.n_proposals ?? 0} prop · {it.governor_action ?? "OK"}
                </span>
              </div>
              <div
                style={{
                  fontSize: "var(--fs-xs)",
                  color: "var(--text-primary)",
                  lineHeight: 1.4,
                }}
              >
                {it.summary || "(no summary)"}
              </div>
              {it.kinds && it.kinds.length > 0 ? (
                <div
                  style={{
                    fontSize: "10px",
                    color: "var(--text-tertiary)",
                  }}
                >
                  kinds: {it.kinds.join(", ")}
                </div>
              ) : null}
            </li>
          ))}
        </ul>
      )}
    </Section>
  );
}


function FreezeWindowsSection() {
  const { data, error, refetch } = useFreezeWindows();
  const addMutation = useAddFreezeWindow();
  const deleteMutation = useDeleteFreezeWindow();
  const [showForm, setShowForm] = useState(false);
  const [strategy, setStrategy] = useState("");
  const [param, setParam] = useState("");
  const [fromIso, setFromIso] = useState("");
  const [untilIso, setUntilIso] = useState("");
  const [reason, setReason] = useState("");

  if (error) return null;
  const active = data?.active ?? [];

  const onSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      await addMutation.mutateAsync({
        strategy_id: strategy || null,
        param: param || null,
        from_iso: fromIso,
        until_iso: untilIso,
        reason: reason || null,
      });
      setStrategy("");
      setParam("");
      setFromIso("");
      setUntilIso("");
      setReason("");
      setShowForm(false);
      void refetch();
    } catch {
      /* surfaced via mutation state */
    }
  };

  return (
    <Section title={`FREEZE WINDOWS · ${active.length} ACTIVE`}>
      {active.length === 0 ? (
        <FineEmpty>
          No active freezes. Declare one to pin a (strategy, param)
          against Tier-2 auto-tuning during a date range.
        </FineEmpty>
      ) : (
        <ul style={listStyle}>
          {active.map((f) => (
            <li
              key={f.id}
              style={{
                display: "grid",
                gridTemplateColumns: "1fr 1fr 1fr 80px",
                gap: 8,
                padding: "4px 6px",
                fontFamily: "var(--font-mono)",
                fontSize: "var(--fs-xs)",
                borderBottom: "1px solid var(--border-subtle)",
              }}
            >
              <span style={{ color: "var(--text-primary)" }}>
                {f.strategy_id ?? "*"}
                {f.param ? `.${f.param}` : ""}
              </span>
              <span style={{ color: "var(--text-tertiary)" }}>
                {new Date(f.from_iso).toLocaleDateString()} →{" "}
                {new Date(f.until_iso).toLocaleDateString()}
              </span>
              <span
                style={{
                  color: "var(--text-secondary)",
                  fontSize: "10px",
                }}
              >
                {f.reason ?? ""}
              </span>
              <button
                type="button"
                onClick={() => {
                  void deleteMutation.mutateAsync(f.id).then(() => refetch());
                }}
                style={{
                  fontSize: "10px",
                  background: "transparent",
                  border: "1px solid var(--border-subtle)",
                  color: "var(--text-tertiary)",
                  cursor: "pointer",
                  padding: "1px 6px",
                }}
              >
                ✕
              </button>
            </li>
          ))}
        </ul>
      )}
      {showForm ? (
        <form
          onSubmit={onSubmit}
          style={{
            display: "grid",
            gridTemplateColumns: "1fr 1fr",
            gap: 6,
            paddingTop: 8,
            fontSize: "10px",
            fontFamily: "var(--font-mono)",
          }}
        >
          <input
            placeholder="strategy_id (blank = global)"
            value={strategy}
            onChange={(e) => setStrategy(e.target.value)}
            style={inputStyle}
          />
          <input
            placeholder="param (blank = whole strategy)"
            value={param}
            onChange={(e) => setParam(e.target.value)}
            style={inputStyle}
          />
          <input
            type="datetime-local"
            value={fromIso}
            onChange={(e) =>
              setFromIso(e.target.value + ":00Z")
            }
            style={inputStyle}
            required
          />
          <input
            type="datetime-local"
            value={untilIso}
            onChange={(e) =>
              setUntilIso(e.target.value + ":00Z")
            }
            style={inputStyle}
            required
          />
          <input
            placeholder="reason"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            style={{ ...inputStyle, gridColumn: "1 / 3" }}
          />
          <div
            style={{
              gridColumn: "1 / 3",
              display: "flex",
              gap: 6,
              justifyContent: "flex-end",
            }}
          >
            <button
              type="button"
              onClick={() => setShowForm(false)}
              style={btnSecondaryStyle}
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={addMutation.isPending}
              style={btnPrimaryStyle}
            >
              {addMutation.isPending ? "Adding…" : "Add freeze"}
            </button>
          </div>
        </form>
      ) : (
        <button
          type="button"
          onClick={() => setShowForm(true)}
          style={{
            ...btnSecondaryStyle,
            marginTop: 8,
          }}
        >
          + Declare freeze
        </button>
      )}
    </Section>
  );
}


function BucketCisSection() {
  const { data, error } = useBucketCis();
  if (error || !data || data.status !== "ok") return null;
  const buckets = Object.values(data.buckets);
  if (buckets.length === 0) return null;
  return (
    <Section
      title={`BAYESIAN BUCKETS · ${data.feature_flag === "bayesian" ? "ACTIVE" : "SHADOW (EWMA canonical)"}`}
    >
      <ul style={listStyle}>
        {buckets.slice(0, 10).map((b) => (
          <li
            key={b.key}
            style={{
              display: "grid",
              gridTemplateColumns: "1fr 60px 60px 100px 50px",
              gap: 8,
              padding: "4px 6px",
              fontFamily: "var(--font-mono)",
              fontSize: "var(--fs-xs)",
              borderBottom: "1px solid var(--border-subtle)",
            }}
          >
            <span style={{ color: "var(--text-primary)" }}>{b.key}</span>
            <span
              style={{
                textAlign: "right",
                color: "var(--text-secondary)",
              }}
            >
              α {b.alpha.toFixed(1)}
            </span>
            <span
              style={{
                textAlign: "right",
                color: "var(--text-secondary)",
              }}
            >
              β {b.beta.toFixed(1)}
            </span>
            <span
              style={{
                textAlign: "right",
                color: "var(--text-secondary)",
                fontSize: "10px",
              }}
            >
              {(b.mean * 100).toFixed(1)}%
              <span style={{ color: "var(--text-tertiary)", marginLeft: 4 }}>
                [{(b.ci_low * 100).toFixed(0)}-{(b.ci_high * 100).toFixed(0)}%]
              </span>
            </span>
            <span
              style={{
                textAlign: "right",
                color: "var(--text-tertiary)",
                fontSize: "10px",
              }}
            >
              n={b.n}
            </span>
          </li>
        ))}
      </ul>
    </Section>
  );
}


function CounterfactualForksSection() {
  const { data, error } = useCounterfactualForks(20);
  if (error || !data || data.status !== "ok") return null;
  const items = data.items;
  if (items.length === 0) return null;
  return (
    <Section title={`COUNTERFACTUAL FORKS · ${items.length}`}>
      <ul style={listStyle}>
        {items.slice(0, 10).map((f) => {
          const collapsed = f.ts_collapsed !== null;
          const delta = f.delta;
          const deltaColor = delta == null
            ? "var(--text-tertiary)"
            : delta > 0
              ? "var(--neg)"  // counterfactual > canonical = operator's call cost P&L
              : "var(--pos)"; // counterfactual ≤ canonical = operator's call paid off
          return (
            <li
              key={f.id}
              style={{
                display: "grid",
                gridTemplateColumns: "120px 1fr 80px 100px",
                gap: 8,
                padding: "4px 6px",
                fontFamily: "var(--font-mono)",
                fontSize: "var(--fs-xs)",
                borderBottom: "1px solid var(--border-subtle)",
              }}
            >
              <span style={{ color: "var(--text-tertiary)" }}>
                {f.ts_started
                  ? new Date(f.ts_started).toLocaleDateString()
                  : "—"}
              </span>
              <span style={{ color: "var(--text-primary)" }}>
                {f.strategy_id} · {f.proposal_kind}
              </span>
              <Pill
                variant={collapsed ? "neutral" : "warn"}
                dot
              >
                {collapsed ? "DONE" : "ACTIVE"}
              </Pill>
              <span
                style={{
                  textAlign: "right",
                  color: deltaColor,
                  fontFamily: "var(--font-mono)",
                }}
              >
                {delta != null ? `Δ $${delta.toFixed(0)}` : ""}
              </span>
            </li>
          );
        })}
      </ul>
    </Section>
  );
}


const inputStyle: React.CSSProperties = {
  background: "transparent",
  border: "1px solid var(--border-subtle)",
  color: "var(--text-primary)",
  fontFamily: "var(--font-mono)",
  fontSize: "10px",
  padding: "4px 6px",
};

const btnPrimaryStyle: React.CSSProperties = {
  background: "var(--accent-emit)",
  border: "1px solid var(--accent-emit)",
  color: "var(--text-inverted, #000)",
  fontFamily: "var(--font-mono)",
  fontSize: "10px",
  padding: "4px 10px",
  cursor: "pointer",
};

const btnSecondaryStyle: React.CSSProperties = {
  background: "transparent",
  border: "1px solid var(--border-subtle)",
  color: "var(--text-secondary)",
  fontFamily: "var(--font-mono)",
  fontSize: "10px",
  padding: "4px 10px",
  cursor: "pointer",
};
