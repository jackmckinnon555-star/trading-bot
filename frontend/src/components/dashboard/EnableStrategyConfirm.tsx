/**
 * EnableStrategyConfirm — modal that asks the operator to confirm
 * enabling a (likely gated) strategy.
 *
 * Used by StrategySummaryRow (the WHAT'S RECOMMENDED card), the
 * StrategyLabDrawer toggle, WelcomeCard, and (P.91) the StrategiesPage
 * toggle in LIVE. Shows the strategy's requirements, the literature Sharpe
 * for its general class (labelled as literature, never as this bot's
 * result — P.98), and a clear warning when the operator is about to
 * override PromotionGate.
 *
 * P.91 Batch 4 — in LIVE this is THE real-money arming surface. It fetches
 * `GET /api/strategies/{id}/promotion-verdict` and renders:
 *   - the paper-consistency gate criteria pass/fail WITH `n` next to every
 *     Sharpe (honesty: it is NOT an edge claim — the label says so),
 *   - the structural blockers / alert-channel status,
 *   - the ramp week-1 size in $ at the current account equity,
 *   - when the gate FAILS: an override that requires the operator to TYPE the
 *     strategy id (the backend audits `LIVE_PROMOTION_OVERRIDE` CRITICAL),
 * and POSTs `{confirm, override, typed}` — the backend refuses anything else
 * with a structured 409 that this modal renders verbatim.
 */
import { useEffect, useState } from "react";
import { Pill } from "../primitives";
import {
  lookupStrategy,
  literatureSharpeText,
  LITERATURE_SHARPE_LABEL,
  LITERATURE_SHARPE_TOOLTIP,
} from "../../lib/strategy_catalog";
// P.107 — one copy table, shared with the Go LIVE panel. It used to
// live here, so that panel printed raw reason codes instead.
import { reasonText } from "../../lib/promotionReasons";
import { api, ApiClientError } from "../../lib/api";
import { fmtMoney } from "../../lib/format";
import { useMode } from "../../lib/hooks/useMode";
import { useAccount } from "../../lib/hooks/useAccount";
import { usePromotionVerdict } from "../../lib/hooks/useStrategies";
import type {
  EnableSuccess,
  EnableRefusal,
  PromotionCriterion,
  PromotionVerdict,
} from "../../types/strategies";

export interface EnableStrategyConfirmProps {
  /** Strategy id to enable. `null` = modal hidden. */
  strategyId: string | null;
  /** Whether this strategy is currently gated by PromotionGate (drives
   *  the "you are overriding the gate" warning). DEMO/PAPER only — in
   *  LIVE the verdict endpoint is the source of truth. */
  isGated?: boolean;
  onClose: () => void;
  onSuccess?: () => void;
}


function num(v: number | null | undefined, dp = 2): string {
  return v == null || Number.isNaN(v) ? "—" : v.toFixed(dp);
}

