/**
 * RiskArc (P.94) — the daily-loss envelope as a real gauge.
 *
 * Geometry follows FAA AC 20-88A instrument-marking practice as adapted
 * in the design research: a 270-degree sweep, zone arcs carried on the
 * FRAME outside the scale (arc weight ~2x the radial ticks), a red band
 * that starts with headroom before the limit rather than at it, and a
 * flieger triangle at the threshold that demands action. The needle is
 * damped rather than snapped, so a moving loss reads as motion.
 *
 * Colour grammar: amber = caution (awareness), red = action required.
 * Nothing else on this instrument is allowed to be red.
 */
import { useQuery } from "@tanstack/react-query";

import { api } from "../../lib/api";
import { useHealthSummary } from "../../lib/hooks/useHealthSummary";
import { arcPath, clamp, InstrumentCard, polar, signed, useDamped } from "../shared";

/** The five-tier ladder the DailyLossBreaker actually enforces. */
const TIERS = [
  { name: "WARN", pct: 2 },
  { name: "PAUSE", pct: 3 },
  { name: "FLATTEN", pct: 5 },
  { name: "KILL_24H", pct: 7 },
  { name: "KILL_7D", pct: 10 },
] as const;

const G = { cx: 100, cy: 92, r: 68 };
const MAX_PCT = 10;

function angle(pctAbs: number): number {
  return -135 + (clamp(pctAbs, 0, MAX_PCT) / MAX_PCT) * 270;
}

interface BreakerState {
  status: string;
  tier?: string;
  loss_pct?: number;
}

