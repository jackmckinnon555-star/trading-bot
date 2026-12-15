/**
 * OpenPositions — current open trades pulled from /api/trades?status=OPEN.
 *
 * Each row is a single position with quick-close button. Refreshes
 * every 3s so fills show up promptly.
 */
import React from "react";

import { Panel, Pill } from "../primitives";
import { EmptyHint } from "../primitives/EmptyHint";
import { RefetchHint } from "../primitives/RefetchHint";
import { useTrades } from "../../lib/hooks/useTrades";
import {
  fmtMoney,
  fmtPrice,
  holdRemainingLabel,
  signClass,
} from "../../lib/format";
import type { Trade } from "../../types/api";

export interface OpenPositionsProps {
  /** Click handler — receives the row's full trade so the parent can
   *  open a TradeChartModal. */
  onSelectTrade?: (t: Trade) => void;
}

/**
 * P.98 C (C15) — how often the HOLD countdown re-reads the clock. The label's
 * finest unit is a minute, so a 30 s tick keeps it within half a minute of the
 * truth while the memoised rows still skip the 3 s poll re-render in between.
 */
const HOLD_CLOCK_TICK_MS = 30_000;

export function OpenPositions({ onSelectTrade }: OpenPositionsProps = {}) {
  const { data, error, isLoading, isFetching, refetch } = useTrades(
    { status: "OPEN", limit: 50 },
    { refetchIntervalMs: 3000 },
  );
  const open = data ?? [];
  // P.98 C (C15) — the countdown's clock lives HERE and goes down as a prop.
  // PositionRow is memoised and an OPEN row's JSON never changes between polls
  // (structural sharing hands back the same Trade object), so a label computed
  // from `new Date()` inside the row froze at first render and could never
  // reach "past due". As a prop, the tick takes part in the memo comparison.
  const [nowMs, setNowMs] = React.useState<number>(() => Date.now());
  React.useEffect(() => {
    const handle = setInterval(() => setNowMs(Date.now()), HOLD_CLOCK_TICK_MS);
    return () => clearInterval(handle);
  }, []);

  return (
    <Panel
      title="OPEN POSITIONS (incl. baseline)"
      meta={
        <span className="label" style={{ color: "var(--text-tertiary)" }}>
          {isLoading ? "…" : `${open.length}`}
        </span>
      }
      flush
    >
      {/* P.32 — transient errors during cold boot get the same empty
          state as "no positions yet"; React Query's retry handles
          recovery. Only show backend-offline copy if data is null AND
          the query has finished retrying. */}
      {open.length === 0 ? (
        error ? (
          <RefetchHint
            message="Waiting for backend… (auto-retries every 3s)"
            onRetry={() => refetch()}
            pending={isFetching}
          />
        ) : (
          <EmptyHint
            summary="No open positions yet."
            ctaKey="l"
            ctaLabel="Open Strategy Lab"
            trailing="to enable a cited strategy — DEMO trades virtual fills, PAPER uses real Alpaca."
          />
        )
      ) : (
        // P.45.V — scroll the 6-column table WITHIN its panel on a
        // very narrow viewport instead of overflowing the page; a
        // table cannot shrink below its content's intrinsic width.
        <div style={{ overflowX: "auto" }}>
        <table
          style={{
            width: "100%",
            fontFamily: "var(--font-mono)",
            fontSize: "var(--fs-xs)",
            borderCollapse: "collapse",
          }}
        >
          <thead>
            <tr style={{ color: "var(--text-tertiary)" }}>
              <th scope="col" style={th("left")}>SYMBOL</th>
              <th scope="col" style={th("right")}>QTY</th>
              <th scope="col" style={th("right")}>ENTRY</th>
              <th scope="col" style={th("right")}>STOP</th>
              <th scope="col" style={th("right")}>TARGET</th>
              {/* P.98 C — how much of the position's time horizon is left,
                  and whether the PLATFORM cap (not the strategy's design)
                  set it. */}
              <th scope="col" style={th("left")}>HOLD</th>
              <th scope="col" style={th("right")}>P&L</th>
            </tr>
          </thead>
          <tbody>
            {open.map((t) => (
              <PositionRow
                key={t.id}
                trade={t}
                nowMs={nowMs}
                onSelectTrade={onSelectTrade}
              />
            ))}
          </tbody>
        </table>
        </div>
      )}
    </Panel>
  );
}

