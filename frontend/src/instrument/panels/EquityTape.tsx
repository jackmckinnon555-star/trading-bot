/**
 * EquityTape (P.94) — the WHOLE account's equity as a moving-scale tape.
 * (P.99 — labelled so: every P&L headline now shows this system by default.)
 *
 * The Garmin/PFD convention, which the research brief pinned precisely:
 * the SCALE moves past a FIXED pointer, and the digital value lives
 * INSIDE the pointer rather than beside it. Tick density encodes how
 * precisely the quantity needs reading ($20 minor / $100 major here).
 *
 * The trend vector is the honest part. A PFD trend vector VANISHES when
 * it cannot be computed rather than drawing zero — absence is meaningful.
 * Same here: until there are enough samples to measure a slope, no vector
 * is drawn at all.
 *
 * Degradation follows the three-state ladder: normal, then yellow
 * numerals while the feed is stale but still readable, then a red X over
 * this instrument alone with the data removed and the dead upstream named.
 */
import { useEffect, useRef, useState } from "react";

import { useAccount } from "../../lib/hooks/useAccount";
import { useHealthSummary } from "../../lib/hooks/useHealthSummary";
import { clamp, InstrumentCard, plain, signed, useDamped } from "../shared";

const W = 190;
const H = 340;
const PX_PER_USD = 0.5;
/** How far back the trend vector measures, and the horizon it
 *  projects. Both are the same number so the vector reads as
 *  "the last minute, projected one minute". */
const TREND_WINDOW_S = 180;
const TREND_HORIZON_S = 60;
const TREND_MIN_BASE_S = 10;

export function EquityTape() {
  const { data: account } = useAccount();
  const { data: health } = useHealthSummary();

  const equity = account?.available ? account.equity : 0;
  const baseline = account?.baseline ?? 0;
  const shown = useDamped(equity);

  const stale = account?.stale === true;
  const feedLost = account?.available === false;
  const degraded = stale || health?.feed_degraded === true;

  // Trend vector — measured off the ACCOUNT DATA, at a real cadence.
  //
  // P.94 review fix: this used to sample `shown`, the DAMPED ANIMATION
  // value, once per animation frame. That measures how fast the needle is
  // catching up to its target, not how fast the account is moving — a
  // single equity step produced a steep "trend" that was pure easing
  // curve. It now samples the account value itself and only when that
  // value actually changes, so the vector is a measured rate or nothing.
  // The account polls on the order of seconds, so the honest horizon is a
  // minute, not six seconds.
  const hist = useRef<Array<[number, number]>>([]);
  const [slope, setSlope] = useState<number | null>(null);
  useEffect(() => {
    if (!Number.isFinite(equity) || equity === 0) return;
    const now = performance.now();
    const last = hist.current[hist.current.length - 1];
    if (!last || last[1] !== equity) hist.current.push([now, equity]);
    while (
      hist.current.length > 2 &&
      now - (hist.current[0]?.[0] ?? now) > TREND_WINDOW_S * 1000
    ) {
      hist.current.shift();
    }
    const a = hist.current[0];
    const b = hist.current[hist.current.length - 1];
    if (hist.current.length < 2 || !a || !b) {
      setSlope(null);
      return;
    }
    const dt = (b[0] - a[0]) / 1000;
    // Too short a base is not a trend — draw nothing rather than a rate.
    setSlope(dt < TREND_MIN_BASE_S ? null : (b[1] - a[1]) / dt);
  }, [equity]);

  const twin = (
    <table className="ins-tw">
      <tbody>
        <tr>
          <td style={{ color: "var(--text-tertiary)" }}>Whole account equity</td>
          <td className="r">
            {feedLost ? (
              <span style={{ color: "var(--neg)" }}>removed — feed lost</span>
            ) : (
              <b className="ins-suspect">{plain(equity, 0)}</b>
            )}
          </td>
        </tr>
        <tr>
          <td style={{ color: "var(--text-tertiary)" }}>Baseline</td>
          <td className="r">{plain(baseline, 0)}</td>
        </tr>
        <tr>
          <td style={{ color: "var(--text-tertiary)" }}>Whole account total P&amp;L</td>
          <td className="r">{signed(account?.total_pnl ?? 0, 0)}</td>
        </tr>
        <tr>
          <td style={{ color: "var(--text-tertiary)" }}>60-second trend</td>
          <td className="r">
            {slope === null ? (
              <span style={{ color: "var(--text-tertiary)" }}>
                not computable
              </span>
            ) : (
              `${signed(slope * TREND_HORIZON_S, 0)} projected`
            )}
          </td>
        </tr>
        <tr>
          <td style={{ color: "var(--text-tertiary)" }}>Scale</td>
          <td className="r">$20 minor · $100 major</td>
        </tr>
        <tr>
          <td style={{ color: "var(--text-tertiary)" }}>Feed</td>
          <td className="r">
            {feedLost ? (
              <span style={{ color: "var(--neg)" }}>LOST</span>
            ) : degraded ? (
              <span style={{ color: "var(--warn)" }}>DEGRADED</span>
            ) : (
              "LIVE"
            )}
          </td>
        </tr>
      </tbody>
    </table>
  );

  return (
    <InstrumentCard title="Equity tape · whole account" twin={twin}>
      <div style={{ position: "relative", maxWidth: W, margin: "0 auto" }}>
        <svg
          viewBox={`0 0 ${W} ${H}`}
          style={{ width: "100%", opacity: feedLost ? 0.06 : 1 }}
          aria-hidden="true"
        >
          <Ticks equity={shown} />
          <BaselineBug equity={shown} baseline={baseline} />
          {slope !== null && Math.abs(slope * TREND_HORIZON_S) > 6 ? (
            <line
              x1={96}
              y1={H / 2}
              x2={96}
              y2={clamp(H / 2 - slope * TREND_HORIZON_S * PX_PER_USD, 8, H - 8)}
              stroke="var(--machine)"
              strokeWidth={3}
              strokeLinecap="round"
            />
          ) : null}
          <Pointer equity={shown} degraded={degraded} />
          <text
            x={14}
            y={14}
            fontFamily="var(--font-mono)"
            fontSize={9}
            letterSpacing="1.5"
            fill="var(--text-tertiary)"
          >
            WHOLE ACCT EQUITY · $
          </text>
        </svg>

        {feedLost ? (
          <div
            style={{
              position: "absolute",
              inset: "26px 0 0 0",
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
            }}
            aria-hidden="true"
          >
            <svg viewBox="0 0 100 100" width={90} height={90}>
              <line x1={12} y1={12} x2={88} y2={88} stroke="var(--neg)" strokeWidth={9} strokeLinecap="round" />
              <line x1={88} y1={12} x2={12} y2={88} stroke="var(--neg)" strokeWidth={9} strokeLinecap="round" />
            </svg>
          </div>
        ) : null}
      </div>

      {feedLost ? (
        <div
          style={{
            fontFamily: "var(--font-mono)",
            fontSize: "var(--fs-xs)",
            color: "var(--neg)",
            fontWeight: 600,
            marginTop: "var(--sp-2)",
          }}
        >
          EQUITY FEED LOST — data removed. Upstream: broker account read.
        </div>
      ) : null}
    </InstrumentCard>
  );
}