export function EnableStrategyConfirm({
  strategyId,
  isGated,
  onClose,
  onSuccess,
}: EnableStrategyConfirmProps) {
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [refusal, setRefusal] = useState<EnableRefusal | null>(null);
  const [typed, setTyped] = useState("");
  const [note, setNote] = useState("");

  const modeQ = useMode();
  const isLive = modeQ.data?.current === "LIVE";
  const verdictQ = usePromotionVerdict(strategyId, isLive);
  const account = useAccount();

  // Reset per-strategy state whenever the target changes.
  useEffect(() => {
    setErr(null);
    setRefusal(null);
    setTyped("");
    setNote("");
  }, [strategyId]);

  if (!strategyId) return null;
  const cat = lookupStrategy(strategyId);
  const verdict: PromotionVerdict | null = refusal?.verdict ?? verdictQ.data ?? null;

  const gateAllowed = !!verdict?.gate.allowed;
  const structural = verdict?.structural_blockers ?? [];
  const alertOk = !!verdict?.alert.ok;
  const liveBlocked = isLive && (structural.length > 0 || (verdict != null && !alertOk));
  const needsOverride = isLive && verdict != null && !gateAllowed && !liveBlocked;
  const typedOk = typed.trim() === strategyId;
  const equity = account.data?.equity ?? null;
  const week1Pct = verdict?.ramp?.week1_pct ?? null;
  const week1Dollars =
    equity != null && week1Pct != null ? equity * Number(week1Pct) : null;

  const submit = async () => {
    if (busy) return;
    if (isLive && verdictQ.isLoading && !refusal) return; // wait for the verdict
    if (isLive && liveBlocked) return;
    if (needsOverride && !typedOk) {
      setErr(`Type ${strategyId} exactly to override the paper-consistency gate.`);
      return;
    }
    setBusy(true);
    setErr(null);
    try {
      const body = isLive
        ? {
            confirm: true,
            override: needsOverride,
            typed: needsOverride ? typed.trim() : null,
            note: note.trim() || null,
          }
        : undefined;
      const res = (await api.post(
        `/api/strategies/${encodeURIComponent(strategyId)}/enable`,
        body,
      )) as Partial<EnableSuccess> | undefined;
      onSuccess?.();
      // P.91 Batch 7 — the enable IS real, but if its record did not persist
      // the strategy comes back DISABLED after a restart. Closing silently
      // would leave the operator believing a real-money strategy is armed
      // for good, then wondering later why it stopped trading.
      if (res && res.persisted === false) {
        setErr(
          `${strategyId} is armed now, but the arming record could NOT be saved — ` +
            `it will be DISABLED again after a restart. Check disk/database health, ` +
            `then arm it again.`,
        );
        return; // keep the modal open so the warning is actually read
      }
      onClose();
    } catch (e) {
      const ae = e as ApiClientError;
      const raw = ae?.raw as Partial<EnableRefusal> | undefined;
      if (raw && typeof raw === "object" && typeof raw.status === "string") {
        setRefusal(raw as EnableRefusal);
        setErr(null);
      } else {
        setErr((e as Error).message ?? "enable failed");
      }
    } finally {
      setBusy(false);
    }
  };

  const primaryLabel = busy
    ? "ENABLING…"
    : isLive
    ? needsOverride
      ? "OVERRIDE GATE & ARM REAL MONEY"
      : "ARM FOR REAL MONEY"
    : isGated
    ? "OVERRIDE GATE & ENABLE"
    : "ENABLE";
  const primaryDisabled =
    busy || (isLive && (liveBlocked || (verdictQ.isLoading && !refusal) || (needsOverride && !typedOk)));

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Confirm strategy enable"
      style={{
        position: "fixed",
        inset: 0,
        zIndex: 200,
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        background: "rgba(0,0,0,0.6)",
      }}
      onClick={onClose}
    >
      <div
        onClick={(e) => e.stopPropagation()}
        style={{
          background: "var(--bg-panel)",
          border: "1px solid var(--border-default)",
          borderRadius: "var(--r-md)",
          padding: "var(--sp-4)",
          width: 560,
          maxWidth: "min(90vw, 560px)",
          maxHeight: "90vh",
          overflowY: "auto",
          display: "flex",
          flexDirection: "column",
          gap: "var(--sp-3)",
          boxShadow: "0 12px 40px rgba(0,0,0,0.5)",
        }}
      >
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "baseline",
            gap: "var(--sp-2)",
          }}
        >
          <h2
            style={{
              margin: 0,
              fontSize: "var(--fs-lg)",
              letterSpacing: "0.04em",
              color: "var(--text-primary)",
            }}
          >
            {isLive ? "Arm" : "Enable"} {cat?.display ?? strategyId}?
          </h2>
          {isLive ? (
            <Pill variant="err">LIVE · REAL MONEY</Pill>
          ) : isGated ? (
            <Pill variant="warn">OVERRIDING GATE</Pill>
          ) : (
            <Pill variant="info">{cat?.requirement ?? "READY"}</Pill>
          )}
        </div>

        {cat ? (
          <div
            style={{
              fontFamily: "var(--font-mono)",
              fontSize: "var(--fs-xs)",
              color: "var(--text-secondary)",
              lineHeight: 1.6,
            }}
          >
            {cat.description}
            <div
              style={{
                display: "grid",
                gridTemplateColumns: "auto 1fr",
                rowGap: 4,
                columnGap: "var(--sp-3)",
                marginTop: 8,
              }}
            >
              {/* P.98 — the "EXPECTED $/yr on $50k" row that used to sit
                  here was a fabricated projection and is gone for good. The
                  Sharpe that remains is a LITERATURE figure for the strategy
                  class, labelled as such, and renders only when this entry
                  can source it to one of its own references. */}
              {literatureSharpeText(cat) ? (
                <>
                  <span
                    style={{ color: "var(--text-tertiary)" }}
                    title={LITERATURE_SHARPE_TOOLTIP}
                  >
                    LITERATURE SHARPE
                  </span>
                  <span className="num" title={LITERATURE_SHARPE_TOOLTIP}>
                    {literatureSharpeText(cat)} — {LITERATURE_SHARPE_LABEL}
                  </span>
                </>
              ) : null}
              <span style={{ color: "var(--text-tertiary)" }}>CROWDING</span>
              <span>{cat.crowding}</span>
              <span style={{ color: "var(--text-tertiary)" }}>SOURCE</span>
              <span style={{ color: "var(--text-tertiary)", fontFamily: "var(--font-sans)", fontStyle: "italic" }}>
                {cat.citation}
              </span>
            </div>
          </div>
        ) : null}

        {isLive ? (
          <LiveVerdictBlock
            strategyId={strategyId}
            verdict={verdict}
            loading={verdictQ.isLoading && !refusal}
            error={verdictQ.error ? String((verdictQ.error as Error).message) : null}
            week1Dollars={week1Dollars}
            week1Pct={week1Pct}
            equity={equity}
          />
        ) : isGated ? (
          <div
            style={{
              padding: "var(--sp-3)",
              background: "rgba(255, 191, 0, 0.08)",
              border: "1px solid var(--amber)",
              borderRadius: "var(--r-sm)",
              color: "var(--text-secondary)",
              fontSize: "var(--fs-xs)",
              lineHeight: 1.55,
            }}
          >
            <strong style={{ color: "var(--amber)", letterSpacing: "0.06em" }}>
              GATE OVERRIDE
            </strong>
            <br />
            This strategy hasn't accrued the 30 days of paper history that
            PromotionGate requires. Enabling now means the strategy will
            run on every tick — its trades count toward your live-ramp
            budget. Past performance ≠ future results.
          </div>
        ) : null}

        {refusal ? (
          <div
            role="alert"
            data-testid="enable-refusal"
            style={{
              padding: "var(--sp-2) var(--sp-3)",
              border: "1px solid var(--amber)",
              borderRadius: "var(--r-sm)",
              color: "var(--text-secondary)",
              fontSize: "var(--fs-xs)",
              fontFamily: "var(--font-mono)",
              lineHeight: 1.55,
            }}
          >
            <strong style={{ color: "var(--amber)" }}>
              {refusal.status === "needs_confirm"
                ? "Confirmation required"
                : refusal.status === "needs_override"
                ? "Paper-consistency gate not met"
                : "Refused"}
            </strong>
            {refusal.reasons.length ? (
              <ul style={{ margin: "4px 0 0", paddingLeft: 18 }}>
                {refusal.reasons.map((r) => (
                  <li key={r}>{reasonText(r)}</li>
                ))}
              </ul>
            ) : null}
          </div>
        ) : null}

        {needsOverride ? (
          <div
            data-testid="override-block"
            style={{
              padding: "var(--sp-3)",
              background: "rgba(255, 80, 80, 0.06)",
              border: "1px solid var(--neg)",
              borderRadius: "var(--r-sm)",
              color: "var(--text-secondary)",
              fontSize: "var(--fs-xs)",
              lineHeight: 1.55,
              display: "flex",
              flexDirection: "column",
              gap: 8,
            }}
          >
            <div>
              <strong style={{ color: "var(--neg)", letterSpacing: "0.06em" }}>
                OVERRIDE — CRITICAL AUDIT
              </strong>
              <br />
              The paper-consistency gate is NOT met. Arming this strategy for
              real money now is recorded as a CRITICAL audit
              (LIVE_PROMOTION_OVERRIDE) with the failing reasons and pages the
              alert channel. Type the strategy id to proceed.
            </div>
            <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              <span style={{ color: "var(--text-tertiary)" }}>
                Type <code>{strategyId}</code> to confirm
              </span>
              <input
                aria-label={`Type ${strategyId} to override the gate`}
                value={typed}
                onChange={(e) => setTyped(e.target.value)}
                autoComplete="off"
                spellCheck={false}
                style={inputStyle}
              />
            </label>
            <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              <span style={{ color: "var(--text-tertiary)" }}>Why (optional, audited)</span>
              <input
                aria-label="Override note"
                value={note}
                onChange={(e) => setNote(e.target.value)}
                maxLength={200}
                style={inputStyle}
              />
            </label>
          </div>
        ) : null}

        {err ? (
          <div
            role="alert"
            style={{
              padding: "var(--sp-2)",
              color: "var(--neg)",
              fontSize: "var(--fs-xs)",
              fontFamily: "var(--font-mono)",
            }}
          >
            {err}
          </div>
        ) : null}

        <div
          style={{
            display: "flex",
            gap: "var(--sp-2)",
            justifyContent: "flex-end",
          }}
        >
          <button
            type="button"
            onClick={onClose}
            disabled={busy}
            style={btn("ghost")}
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={submit}
            disabled={primaryDisabled}
            aria-disabled={primaryDisabled}
            style={btn(isLive ? (needsOverride ? "danger" : "warn") : isGated ? "warn" : "primary")}
          >
            {primaryLabel}
          </button>
        </div>
      </div>
    </div>
  );
}

