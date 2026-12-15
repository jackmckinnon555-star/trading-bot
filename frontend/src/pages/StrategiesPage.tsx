/**
 * StrategiesPage — multi-strategy platform control panel.
 *
 * Layout:
 *   ┌─ Strategy table (sleeve %, IC, P&L, n_open, errors_24h, controls)
 *   └─ Per-strategy detail pane on the right (track record sparkline + events)
 *
 * Per pivot plan §P.B.9:
 *   - Lists every registered Strategy plugin with per-strategy P&L attribution.
 *   - One-click enable/disable.
 *   - Sleeve lock/unlock for operator override.
 *   - Track-record sparkline reads from /api/strategies/{id}/track-record.
 *   - Failure-isolation surface: error_count + last_error per strategy.
 */
import { useState } from "react";
import { Panel, Pill, StatBlock } from "../components/primitives";
import { EnableStrategyConfirm } from "../components/dashboard/EnableStrategyConfirm";
import { useMode } from "../lib/hooks/useMode";
import { AuditLogPanel } from "../components/domain/AuditLogPanel";
import { CostDragPanel } from "../components/domain/CostDragPanel";
import { EdgeAttributionPanel } from "../components/domain/EdgeAttributionPanel";
import { LiveRampPanel } from "../components/domain/LiveRampPanel";
import { PendingReviewPanel } from "../components/domain/PendingReviewPanel";
import {
  useStrategies,
  useStrategyDetail,
  useToggleStrategy,
  useTrackRecord,
} from "../lib/hooks/useStrategies";
import { fmtMoney, fmtPct, fmtCount, signClass } from "../lib/format";

export default function StrategiesPage() {
  const list = useStrategies({ failFast: true });
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const detail = useStrategyDetail(selectedId);
  const trackRecord = useTrackRecord(selectedId);
  const toggle = useToggleStrategy();
  // P.91 Batch 4 — in LIVE an ENABLE is a real-money arming decision:
  // route it through the confirm modal (verdict + typed override) instead
  // of the one-click toggle. Disables + DEMO/PAPER toggles stay one-click.
  const modeQ = useMode();
  const isLive = modeQ.data?.current === "LIVE";
  const [liveEnableTarget, setLiveEnableTarget] = useState<string | null>(null);
  const [toggleWarning, setToggleWarning] = useState<string | null>(null);

  const data = list.data;

  return (
    <div
      style={{
        display: "grid",
        gridTemplateColumns: "minmax(0, 1fr) 380px",
        gap: "var(--sp-3)",
      }}
    >
      <div style={{ display: "flex", flexDirection: "column", gap: "var(--sp-3)" }}>
        {/* P.G — Live ramp control banner above the strategy table. */}
        <Panel title="LIVE RAMP" flush>
          <LiveRampPanel />
        </Panel>
        <Panel
          title="STRATEGIES"
          meta={
            <span className="label">
              {data ? `${data.strategies.length} registered` : "loading…"}
            </span>
          }
          flush
        >
          {list.error ? (
            <BackendDownPanel
              onRetry={() => list.refetch()}
              note="/api/strategies unreachable"
            />
          ) : data?.status === "no_orchestrator" ? (
            <NoOrchestratorPanel />
          ) : (
            <StrategyTable
              data={data}
              onSelect={setSelectedId}
              selectedId={selectedId}
              onToggle={(id, enable) => {
                if (enable && isLive) {
                  setLiveEnableTarget(id);
                  return;
                }
                toggle.mutate(
                  { id, enable, reason: enable ? "manual" : "operator_disable" },
                  {
                    // P.91 Batch 7 — a change that did not persist is undone
                    // by the next restart; the operator has to be told.
                    onSuccess: (res) => {
                      setToggleWarning(
                        res && res.persisted === false
                          ? (res.warning ??
                              `${id} changed, but the change could NOT be saved — a restart may undo it.`)
                          : null,
                      );
                    },
                  },
                );
              }}
            />
          )}
          {toggleWarning ? (
            <div
              role="alert"
              style={{
                marginTop: "var(--sp-2)",
                color: "var(--neg)",
                fontSize: "var(--fs-xs)",
              }}
            >
              {toggleWarning}
            </div>
          ) : null}
        </Panel>
        <EnableStrategyConfirm
          strategyId={liveEnableTarget}
          onClose={() => setLiveEnableTarget(null)}
          onSuccess={() => list.refetch()}
        />
      </div>

      <div style={{ display: "flex", flexDirection: "column", gap: "var(--sp-3)" }}>
        <Panel title="DETAIL" meta={<span className="label">{selectedId ?? "—"}</span>}>
          {!selectedId ? (
            <div
              style={{
                color: "var(--text-tertiary)",
                fontSize: "var(--fs-xs)",
                letterSpacing: "0.08em",
                textTransform: "uppercase",
                padding: "var(--sp-3)",
              }}
            >
              Select a strategy
            </div>
          ) : detail.data ? (
            <StrategyDetailView
              detail={detail.data}
              trackRecord={trackRecord.data ?? []}
            />
          ) : (
            <div style={{ color: "var(--text-tertiary)", padding: "var(--sp-3)" }}>
              loading…
            </div>
          )}
        </Panel>
      </div>
    </div>
  );
}

