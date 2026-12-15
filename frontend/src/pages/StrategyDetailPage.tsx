/**
 * StrategyDetailPage — `/strategy/:id` deep-dive view.
 *
 * P.37 §B3 — promotes the existing `StrategyDetail` Drawer modal to a
 * deep-linkable route. Per-strategy view collects:
 *   - Header: emoji + display name + status pill + back link
 *   - Citation block: research papers + Sharpe range + capacity
 *   - Per-strategy KPIs: trades / realized P&L / win rate / sleeve %
 *   - Trade list scoped to this strategy
 *   - Tunable params + their current values
 *
 * Operators reach this from:
 *   - StrategySummaryRow rows → Link
 *   - StrategyLab drawer rows → Link
 *   - Pasting a deep-link URL
 *   - cmdk command palette ("Open strategy detail …")
 */
import { useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";

import { Panel, Pill, StatBlock } from "../components/primitives";
import { useStrategies } from "../lib/hooks/useStrategies";
import { useTrades } from "../lib/hooks/useTrades";
import { useMode } from "../lib/hooks/useMode";
import { useLearning } from "../lib/hooks/useLearning";
import {
  lookupStrategy,
  literatureSharpeText,
  LITERATURE_SHARPE_TOOLTIP,
} from "../lib/strategy_catalog";
import { fmtMoney, fmtPct } from "../lib/format";


export default function StrategyDetailPage() {
  const params = useParams<{ id: string }>();
  const id = params.id ?? "";
  const cat = lookupStrategy(id);
  const strategies = useStrategies();
  const learning = useLearning();
  // This strategy's own newest 200 trades in the running mode, filtered on
  // the server. It used to take the whole book's newest 200 rows (every
  // strategy, mode and validation-book row) and filter them here, so a busy
  // book could leave a strategy showing none of its trades.
  const mode = useMode({ failFast: true });
  const modeName = mode.data?.current;
  // P.101 review 5 — without the running mode the request would read
  // every mode's rows and show them as this mode's counts.
  const modeFailed = mode.isError && !mode.data;
  const tradesQuery = useTrades(
    {
      strategy: id,
      include_baseline: false,
      limit: 200,
      ...(modeName ? { source: modeName } : {}),
    },
    { enabled: !!id && !mode.isLoading && !modeFailed },
  );

  // The trades query waits for the mode, and a disabled query doesn't
  // report isLoading; count that wait as loading.
  const tradesLoading = !!id && (mode.isLoading || tradesQuery.isLoading);
  const tradesFailed = modeFailed || (tradesQuery.isError && !tradesQuery.data);
  const tradesUnknown = tradesLoading || tradesFailed;
  const live = strategies.data?.strategies?.find((s) => s.id === id);
  const exists = !!cat || !!live;

  const myTrades = useMemo(() => {
    const all = tradesQuery.data ?? [];
    return all.filter((t) =>
      (t.signal_tags ?? []).some((tag) => tag === `strat:${id}`),
    );
  }, [tradesQuery.data, id]);
  const scopeText = modeName
    ? `this strategy's newest 200 ${modeName} trades`
    : "this strategy's newest 200 trades in any mode";

  const closed = myTrades.filter((t) => t.status === "CLOSED");
  const realized = closed.reduce((acc, t) => acc + (t.pnl ?? 0), 0);
  const wins = closed.filter((t) => (t.pnl ?? 0) > 0).length;
  const winRate = closed.length === 0 ? 0 : wins / closed.length;
  const tunables = useMemo(() => {
    const all = learning.data?.tunable_params ?? [];
    return all.filter((p) => p.strategy_id === id);
  }, [learning.data, id]);

  // P.38 F5 — paginate the trade list so strategies with 200+ trades
  // don't silently truncate. Operator sees an explicit "Load more"
  // affordance with "Showing N of M" footer.
  const [tradeLimit, setTradeLimit] = useState(50);
  const visibleTrades = myTrades.slice(0, tradeLimit);
  const hasMoreTrades = myTrades.length > tradeLimit;

  if (!exists) {
    return (
      <div
        data-testid="strategy-detail-page"
        style={{
          padding: "var(--sp-6)",
          display: "flex",
          flexDirection: "column",
          gap: "var(--sp-3)",
          color: "var(--text-secondary)",
        }}
      >
        <Link to="/" style={backLinkStyle}>
          ← Back to dashboard
        </Link>
        <h1 style={{ fontSize: "var(--fs-xl)", margin: 0 }}>
          Strategy not found
        </h1>
        <p style={{ color: "var(--text-tertiary)", fontSize: "var(--fs-sm)" }}>
          No registered strategy with id <code>{id || "(empty)"}</code>.
          The dashboard's Strategy Lab drawer lists the registered set.
        </p>
      </div>
    );
  }

  const status = !live
    ? "UNREGISTERED"
    : live.enabled
    ? "RUNNING"
    : (live.last_error ?? "").startsWith("promotion_gate")
    ? "GATED"
    : "DISABLED";
  const statusVariant: "ok" | "warn" | "err" | "neutral" =
    status === "RUNNING"
      ? "ok"
      : status === "GATED"
      ? "warn"
      : status === "DISABLED"
      ? "neutral"
      : "neutral";

  return (
    <div
      data-testid="strategy-detail-page"
      style={{
        display: "flex",
        flexDirection: "column",
        gap: "var(--sp-3)",
        padding: "var(--sp-3)",
      }}
    >
      <div
        style={{
          display: "flex",
          alignItems: "baseline",
          gap: "var(--sp-3)",
          flexWrap: "wrap",
        }}
      >
        <Link to="/" style={backLinkStyle}>
          ← Back
        </Link>
        <h1
          style={{
            fontSize: "var(--fs-xl)",
            fontWeight: 700,
            margin: 0,
            color: "var(--text-primary)",
            letterSpacing: "-0.01em",
          }}
        >
          {cat?.display ?? id}
        </h1>
        <Pill variant={statusVariant} dot>
          {status}
        </Pill>
      </div>

      {/* Citation */}
      {cat ? (
        <Panel title="CITATION + EXPECTATIONS">
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "minmax(0, 2fr) minmax(0, 1fr)",
              gap: "var(--sp-3)",
              alignItems: "start",
            }}
          >
            <p
              style={{
                margin: 0,
                color: "var(--text-secondary)",
                fontSize: "var(--fs-sm)",
                lineHeight: 1.5,
              }}
            >
              {cat.description}
              {cat.citation ? (
                <span style={{ display: "block", marginTop: "var(--sp-1)", color: "var(--text-tertiary)" }}>
                  {cat.citation}
                </span>
              ) : null}
            </p>
            <div
              style={{
                display: "flex",
                flexDirection: "column",
                gap: "var(--sp-1)",
                fontSize: "var(--fs-xs)",
                color: "var(--text-tertiary)",
                fontFamily: "var(--font-mono)",
              }}
            >
              {/* P.98 — a literature figure for the strategy CLASS, never
                  this implementation's result. Renders only when the entry
                  can source it to one of its own references. */}
              {literatureSharpeText(cat) ? (
                <div title={LITERATURE_SHARPE_TOOLTIP}>
                  <strong style={{ color: "var(--text-primary)" }}>
                    Literature Sharpe (not this bot&apos;s result):
                  </strong>{" "}
                  {literatureSharpeText(cat)}
                </div>
              ) : null}
              <div>
                <strong style={{ color: "var(--text-primary)" }}>
                  Capacity:
                </strong>{" "}
                {cat.capacity ?? "—"}
              </div>
              <div>
                <strong style={{ color: "var(--text-primary)" }}>
                  Crowding:
                </strong>{" "}
                {cat.crowding ?? "—"}
              </div>
            </div>
          </div>
        </Panel>
      ) : null}

      {/* Per-strategy KPIs */}
      <Panel
        title="PERFORMANCE — RECENT TRADES"
        subtitle={`From ${scopeText} (not only today's; validation-book trades aren't included).`}
      >
        <div
          style={{
            display: "grid",
            gridTemplateColumns: "repeat(4, minmax(0, 1fr))",
            gap: "var(--sp-3)",
          }}
        >
          <StatBlock
            label="Trades"
            value={tradesUnknown ? "—" : `${myTrades.length}`}
            sub={tradesUnknown ? undefined : `${closed.length} closed`}
          />
          <StatBlock
            label="Realized P&L"
            value={tradesUnknown ? "—" : fmtMoney(realized)}
            signal={tradesUnknown ? undefined : realized}
          />
          <StatBlock
            label="Win Rate"
            value={tradesUnknown || closed.length === 0 ? "—" : fmtPct(winRate)}
          />
          <StatBlock
            label="Sleeve"
            value={
              live?.sleeve_pct != null
                ? `${(live.sleeve_pct * 100).toFixed(0)}%`
                : "—"
            }
          />
        </div>
      </Panel>

      {/* Tunable params */}
      <Panel title="TUNABLE PARAMETERS">
        {tunables.length === 0 ? (
          <Empty>
            No tunable params for this strategy. (Strategy classes
            without explicit `TUNABLE_PARAMS` declarations show empty.)
          </Empty>
        ) : (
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
                <th style={th("left")}>Param</th>
                <th style={th("right")}>Current</th>
                <th style={th("right")}>Default</th>
                <th style={th("right")}>Bounds</th>
              </tr>
            </thead>
            <tbody>
              {tunables.map((p) => (
                <tr
                  key={p.name}
                  style={{ borderTop: "1px solid var(--border-subtle)" }}
                  title={p.desc}
                >
                  <td style={td("left")}>{p.name}</td>
                  <td style={td("right")}>{p.current.toFixed(3)}</td>
                  <td style={td("right")}>{p.default.toFixed(3)}</td>
                  <td style={td("right")}>
                    [{p.min_value.toFixed(3)}, {p.max_value.toFixed(3)}]
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Panel>

      {/* Trade list */}
      <Panel
        title={tradesUnknown ? "TRADES — —" : `TRADES — ${myTrades.length}`}
        meta={
          tradesLoading ? (
            <Pill variant="warn" dot>
              LOADING
            </Pill>
          ) : tradesFailed ? (
            <Pill variant="err" dot>
              ERROR
            </Pill>
          ) : null
        }
        flush
      >
        {myTrades.length === 0 && tradesLoading ? (
          <Empty>Loading this strategy's trades…</Empty>
        ) : tradesFailed ? (
          <Empty>
            {modeFailed
              ? "Couldn't load the running mode, so this strategy's trades weren't requested"
              : "Couldn't load this strategy's trades"}
            {!modeFailed && tradesQuery.error ? `: ${String((tradesQuery.error as Error).message ?? tradesQuery.error)}` : ""}
            . This strategy's counts are unknown until they load.
            {modeFailed ? (
              <>
                {" "}
                {/* P.101 review 6 — nothing refetches the mode here by itself.
                    P.101 review 7 — no in-flight state: with no cached mode, a
                    refetch puts the query back to pending, so this block
                    unmounts and the loading state shows until it answers. */}
                <button
                  type="button"
                  onClick={() => void mode.refetch()}
                  style={{
                    background: "transparent",
                    border: "1px solid var(--border-subtle)",
                    borderRadius: "var(--r-sm)",
                    color: "var(--text-primary)",
                    padding: "2px 8px",
                    cursor: "pointer",
                  }}
                >
                  Retry
                </button>
              </>
            ) : null}
          </Empty>
        ) : myTrades.length === 0 ? (
          <Empty>
            No trades for this strategy yet
            {modeName ? ` in ${modeName}` : ""}. Trades appear here as the
            bot fires entries + exits.
          </Empty>
        ) : (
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
                <th style={th("left")}>SYM</th>
                <th style={th("left")}>SIDE</th>
                <th style={th("right")}>ENTRY</th>
                <th style={th("right")}>EXIT</th>
                <th style={th("right")}>P&L</th>
                <th style={th("left")}>REASON</th>
              </tr>
            </thead>
            <tbody>
              {visibleTrades.map((t) => (
                <tr
                  key={t.id}
                  style={{ borderTop: "1px solid var(--border-subtle)" }}
                >
                  <td style={td("left")}>{t.symbol}</td>
                  <td style={td("left")}>{t.side}</td>
                  <td style={td("right")}>{t.entry_price.toFixed(2)}</td>
                  <td style={td("right")}>
                    {t.exit_price != null ? t.exit_price.toFixed(2) : "—"}
                  </td>
                  <td style={td("right")}>{fmtMoney(t.pnl ?? 0)}</td>
                  <td style={td("left")}>{t.reason ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {myTrades.length > 0 ? (
          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
              padding: "var(--sp-2) var(--sp-3)",
              borderTop: "1px solid var(--border-subtle)",
              fontFamily: "var(--font-mono)",
              fontSize: "var(--fs-xs)",
              color: "var(--text-tertiary)",
            }}
          >
            <span>
              Showing {visibleTrades.length} of {myTrades.length} trades
            </span>
            {hasMoreTrades ? (
              <button
                type="button"
                onClick={() => setTradeLimit((n) => n + 50)}
                style={{
                  background: "transparent",
                  border: "1px solid var(--border-default)",
                  color: "var(--text-secondary)",
                  padding: "2px 10px",
                  fontFamily: "var(--font-mono)",
                  fontSize: "var(--fs-xs)",
                  borderRadius: "var(--r-sm)",
                  cursor: "pointer",
                  textTransform: "uppercase",
                  letterSpacing: "0.04em",
                }}
              >
                Load 50 more
              </button>
            ) : null}
          </div>
        ) : null}
      </Panel>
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

const backLinkStyle: React.CSSProperties = {
  color: "var(--text-tertiary)",
  fontSize: "var(--fs-sm)",
  textDecoration: "none",
  fontFamily: "var(--font-mono)",
};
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
