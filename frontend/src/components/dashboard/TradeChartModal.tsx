/**
 * TradeChartModal — full-size SymbolChart shown when the operator clicks
 * an OpenPositions or TodayTrades row.
 *
 * Reuses the existing Drawer primitive for a consistent slide-in feel.
 */
import { useEffect, useRef, useState } from "react";
import { Drawer } from "../drawers/Drawer";
import { SymbolChart } from "./SymbolChart";
import { Pill } from "../primitives";
import { TradeReplayPanel } from "./TradeReplayPanel";
import { TradeOutcomeExplainer } from "./TradeOutcomeExplainer";
import { TechnicalContextToggle } from "./TechnicalContextToggle";
import type { Trade, WhyAuditRow } from "../../types/api";
import { fmtMoney, fmtPrice, fmtTimeLocal, signClass } from "../../lib/format";
import { api } from "../../lib/api";
import { useWhy } from "../../lib/hooks/useAttribution";

export interface TradeChartModalProps {
  open: boolean;
  onClose: () => void;
  trade: Trade | null;
}

export function TradeChartModal({
  open,
  onClose,
  trade,
}: TradeChartModalProps) {
  if (!trade) {
    return (
      <Drawer open={open} onClose={onClose} title="Trade detail" width={680}>
        <div style={{ color: "var(--text-tertiary)", fontSize: "var(--fs-xs)" }}>
          No trade selected.
        </div>
      </Drawer>
    );
  }

  const pnl = trade.pnl ?? 0;
  const pnlPct = trade.pnl_pct ?? 0;
  return (
    <Drawer
      open={open}
      onClose={onClose}
      title={`${trade.symbol} · ${trade.side} #${trade.id}`}
      width={680}
    >
      <div style={{ display: "flex", flexDirection: "column", gap: "var(--sp-3)" }}>
        <div
          style={{
            display: "grid",
            gridTemplateColumns: "auto 1fr auto",
            gap: "var(--sp-3)",
            alignItems: "baseline",
            fontFamily: "var(--font-mono)",
            fontSize: "var(--fs-xs)",
          }}
        >
          <span style={{ color: "var(--text-tertiary)" }}>STATUS</span>
          <span style={{ color: "var(--text-primary)" }}>{trade.status}</span>
          <Pill
            variant={trade.status === "OPEN" ? "warn" : pnl >= 0 ? "ok" : "err"}
            dot
          >
            {trade.status === "OPEN"
              ? "OPEN"
              : pnl >= 0
              ? "WINNER"
              : "LOSER"}
          </Pill>
        </div>

        <SymbolChart
          symbol={trade.symbol}
          height={260}
          compact={false}
          lookbackMinutes={360}
        />

        {/* P.101 E — descriptive technical context for the symbol (no rating). */}
        <TechnicalContextToggle symbol={trade.symbol} />

        <div
          style={{
            display: "grid",
            gridTemplateColumns: "auto 1fr",
            rowGap: 6,
            columnGap: "var(--sp-3)",
            fontFamily: "var(--font-mono)",
            fontSize: "var(--fs-xs)",
          }}
        >
          <Cell label="ENTRY" value={fmtPrice(trade.entry_price)} />
          <Cell
            label="EXIT"
            value={trade.exit_price != null ? fmtPrice(trade.exit_price) : "open"}
          />
          <Cell
            label="STOP"
            value={trade.stop_price != null ? fmtPrice(trade.stop_price) : "—"}
          />
          <Cell
            label="TARGET"
            value={trade.target_price != null ? fmtPrice(trade.target_price) : "—"}
          />
          <Cell label="QTY" value={String(trade.qty)} />
          <Cell label="REASON" value={trade.reason ?? "—"} />
          <Cell
            label="P&L"
            value={
              <span className={`num ${signClass(pnl)}`}>
                {trade.exit_price != null ? fmtMoney(pnl) : "open"}{" "}
                {trade.exit_price != null && pnlPct ? (
                  <span style={{ color: "var(--text-tertiary)" }}>
                    ({(pnlPct * 100).toFixed(2)}%)
                  </span>
                ) : null}
              </span>
            }
          />
          <Cell
            label="REGIME"
            value={trade.regime ?? "—"}
          />
          <Cell
            label="STRATEGY"
            value={
              (trade.signal_tags ?? []).find((t) => t.startsWith("strat:"))
                ?.replace("strat:", "")
                ?? "—"
            }
          />
        </div>

        <TradeNoteEditor tradeId={trade.id} initial={trade.note ?? null} />

        {/* P.41.E E5 — replay scrubber. The static WhyAuditTrail below
            stays available too — operator can fall back to it if they
            just want a list view without scrubbing. */}
        <TradeReplayPanel tradeId={trade.id} />

        {/* P.58.D — plain-English "why it made/lost money" (open by
            default); the WhyAuditTrail below explains why the entry fired. */}
        <TradeOutcomeExplainer trade={trade} />

        <WhyAuditTrail tradeId={trade.id} />
      </div>
    </Drawer>
  );
}

