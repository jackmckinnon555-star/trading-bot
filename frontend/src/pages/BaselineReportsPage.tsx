/**
 * BaselineReportsPage — /baseline route (P.41.H.D).
 *
 * Left rail: most-recent-first list of weekly reports.
 * Right pane: selected report detail — Anthropic narrative + per-strategy
 *   projection table (4 capital tiers) + aggregate row.
 * Header: "Generate report now" button (calls
 *   POST /api/baseline/reports/generate, idempotent on ISO week).
 *
 * When the baseline subsystem is off, renders an empty state with a
 * one-click "Open Settings" affordance.
 */
import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";

import { Panel, Pill, StatBlock } from "../components/primitives";
import { fmtMoney, fmtPct } from "../lib/format";
import {
  useBaselineReport,
  useBaselineReports,
  useBaselineState,
  useGenerateBaselineReport,
} from "../lib/hooks/useBaseline";
import type {
  BaselinePeriodKind,
  BaselineReportSummary,
} from "../types/baseline";


const PERIOD_KINDS: BaselinePeriodKind[] = ["WEEKLY", "MONTHLY", "ANNUAL"];


function _parsePeriodKind(raw: string | null): BaselinePeriodKind {
  const upper = (raw ?? "WEEKLY").toUpperCase();
  if (PERIOD_KINDS.includes(upper as BaselinePeriodKind))
    return upper as BaselinePeriodKind;
  return "WEEKLY";
}


