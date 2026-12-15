/**
 * TechnicalContextPanel (P.101 E) — what one symbol's price has done,
 * measured the way the strategies measure it: trend vs the 50/200-session
 * averages, RSI(2)/RSI(14), Wilder ATR, the 20-day range, distance from the
 * 52-week high, relative volume and the session VWAP.
 *
 * Descriptive only. Every figure shows the number of bars behind it, and a
 * figure without enough bars renders an em dash plus what it still needs —
 * never a zero, never a guess. The API disclaimer stays visible.
 */
import type { CSSProperties, ReactNode } from "react";

import { Panel } from "../primitives";
import { EmptyHint } from "../primitives/EmptyHint";
import { useTechnicalContext } from "../../lib/hooks/useP101";
import { fmtAmount, fmtPct } from "../../lib/format";
import type { TechnicalContext } from "../../types/p101";

const DASH = "—";

/** Unsigned percent for shares/positions ("2.1% of close") — delegates to
 *  the shared formatter so digits and missing-value handling stay in one
 *  place, then drops the leading "+". */
function pctPlain(v: number | null | undefined, digits = 1): string {
  return fmtPct(v, digits).replace(/^\+/, "");
}

const rowStyle: CSSProperties = {
  display: "grid",
  gridTemplateColumns: "minmax(110px, 34%) 1fr",
  gap: "var(--sp-2)",
  padding: "3px 0",
  borderBottom: "1px solid var(--border-subtle)",
};

const labelStyle: CSSProperties = {
  color: "var(--text-tertiary)",
  fontSize: "var(--fs-xs)",
};

const valueStyle: CSSProperties = {
  fontFamily: "var(--font-mono)",
  fontSize: "var(--fs-xs)",
  color: "var(--text-secondary)",
};

const missingStyle: CSSProperties = { color: "var(--text-tertiary)" };

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div style={rowStyle}>
      <span style={labelStyle}>{label}</span>
      <span style={valueStyle}>{children}</span>
    </div>
  );
}

function Missing({ children }: { children: ReactNode }) {
  return (
    <span style={missingStyle}>
      {DASH} {children}
    </span>
  );
}

function signColor(v: number | null | undefined): string | undefined {
  if (typeof v !== "number" || !Number.isFinite(v) || v === 0) return undefined;
  return v > 0 ? "var(--pos)" : "var(--neg)";
}