function Ticks({ equity }: { equity: number }) {
  const cy = H / 2;
  const out: JSX.Element[] = [];
  const top = equity + cy / PX_PER_USD;
  const start = Math.floor(top / 20) * 20;
  for (let v = start; v > equity - cy / PX_PER_USD - 20; v -= 20) {
    const y = cy + (equity - v) * PX_PER_USD;
    if (y < -4 || y > H + 4) continue;
    const major = v % 100 === 0;
    out.push(
      <line
        key={`t${v}`}
        x1={0}
        y1={y}
        x2={major ? 20 : 11}
        y2={y}
        stroke={major ? "var(--text-primary)" : "var(--text-secondary)"}
        strokeWidth={major ? 1.4 : 0.8}
      />,
    );
    if (major && Math.abs(y - cy) > 14) {
      out.push(
        <text
          key={`l${v}`}
          x={26}
          y={y + 3.5}
          fontFamily="var(--font-mono)"
          fontSize={10.5}
          fill="var(--text-secondary)"
        >
          {v.toLocaleString("en-US")}
        </text>,
      );
    }
  }
  return <>{out}</>;
}

/** Off-scale targets clamp to the tape edge instead of disappearing. */
function BaselineBug({ equity, baseline }: { equity: number; baseline: number }) {
  if (!baseline) return null;
  const cy = H / 2;
  const raw = cy + (equity - baseline) * PX_PER_USD;
  const clamped = raw < 10 || raw > H - 10;
  const y = clamp(raw, 10, H - 10);
  return (
    <path
      d={`M 4 ${y - 5} L 12 ${y} L 4 ${y + 5} Z`}
      fill="var(--commit)"
      opacity={clamped ? 0.6 : 1}
    />
  );
}

function Pointer({ equity, degraded }: { equity: number; degraded: boolean }) {
  const cy = H / 2;
  return (
    <g>
      <path
        d={`M 14 ${cy} L 26 ${cy - 11} L 118 ${cy - 11} L 118 ${cy + 11} L 26 ${cy + 11} Z`}
        fill="var(--bg-panel-elevated)"
        stroke="var(--text-primary)"
        strokeWidth={1.6}
      />
      <text
        x={72}
        y={cy + 4}
        textAnchor="middle"
        fontFamily="var(--font-mono)"
        fontSize={13}
        fontWeight={700}
        fill={degraded ? "var(--warn)" : "var(--text-primary)"}
      >
        {Math.round(equity).toLocaleString("en-US")}
      </text>
    </g>
  );
}