// P.50.C2 — memoized row: the table polls every 3s, but TanStack
// Query's structural sharing keeps unchanged Trade objects
// reference-stable, so identical rows skip re-rendering.
// P.98 C (C15) — `nowMs` is a prop on purpose: it is the one input that
// changes for an otherwise static OPEN row, so the HOLD countdown advances
// once per clock tick instead of freezing at first render.
const PositionRow = React.memo(function PositionRow({
  trade: t,
  nowMs,
  onSelectTrade,
}: {
  trade: Trade;
  nowMs: number;
  onSelectTrade?: (t: Trade) => void;
}) {
  const pnl = t.pnl ?? 0;
  return (
    <tr
      onClick={onSelectTrade ? () => onSelectTrade(t) : undefined}
      style={{
        borderTop: "1px solid var(--border-subtle)",
        cursor: onSelectTrade ? "pointer" : "default",
      }}
      title={onSelectTrade ? "Click for chart + details" : undefined}
    >
      <td style={td("left")}>
        <span style={{ color: t.side === "BUY" ? "var(--pos)" : "var(--neg)" }}>
          {t.side}{" "}
        </span>
        <span style={{ color: "var(--text-primary)", fontWeight: 600 }}>
          {t.symbol}
        </span>
        {t.source === "BASELINE" && (
          <span style={{ marginLeft: 6 }} data-testid="baseline-pill">
            <Pill variant="warn">BASELINE</Pill>
          </span>
        )}
      </td>
      <td style={td("right")}>{t.qty}</td>
      <td style={td("right")}>{fmtPrice(t.entry_price)}</td>
      <td style={td("right")}>
        {t.stop_price != null ? fmtPrice(t.stop_price) : "—"}
      </td>
      <td style={td("right")}>
        {t.target_price != null ? fmtPrice(t.target_price) : "—"}
      </td>
      <HoldCell trade={t} nowMs={nowMs} />
      <td className={`num ${signClass(pnl)}`} style={td("right")}>
        {fmtMoney(pnl)}
      </td>
    </tr>
  );
});

/**
 * P.98 C — the HOLD cell: "hold: 12d 3h left of 30d".
 *
 * A MULTI_DAY strategy now keeps its REGISTERED horizon (up to the 35-day
 * platform ceiling) instead of the flat 7-day cap that was round-tripping
 * QUALITY / CROSS_ASSET / PAIRS weekly. When `hold_truncated` is true the
 * platform ceiling — not the strategy's design — set THIS position's
 * horizon, and the row says so with an amber pill.
 *
 * Renders an em-dash when the row carries no deadline: a position with no
 * time horizon, or a BASELINE row (that table has no max-hold column).
 * Nothing here is estimated.
 */
function HoldCell({ trade: t, nowMs }: { trade: Trade; nowMs: number }) {
  const label = holdRemainingLabel(t.hold_deadline, t.max_hold_seconds, new Date(nowMs));
  if (label === null) {
    return (
      <td style={td("left")} data-testid="hold-cell">
        —
      </td>
    );
  }
  const capped = t.hold_truncated === true;
  return (
    <td style={td("left")} data-testid="hold-cell">
      <span
        style={{ color: capped ? "var(--amber)" : "var(--text-secondary)" }}
        title={
          capped
            ? "This position's time horizon was set by the PLATFORM hold cap, not by the strategy's designed horizon — it will be closed earlier than the strategy intended."
            : "Time remaining before the max-hold exit, out of the horizon this position was opened with."
        }
      >
        hold: {label}
      </span>
      {capped ? (
        <span style={{ marginLeft: 6 }} data-testid="hold-capped-pill">
          <Pill
            variant="warn"
            title="Platform hold cap applied — shorter than the strategy's registered design."
          >
            CAPPED
          </Pill>
        </span>
      ) : null}
    </td>
  );
}

const th = (align: "left" | "right"): React.CSSProperties => ({
  textAlign: align,
  padding: "6px var(--sp-3)",
  fontSize: "var(--fs-xs)",
  letterSpacing: "0.06em",
  textTransform: "uppercase",
  fontWeight: 500,
});
const td = (align: "left" | "right"): React.CSSProperties => ({
  textAlign: align,
  padding: "5px var(--sp-3)",
  color: "var(--text-secondary)",
});