function StrategyTable({
  data,
  onSelect,
  selectedId,
  onToggle,
}: {
  data: ReturnType<typeof useStrategies>["data"];
  onSelect: (id: string) => void;
  selectedId: string | null;
  onToggle: (id: string, enable: boolean) => void;
}) {
  if (!data) return null;
  return (
    <div style={{ overflowX: "auto" }}>
      <table
        style={{
          width: "100%",
          fontSize: "var(--fs-sm)",
          fontFamily: "var(--font-mono)",
          borderCollapse: "separate",
          borderSpacing: 0,
        }}
      >
        <thead>
          <tr style={{ background: "var(--bg-panel-elevated)" }}>
            {[
              "STRATEGY",
              "TIMEFRAME",
              "SLEEVE",
              "STATE",
              "OPEN",
              "TRADES",
              "WIN%",
              "P&L",
              "SHARPE",
              "ERRORS",
              "ACTIONS",
            ].map((h) => (
              <th
                key={h}
                style={{
                  textAlign: h === "ACTIONS" ? "right" : "left",
                  padding: "6px var(--sp-2)",
                  fontSize: "var(--fs-xs)",
                  letterSpacing: "0.06em",
                  color: "var(--text-tertiary)",
                  fontWeight: 600,
                  borderBottom: "1px solid var(--border-default)",
                }}
              >
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {data.strategies.map((s, i) => {
            const tr = s.track_record;
            const isSelected = selectedId === s.id;
            return (
              <tr
                key={s.id}
                onClick={() => onSelect(s.id)}
                style={{
                  cursor: "pointer",
                  background: isSelected
                    ? "var(--bg-row-hover)"
                    : i % 2 === 0
                    ? "var(--bg-panel)"
                    : "var(--bg-row-stripe)",
                }}
              >
                <td style={cellLeft}>
                  <strong>{s.id}</strong>
                </td>
                <td style={cellLeft}>
                  <span className="label">{s.timeframe}</span>
                </td>
                <td style={cellRight}>{fmtPct((s.sleeve_pct ?? 0) * 100, 1)}</td>
                <td style={cellLeft}>
                  <Pill variant={s.enabled ? "ok" : "warn"} dot>
                    {s.enabled ? "ENABLED" : "DISABLED"}
                  </Pill>
                </td>
                <td style={cellRight}>{s.open_trades}</td>
                <td style={cellRight}>{fmtCount(tr?.n_trades ?? 0)}</td>
                <td style={cellRight}>
                  {tr?.win_rate != null ? fmtPct(tr.win_rate * 100, 1) : "—"}
                </td>
                <td
                  style={{
                    ...cellRight,
                    color: tr?.total_pnl != null ? undefined : "var(--text-tertiary)",
                  }}
                  className={tr?.total_pnl != null ? signClass(tr.total_pnl) : ""}
                >
                  {fmtMoney(tr?.total_pnl ?? null)}
                </td>
                <td className={tr?.sharpe != null ? signClass(tr.sharpe) : ""} style={cellRight}>
                  {tr?.sharpe != null ? tr.sharpe.toFixed(2) : "—"}
                </td>
                <td
                  style={{
                    ...cellRight,
                    color:
                      (s.error_count ?? 0) > 0
                        ? "var(--neg)"
                        : "var(--text-tertiary)",
                  }}
                  title={s.last_error ?? ""}
                >
                  {s.error_count}
                </td>
                <td style={{ ...cellRight, padding: "6px var(--sp-2)" }}>
                  <button
                    type="button"
                    onClick={(e) => {
                      e.stopPropagation();
                      onToggle(s.id, !s.enabled);
                    }}
                    style={{
                      padding: "2px 8px",
                      background: "var(--bg-panel-elevated)",
                      border: "1px solid var(--border-default)",
                      color: s.enabled ? "var(--amber)" : "var(--pos)",
                      fontSize: "var(--fs-xs)",
                      letterSpacing: "0.06em",
                      borderRadius: "var(--r-sm)",
                    }}
                  >
                    {s.enabled ? "DISABLE" : "ENABLE"}
                  </button>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function StrategyDetailView({
  detail,
  trackRecord,
}: {
  detail: NonNullable<ReturnType<typeof useStrategyDetail>["data"]>;
  trackRecord: import("../types/strategies").TrackRecordPoint[];
}) {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "var(--sp-3)" }}>
      <div
        style={{
          display: "grid",
          gridTemplateColumns: "1fr 1fr",
          gap: "var(--sp-2)",
        }}
      >
        <StatBlock
          label="OPEN TRADES"
          value={detail.open_trades}
          size="md"
          tone="info"
        />
        <StatBlock
          label="ERRORS"
          value={detail.error_count ?? 0}
          size="md"
          tone={(detail.error_count ?? 0) > 0 ? "neg" : "neutral"}
        />
      </div>

      {detail.track_record && (
        <>
          <EdgeAttributionPanel trackRecord={detail.track_record} />
          <CostDragPanel trackRecord={detail.track_record} />
        </>
      )}

      {/* T1.D — HITL queue for this strategy. Renders empty state when
          the strategy isn't in HITL mode. */}
      <PendingReviewPanel strategyId={detail.id} />

      {/* P.17 — audit log slice for this strategy. Default filter is
          LLM_ for LLM_EVENT, ALL otherwise. */}
      <AuditLogPanel
        defaultFilter={detail.id === "LLM_EVENT" ? "LLM" : "ALL"}
        compact
      />

      {detail.last_error && (
        <div
          role="alert"
          style={{
            padding: "var(--sp-2)",
            background: "rgba(255, 77, 77, 0.10)",
            border: "1px solid var(--neg)",
            color: "var(--neg-strong)",
            fontSize: "var(--fs-xs)",
            borderRadius: "var(--r-sm)",
          }}
        >
          <div className="label" style={{ color: "var(--neg-strong)" }}>
            LAST ERROR
          </div>
          <div style={{ marginTop: 4, fontFamily: "var(--font-mono)" }}>
            {detail.last_error}
          </div>
        </div>
      )}

      {trackRecord.length > 0 ? (
        <div>
          <div className="label" style={{ marginBottom: 4 }}>
            P&L (recent snapshots)
          </div>
          <div
            style={{
              display: "flex",
              alignItems: "flex-end",
              gap: 2,
              height: 40,
            }}
          >
            {trackRecord
              .slice()
              .reverse()
              .map((p, i) => {
                const v = p.total_pnl ?? 0;
                const max =
                  Math.max(
                    ...trackRecord.map((x) => Math.abs(x.total_pnl ?? 0)),
                  ) || 1;
                const h = Math.max(2, (Math.abs(v) / max) * 38);
                return (
                  <div
                    key={i}
                    title={`${p.snapshot_at}: ${fmtMoney(v)}`}
                    style={{
                      width: 4,
                      height: h,
                      background: v >= 0 ? "var(--pos)" : "var(--neg)",
                    }}
                  />
                );
              })}
          </div>
        </div>
      ) : (
        <div className="label" style={{ color: "var(--text-tertiary)" }}>
          No track record yet
        </div>
      )}

      <div>
        <div className="label" style={{ marginBottom: 4 }}>
          RECENT EVENTS
        </div>
        {detail.events.length === 0 ? (
          <div
            style={{
              color: "var(--text-tertiary)",
              fontSize: "var(--fs-xs)",
            }}
          >
            no events yet
          </div>
        ) : (
          <ul
            style={{
              listStyle: "none",
              margin: 0,
              padding: 0,
              fontSize: "var(--fs-xs)",
              fontFamily: "var(--font-mono)",
            }}
          >
            {detail.events.slice(0, 8).map((e, i) => (
              <li
                key={i}
                style={{
                  padding: "2px 0",
                  color: "var(--text-secondary)",
                  borderBottom: "1px solid var(--border-subtle)",
                }}
              >
                <span style={{ color: "var(--text-tertiary)" }}>
                  {e.ts?.slice(11, 19)}
                </span>{" "}
                <span style={{ color: "var(--cyan)" }}>{e.event}</span>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}

function BackendDownPanel({ note, onRetry }: { note: string; onRetry: () => void }) {
  return (
    <div style={{ padding: "var(--sp-6)", textAlign: "center" }}>
      <div
        style={{
          color: "var(--neg)",
          letterSpacing: "0.08em",
          textTransform: "uppercase",
          fontSize: "var(--fs-xs)",
          marginBottom: "var(--sp-2)",
        }}
      >
        Awaiting backend
      </div>
      <div
        style={{
          color: "var(--text-tertiary)",
          fontSize: "var(--fs-xs)",
          marginBottom: "var(--sp-3)",
        }}
      >
        <code style={{ color: "var(--text-secondary)" }}>{note}</code>
      </div>
      <button
        type="button"
        onClick={onRetry}
        style={{
          padding: "var(--sp-1) var(--sp-3)",
          background: "var(--bg-panel-elevated)",
          border: "1px solid var(--border-default)",
          color: "var(--text-secondary)",
          fontSize: "var(--fs-xs)",
          letterSpacing: "0.06em",
          borderRadius: "var(--r-sm)",
        }}
      >
        RETRY
      </button>
    </div>
  );
}

function NoOrchestratorPanel() {
  return (
    <div style={{ padding: "var(--sp-6)", textAlign: "center" }}>
      <div
        style={{
          color: "var(--amber)",
          letterSpacing: "0.08em",
          textTransform: "uppercase",
          fontSize: "var(--fs-xs)",
          marginBottom: "var(--sp-2)",
        }}
      >
        Orchestrator not running
      </div>
      <div
        style={{
          color: "var(--text-tertiary)",
          fontSize: "var(--fs-xs)",
          lineHeight: "var(--lh-relaxed)",
        }}
      >
        Set <code style={{ color: "var(--cyan)" }}>ALPACA_KEY</code> and{" "}
        <code style={{ color: "var(--cyan)" }}>ALPACA_SECRET</code> in your
        environment so the broker stack and StrategyOrchestrator can boot.
      </div>
    </div>
  );
}

const cellLeft: React.CSSProperties = {
  textAlign: "left",
  padding: "6px var(--sp-2)",
  whiteSpace: "nowrap",
};

const cellRight: React.CSSProperties = {
  textAlign: "right",
  padding: "6px var(--sp-2)",
  whiteSpace: "nowrap",
};