export default function BaselineReportsPage(): JSX.Element {
  const stateQ = useBaselineState();
  const enabled = stateQ.data?.enabled !== false; // true when null/undef (loading)

  // P.41.I — period_kind from URL with WEEKLY default. URL syncs both
  // ways so deep-links (`/baseline?period_kind=MONTHLY`) work.
  const [searchParams, setSearchParams] = useSearchParams();
  const periodKind = _parsePeriodKind(searchParams.get("period_kind"));

  const reports = useBaselineReports(20, periodKind);
  const [selectedLabel, setSelectedLabel] = useState<string | null>(null);
  const reportQ = useBaselineReport(selectedLabel, periodKind);
  const generate = useGenerateBaselineReport();

  // Auto-select first report on chip switch OR first load.
  useEffect(() => {
    const list = reports.data?.reports;
    if (list && list.length > 0) {
      const first = list[0];
      if (!first) return;
      // If current selection isn't in the new list, reset to first.
      const present = list.some(
        (r) => (r.period_label ?? r.iso_week) === selectedLabel,
      );
      if (!present) {
        setSelectedLabel(first.period_label ?? first.iso_week);
      }
    } else if (list && list.length === 0) {
      setSelectedLabel(null);
    }
  }, [reports.data, selectedLabel]);

  const onGenerate = async () => {
    try {
      const res = await generate.mutateAsync(periodKind);
      setSelectedLabel(res.period_label ?? res.iso_week);
    } catch {
      /* surface via mutation.error below */
    }
  };

  const setPeriodKind = (k: BaselinePeriodKind) => {
    const next = new URLSearchParams(searchParams);
    if (k === "WEEKLY") next.delete("period_kind");
    else next.set("period_kind", k);
    setSearchParams(next, { replace: true });
    // Clear selection so the new chip's list takes over.
    setSelectedLabel(null);
  };

  return (
    <div
      style={{
        display: "flex",
        flexDirection: "column",
        gap: "var(--sp-4)",
        padding: "var(--sp-4)",
      }}
    >
      <header
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          gap: "var(--sp-3)",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: "var(--sp-3)" }}>
          <Link
            to="/"
            style={{
              fontSize: "var(--fs-xs)",
              color: "var(--text-tertiary)",
              letterSpacing: "0.08em",
              textTransform: "uppercase",
              textDecoration: "none",
            }}
          >
            ← Dashboard
          </Link>
          <span
            style={{
              fontSize: "var(--fs-md)",
              fontWeight: 600,
              letterSpacing: "0.08em",
              textTransform: "uppercase",
            }}
          >
            BASELINE Reports
          </span>
          {stateQ.data?.enabled === false ? (
            <Pill variant="warn">SUBSYSTEM OFF</Pill>
          ) : (
            <Pill variant="info">PARALLEL</Pill>
          )}
        </div>
        <div style={{ display: "flex", gap: "var(--sp-2)" }}>
          <button
            type="button"
            onClick={onGenerate}
            disabled={generate.isPending || !enabled}
            title={
              enabled
                ? "Generate (or refresh) this ISO week's report"
                : "Turn baseline on in Settings first."
            }
            style={{
              background: "var(--cyan-dim, rgba(74, 214, 255, 0.1))",
              border: "1px solid var(--cyan)",
              color: "var(--cyan)",
              padding: "6px 14px",
              fontSize: "var(--fs-xs)",
              fontWeight: 600,
              letterSpacing: "0.08em",
              textTransform: "uppercase",
              borderRadius: "var(--r-sm)",
              cursor: enabled && !generate.isPending ? "pointer" : "not-allowed",
              opacity: enabled && !generate.isPending ? 1 : 0.5,
            }}
          >
            {generate.isPending ? "Generating…" : "Generate Report Now"}
          </button>
        </div>
      </header>

      {!enabled ? (
        <Panel title="BASELINE OFF">
          <div
            style={{
              padding: "var(--sp-4)",
              color: "var(--text-secondary)",
              fontSize: "var(--fs-sm)",
              lineHeight: 1.5,
            }}
          >
            The baseline subsystem isn't running. Open{" "}
            <a
              href="#"
              onClick={(e) => {
                e.preventDefault();
                window.dispatchEvent(
                  new CustomEvent("tra:open-drawer", {
                    detail: "settings",
                  }),
                );
              }}
              style={{ color: "var(--cyan)" }}
            >
              Settings → Baseline
            </a>{" "}
            to enable it. The subsystem trades every registered strategy
            against a virtual $10k book and writes weekly reports here.
          </div>
        </Panel>
      ) : (
        <>
          <PeriodKindChipRow
            current={periodKind}
            onChange={setPeriodKind}
          />
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "320px minmax(0, 1fr)",
              gap: "var(--sp-3)",
            }}
          >
            <ReportListPanel
              reports={reports.data?.reports ?? []}
              selectedLabel={selectedLabel}
              onSelect={setSelectedLabel}
              loading={reports.isLoading}
              empty={
                reports.data?.reports?.length === 0 &&
                !reports.isLoading
              }
            />
            <ReportDetailPanel
              periodLabel={selectedLabel}
              payload={reportQ.data?.payload ?? null}
              narrativeMd={reportQ.data?.narrative_md ?? null}
              loading={Boolean(selectedLabel) && reportQ.isLoading}
              errored={Boolean(selectedLabel) && reportQ.isError}
            />
          </div>
        </>
      )}
    </div>
  );
}


function PeriodKindChipRow(props: {
  current: BaselinePeriodKind;
  onChange: (k: BaselinePeriodKind) => void;
}): JSX.Element {
  return (
    <div
      data-testid="period-chip-row"
      style={{ display: "flex", gap: "var(--sp-1)" }}
    >
      {PERIOD_KINDS.map((k) => {
        const active = props.current === k;
        return (
          <button
            key={k}
            type="button"
            data-period-kind={k}
            data-active={active ? "true" : "false"}
            onClick={() => props.onChange(k)}
            style={{
              padding: "6px 14px",
              fontSize: "var(--fs-xs)",
              fontWeight: 600,
              letterSpacing: "0.08em",
              textTransform: "uppercase",
              borderRadius: "var(--r-sm)",
              cursor: "pointer",
              background: active
                ? "var(--cyan-dim, rgba(74, 214, 255, 0.1))"
                : "transparent",
              border: active
                ? "1px solid var(--cyan)"
                : "1px solid var(--border-subtle)",
              color: active ? "var(--cyan)" : "var(--text-secondary)",
            }}
          >
            {k}
          </button>
        );
      })}
    </div>
  );
}


