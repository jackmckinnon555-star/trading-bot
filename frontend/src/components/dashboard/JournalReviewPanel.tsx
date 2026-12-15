/**
 * JournalReviewPanel (P.101 G) — patterns in this system's own recent closed
 * trades: how they exit, same-day re-entries, the trade after a loss, hold
 * time, entry hour/weekday, streaks, per-strategy results and slippage.
 *
 * These are hypotheses to test, not rules — the API header says so and stays
 * at the top. Every row shows its sample size; any statistic built on fewer
 * than `min_n` trades is suppressed server-side and rendered as an em dash
 * with the threshold. Missed opportunities are counts only: what a skipped
 * trade would have made is unknown, and the panel says exactly that.
 */
import { useState } from "react";
import type { CSSProperties, ReactNode } from "react";

import { Panel } from "../primitives";
import { EmptyHint } from "../primitives/EmptyHint";
import {
  useJournalNarrative,
  useJournalReview,
} from "../../lib/hooks/useP101";
import {
  fmtBps,
  fmtDateTimeLocal,
  fmtMoney,
  fmtPct,
} from "../../lib/format";
import type {
  JournalFinding,
  JournalReview,
  JournalRowFinding,
  JournalSlippageFinding,
  JournalStreakFinding,
  SlippageStat,
} from "../../types/p101";

const DASH = "—";
const N_CHOICES = [20, 50, 100, 200] as const;

function winRate(v: number | null | undefined): string {
  if (typeof v !== "number" || !Number.isFinite(v)) return DASH;
  return fmtPct(v * 100, 1).replace(/^\+/, "");
}

const dim: CSSProperties = { color: "var(--text-tertiary)" };
const mono: CSSProperties = {
  fontFamily: "var(--font-mono)",
  fontSize: "var(--fs-xs)",
};

const sectionTitle: CSSProperties = {
  marginTop: "var(--sp-3)",
  marginBottom: 4,
  fontSize: "var(--fs-xs)",
  color: "var(--text-tertiary)",
  textTransform: "uppercase",
  letterSpacing: "0.04em",
};

const th: CSSProperties = {
  textAlign: "left",
  fontWeight: 400,
  color: "var(--text-tertiary)",
  padding: "2px var(--sp-2) 2px 0",
  borderBottom: "1px solid var(--border-subtle)",
  whiteSpace: "nowrap",
};

const td: CSSProperties = {
  padding: "2px var(--sp-2) 2px 0",
  borderBottom: "1px solid var(--border-subtle)",
};

function isRowFinding(f: JournalFinding): f is JournalRowFinding {
  return "rows" in f;
}

