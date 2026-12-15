/**
 * AuditLogPanel — operator's "why didn't this fire?" viewer.
 *
 * Per pivot plan §P.17. Shows recent audit-chain entries with filter
 * chips for the families the operator most often debugs:
 *
 *   LLM_*  — LLM thesis pass / reject / below-threshold / skipped
 *   HITL_* — pending-review request + decisions
 *   STRATEGY_* — auto-disable, re-enable, registration events
 *   BREAKER_* + KILL_* — risk events
 *
 * Defaults to LLM filter when wired into LlmEventStrategy detail; defaults
 * to ALL when used standalone.
 */
import { useMemo, useState } from "react";
import { useAuditRecent, useLlmCost } from "../../lib/hooks/useAudit";
import type { AuditEntry } from "../../types/audit";
import { AuditDiffPanel } from "./AuditDiffPanel";


type FilterKey = "ALL" | "LLM" | "HITL" | "STRATEGY" | "BREAKER";


const FILTER_PREFIXES: Record<FilterKey, string | undefined> = {
  ALL: undefined,
  LLM: "LLM_",
  HITL: "HITL_",
  STRATEGY: "STRATEGY_",
  BREAKER: "BREAKER",  // also matches DAILY_LOSS_*
};


interface Props {
  defaultFilter?: FilterKey;
  compact?: boolean;
}


export function AuditLogPanel({
  defaultFilter = "ALL",
  compact = false,
}: Props) {
  const [filter, setFilter] = useState<FilterKey>(defaultFilter);
  // P.41.G G1 — narrow audit feed to one strategy. Empty string = ALL.
  const [strategyFilter, setStrategyFilter] = useState<string>("");
  // P.41.E E10 — shift-click two rows to open the diff side panel.
  // Anchor = first selected; Diff = second. Shift-click on the anchor
  // again clears it.
  const [diffAnchor, setDiffAnchor] = useState<AuditEntry | null>(null);
  const [diffOther, setDiffOther] = useState<AuditEntry | null>(null);
  const audit = useAuditRecent({
    limit: compact ? 25 : 100,
    actionPrefix: FILTER_PREFIXES[filter],
    failFast: true,
  });
  const llmCost = useLlmCost({ failFast: true });

  // P.41.G G1 — derive the dropdown options from whichever strategy_id
  // values are present in the current 100-row dataset. Empty when
  // none have surfaced yet (e.g. fresh DEMO before MOMENTUM_DEMO fires).
  const items = audit.data?.items ?? [];
  const strategyOptions = useMemo(() => {
    const seen = new Set<string>();
    for (const r of items) {
      const sid = (r.payload as Record<string, unknown> | undefined)
        ?.strategy_id;
      if (typeof sid === "string" && sid.length > 0) seen.add(sid);
    }
    return Array.from(seen).sort();
  }, [items]);
  const filteredItems = useMemo(() => {
    if (!strategyFilter) return items;
    return items.filter(
      (r) =>
        (r.payload as Record<string, unknown> | undefined)?.strategy_id ===
        strategyFilter,
    );
  }, [items, strategyFilter]);

  const handleRowShiftClick = (entry: AuditEntry) => {
    if (!diffAnchor) {
      setDiffAnchor(entry);
      setDiffOther(null);
      return;
    }
    if (entry.id === diffAnchor.id) {
      // shift-click on the anchor again clears
      setDiffAnchor(null);
      setDiffOther(null);
      return;
    }
    setDiffOther(entry);
  };
  const closeDiff = () => {
    setDiffAnchor(null);
    setDiffOther(null);
  };

  return (
    <div
      style={{
        padding: "var(--sp-3)",
        display: "flex",
        flexDirection: "column",
        gap: "var(--sp-2)",
      }}
    >
      {filter === "LLM" || filter === "ALL" ? (
        <LlmCostBar
          status={llmCost.data}
          isLoading={llmCost.isLoading}
        />
      ) : null}

      <div
        style={{
          display: "flex",
          gap: 4,
          alignItems: "center",
          marginBottom: 4,
        }}
      >
        <span
          className="label"
          style={{ color: "var(--text-tertiary)", marginRight: 6 }}
        >
          AUDIT LOG
        </span>
        {(["ALL", "LLM", "HITL", "STRATEGY", "BREAKER"] as FilterKey[]).map(
          (key) => (
            <FilterChip
              key={key}
              active={filter === key}
              onClick={() => setFilter(key)}
            >
              {key}
            </FilterChip>
          ),
        )}
        {/* P.41.G G1 — strategy_id narrowing dropdown. Hidden until at
            least one strategy_id is observed in the current dataset. */}
        {strategyOptions.length > 0 ? (
          <select
            value={strategyFilter}
            onChange={(e) => setStrategyFilter(e.target.value)}
            aria-label="Filter audit log by strategy_id"
            style={{
              marginLeft: "auto",
              background: "var(--bg-panel-elevated)",
              color: "var(--text-primary)",
              border: "1px solid var(--border-default)",
              padding: "2px 6px",
              fontFamily: "var(--font-mono)",
              fontSize: "10px",
              borderRadius: "var(--r-sm)",
            }}
          >
            <option value="">all strategies</option>
            {strategyOptions.map((sid) => (
              <option key={sid} value={sid}>
                {sid}
              </option>
            ))}
          </select>
        ) : null}
      </div>

      {audit.error ? (
        <div
          style={{
            padding: "var(--sp-2)",
            color: "var(--text-tertiary)",
            fontSize: "var(--fs-xs)",
          }}
        >
          Waiting for backend…
        </div>
      ) : audit.isLoading ? (
        <div
          style={{
            padding: "var(--sp-2)",
            color: "var(--text-tertiary)",
            fontSize: "var(--fs-xs)",
          }}
        >
          Loading…
        </div>
      ) : audit.data?.status === "no_db" ? (
        <div
          style={{
            padding: "var(--sp-2)",
            color: "var(--text-tertiary)",
            fontSize: "var(--fs-xs)",
          }}
        >
          Audit DB not yet populated. First entry will appear shortly.
        </div>
      ) : filteredItems.length === 0 ? (
        <div
          style={{
            padding: "var(--sp-2)",
            color: "var(--text-tertiary)",
            fontSize: "var(--fs-xs)",
          }}
        >
          No entries match the current filter.
        </div>
      ) : (
        <ul
          style={{
            margin: 0,
            padding: 0,
            listStyle: "none",
            display: "flex",
            flexDirection: "column",
            gap: 1,
            fontFamily: "var(--font-mono)",
            fontSize: "var(--fs-xs)",
            maxHeight: compact ? 240 : 480,
            overflowY: "auto",
          }}
        >
          {filteredItems.map((row) => (
            <AuditRow
              key={row.id}
              entry={row}
              onShiftClick={() => handleRowShiftClick(row)}
              isAnchor={diffAnchor?.id === row.id}
              isDiffOther={diffOther?.id === row.id}
            />
          ))}
        </ul>
      )}
      {/* P.41.E E10 — diff side panel renders when both anchor + other selected. */}
      {diffAnchor && diffOther && (
        <AuditDiffPanel
          ts_from={diffAnchor.ts ?? null}
          ts_to={diffOther.ts ?? null}
          onClose={closeDiff}
        />
      )}
      {diffAnchor && !diffOther && (
        <div
          style={{
            padding: "var(--sp-2)",
            color: "var(--cyan)",
            fontSize: "var(--fs-xs)",
            fontFamily: "var(--font-mono)",
            border: "1px dashed var(--cyan)",
            borderRadius: "var(--r-sm)",
            marginTop: "var(--sp-2)",
          }}
        >
          Anchor selected at {diffAnchor.ts?.slice(11, 19)} — shift-click
          another row to see the engine_state diff. Shift-click anchor
          again to cancel.
        </div>
      )}
    </div>
  );
}


