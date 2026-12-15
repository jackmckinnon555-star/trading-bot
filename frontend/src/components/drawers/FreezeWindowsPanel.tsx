/**
 * FreezeWindowsPanel (P.41.E E7) — operator-declared freeze windows UI.
 *
 * P.28.C4 shipped the backend (table, repo, endpoints, param-tuner
 * integration) but the UI was deferred. This panel closes that gap.
 *
 * Operator can:
 *   1. See active + scheduled freezes
 *   2. Declare a new freeze (strategy_id + param + from + until + reason)
 *   3. Delete an existing freeze with one-click confirm
 *
 * When a freeze is active, ParamTuner skips writes to that param +
 * audits `PARAM_TUNE_BLOCKED_FROZEN` (already wired pre-P.41.E).
 */
import { useMemo, useState } from "react";
import { Pill } from "../primitives";
import {
  useAddFreezeWindow,
  useDeleteFreezeWindow,
  useFreezeWindows,
  useLearning,
} from "../../lib/hooks/useLearning";
import type { LearningStateResponse, TunableParam } from "../../types/api";

function isoToLocalInput(iso: string | undefined): string {
  if (!iso) return "";
  try {
    const d = new Date(iso);
    if (isNaN(d.getTime())) return "";
    // Format yyyy-MM-ddTHH:mm in local time for <input type="datetime-local">
    const pad = (n: number) => String(n).padStart(2, "0");
    return (
      `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T` +
      `${pad(d.getHours())}:${pad(d.getMinutes())}`
    );
  } catch {
    return "";
  }
}

function localInputToIso(local: string): string {
  if (!local) return "";
  try {
    return new Date(local).toISOString();
  } catch {
    return "";
  }
}

function fmtRange(from_iso: string, until_iso: string): string {
  try {
    const f = new Date(from_iso);
    const u = new Date(until_iso);
    const sameDay =
      f.getFullYear() === u.getFullYear() &&
      f.getMonth() === u.getMonth() &&
      f.getDate() === u.getDate();
    const fmtDate = (d: Date) =>
      d.toLocaleDateString(undefined, {
        month: "short",
        day: "numeric",
      });
    const fmtTime = (d: Date) =>
      d.toLocaleTimeString(undefined, {
        hour: "2-digit",
        minute: "2-digit",
      });
    if (sameDay) {
      return `${fmtDate(f)} ${fmtTime(f)}–${fmtTime(u)}`;
    }
    return `${fmtDate(f)} ${fmtTime(f)} → ${fmtDate(u)} ${fmtTime(u)}`;
  } catch {
    return `${from_iso} → ${until_iso}`;
  }
}