// ─────────────────────── LIVE verdict block ───────────────────────

function LiveVerdictBlock({
  strategyId,
  verdict,
  loading,
  error,
  week1Dollars,
  week1Pct,
  equity,
}: {
  strategyId: string;
  verdict: PromotionVerdict | null;
  loading: boolean;
  error: string | null;
  week1Dollars: number | null;
  week1Pct: number | null;
  equity: number | null;
}) {
  const box: React.CSSProperties = {
    padding: "var(--sp-3)",
    border: "1px solid var(--border-default)",
    borderRadius: "var(--r-sm)",
    color: "var(--text-secondary)",
    fontSize: "var(--fs-xs)",
    fontFamily: "var(--font-mono)",
    lineHeight: 1.6,
    display: "flex",
    flexDirection: "column",
    gap: 8,
  };
  if (loading) {
    return <div style={box} data-testid="verdict-loading">Loading the paper-consistency verdict…</div>;
  }
  if (error && !verdict) {
    return (
      <div style={{ ...box, borderColor: "var(--neg)" }} role="alert">
        Could not load the verdict ({error}). Real-money enable is blocked until it loads.
      </div>
    );
  }
  if (!verdict) return null;

  const g = verdict.gate;
  const paperN = verdict.record?.paper?.n ?? verdict.inputs.paper_trades_count ?? 0;
  const btN = verdict.record?.backtest?.n_trades ?? null;
  const criteria = g.criteria ?? [];
  const row = (ok: boolean, label: React.ReactNode, detail?: React.ReactNode) => (
    <div style={{ display: "grid", gridTemplateColumns: "14px 1fr auto", gap: 8, alignItems: "baseline" }}>
      <span style={{ color: ok ? "var(--pos)" : "var(--neg)" }} aria-label={ok ? "pass" : "fail"}>
        {ok ? "✓" : "✗"}
      </span>
      <span>{label}</span>
      <span className="num" style={{ color: "var(--text-tertiary)" }}>{detail}</span>
    </div>
  );
  // P.100 P0.6 — the measured value beside each criterion. The STATUS is
  // whatever the backend resolved; this only supplies the number.
  const measured = (key: string): React.ReactNode => {
    switch (key) {
      case "paper_days":
        return `${g.paper_days} d`;
      case "paper_trades":
        return `n=${g.paper_trades}`;
      case "backtest_sharpe":
        return `${num(g.backtest_sharpe)}${btN != null ? ` (n=${btN})` : ""}`;
      case "realized_vs_backtest":
        return `${num(verdict.inputs.realized_sharpe_annualized ?? null)} ann (n=${paperN})`;
      case "slippage":
        return `${num(verdict.inputs.realized_slippage_bps_p50, 1)} bps`;
      case "no_breaker_fires":
        return `${verdict.inputs.breaker_fires_in_window}`;
      case "record_recency": {
        const last = verdict.inputs.paper_last_exit ?? verdict.record?.paper?.last_exit ?? null;
        return last ? String(last).slice(0, 10) : "—";
      }
      default:
        return "";
    }
  };
  // Three states, not two. `not_evaluated` renders as a neutral dash with
  // the reason — never as a satisfied row.
  const criterionRow = (c: PromotionCriterion) => {
    const abstain = c.status === "not_evaluated";
    const glyph = abstain ? "–" : c.status === "pass" ? "✓" : "✗";
    const color = abstain
      ? "var(--text-tertiary)"
      : c.status === "pass"
        ? "var(--pos)"
        : "var(--neg)";
    return (
      <div
        key={c.key}
        data-testid={`criterion-${c.key}`}
        data-status={c.status}
        style={{ display: "grid", gridTemplateColumns: "14px 1fr auto", gap: 8, alignItems: "baseline" }}
      >
        <span style={{ color }} aria-label={abstain ? "not evaluated" : c.status}>
          {glyph}
        </span>
        <span style={abstain ? { color: "var(--text-tertiary)" } : undefined}>
          {c.label}
          {c.detail ? (
            <span style={{ color: "var(--text-tertiary)" }}> — {reasonText(c.detail)}</span>
          ) : abstain ? (
            <span style={{ color: "var(--text-tertiary)" }}> — not evaluated</span>
          ) : null}
        </span>
        <span className="num" style={{ color: "var(--text-tertiary)" }}>{measured(c.key)}</span>
      </div>
    );
  };

  return (
    <div style={box} data-testid="live-verdict">
      <div style={{ color: "var(--text-tertiary)", letterSpacing: "0.06em" }}>
        PAPER-CONSISTENCY GATE ·{" "}
        <span style={{ color: g.allowed ? "var(--pos)" : "var(--amber)" }}>
          {g.allowed ? "WOULD ALLOW" : "NOT MET"}
        </span>
      </div>
      <div style={{ color: "var(--text-tertiary)", fontFamily: "var(--font-sans)", fontStyle: "italic" }}>
        {verdict.gate_label}
      </div>
      {criteria.length > 0 ? (
        criteria.map(criterionRow)
      ) : (
        <div style={{ color: "var(--text-tertiary)" }}>
          This backend did not return per-criterion results, so no checklist
          is shown. Read the reasons below instead — a missing checklist is
          better than a wrong one.
        </div>
      )}
      {criteria.length === 0 && g.reasons.length > 0 ? (
        <ul style={{ margin: 0, paddingLeft: 18 }}>
          {g.reasons.map((r) => (
            <li key={r}>{reasonText(r)}</li>
          ))}
        </ul>
      ) : null}
      {verdict.record?.backtest?.is_fixture ? (
        <div style={{ color: "var(--amber)" }} data-testid="fixture-backtest">
          The backtest on file for {strategyId} was measured on a SYNTHESIZED
          instrument ({verdict.record.backtest.bar_source}), not on market
          data — a seeded random-number fixture that reverts by
          construction. It is shown for the record and counts for nothing.
        </div>
      ) : verdict.record?.backtest?.verdict ? (
        <div style={{ color: "var(--text-tertiary)" }}>
          Backtest verdict on file: <b>{verdict.record.backtest.verdict}</b>
          {verdict.record.backtest.dsr != null ? ` · DSR ${num(verdict.record.backtest.dsr, 2)}` : ""}{" "}
          — a passing gate is paper-consistency, not proof of edge.
        </div>
      ) : (
        <div style={{ color: "var(--text-tertiary)" }}>
          No genuine backtest on file for {strategyId}. Nothing has cleared the DSR ≥ 0.95 edge bar.
        </div>
      )}
      <hr style={{ border: 0, borderTop: "1px solid var(--border-subtle)", margin: "2px 0" }} />
      {row(verdict.structural_blockers.length === 0, "platform can route this strategy",
        verdict.structural_blockers.map(reasonText).join("; ") || "ok")}
      {row(verdict.alert.ok, "alert channel verified ≤ 7 days + configured",
        verdict.alert.ok
          ? `${verdict.alert.channel} · ${num(verdict.alert.age_days, 1)} d ago`
          : reasonText(String(verdict.alert.reason ?? "alert_channel_unverified")))}
      <div style={{ marginTop: 2 }}>
        Week-1 ramp size:{" "}
        <b className="num">
          {week1Pct != null ? `${(Number(week1Pct) * 100).toFixed(2)}%` : "—"}
        </b>{" "}
        of equity
        {week1Dollars != null ? (
          <>
            {" "}= <b className="num">{fmtMoney(week1Dollars)}</b> per trade at{" "}
            {fmtMoney(equity ?? 0)} equity
          </>
        ) : (
          <> (account equity unavailable — $ shown once the broker read succeeds)</>
        )}
        . Long-only. PDT headroom is enforced per order for a sub-$25k margin account.
      </div>
    </div>
  );
}