function ReportListPanel(props: {
  reports: BaselineReportSummary[];
  selectedLabel: string | null;
  onSelect: (w: string) => void;
  loading: boolean;
  empty: boolean;
}): JSX.Element {
  return (
    <Panel title="REPORTS">
      {props.loading ? (
        <div
          style={{
            padding: "var(--sp-3)",
            color: "var(--text-tertiary)",
            fontSize: "var(--fs-xs)",
          }}
        >
          Loading…
        </div>
      ) : props.empty ? (
        <div
          style={{
            padding: "var(--sp-3)",
            color: "var(--text-tertiary)",
            fontSize: "var(--fs-xs)",
            lineHeight: 1.5,
          }}
        >
          No reports yet. Click "Generate Report Now" to create the first
          report for this ISO week (the weekly cron also fires every
          Sunday at 17:00 ET).
        </div>
      ) : (
        <div style={{ display: "flex", flexDirection: "column" }}>
          {props.reports.map((r) => {
            const label = r.period_label ?? r.iso_week;
            const isSel = label === props.selectedLabel;
            return (
              <button
                type="button"
                key={`${r.period_kind ?? "WEEKLY"}|${label}`}
                onClick={() => props.onSelect(label)}
                data-period-label={label}
                style={{
                  background: isSel
                    ? "var(--bg-panel-elevated)"
                    : "transparent",
                  border: "none",
                  borderLeft: isSel
                    ? "2px solid var(--cyan)"
                    : "2px solid transparent",
                  textAlign: "left",
                  padding: "var(--sp-2) var(--sp-3)",
                  color: "var(--text-primary)",
                  fontSize: "var(--fs-xs)",
                  cursor: "pointer",
                  display: "flex",
                  flexDirection: "column",
                  gap: 2,
                }}
              >
                <span style={{ fontWeight: 600 }}>{label}</span>
                <span
                  style={{
                    color: "var(--text-tertiary)",
                    fontSize: "10px",
                  }}
                >
                  {r.week_start ?? "?"} → {r.week_end ?? "?"}{" "}
                  {r.narrative_present ? "· 📝" : ""}
                </span>
              </button>
            );
          })}
        </div>
      )}
    </Panel>
  );
}