export function FreezeWindowsPanel() {
  const { data: freezes, isLoading } = useFreezeWindows();
  const { data: learning } = useLearning();
  const addMutation = useAddFreezeWindow();
  const deleteMutation = useDeleteFreezeWindow();

  // Build strategy + param options from the live tunable_params catalog.
  // `tunable_params` is a flat array of {strategy_id, name, ...} entries.
  const tunableParams: TunableParam[] = useMemo(() => {
    const learningTyped = learning as LearningStateResponse | undefined;
    return learningTyped?.tunable_params ?? [];
  }, [learning]);
  const strategyOptions = useMemo(() => {
    const ids = new Set<string>();
    for (const p of tunableParams) ids.add(p.strategy_id);
    return Array.from(ids).sort();
  }, [tunableParams]);

  const [showForm, setShowForm] = useState(false);
  const [strategyId, setStrategyId] = useState<string>("");
  const [param, setParam] = useState<string>("");
  const [fromLocal, setFromLocal] = useState<string>(() => {
    const now = new Date();
    return isoToLocalInput(now.toISOString());
  });
  const [untilLocal, setUntilLocal] = useState<string>(() => {
    const tomorrow = new Date(Date.now() + 24 * 3600 * 1000);
    return isoToLocalInput(tomorrow.toISOString());
  });
  const [reason, setReason] = useState("");

  const paramOptions = useMemo(() => {
    if (!strategyId) return [];
    const names = tunableParams
      .filter((p) => p.strategy_id === strategyId)
      .map((p) => p.name);
    return Array.from(new Set(names)).sort();
  }, [strategyId, tunableParams]);

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!strategyId || !param || !fromLocal || !untilLocal) return;
    const from_iso = localInputToIso(fromLocal);
    const until_iso = localInputToIso(untilLocal);
    if (!from_iso || !until_iso || until_iso <= from_iso) {
      window.alert("Until must be after From.");
      return;
    }
    addMutation.mutate(
      {
        strategy_id: strategyId,
        param,
        from_iso,
        until_iso,
        reason: reason.trim() || null,
      },
      {
        onSuccess: () => {
          setShowForm(false);
          setReason("");
        },
        onError: (err) => {
          window.alert(`Failed to add freeze: ${(err as Error).message}`);
        },
      },
    );
  };

  const handleDelete = (id: number) => {
    if (!window.confirm(`Delete freeze #${id}?`)) return;
    deleteMutation.mutate(id);
  };

  const active = freezes?.active ?? [];

  return (
    <div
      style={{
        marginTop: "var(--sp-3)",
        padding: "var(--sp-3)",
        border: "1px solid var(--border-subtle)",
        borderRadius: "var(--r-sm)",
        background: "var(--bg-app)",
      }}
    >
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          marginBottom: "var(--sp-2)",
        }}
      >
        <span
          style={{
            color: "var(--text-tertiary)",
            fontSize: "var(--fs-xs)",
            letterSpacing: "0.06em",
            textTransform: "uppercase",
          }}
        >
          Freeze windows
        </span>
        <button
          type="button"
          onClick={() => setShowForm((v) => !v)}
          style={btnStyle}
        >
          {showForm ? "Cancel" : "+ Add freeze"}
        </button>
      </div>

      <p
        style={{
          color: "var(--text-tertiary)",
          fontSize: "var(--fs-xs)",
          margin: "0 0 var(--sp-2) 0",
          lineHeight: 1.5,
        }}
      >
        Pin a strategy or specific param so Tier-2 + Tier-4 don't auto-tune
        during a date range (e.g. "freeze MOMENTUM_V2.max_spread_bps for FOMC week").
      </p>

      {showForm && (
        <form
          onSubmit={handleSubmit}
          style={{
            display: "grid",
            gridTemplateColumns: "1fr 1fr",
            gap: "8px",
            padding: "var(--sp-2)",
            border: "1px dashed var(--border-default)",
            borderRadius: "var(--r-sm)",
            marginBottom: "var(--sp-2)",
          }}
        >
          <label style={fieldLabel}>
            Strategy
            <select
              value={strategyId}
              onChange={(e) => {
                setStrategyId(e.target.value);
                setParam("");
              }}
              style={inputStyle}
              required
            >
              <option value="">— select —</option>
              {strategyOptions.map((s) => (
                <option key={s} value={s}>
                  {s}
                </option>
              ))}
            </select>
          </label>
          <label style={fieldLabel}>
            Param
            <select
              value={param}
              onChange={(e) => setParam(e.target.value)}
              style={inputStyle}
              required
              disabled={!strategyId}
            >
              <option value="">— select —</option>
              {paramOptions.map((p) => (
                <option key={p} value={p}>
                  {p}
                </option>
              ))}
            </select>
          </label>
          <label style={fieldLabel}>
            From
            <input
              type="datetime-local"
              value={fromLocal}
              onChange={(e) => setFromLocal(e.target.value)}
              style={inputStyle}
              required
            />
          </label>
          <label style={fieldLabel}>
            Until
            <input
              type="datetime-local"
              value={untilLocal}
              onChange={(e) => setUntilLocal(e.target.value)}
              style={inputStyle}
              required
            />
          </label>
          <label style={{ ...fieldLabel, gridColumn: "1 / span 2" }}>
            Reason (optional)
            <input
              type="text"
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              placeholder="FOMC week — preserve current setting"
              style={inputStyle}
              maxLength={200}
            />
          </label>
          <div style={{ gridColumn: "1 / span 2" }}>
            <button
              type="submit"
              disabled={addMutation.isPending}
              style={{
                ...btnStyle,
                background: "var(--cyan)",
                color: "var(--bg-app)",
                borderColor: "var(--cyan)",
              }}
            >
              {addMutation.isPending ? "Adding…" : "Save freeze"}
            </button>
          </div>
        </form>
      )}

      {isLoading ? (
        <div
          style={{ color: "var(--text-tertiary)", fontSize: "var(--fs-xs)" }}
        >
          Loading…
        </div>
      ) : active.length === 0 ? (
        <div
          style={{ color: "var(--text-tertiary)", fontSize: "var(--fs-xs)" }}
        >
          No active freezes.
        </div>
      ) : (
        <div role="list" style={{ display: "flex", flexDirection: "column", gap: 6 }}>
          {active.map((f) => (
            <div
              role="listitem"
              key={f.id}
              style={{
                display: "grid",
                gridTemplateColumns: "1fr auto",
                gap: 8,
                padding: "6px 8px",
                background: "var(--bg-panel-elevated)",
                border: "1px solid var(--border-subtle)",
                borderRadius: "var(--r-sm)",
                fontSize: "var(--fs-xs)",
                fontFamily: "var(--font-mono)",
              }}
            >
              <div>
                <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                  <Pill variant="warn" dot>
                    ACTIVE
                  </Pill>
                  <span style={{ color: "var(--text-primary)", fontWeight: 600 }}>
                    {f.strategy_id ?? "ALL"}.{f.param ?? "*"}
                  </span>
                </div>
                <div style={{ color: "var(--text-tertiary)", marginTop: 2 }}>
                  {fmtRange(f.from_iso, f.until_iso)}
                </div>
                {f.reason && (
                  <div
                    style={{
                      color: "var(--text-secondary)",
                      marginTop: 2,
                      fontStyle: "italic",
                      fontSize: "11px",
                    }}
                  >
                    "{f.reason}"
                  </div>
                )}
              </div>
              <button
                type="button"
                onClick={() => handleDelete(f.id)}
                disabled={deleteMutation.isPending}
                style={{
                  ...btnStyle,
                  color: "var(--neg)",
                  borderColor: "var(--neg)",
                  alignSelf: "start",
                }}
                title="Delete this freeze"
              >
                ✕
              </button>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

const fieldLabel: React.CSSProperties = {
  display: "flex",
  flexDirection: "column",
  gap: 2,
  fontSize: "11px",
  color: "var(--text-tertiary)",
  textTransform: "uppercase",
  letterSpacing: "0.05em",
};

const inputStyle: React.CSSProperties = {
  background: "var(--bg-panel-elevated)",
  border: "1px solid var(--border-default)",
  color: "var(--text-primary)",
  padding: "4px 8px",
  fontFamily: "var(--font-mono)",
  fontSize: "var(--fs-xs)",
  borderRadius: "var(--r-sm)",
};

const btnStyle: React.CSSProperties = {
  background: "transparent",
  border: "1px solid var(--border-default)",
  color: "var(--text-secondary)",
  padding: "4px 10px",
  fontFamily: "var(--font-mono)",
  fontSize: "var(--fs-xs)",
  borderRadius: "var(--r-sm)",
  cursor: "pointer",
};