function LlmCostBar({
  status,
  isLoading,
}: {
  status?: import("../../types/audit").LlmCostStatus;
  isLoading: boolean;
}) {
  if (isLoading || !status) {
    return null;
  }
  if (status.status === "no_governor") {
    return null;
  }
  const pct = (status.pct_of_budget ?? 0) * 100;
  const color =
    status.action === "DISABLE"
      ? "var(--neg)"
      : status.action === "WARN"
      ? "var(--amber)"
      : "var(--pos)";
  const widthPct = Math.min(100, Math.max(0, pct));
  return (
    <div
      style={{
        background: "var(--bg-panel-elevated)",
        border: `1px solid ${color}`,
        borderRadius: "var(--r-sm)",
        padding: "var(--sp-2)",
      }}
    >
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "baseline",
          marginBottom: 4,
          fontFamily: "var(--font-mono)",
          fontSize: "var(--fs-xs)",
        }}
      >
        <span className="label" style={{ color: "var(--text-tertiary)" }}>
          LLM SPEND · TRAILING 30D
        </span>
        <span style={{ color, fontWeight: 600 }}>
          ${(status.cumulative_usd ?? 0).toFixed(2)} / ${(status.budget_usd ?? 0).toFixed(0)}
          {"  "}({pct.toFixed(0)}%) · {status.action}
        </span>
      </div>
      <div
        style={{
          height: 6,
          background: "var(--bg-app)",
          borderRadius: 3,
          overflow: "hidden",
        }}
      >
        <div
          style={{
            width: `${widthPct}%`,
            height: "100%",
            background: color,
            transition: "width 200ms",
          }}
        />
      </div>
      {status.reason && (
        <div
          style={{
            marginTop: 4,
            fontSize: "var(--fs-xs)",
            color: "var(--text-secondary)",
          }}
        >
          {status.reason}
        </div>
      )}
    </div>
  );
}