function Body({ data }: { data: TechnicalContext }) {
  const nDaily = data.n_daily ?? 0;
  const notEnough = `not enough daily bars (have ${nDaily})`;
  const sma50 = data.trend?.sma50;
  const sma200 = data.trend?.sma200;
  const rsi2 = data.momentum?.rsi2;
  const rsi14 = data.momentum?.rsi14;
  const atr = data.volatility?.atr14;
  const don = data.range?.donchian20;
  const hi = data.range?.high_52w;
  const rvol = data.volume?.relative_volume;
  const vwap = data.session_vwap;
  const levels = data.levels ?? [];

  const smaLine = (
    block: typeof sma50,
    period: number,
  ): ReactNode => {
    if (!block) return <Missing>not reported</Missing>;
    if (block.insufficient || block.value == null) {
      return (
        <Missing>
          needs {block.n} sessions, have {block.n_available}
        </Missing>
      );
    }
    return (
      <>
        <span style={{ color: signColor(block.close_vs_pct) }}>
          {fmtPct(block.close_vs_pct, 1)}
        </span>{" "}
        vs SMA {period} ({block.n} sessions) · SMA {fmtAmount(block.value)}
      </>
    );
  };

  const rsiLine = (block: typeof rsi2): ReactNode => {
    if (!block) return <Missing>not reported</Missing>;
    if (block.insufficient || block.value == null) {
      return <Missing>{notEnough}</Missing>;
    }
    return <>{block.value.toFixed(1)}</>;
  };

  const highLabel =
    hi && hi.full_year === false && typeof hi.n_sessions === "number"
      ? `${hi.n_sessions}-session high`
      : "52-week high";

  return (
    <div
      data-testid="technical-context-panel"
      style={{
        padding: "var(--sp-2) var(--sp-3)",
        fontSize: "var(--fs-sm)",
        lineHeight: 1.5,
        color: "var(--text-secondary)",
      }}
    >
      {data.price && (
        <div
          style={{
            display: "flex",
            gap: "var(--sp-3)",
            flexWrap: "wrap",
            fontFamily: "var(--font-mono)",
            fontSize: "var(--fs-xs)",
            marginBottom: "var(--sp-2)",
          }}
        >
          <span>
            Last close {fmtAmount(data.price.last_close)}
            {data.price.last_close_date ? ` (${data.price.last_close_date})` : ""}
          </span>
          {data.price.intraday_last != null && (
            <span>Latest intraday {fmtAmount(data.price.intraday_last)}</span>
          )}
        </div>
      )}

      <Row label="Close vs SMA 50">{smaLine(sma50, 50)}</Row>
      <Row label="Close vs SMA 200">{smaLine(sma200, 200)}</Row>
      <Row label="RSI(2)">{rsiLine(rsi2)}</Row>
      <Row label="RSI(14)">{rsiLine(rsi14)}</Row>
      <Row label="ATR(14)">
        {!atr || atr.insufficient || atr.value == null ? (
          <Missing>{notEnough}</Missing>
        ) : (
          <>
            {fmtAmount(atr.value)} (
            {atr.pct_of_close == null ? DASH : `${pctPlain(atr.pct_of_close, 1)} of close`}
            )
          </>
        )}
      </Row>
      <Row label="20-day range">
        {!don || don.insufficient ? (
          <Missing>{notEnough}</Missing>
        ) : don.position_pct == null ? (
          <Missing>
            range has no width ({fmtAmount(don.low)} to {fmtAmount(don.high)})
          </Missing>
        ) : (
          // P.101 review S8 — today's price can sit outside the prior 20-day
          // range; "112% of the range" read as nonsense.
          <>
            {don.position_pct > 100
              ? "above the 20-day high"
              : don.position_pct < 0
                ? "below the 20-day low"
                : `${pctPlain(don.position_pct, 1)} of the 20-day range`}{" "}
            ({fmtAmount(don.low)} to {fmtAmount(don.high)})
          </>
        )}
      </Row>
      <Row label={hi && hi.full_year === false ? "Distance from high" : "Below 52-week high"}>
        {!hi || hi.insufficient ? (
          <Missing>{notEnough}</Missing>
        ) : hi.pct_below == null ? (
          <Missing>
            {highLabel} {fmtAmount(hi.value)}
          </Missing>
        ) : (
          <>
            {hi.pct_below < 0
              ? `${pctPlain(-hi.pct_below, 1)} above the ${highLabel}`
              : hi.pct_below === 0
                ? `at the ${highLabel}`
                : `${pctPlain(hi.pct_below, 1)} below the ${highLabel}`}{" "}
            ({fmtAmount(hi.value)})
          </>
        )}
      </Row>
      <Row label="Relative volume">
        {!rvol ? (
          <Missing>not reported</Missing>
        ) : rvol.insufficient || rvol.value == null ? (
          <Missing>
            not available ({rvol.n_prior_sessions} prior sessions of intraday
            bars)
          </Missing>
        ) : (
          <>
            {rvol.value.toFixed(2)}× — {rvol.basis} ({rvol.n_prior_sessions}{" "}
            prior sessions)
          </>
        )}
      </Row>
      <Row label="Session VWAP">
        {!vwap ? (
          <Missing>not reported</Missing>
        ) : vwap.insufficient || vwap.value == null ? (
          <Missing>
            {vwap.n_bars === 0
              ? "no intraday bars today"
              : `not available (${vwap.n_bars} bars)`}
          </Missing>
        ) : (
          <>
            price{" "}
            <span style={{ color: signColor(vwap.price_vs_pct) }}>
              {fmtPct(vwap.price_vs_pct, 1)}
            </span>{" "}
            vs VWAP {fmtAmount(vwap.value)} ({vwap.n_bars} bars)
          </>
        )}
      </Row>
      <Row label="Regime">
        {data.regime?.label ? (
          data.regime.label
        ) : (
          <Missing>{data.regime?.note ?? "no current regime reading"}</Missing>
        )}
      </Row>

      <div style={{ marginTop: "var(--sp-2)" }}>
        <div style={{ ...labelStyle, marginBottom: 2 }}>Levels</div>
        {levels.length === 0 ? (
          <span style={{ ...valueStyle, ...missingStyle }}>
            {DASH} none with enough bars
          </span>
        ) : (
          <ul
            style={{
              listStyle: "none",
              margin: 0,
              padding: 0,
              fontFamily: "var(--font-mono)",
              fontSize: "var(--fs-xs)",
            }}
          >
            {levels.map((lvl) => (
              <li
                key={`${lvl.label}-${lvl.price}`}
                style={{ display: "flex", gap: "var(--sp-2)" }}
              >
                <span style={{ minWidth: 90 }}>{fmtAmount(lvl.price)}</span>
                <span>{lvl.label}</span>
                {lvl.n != null && (
                  <span style={{ color: "var(--text-tertiary)" }}>
                    n {lvl.n}
                  </span>
                )}
              </li>
            ))}
          </ul>
        )}
      </div>

      <div
        style={{
          marginTop: "var(--sp-2)",
          fontSize: "var(--fs-xs)",
          color: "var(--text-tertiary)",
        }}
      >
        Daily bars: {nDaily} sessions from {data.daily_source}
      </div>
      <div
        style={{
          marginTop: 4,
          fontSize: "var(--fs-xs)",
          color: "var(--text-tertiary)",
        }}
      >
        {data.disclaimer}
      </div>
    </div>
  );
}

export function TechnicalContextPanel({
  symbol,
  compact = false,
}: {
  symbol: string | null;
  compact?: boolean;
}) {
  const { data, error, isLoading } = useTechnicalContext(symbol);

  let body: ReactNode;
  if (!symbol) {
    body = <EmptyHint summary="Pick a symbol to see its technical context." />;
  } else if (isLoading && !data) {
    body = (
      <div style={{ padding: "var(--sp-2) var(--sp-3)" }}>
        <span style={{ color: "var(--text-tertiary)" }}>Loading…</span>
      </div>
    );
  } else if (error && !data) {
    body = (
      <div style={{ padding: "var(--sp-2) var(--sp-3)" }}>
        <span style={{ color: "var(--text-tertiary)" }}>
          Waiting for backend…
        </span>
      </div>
    );
  } else if (!data) {
    body = null;
  } else if (data.status !== "ok") {
    body = (
      <>
        <EmptyHint
          summary={data.reason ?? "No technical context for this symbol."}
        />
        {data.disclaimer && (
          <div
            style={{
              padding: "0 var(--sp-3) var(--sp-2)",
              fontSize: "var(--fs-xs)",
              color: "var(--text-tertiary)",
              textAlign: "center",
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

  if (compact) return <>{body}</>;

  const shown = data?.symbol ?? symbol;
  return (
    <Panel title={shown ? `TECHNICAL CONTEXT · ${shown}` : "TECHNICAL CONTEXT"}>
      {body}
    </Panel>
  );
}