export function RiskArc() {
  const { data: health } = useHealthSummary();
  const { data: breaker } = useQuery({
    queryKey: ["health", "breaker"] as const,
    queryFn: () => api.get<BreakerState>("/api/health/breaker"),
    staleTime: 30_000,
    refetchInterval: 60_000,
    refetchIntervalInBackground: true,
    retry: 0,
  });

  // loss_pct is a signed FRACTION of starting equity (-0.05 means -5%);
  // DailyLossBreaker's own TIER_THRESHOLDS compare against -0.02..-0.10.
  // This gauge's scale is in PERCENT, so convert exactly once, here.
  // Reading the fraction as a percent made the needle under-read by 100x:
  // a real -5% day (FLATTEN, positions being liquidated) pinned the needle
  // at zero, printed "-0.05%", and reported every tier including KILL as
  // "clear". The classic surface for the same endpoint gets this right
  // (BreakerBanner does `lossPct * 100`).
  const rawLoss = breaker?.loss_pct ?? health?.breaker_loss_pct ?? 0;
  const lossPct = Number.isFinite(rawLoss) ? Math.min(0, rawLoss * 100) : 0;
  const tier = breaker?.tier ?? health?.breaker_tier ?? "OK";
  const shown = useDamped(Math.abs(lossPct));

  const known = breaker?.status === "ok" || health?.breaker_loss_pct != null;

  const twin = (
    <table className="ins-tw">
      <thead>
        <tr>
          <th>TIER</th>
          <th className="r">AT</th>
          <th>STATE</th>
        </tr>
      </thead>
      <tbody>
        <tr>
          <td>
            <b>NOW</b>
          </td>
          <td className="r">
            {known ? `${lossPct <= -0.005 ? "−" : ""}${Math.abs(lossPct).toFixed(2)}%` : "unknown"}
          </td>
          <td style={{ color: tier === "OK" ? "var(--text-secondary)" : "var(--neg)" }}>
            {tier}
          </td>
        </tr>
        {TIERS.map((t) => {
          const reached = known && Math.abs(lossPct) >= t.pct;
          return (
            <tr key={t.name}>
              <td>{t.name}</td>
              <td className="r">−{t.pct.toFixed(2)}%</td>
              <td style={{ color: reached ? "var(--neg)" : "var(--text-tertiary)" }}>
                {reached ? "REACHED" : "clear"}
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );

  return (
    <InstrumentCard title="Daily loss envelope" twin={twin}>
      <svg viewBox="0 0 200 164" style={{ width: "100%" }} aria-hidden="true">
        {/* zone bands, carried on the frame outside the scale */}
        <path
          d={arcPath(G.cx, G.cy, G.r + 7, angle(0), angle(2))}
          stroke="var(--border-default)"
          strokeWidth={3}
          fill="none"
        />
        <path
          d={arcPath(G.cx, G.cy, G.r + 7, angle(2), angle(5))}
          stroke="var(--amber)"
          strokeWidth={5}
          fill="none"
        />
        {/* red starts at FLATTEN with headroom before KILL at the end */}
        <path
          d={arcPath(G.cx, G.cy, G.r + 7, angle(5), angle(10))}
          stroke="var(--neg)"
          strokeWidth={5}
          fill="none"
        />

        {/* the scale itself — arc weight ~2x the radials */}
        <path
          d={arcPath(G.cx, G.cy, G.r, -135, 135)}
          stroke="var(--text-primary)"
          strokeWidth={2.4}
          fill="none"
        />

        {Array.from({ length: 21 }, (_, i) => {
          const pct = i / 2;
          const major = i % 2 === 0;
          const a = angle(pct);
          const [x0, y0] = polar(G.cx, G.cy, G.r, a);
          const [x1, y1] = polar(G.cx, G.cy, G.r - (major ? 11 : 5.5), a);
          return (
            <line
              key={i}
              x1={x0}
              y1={y0}
              x2={x1}
              y2={y1}
              stroke={major ? "var(--text-primary)" : "var(--text-secondary)"}
              strokeWidth={major ? 1.4 : 0.9}
            />
          );
        })}

        {[0, 2, 3, 5, 7, 10].map((lv) => {
          const [lx, ly] = polar(G.cx, G.cy, G.r - 21, angle(lv));
          return (
            <text
              key={lv}
              x={lx}
              y={ly + 3}
              textAnchor="middle"
              fontFamily="var(--font-mono)"
              fontSize={9}
              fill={
                lv >= 5
                  ? "var(--neg)"
                  : lv >= 2
                    ? "var(--amber)"
                    : "var(--text-secondary)"
              }
            >
              {lv === 0 ? "0" : `−${lv}`}
            </text>
          );
        })}

        {/* flieger triangle at the action threshold (FLATTEN) */}
        <FliegerMark />

        {/* needle — damped, never snapped */}
        <g transform={`rotate(${angle(shown)} ${G.cx} ${G.cy})`}>
          <line
            x1={G.cx}
            y1={G.cy + 10}
            x2={G.cx}
            y2={G.cy - (G.r - 14)}
            stroke="var(--text-primary)"
            strokeWidth={2.6}
            strokeLinecap="round"
          />
          <circle cx={G.cx} cy={G.cy} r={4.5} fill="var(--text-primary)" />
        </g>
      </svg>

      <div
        style={{
          textAlign: "center",
          fontFamily: "var(--font-mono)",
          fontSize: "var(--fs-base)",
          fontVariantNumeric: "tabular-nums",
        }}
      >
        <span className="ins-suspect">
          {known
            ? `${lossPct <= -0.005 ? "−" : ""}${Math.abs(lossPct).toFixed(2)}%`
            : "—"}
        </span>
        <span
          style={{
            display: "block",
            fontSize: 10,
            letterSpacing: "0.14em",
            color: tier === "OK" ? "var(--text-tertiary)" : "var(--neg)",
            marginTop: 1,
          }}
        >
          TIER {tier}
          {known ? "" : " · no equity baseline yet"}
        </span>
      </div>
    </InstrumentCard>
  );
}

function FliegerMark() {
  const a = angle(5);
  const [x0, y0] = polar(G.cx, G.cy, G.r + 14, a);
  const [x1, y1] = polar(G.cx, G.cy, G.r + 22, a - 4);
  const [x2, y2] = polar(G.cx, G.cy, G.r + 22, a + 4);
  return <path d={`M${x0} ${y0} L${x1} ${y1} L${x2} ${y2} Z`} fill="var(--neg)" />;
}

export { signed };