/**
 * WhyAuditTrail (P.25, gap U-why) — collapsed-by-default audit context
 * for the entry decision. Lazy-loads `/api/analytics/why?trade_id=…`
 * only when the operator expands the block, so opening the modal stays
 * cheap.
 */
function WhyAuditTrail({ tradeId }: { tradeId: number }) {
  const [open, setOpen] = useState(false);
  const { data, isLoading, error } = useWhy(tradeId, open);

  return (
    <div
      style={{
        border: "1px solid var(--border-subtle)",
        borderRadius: "var(--r-sm)",
      }}
    >
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        style={{
          width: "100%",
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          background: "transparent",
          border: "none",
          padding: "8px 12px",
          color: "var(--text-primary)",
          fontFamily: "var(--font-mono)",
          fontSize: "10px",
          letterSpacing: "0.10em",
          textTransform: "uppercase",
          fontWeight: 700,
          cursor: "pointer",
          textAlign: "left",
        }}
      >
        <span>Audit trail · why this fired</span>
        <span style={{ color: "var(--text-tertiary)" }}>{open ? "−" : "+"}</span>
      </button>
      {open ? (
        <div style={{ padding: "0 12px 10px 12px" }}>
          {isLoading ? (
            <div style={{ color: "var(--text-tertiary)", fontSize: "var(--fs-xs)" }}>
              Loading audit window…
            </div>
          ) : error ? (
            <div style={{ color: "var(--neg)", fontSize: "var(--fs-xs)" }}>
              Failed to load: {(error as Error).message}
            </div>
          ) : !data || data.status !== "ok" ? (
            <div style={{ color: "var(--text-tertiary)", fontSize: "var(--fs-xs)" }}>
              No audit context available for this trade.
            </div>
          ) : (
            <WhyBody data={data} />
          )}
        </div>
      ) : null}
    </div>
  );
}

function WhyBody({
  data,
}: {
  data: import("../../types/api").WhyResponse;
}) {
  const audit = data.audit_window ?? [];
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
      <div
        style={{
          display: "grid",
          gridTemplateColumns: "auto 1fr",
          rowGap: 4,
          columnGap: "var(--sp-3)",
          fontFamily: "var(--font-mono)",
          fontSize: "10px",
        }}
      >
        <Meta label="REGIME" value={data.regime_at_entry ?? "—"} />
        <Meta
          label="VOL TARGET MULT"
          value={
            data.vol_target_mult != null
              ? data.vol_target_mult.toFixed(2)
              : "—"
          }
        />
        <Meta
          label="SIGNAL SCORE"
          value={
            data.signal_score != null ? data.signal_score.toFixed(2) : "—"
          }
        />
        <Meta
          label="EXPECTED EDGE"
          value={
            data.expected_edge_dollars != null
              ? `$${data.expected_edge_dollars.toFixed(2)}`
              : "—"
          }
        />
        <Meta
          label="EXPECTED COSTS"
          value={
            data.expected_costs_dollars != null
              ? `$${data.expected_costs_dollars.toFixed(2)}`
              : "—"
          }
        />
        <Meta
          label="COST DRAG"
          value={
            data.cost_drag_bps != null
              ? `${data.cost_drag_bps.toFixed(1)} bps`
              : "—"
          }
        />
      </div>

      {audit.length === 0 ? (
        <div style={{ color: "var(--text-tertiary)", fontSize: "var(--fs-xs)" }}>
          No audit rows in the ±60s window around this entry.
        </div>
      ) : (
        <ol
          style={{
            margin: 0,
            padding: 0,
            listStyle: "none",
            display: "flex",
            flexDirection: "column",
            gap: 2,
          }}
        >
          {audit.map((a) => (
            <AuditRow key={a.id} a={a} />
          ))}
        </ol>
      )}
    </div>
  );
}

function AuditRow({ a }: { a: WhyAuditRow }) {
  const ts = fmtTimeLocal(a.ts, { suffix: false });
  const headlineColor = colorForAction(a.action);
  const detail = summarizePayload(a.action, a.payload);
  return (
    <li
      style={{
        display: "grid",
        gridTemplateColumns: "70px 1fr",
        gap: 6,
        fontFamily: "var(--font-mono)",
        fontSize: "10px",
        padding: "2px 0",
        alignItems: "baseline",
      }}
    >
      <span style={{ color: "var(--text-tertiary)" }}>{ts}</span>
      <span>
        <span style={{ color: headlineColor, fontWeight: 700 }}>{a.action}</span>
        {detail ? (
          <span style={{ color: "var(--text-tertiary)", marginLeft: 6 }}>
            {detail}
          </span>
        ) : null}
      </span>
    </li>
  );
}

