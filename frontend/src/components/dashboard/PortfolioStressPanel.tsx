/**
 * PortfolioStressPanel (P.101 F) — "what would a broad market fall do to
 * what this system holds right now?"
 *
 * The estimate is own market value × measured beta to SPY × the chosen
 * shock, with the range from the beta confidence interval. Positions with no
 * usable beta are listed as NOT in the estimate rather than zero-filled. The
 * historical replay, correlation pairs, sector read and concentration line
 * are descriptive; the action lines are observations, each labelled "not an
 * order". The API disclaimer stays visible.
 */
import { useState } from "react";
import type { CSSProperties, ReactNode } from "react";

import { Panel, Pill } from "../primitives";
import { EmptyHint } from "../primitives/EmptyHint";
import { usePortfolioStress } from "../../lib/hooks/useP101";
import { fmtAmount, fmtMoney, fmtPct } from "../../lib/format";
import type { PortfolioStress, StressPosition } from "../../types/p101";

const DASH = "—";
const SHOCKS = [-0.1, -0.2, -0.3] as const;

function pctPlain(v: number | null | undefined, digits = 1): string {
  return fmtPct(v, digits).replace(/^\+/, "");
}

const sectionTitle: CSSProperties = {
  marginTop: "var(--sp-3)",
  marginBottom: 4,
  fontSize: "var(--fs-xs)",
  color: "var(--text-tertiary)",
  textTransform: "uppercase",
  letterSpacing: "0.04em",
};

const mono: CSSProperties = {
  fontFamily: "var(--font-mono)",
  fontSize: "var(--fs-xs)",
};

const dim: CSSProperties = { color: "var(--text-tertiary)" };

const th: CSSProperties = {
  textAlign: "left",
  fontWeight: 400,
  color: "var(--text-tertiary)",
  padding: "2px var(--sp-2) 2px 0",
  borderBottom: "1px solid var(--border-subtle)",
  whiteSpace: "nowrap",
};

const td: CSSProperties = {
  padding: "3px var(--sp-2) 3px 0",
  borderBottom: "1px solid var(--border-subtle)",
  verticalAlign: "top",
};

/** Daily-loss breaker tiers: OK / WARN / PAUSE / FLATTEN / KILL_24H / KILL_7D.
 *  P.101 review S6 — the KILL tiers are worse than FLATTEN, so they are red too. */
export function tierVariant(tier: string): "ok" | "warn" | "err" {
  const t = tier.toUpperCase();
  if (t === "OK") return "ok";
  if (t === "FLATTEN" || t.startsWith("KILL")) return "err";
  return "warn";
}

function BetaCell({ p }: { p: StressPosition }) {
  if (p.beta == null) {
    return (
      <span style={dim}>
        {DASH} {p.beta_reason ?? "no beta measured"}
        {p.beta_n > 0 ? ` (n ${p.beta_n} days)` : ""}
      </span>
    );
  }
  return (
    <>
      {p.beta.toFixed(2)}{" "}
      <span style={dim}>
        {p.beta_ci
          ? `[${p.beta_ci[0].toFixed(2)}, ${p.beta_ci[1].toFixed(2)}] · `
          : ""}
        {p.beta_n} days
      </span>
    </>
  );
}

function SectorCell({ p }: { p: StressPosition }) {
  const s = p.sector;
  if (!s) return <span style={dim}>{DASH}</span>;
  if (s.rho == null) {
    return (
      <span style={dim}>
        {s.label} {DASH} · n {s.n}
      </span>
    );
  }
  return (
    <>
      {s.label} ρ{s.rho.toFixed(2)} <span style={dim}>· n {s.n}</span>
    </>
  );
}