function ReportDetailPanel(props: {
  periodLabel: string | null;
  payload: any | null;
  narrativeMd: string | null;
  loading: boolean;
  errored: boolean;
}): JSX.Element {
  if (!props.periodLabel) {
    return (
      <Panel title="DETAIL">
        <div
          style={{
            padding: "var(--sp-3)",
            color: "var(--text-tertiary)",
            fontSize: "var(--fs-xs)",
          }}
        >
          Select a report from the list (or generate one) to see the
          per-strategy + per-capital-tier breakdown.
        </div>
      </Panel>
    );
  }
  if (props.loading) {
    return (
      <Panel title={`DETAIL · ${props.periodLabel}`}>
        <div
          style={{
            padding: "var(--sp-3)",
            color: "var(--text-tertiary)",
            fontSize: "var(--fs-xs)",
          }}
        >
          Loading…
        </div>
      </Panel>
    );
  }
  if (props.errored || !props.payload) {
    return (
      <Panel title={`DETAIL · ${props.periodLabel}`}>
        <div
          style={{
            padding: "var(--sp-3)",
            color: "var(--neg)",
            fontSize: "var(--fs-xs)",
          }}
        >
          Couldn't load that report.
        </div>
      </Panel>
    );
  }

  const p = props.payload;
  const strategies = (p.strategies ?? []) as any[];
  const tiers: number[] = p.capital_tiers ?? [];
  const aggregate = p.aggregate ?? {};
  const label = p.period_label ?? p.iso_week ?? props.periodLabel;

  return (
    <Panel title={`DETAIL · ${label}`}>
      <div
        style={{
          display: "flex",
          flexDirection: "column",
          gap: "var(--sp-3)",
          padding: "var(--sp-3)",
        }}
      >
        <header
          style={{
            display: "grid",
            gridTemplateColumns: "repeat(4, 1fr)",
            gap: "var(--sp-2)",
          }}
        >
          <StatBlock
            label="STRATEGIES"
            value={String(aggregate.n_strategies_total ?? 0)}
            sub={`${aggregate.n_strategies_positive ?? 0} positive`}
          />
          <StatBlock
            label="BEST"
            value={aggregate.best_strategy ?? "—"}
          />
          <StatBlock
            label="WORST"
            value={aggregate.worst_strategy ?? "—"}
          />
          <StatBlock
            label="@ $50k DIVERSIFIED"
            value={fmtMoney(
              aggregate.diversified_book_pnl_at_50k_total ?? 0,
            )}
            signal={aggregate.diversified_book_pnl_at_50k_total ?? 0}
          />
        </header>

        {props.narrativeMd ? (
          <section
            style={{
              border: "1px solid var(--border-subtle)",
              borderRadius: "var(--r-sm)",
              padding: "var(--sp-3)",
              background: "var(--bg-panel-elevated)",
              color: "var(--text-secondary)",
              fontSize: "var(--fs-sm)",
              lineHeight: 1.5,
              whiteSpace: "pre-wrap",
            }}
          >
            {props.narrativeMd}
          </section>
        ) : (
          <section
            style={{
              fontSize: "var(--fs-xs)",
              color: "var(--text-tertiary)",
              lineHeight: 1.5,
            }}
          >
            No Anthropic narrative for this report (key not configured or
            governor cap hit). Numeric report below still applies.
          </section>
        )}

        <section
          style={{
            border: "1px solid var(--border-subtle)",
            borderRadius: "var(--r-sm)",
            overflow: "hidden",
          }}
        >
          <table
            style={{
              width: "100%",
              fontSize: "var(--fs-xs)",
              borderCollapse: "collapse",
              fontVariantNumeric: "tabular-nums",
            }}
          >
            <thead style={{ background: "var(--bg-panel-elevated)" }}>
              <tr>
                <th style={cell()}>STRATEGY</th>
                <th style={cell("right")}>N</th>
                <th style={cell("right")}>WIN %</th>
                <th style={cell("right")}>PNL ($10k)</th>
                {tiers.map((t) => (
                  <th key={t} style={cell("right")}>
                    ${t.toLocaleString()}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {strategies.length === 0 ? (
                <tr>
                  <td
                    colSpan={4 + tiers.length}
                    style={{ ...cell(), color: "var(--text-tertiary)" }}
                  >
                    No closed trades this week.
                  </td>
                </tr>
              ) : (
                strategies.map((s) => (
                  <tr key={s.strategy_id} data-strategy={s.strategy_id}>
                    <td style={cell()}>{s.strategy_id}</td>
                    <td style={cell("right")}>{s.n_trades}</td>
                    <td style={cell("right")}>{fmtPct(s.win_rate)}</td>
                    <td
                      style={{
                        ...cell("right"),
                        color:
                          (s.realized_pnl_sleeve ?? 0) >= 0
                            ? "var(--pos)"
                            : "var(--neg)",
                      }}
                    >
                      {fmtMoney(s.realized_pnl_sleeve ?? 0)}
                    </td>
                    {(s.projections ?? []).map((p: any) => (
                      <td
                        key={p.capital}
                        style={{
                          ...cell("right"),
                          color:
                            (p.projected_pnl ?? 0) >= 0
                              ? "var(--pos)"
                              : "var(--neg)",
                        }}
                      >
                        {fmtMoney(p.projected_pnl ?? 0)}
                      </td>
                    ))}
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </section>

        <footer
          style={{
            fontSize: "10px",
            color: "var(--text-tertiary)",
            lineHeight: 1.4,
          }}
        >
          Generated {p.generated_at}. Sleeve ${" "}
          {p.sleeve_equity_per_strategy?.toLocaleString() ?? "?"} per
          strategy. Past performance is not indicative of future
          results.
        </footer>
      </div>
    </Panel>
  );
}


function cell(align: "left" | "right" = "left"): React.CSSProperties {
  return {
    padding: "6px 10px",
    textAlign: align,
    borderBottom: "1px solid var(--border-subtle)",
    fontWeight: 500,
  };
}
