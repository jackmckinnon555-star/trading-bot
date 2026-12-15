/**
 * CoreInstrument (P.94, P.99) — the one thing you fly by.
 *
 * Per 14 CFR 25.1321 the primary instrument sits dead centre and
 * everything else is subordinate to it; per the F1 dash convention one
 * numeral dominates at 5-10x every other glyph. So: today's P&L as the
 * hero, always carrying its sign, with the equity trace drawn INSIDE the
 * instrument rather than in a separate chart panel.
 *
 * P.99 — the hero follows the same scope switch as the classic header:
 * this system's result today by default (`useSystemPnl`), the whole
 * account's when Settings → Header P/L says so (`useHeadlinePnl`, the one
 * place that decides whole-account precedence). An unknown figure reads "—",
 * checked before `signed()` and `useDamped()`, which both turn a missing
 * value into zero. The trace is the whole account's equity and says so.
 */
import { useMemo } from "react";

import { useEquityCurve } from "../../lib/hooks/useEquityCurve";
import { useHeadlinePnl } from "../../lib/hooks/useHeadlinePnl";
import { usePnlScope } from "../../lib/hooks/usePnlScope";
import { useSystemPnl } from "../../lib/hooks/useSystemPnl";
import { InstrumentCard, signed, useDamped } from "../shared";

const DASH = "—";

function orDash(v: number | null, digits = 2): string {
  return v === null ? DASH : signed(v, digits);
}

export function CoreInstrument() {
  const [scope] = usePnlScope();
  const s = useSystemPnl();
  const p = useHeadlinePnl();
  const { data: curve } = useEquityCurve("1m", "account");
  const isSystem = scope === "system";

  const accountToday = p.accountLive ? p.today : null;
  const heroValue = isSystem ? s.today : accountToday;
  const subValue = isSystem ? s.total : p.total;
  const shownToday = useDamped(heroValue ?? 0);
  const shownSub = useDamped(subValue ?? 0);
  const stale = isSystem ? s.stale : p.stale;
  const systemSince = s.sinceLabel ? `since ${s.sinceLabel}` : "all time";

  const pts = useMemo(
    () => (curve ?? []).map((d) => d.bot).filter((v) => Number.isFinite(v)),
    [curve],
  );

  const cls =
    heroValue === null
      ? "flat"
      : shownToday > 25
        ? "pos"
        : shownToday < -25
          ? "neg"
          : "flat";

  const twin = (
    <table className="ins-tw">
      <tbody>
        <Row k="This system today" v={orDash(s.today)} />
        <Row k={`This system total (${systemSince})`} v={orDash(s.total)} />
        <Row k="Whole account today" v={orDash(accountToday)} />
        <Row k="Whole account total P&L" v={signed(p.total)} />
        {p.hasBaseline ? (
          <>
            <Row
              k="Validation book today (VIRTUAL)"
              v={signed(p.baselineToday)}
            />
            <Row
              k={`Validation book total (VIRTUAL${p.baselineSinceLabel ? `, since ${p.baselineSinceLabel}` : ""})`}
              v={signed(p.baselineTotal)}
            />
            {/* P.96 D — the "Combined today" row is gone here too: real money
                + VIRTUAL validation money in one figure is the category error
                the header removed, and the two headline surfaces must agree.
                (`combinedToday` stays on the hook/API for back-compat.) */}
          </>
        ) : null}
        <Row
          k="Equity source"
          v={
            p.accountLive
              ? p.stale
                ? `last known${p.asOfLabel ? ` · ${p.asOfLabel}` : ""}`
                : "live"
              : "no broker — KPI fallback"
          }
        />
        <Row k="Trace points (30d, whole account)" v={String(pts.length)} />
      </tbody>
    </table>
  );

  return (
    <InstrumentCard
      sectionId="hero"
      title={
        isSystem ? (
          <>P&amp;L core · this system today</>
        ) : (
          <>P&amp;L core · whole account today</>
        )
      }
      twin={twin}
    >
      <div className="ins-core">
        <span className="ins-label">
          {isSystem ? "This system today" : "Whole account today"}
        </span>
        <div className={`ins-hero ${cls}`}>
          {heroValue === null ? DASH : signed(shownToday)}
        </div>
        <div className="ins-sub">
          {isSystem
            ? s.sinceLabel
              ? `This system since ${s.sinceLabel}`
              : "This system, all time"
            : "Whole account total"}{" "}
          <b className="ins-suspect">
            {subValue === null ? DASH : signed(shownSub)}
          </b>
          {stale ? (
            <span style={{ color: "var(--warn)", fontWeight: 600 }}>
              {isSystem
                ? " · RECONNECTING"
                : ` · LAST KNOWN${p.asOfLabel ? ` ${p.asOfLabel}` : ""}`}
            </span>
          ) : null}
          {p.hasBaseline ? (
            <>
              {" · "}
              <span title="Virtual validation book — not real money.">
                validation {signed(p.baselineToday, 0)} (VIRTUAL)
              </span>
            </>
          ) : null}
        </div>

        <Trace values={pts} />

        <div className="ins-foot">
          <span>30-DAY TRACE · WHOLE ACCOUNT</span>
          <span>
            WHOLE ACCT TODAY <b>{orDash(accountToday, 0)}</b>
          </span>
          {isSystem ? (
            <span>
              CLOSED TODAY <b>{s.todayClosedCount}</b>
            </span>
          ) : (
            <span>
              TRADES <b>{p.trades}</b>
            </span>
          )}
        </div>
      </div>
    </InstrumentCard>
  );
}

/** The trace lives inside the instrument, not beside it. */
function Trace({ values }: { values: number[] }) {
  if (values.length < 2) {
    return (
      <div className="ins-empty" style={{ textAlign: "center" }}>
        Equity trace appears once there are two or more snapshots.
      </div>
    );
  }
  const W = 560;
  const H = 110;
  const pad = 8;
  const min = Math.min(...values);
  const max = Math.max(...values);
  const span = max - min || 1;
  const x = (i: number) => pad + (i / (values.length - 1)) * (W - 2 * pad);
  const y = (v: number) => H - pad - ((v - min) / span) * (H - 2 * pad);
  const d = values
    .map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)} ${y(v).toFixed(1)}`)
    .join(" ");
  const last = values[values.length - 1] ?? 0;
  const first = values[0] ?? 0;
  const up = last >= first;
  return (
    <svg
      viewBox={`0 0 ${W} ${H}`}
      style={{ width: "100%", marginTop: "var(--sp-2)" }}
      aria-hidden="true"
    >
      <line
        x1={pad}
        y1={y(first)}
        x2={W - pad}
        y2={y(first)}
        stroke="var(--border-default)"
        strokeWidth={1}
        strokeDasharray="3 4"
      />
      <path
        d={d}
        fill="none"
        stroke="var(--text-primary)"
        strokeWidth={1.8}
        strokeLinejoin="round"
      />
      <circle
        cx={x(values.length - 1)}
        cy={y(last)}
        r={3.4}
        fill={up ? "var(--pos)" : "var(--neg)"}
      />
    </svg>
  );
}

function Row({ k, v }: { k: string; v: string }) {
  return (
    <tr>
      <td style={{ color: "var(--text-tertiary)" }}>{k}</td>
      <td className="r">{v}</td>
    </tr>
  );
}