function Body({ data }: { data: PortfolioStress }) {
  const s = data.stress;
  const positions = data.positions ?? [];
  const replay = data.historical_replay;
  const corr = data.correlation ?? [];
  const conc = data.concentration;
  const actions = data.actions ?? [];
  const shockLabel = fmtPct(data.shock * 100, 0);

  return (
    <div
      data-testid="portfolio-stress-panel"
      style={{
        padding: "var(--sp-2) var(--sp-3)",
        fontSize: "var(--fs-sm)",
        lineHeight: 1.5,
        color: "var(--text-secondary)",
      }}
    >
      {s && (
        <div>
          <div
            style={{
              display: "flex",
              gap: "var(--sp-2)",
              alignItems: "center",
              flexWrap: "wrap",
            }}
          >
            {s.estimate == null ? (
              <span data-testid="stress-headline">
                A {shockLabel} market move: not measured {DASH} none of the held
                positions has a usable beta (each one&apos;s reason is listed below).
              </span>
            ) : (
              <span data-testid="stress-headline">
                A {shockLabel} market move ≈ {fmtMoney(s.estimate)} (
                {s.pct_of_equity == null
                  ? `${DASH} of equity, equity not known`
                  : `${fmtPct(s.pct_of_equity, 2)} of equity`}
                )
              </span>
            )}
            {s.breaker_tier != null && (
              <Pill
                variant={tierVariant(s.breaker_tier)}
                title={s.breaker_tier_note}
              >
                {s.breaker_tier}
              </Pill>
            )}
          </div>
          {s.range != null && (
            <div style={{ ...mono, ...dim, marginTop: 2 }}>
              Range {fmtMoney(s.range[0])} to {fmtMoney(s.range[1])} from the
              beta confidence intervals · covers{" "}
              {fmtAmount(s.covered_exposure)} of exposure
              {s.n_covered != null && s.n_positions != null
                ? ` (${s.n_covered} of ${s.n_positions} positions)`
                : ""}
              {s.equity != null ? ` · equity ${fmtAmount(s.equity)}` : ""}
            </div>
          )}
          {s.uncovered.length > 0 && (
            <ul
              style={{
                margin: "4px 0 0",
                paddingLeft: "1.2em",
                fontSize: "var(--fs-xs)",
                color: "var(--amber)",
              }}
            >
              {s.uncovered.map((u) => (
                <li key={u.symbol}>
                  not in the estimate: {u.symbol} {DASH}{" "}
                  {u.reason ?? "no reason given"}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {data.broker_read_ok === false && (
        <div style={{ marginTop: 4, fontSize: "var(--fs-xs)", color: "var(--amber)" }}>
          Broker read failed{data.broker_error ? `: ${data.broker_error}` : ""}.
          Prices may be missing.
        </div>
      )}

      <div style={sectionTitle}>Positions</div>
      <div style={{ overflowX: "auto" }}>
        <table
          style={{
            ...mono,
            borderCollapse: "collapse",
            width: "100%",
            minWidth: 560,
          }}
        >
          <thead>
            <tr>
              <th style={th}>Symbol</th>
              <th style={th}>Value</th>
              <th style={th}>Weight</th>
              <th style={th}>Beta</th>
              <th style={th}>Shock est.</th>
              <th style={th}>Sector</th>
            </tr>
          </thead>
          <tbody>
            {positions.map((p) => (
              <tr key={p.symbol}>
                <td style={td}>
                  {p.symbol}{" "}
                  <span style={dim}>
                    {p.side} {p.own_qty}
                  </span>
                </td>
                <td style={td}>{fmtAmount(p.market_value)}</td>
                <td style={td}>
                  {p.weight_pct == null ? DASH : pctPlain(p.weight_pct, 1)}
                </td>
                <td style={td}>
                  <BetaCell p={p} />
                </td>
                <td style={td}>
                  {p.shock_loss == null ? (
                    <span style={dim}>{DASH} not estimated</span>
                  ) : (
                    <>
                      {fmtMoney(p.shock_loss)}
                      {p.shock_loss_range && (
                        <div style={dim}>
                          {fmtMoney(p.shock_loss_range[0])} to{" "}
                          {fmtMoney(p.shock_loss_range[1])}
                        </div>
                      )}
                    </>
                  )}
                </td>
                <td style={td}>
                  <SectorCell p={p} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {replay && (
        <>
          <div style={sectionTitle}>Historical replay</div>
          {replay.status === "not_covered" ? (
            <div style={{ fontSize: "var(--fs-xs)", ...dim }}>
              SPY fell {pctPlain(replay.spy_decline_pct, 2)}
              {replay.window ? ` from ${replay.window[0]} to ${replay.window[1]}` : ""}
              , but none of today&apos;s holdings has price history covering that
              window {DASH} not replayed.
            </div>
          ) : replay.status === "ok" ? (
            <div style={{ fontSize: "var(--fs-xs)" }}>
              <div>
                SPY fell {pctPlain(replay.spy_decline_pct, 2)}
                {replay.window
                  ? ` from ${replay.window[0]} to ${replay.window[1]}`
                  : ""}
                . The same move on today's holdings:{" "}
                <span style={mono}>{fmtMoney(replay.total_pnl)}</span>{" "}
                <span style={dim}>(positions with price history only)</span>
              </div>
              <ul style={{ margin: "2px 0 0", paddingLeft: "1.2em", ...mono }}>
                {(replay.positions ?? []).map((rp) => (
                  <li key={rp.symbol}>
                    {rp.symbol}{" "}
                    {rp.return_pct == null ? (
                      <span style={dim}>
                        {DASH} {rp.reason ?? "no price history for that window"}
                      </span>
                    ) : (
                      <>
                        {fmtPct(rp.return_pct, 2)} · {fmtMoney(rp.pnl)}
                      </>
                    )}
                  </li>
                ))}
              </ul>
            </div>
          ) : (
            <div style={{ fontSize: "var(--fs-xs)", ...dim }}>
              {replay.note ?? "No large SPY decline in the cached history."}
              {replay.worst_spy_decline_pct != null && (
                <>
                  {" "}
                  Worst decline in {replay.n_sessions ?? DASH} sessions:{" "}
                  {pctPlain(replay.worst_spy_decline_pct, 2)}
                  {replay.window
                    ? ` (${replay.window[0]} to ${replay.window[1]})`
                    : ""}
                  .
                </>
              )}
            </div>
          )}
        </>
      )}

      {corr.length > 0 && (
        <>
          <div style={sectionTitle}>Correlation between held names</div>
          <ul style={{ margin: 0, paddingLeft: "1.2em", ...mono }}>
            {corr.map((c) => (
              <li key={`${c.a}-${c.b}`}>
                {c.a} / {c.b}{" "}
                {c.rho == null ? (
                  <span style={dim}>
                    {DASH} {c.reason ?? `n ${c.n} days`}
                  </span>
                ) : (
                  <>
                    ρ {c.rho.toFixed(2)} <span style={dim}>· n {c.n} days</span>
                  </>
                )}
              </li>
            ))}
          </ul>
        </>
      )}

      {conc && (
        <>
          <div style={sectionTitle}>Concentration</div>
          <div style={{ fontSize: "var(--fs-xs)" }}>
            Gross exposure {fmtAmount(conc.gross_exposure)} (
            {conc.exposure_ratio == null
              ? `${DASH} × equity`
              : `${conc.exposure_ratio.toFixed(2)}× equity`}
            {conc.max_exposure_ratio != null
              ? `; cap ${conc.max_exposure_ratio.toFixed(2)}×`
              : ""}
            ) · per-position cap {pctPlain(conc.max_position_pct * 100, 1)} (
            {conc.source})
            {conc.over_position_cap.length > 0 && (
              <span style={{ color: "var(--amber)" }}>
                {" "}
                · above the cap: {conc.over_position_cap.join(", ")}
              </span>
            )}
          </div>
        </>
      )}

      {actions.length > 0 && (
        <>
          <div style={sectionTitle}>Observations</div>
          <ul style={{ margin: 0, paddingLeft: "1.2em", fontSize: "var(--fs-xs)" }}>
            {actions.map((a) => (
              <li key={a.text} style={{ marginBottom: 2 }}>
                {a.text} <Pill variant="neutral">{a.label}</Pill>
              </li>
            ))}
          </ul>
        </>
      )}

      {data.benchmark && (
        <div style={{ marginTop: "var(--sp-2)", fontSize: "var(--fs-xs)", ...dim }}>
          Beta measured against {data.benchmark.symbol} over{" "}
          {data.benchmark.n_sessions} sessions ({data.benchmark.source}).
        </div>
      )}
      <div style={{ marginTop: 4, fontSize: "var(--fs-xs)", ...dim }}>
        {data.disclaimer}
      </div>
    </div>
  );
}

export function PortfolioStressPanel() {
  const [shock, setShock] = useState<number>(-0.2);
  const { data, error, isLoading } = usePortfolioStress(shock);

  const selector = (
    <span style={{ display: "inline-flex", gap: 4 }}>
      {SHOCKS.map((s) => {
        const active = s === shock;
        return (
          <button
            key={s}
            type="button"
            aria-pressed={active}
            onClick={() => setShock(s)}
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
            {fmtPct(s * 100, 0)}
          </button>
        );
      })}
    </span>
  );

  let body: ReactNode;
  if (isLoading && !data) {
    body = (
      <div style={{ padding: "var(--sp-2) var(--sp-3)" }}>
        <span style={dim}>Loading…</span>
      </div>
    );
  } else if (error && !data) {
    body = (
      <div style={{ padding: "var(--sp-2) var(--sp-3)" }}>
        <span style={dim}>Waiting for backend…</span>
      </div>
    );
  } else if (!data) {
    body = null;
  } else if (data.status !== "ok") {
    body = (
      <>
        <EmptyHint
          summary={
            data.reason ??
            (data.status === "flat"
              ? "This system holds no open positions."
              : "Portfolio stress isn't available.")
          }
        />
        {data.disclaimer && (
          <div
            style={{
              padding: "0 var(--sp-3) var(--sp-2)",
              fontSize: "var(--fs-xs)",
              textAlign: "center",
              ...dim,
            }}
          >
            {data.disclaimer}
          </div>
        )}
      </>
    );
  } else {
    body = <Body data={data} />;
  }

  return (
    <Panel title="PORTFOLIO RISK · STRESS" meta={selector}>
      {body}
    </Panel>
  );
}
