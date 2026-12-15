/**
 * DailySummaryCard (P.63.B, P.99) — a compact plain-English "what did this
 * system close today?" card built from today's CLOSED trades
 * (`/api/summary/today`).
 *
 * P.99 — the endpoint counts only this system's own book (trades this app
 * placed in the current mode) on the market's trading day, so the title
 * says so. Populated mid-session (unlike the 16:05-ET persisted daily
 * report), so the operator always has a one-line read on the day.
 */
import { Panel, Pill } from "../primitives";
import { useSummaryToday } from "../../lib/hooks/useSummaryToday";
import { fmtMoney } from "../../lib/format";

// P.66 — delegate to the shared formatter so signs are ASCII (`+`/`-`),
// not the Unicode minus this card used to hand-roll (the codebase rule is
// "all formatters return ASCII signs").
function money(v: number): string {
  return fmtMoney(v);
}

export function DailySummaryCard() {
  const { data, error, isLoading } = useSummaryToday();

  const pnl = data?.total_pnl ?? 0;
  const pnlTone = pnl > 0 ? "ok" : pnl < 0 ? "err" : "neutral";

  return (
    <Panel
      title="THIS SYSTEM · CLOSED TODAY"
      meta={
        data && data.trades > 0 ? (
          <Pill variant={pnlTone}>{money(pnl)}</Pill>
        ) : null
      }
    >
      <div
        data-testid="daily-summary-card"
        title="Only trades this app placed in the current mode, on today's US market trading day. Other installs on a shared account are not counted."
        style={{
          padding: "var(--sp-2) var(--sp-3)",
          fontSize: "var(--fs-sm)",
          lineHeight: 1.55,
          color: "var(--text-secondary)",
        }}
      >
        {isLoading && !data ? (
          <span style={{ color: "var(--text-tertiary)" }}>Loading…</span>
        ) : error ? (
          <span style={{ color: "var(--text-tertiary)" }}>
            Waiting for backend…
          </span>
        ) : (
          <>
            <div>{data?.narrative}</div>
            {data && data.trades > 0 && (
              <div
                style={{
                  marginTop: 6,
                  display: "flex",
                  gap: "var(--sp-3)",
                  flexWrap: "wrap",
                  fontFamily: "var(--font-mono)",
                  fontSize: "var(--fs-xs)",
                  color: "var(--text-tertiary)",
                }}
              >
                <span>{(data.win_rate * 100).toFixed(0)}% win</span>
                <span>PF {data.profit_factor.toFixed(2)}</span>
                <span>
                  {data.wins}W / {data.losses}L
                </span>
              </div>
            )}
          </>
        )}
      </div>
    </Panel>
  );
}