const inputStyle: React.CSSProperties = {
  background: "var(--bg-app)",
  color: "var(--text-primary)",
  border: "1px solid var(--border-default)",
  borderRadius: "var(--r-sm)",
  padding: "6px 8px",
  fontFamily: "var(--font-mono)",
  fontSize: "var(--fs-xs)",
};

function btn(kind: "primary" | "warn" | "danger" | "ghost"): React.CSSProperties {
  const base: React.CSSProperties = {
    padding: "8px 16px",
    fontSize: "var(--fs-xs)",
    letterSpacing: "0.08em",
    fontWeight: 700,
    fontFamily: "var(--font-mono)",
    borderRadius: "var(--r-sm)",
    cursor: "pointer",
    textTransform: "uppercase",
  };
  if (kind === "primary") {
    return {
      ...base,
      background: "var(--cyan)",
      color: "var(--bg-app)",
      border: "1px solid var(--cyan)",
    };
  }
  if (kind === "warn") {
    return {
      ...base,
      background: "var(--amber)",
      color: "var(--bg-app)",
      border: "1px solid var(--amber)",
    };
  }
  if (kind === "danger") {
    return {
      ...base,
      background: "var(--neg)",
      color: "var(--bg-app)",
      border: "1px solid var(--neg)",
    };
  }
  return {
    ...base,
    background: "transparent",
    color: "var(--text-secondary)",
    border: "1px solid var(--border-default)",
  };
}