function FilterChip({
  active,
  onClick,
  children,
}: {
  active: boolean;
  onClick: () => void;
  children: React.ReactNode;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      style={{
        padding: "2px 8px",
        background: active ? "var(--bg-panel-elevated)" : "transparent",
        color: active ? "var(--text-primary)" : "var(--text-tertiary)",
        border: `1px solid ${active ? "var(--cyan)" : "var(--border-default)"}`,
        borderRadius: "var(--r-sm)",
        fontSize: "var(--fs-xs)",
        letterSpacing: "0.06em",
        fontWeight: 600,
        fontFamily: "var(--font-mono)",
        cursor: "pointer",
      }}
    >
      {children}
    </button>
  );
}


function AuditRow({
  entry,
  onShiftClick,
  isAnchor,
  isDiffOther,
}: {
  entry: AuditEntry;
  onShiftClick?: () => void;
  isAnchor?: boolean;
  isDiffOther?: boolean;
}) {
  const color = actionColor(entry.action);
  const summary = renderPayloadSummary(entry);
  // P.41.E E10 — shift-click to mark for diff comparison. Plain click
  // is a no-op (preserves prior behavior).
  const handleClick = (e: React.MouseEvent) => {
    if (e.shiftKey && onShiftClick) {
      e.preventDefault();
      onShiftClick();
    }
  };
  const accent = isAnchor
    ? "rgba(74, 214, 255, 0.18)"
    : isDiffOther
    ? "rgba(74, 214, 255, 0.10)"
    : "transparent";
  return (
    <li
      onClick={handleClick}
      title={
        onShiftClick
          ? "Shift-click two rows to compare engine_state between them."
          : undefined
      }
      style={{
        padding: "3px var(--sp-2)",
        borderBottom: "1px solid var(--border-subtle)",
        background: accent,
        display: "flex",
        gap: "var(--sp-2)",
        alignItems: "baseline",
        cursor: onShiftClick ? "pointer" : "default",
        borderLeft: isAnchor
          ? "2px solid var(--cyan)"
          : isDiffOther
          ? "2px solid rgba(74, 214, 255, 0.55)"
          : "2px solid transparent",
      }}
    >
      <span style={{ color: "var(--text-tertiary)", flexShrink: 0 }}>
        {entry.ts ? entry.ts.slice(11, 19) : "—"}
      </span>
      <span
        style={{
          color,
          fontWeight: 600,
          flexShrink: 0,
          minWidth: 180,
        }}
      >
        {entry.action}
      </span>
      <span
        style={{
          color: "var(--text-secondary)",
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


function actionColor(action: string): string {
  if (action === "LLM_THESIS_PASS") return "var(--text-secondary)";
  if (action === "LLM_THESIS_REJECTED") return "var(--neg)";
  if (action === "LLM_THESIS_BELOW_THRESHOLD") return "var(--amber)";
  if (action === "LLM_THESIS_SKIPPED") return "var(--text-tertiary)";
  if (action.startsWith("HITL_")) return "var(--info, #4a9eff)";
  if (action === "STRATEGY_AUTO_DISABLED") return "var(--neg)";
  if (action.startsWith("STRATEGY_TRADE_")) return "var(--pos)";
  if (action.startsWith("BREAKER") || action.startsWith("DAILY_LOSS"))
    return "var(--neg)";
  if (action.startsWith("KILL")) return "var(--neg)";
  return "var(--text-secondary)";
}


function renderPayloadSummary(entry: AuditEntry): string {
  const p = entry.payload || {};
  const sym = (p as Record<string, unknown>).symbol as string | undefined;
  const sid = (p as Record<string, unknown>).strategy_id as string | undefined;
  const reason = (p as Record<string, unknown>).reason as string | undefined;
  const conf = (p as Record<string, unknown>).confidence as number | undefined;
  const parts: string[] = [];
  if (sid) parts.push(`strategy=${sid}`);
  if (sym) parts.push(`symbol=${sym}`);
  if (reason) parts.push(`reason=${reason}`);
  if (typeof conf === "number") parts.push(`conf=${conf.toFixed(2)}`);
  if (parts.length === 0) {
    try {
      return JSON.stringify(p).slice(0, 200);
    } catch {
      return "";
    }
  }
  return parts.join(" · ");
}