function colorForAction(action: string): string {
  if (action === "STRATEGY_TRADE_SUBMITTED") return "var(--pos)";
  if (action === "STRATEGY_PROPOSAL_SKIPPED") return "var(--text-secondary)";
  if (action.startsWith("BREAKER") || action.startsWith("KILL")) return "var(--neg)";
  if (action.startsWith("HITL_")) return "var(--cyan)";
  if (action.startsWith("LLM_")) return "var(--cyan)";
  if (action.startsWith("REGIME_")) return "var(--amber)";
  return "var(--text-secondary)";
}

function summarizePayload(
  action: string,
  payload: Record<string, unknown>,
): string {
  if (!payload) return "";
  const parts: string[] = [];
  const sym = payload.symbol;
  const side = payload.side;
  const reason = payload.reason;
  const conf = payload.confidence;
  const strat = payload.strategy_id;
  if (typeof sym === "string") parts.push(sym);
  if (typeof side === "string") parts.push(side);
  if (typeof strat === "string") parts.push(`via ${strat}`);
  if (typeof conf === "number") parts.push(`conf ${(conf * 100).toFixed(0)}%`);
  if (typeof reason === "string") parts.push(reason);
  if (action === "REGIME_CHANGED") {
    const from = payload.from;
    const to = payload.to;
    if (typeof from === "string" && typeof to === "string") {
      parts.push(`${from} → ${to}`);
    }
  }
  return parts.join(" · ");
}

function Meta({ label, value }: { label: string; value: string }) {
  return (
    <>
      <span
        style={{
          color: "var(--text-tertiary)",
          letterSpacing: "0.06em",
          textTransform: "uppercase",
        }}
      >
        {label}
      </span>
      <span style={{ color: "var(--text-secondary)" }}>{value}</span>
    </>
  );
}

/**
 * Inline trade-journal note (P.24, gap U3). Debounced 800ms autosave to
 * `/api/trades/{id}/note`. The textarea always reflects local state; the
 * status row shows "saved" / "saving…" / error.
 */
function TradeNoteEditor({
  tradeId,
  initial,
}: {
  tradeId: number;
  initial: string | null;
}) {
  const [text, setText] = useState<string>(initial ?? "");
  const [status, setStatus] = useState<"idle" | "saving" | "saved" | "err">(
    "idle",
  );
  const [errMsg, setErrMsg] = useState<string | null>(null);
  const debounceRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const lastSaved = useRef<string>(initial ?? "");

  // Reset when the modal swaps to a different trade.
  useEffect(() => {
    setText(initial ?? "");
    lastSaved.current = initial ?? "";
    setStatus("idle");
    setErrMsg(null);
  }, [tradeId, initial]);

  useEffect(() => {
    if (text === lastSaved.current) {
      if (status !== "idle" && status !== "saved") setStatus("idle");
      return;
    }
    if (debounceRef.current != null) clearTimeout(debounceRef.current);
    debounceRef.current = setTimeout(async () => {
      setStatus("saving");
      try {
        await api.post(`/api/trades/${tradeId}/note`, { note: text });
        lastSaved.current = text;
        setStatus("saved");
        setErrMsg(null);
      } catch (e) {
        setStatus("err");
        setErrMsg((e as Error).message);
      }
    }, 800);
    return () => {
      if (debounceRef.current != null) clearTimeout(debounceRef.current);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [text, tradeId]);

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "baseline",
        }}
      >
        <label
          style={{
            color: "var(--text-tertiary)",
            fontSize: "10px",
            letterSpacing: "0.08em",
            textTransform: "uppercase",
            fontFamily: "var(--font-mono)",
          }}
          htmlFor={`trade-note-${tradeId}`}
        >
          Journal note
        </label>
        <span
          style={{
            fontSize: "10px",
            fontFamily: "var(--font-mono)",
            color:
              status === "err"
                ? "var(--neg)"
                : status === "saving"
                ? "var(--amber)"
                : status === "saved"
                ? "var(--pos)"
                : "var(--text-tertiary)",
          }}
          title={errMsg ?? undefined}
        >
          {status === "saving"
            ? "saving…"
            : status === "saved"
            ? "✓ saved"
            : status === "err"
            ? "save failed"
            : ""}
        </span>
      </div>
      <textarea
        id={`trade-note-${tradeId}`}
        value={text}
        onChange={(e) => setText(e.target.value)}
        placeholder="e.g. FOMC pre-drift entry · Powell speech · sized half because of correlated open"
        maxLength={4096}
        rows={3}
        style={{
          width: "100%",
          background: "var(--bg-app)",
          color: "var(--text-primary)",
          border: "1px solid var(--border-default)",
          borderRadius: "var(--r-sm)",
          padding: "6px 8px",
          fontFamily: "var(--font-mono)",
          fontSize: "var(--fs-xs)",
          resize: "vertical",
          minHeight: 56,
        }}
      />
    </div>
  );
}

function Cell({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <>
      <span
        style={{
          color: "var(--text-tertiary)",
          letterSpacing: "0.06em",
          textTransform: "uppercase",
        }}
      >
        {label}
      </span>
      <span style={{ color: "var(--text-secondary)" }}>{value}</span>
    </>
  );
}