function RowFindingTable({
  finding,
  minN,
}: {
  finding: JournalRowFinding;
  minN: number;
}) {
  return (
    <div>
      <div style={sectionTitle}>
        {finding.title}
        {finding.basis ? (
          <span style={{ textTransform: "none" }}> · by {finding.basis}</span>
        ) : null}
      </div>
      {finding.rows.length === 0 ? (
        <div style={{ ...mono, ...dim }}>No trades in this breakdown.</div>
      ) : (
        <div style={{ overflowX: "auto" }}>
          <table
            style={{ ...mono, borderCollapse: "collapse", width: "100%", minWidth: 380 }}
          >
            <thead>
              <tr>
                <th style={th}>Label</th>
                <th style={th}>n</th>
                <th style={th}>Win rate</th>
                <th style={th}>Avg P&amp;L</th>
                <th style={th}>Total</th>
              </tr>
            </thead>
            <tbody>
              {finding.rows.map((r) => (
                <tr key={r.label}>
                  <td style={td}>{r.label}</td>
                  <td style={td}>{r.n}</td>
                  {r.suppressed ? (
                    <td style={{ ...td, ...dim }} colSpan={3}>
                      {`${DASH} (n < ${minN})`}
                    </td>
                  ) : (
                    <>
                      <td style={td}>{winRate(r.win_rate)}</td>
                      <td style={td}>{fmtMoney(r.avg_pnl)}</td>
                      <td style={td}>{fmtMoney(r.total_pnl)}</td>
                    </>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function Streaks({ f }: { f: JournalStreakFinding }) {
  return (
    <div>
      <div style={sectionTitle}>{f.title}</div>
      <div style={mono}>
        Longest winning {f.longest_winning} · longest losing {f.longest_losing}{" "}
        · current{" "}
        {f.current ? `${f.current.length} ${f.current.kind}` : DASH}{" "}
        <span style={dim}>(n {f.n})</span>
      </div>
    </div>
  );
}

function slipLine(label: string, s: SlippageStat, minN: number): ReactNode {
  return (
    <div>
      {label}:{" "}
      {s.suppressed || s.median_bps == null ? (
        <span style={dim}>
          {DASH} {s.suppressed ? `(n < ${minN})` : "not measured"} · n {s.n}
        </span>
      ) : (
        <>
          median {fmtBps(s.median_bps)} <span style={dim}>· n {s.n}</span>
        </>
      )}
    </div>
  );
}

function Slippage({ f, minN }: { f: JournalSlippageFinding; minN: number }) {
  return (
    <div>
      <div style={sectionTitle}>{f.title}</div>
      <div style={mono}>
        {slipLine("Entry", f.entry, minN)}
        {slipLine("Exit", f.exit, minN)}
        {slipLine("Round trip", f.round_trip, minN)}
      </div>
    </div>
  );
}

function AiSummary({ n }: { n: number }) {
  const m = useJournalNarrative();
  return (
    <div style={{ marginTop: "var(--sp-3)" }}>
      <button
        type="button"
        onClick={() => m.mutate(n)}
        disabled={m.isPending}
        style={{
          font: "inherit",
          fontSize: "var(--fs-xs)",
          padding: "2px 8px",
          borderRadius: "var(--r-sm)",
          border: "1px solid var(--border-subtle)",
          background: "var(--bg-panel-elevated)",
          color: "var(--text-secondary)",
          cursor: m.isPending ? "default" : "pointer",
        }}
      >
        {m.isPending ? "Asking…" : "AI summary"}
      </button>
      {m.error ? (
        <div style={{ marginTop: 4, fontSize: "var(--fs-xs)", color: "var(--amber)" }}>
          {(m.error as Error).message}
        </div>
      ) : m.data ? (
        <div style={{ marginTop: 4, fontSize: "var(--fs-sm)" }}>
          <div>{m.data.narrative ?? `${DASH} the AI returned no text.`}</div>
          <div style={{ fontSize: "var(--fs-xs)", ...dim }}>
            {m.data.label} (n {m.data.n_trades}
            {typeof m.variables === "number" && m.variables !== n
              ? `, from the last ${m.variables} requested`
              : ""}
            )
          </div>
        </div>
      ) : null}
    </div>
  );
}

function Body({ data }: { data: JournalReview }) {
  const minN = data.min_n ?? 5;
  const summary = data.summary;
  const findings = data.findings ?? [];
  const excluded = data.excluded ?? {};
  const estMark = excluded.estimated_mark ?? 0;
  const orphans = excluded.orphan_recovered ?? 0;
  const notes = data.notes ?? [];
  const worst = data.worst_trades ?? [];
  const missed = data.missed_opportunities;

  return (
    <>
      {summary && (
        <div style={mono}>
          {summary.n} trades reviewed
          {data.requested_n != null ? ` (last ${data.requested_n} requested)` : ""}
          {" · "}
          {summary.suppressed ? (
            <span style={dim}>{`${DASH} (n < ${minN})`}</span>
          ) : (
            <>
              win rate {winRate(summary.win_rate)} · avg{" "}
              {fmtMoney(summary.avg_pnl)} · total {fmtMoney(summary.total_pnl)}
            </>
          )}
        </div>
      )}
      {data.anchor && (
        <div style={{ ...mono, ...dim }}>
          Window:{" "}
          {data.anchor.at
            ? `since ${fmtDateTimeLocal(data.anchor.at)} (${data.anchor.label})`
            : data.anchor.label === "all_time"
              ? "all time"
              : data.anchor.label}
          {data.mode ? ` · ${data.mode}` : ""}
        </div>
      )}
      {(estMark > 0 || orphans > 0) && (
        <div style={{ ...mono, ...dim }}>
          Left out of every statistic:{" "}
          {[
            estMark > 0 ? `${estMark} estimated-mark exits` : null,
            orphans > 0 ? `${orphans} recovered orphan positions` : null,
          ]
            .filter(Boolean)
            .join(", ")}
        </div>
      )}

      {findings.map((f) => {
        if (isRowFinding(f)) {
          return <RowFindingTable key={f.key} finding={f} minN={minN} />;
        }
        if (f.key === "streaks") return <Streaks key={f.key} f={f} />;
        return <Slippage key={f.key} f={f} minN={minN} />;
      })}

      {notes.length > 0 && (
        <>
          <div style={sectionTitle}>Your notes</div>
          <ul style={{ margin: 0, paddingLeft: "1.2em", fontSize: "var(--fs-xs)" }}>
            {notes.map((nt) => (
              <li key={nt.trade_id}>
                <span style={mono}>
                  {nt.symbol} {nt.exit_date} {fmtMoney(nt.pnl)}
                </span>{" "}
                “{nt.note}”
              </li>
            ))}
          </ul>
        </>
      )}

      {worst.length > 0 && (
        <>
          <div style={sectionTitle}>Worst trades</div>
          <ul style={{ margin: 0, paddingLeft: "1.2em", fontSize: "var(--fs-xs)" }}>
            {worst.map((w) => (
              <li key={w.trade_id} style={{ marginBottom: 2 }}>
                <span style={mono}>
                  {w.symbol} {fmtMoney(w.pnl)}
                </span>{" "}
                {w.narrative}
              </li>
            ))}
          </ul>
        </>
      )}

      {missed && (
        <>
          <div style={sectionTitle}>Missed opportunities</div>
          <div style={{ fontSize: "var(--fs-xs)" }}>
            <div style={mono}>{missed.n} skipped proposals</div>
            {missed.by_reason.length > 0 && (
              <ul style={{ margin: 0, paddingLeft: "1.2em", ...mono }}>
                {missed.by_reason.map((r) => (
                  <li key={r.reason}>
                    {r.reason} · n {r.n}
                  </li>
                ))}
              </ul>
            )}
            {missed.other_mode_rows > 0 && (
              <div style={dim}>
                {missed.other_mode_rows} rows from another mode not counted.
              </div>
            )}
            {missed.truncated && (
              <div style={dim}>
                The skip scan reached its 20,000-row cap, so older skipped
                proposals in this window are not counted.
              </div>
            )}
            <div style={dim}>{missed.note}</div>
            <div>What they would have made: unknown</div>
          </div>
        </>
      )}
    </>
  );
}

export function JournalReviewPanel() {
  const [n, setN] = useState<number>(20);
  const { data, error, isLoading } = useJournalReview(n);

  const selector = (
    <span style={{ display: "inline-flex", gap: 4 }}>
      {N_CHOICES.map((c) => {
        const active = c === n;
        return (
          <button
            key={c}
            type="button"
            aria-pressed={active}
            onClick={() => setN(c)}
            title={`Review the last ${c} closed trades`}
            style={{
              font: "inherit",
              fontFamily: "var(--font-mono)",
              fontSize: "var(--fs-xs)",
              padding: "1px 6px",
              borderRadius: "var(--r-sm)",
              border: "1px solid var(--border-subtle)",
              background: active ? "var(--bg-panel-elevated)" : "transparent",
              color: active ? "var(--text-secondary)" : "var(--text-tertiary)",
              cursor: "pointer",
            }}
          >
            {c}
          </button>
        );
      })}
    </span>
  );

  let body: ReactNode;
  if (isLoading && !data) {
    body = <span style={dim}>Loading…</span>;
  } else if (error && !data) {
    body = <span style={dim}>Waiting for backend…</span>;
  } else if (!data) {
    body = null;
  } else {
    body = (
      <>
        {data.header && (
          <div
            data-testid="journal-review-header"
            style={{
              fontStyle: "italic",
              color: "var(--text-tertiary)",
              marginBottom: "var(--sp-2)",
            }}
          >
            {data.header}
          </div>
        )}
        {data.status === "ok" ? (
          <>
            <Body data={data} />
            <AiSummary n={n} />
          </>
        ) : (
          <EmptyHint
            summary={
              data.reason ??
              (data.status === "no_trades"
                ? "No closed trades in this window yet."
                : "The journal review isn't available.")
            }
          />
        )}
      </>
    );
  }

  return (
    <Panel title="JOURNAL REVIEW" meta={selector}>
      <div
        data-testid="journal-review-panel"
        style={{
          padding: "var(--sp-2) var(--sp-3)",
          fontSize: "var(--fs-sm)",
          lineHeight: 1.5,
          color: "var(--text-secondary)",
        }}
      >
        {body}
      </div>
    </Panel>
  );
}
