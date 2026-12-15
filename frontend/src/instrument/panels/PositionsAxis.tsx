/**
 * PositionsAxis (P.94) — open positions as objects on a P&L axis.
 *
 * Above the zero line is profit, below is loss, and distance from the line
 * is magnitude — so the shape of the book is readable before any number
 * is. Each chip carries its strategy's identity colour on the left edge.
 *
 * The de-collision wraps into two columns with a row nudge rather than
 * marching right: chips must never leave the viewBox, because an SVG
 * clips silently and a dropped chip is a dropped position.
 */
import { useMemo } from "react";

import { useTrades } from "../../lib/hooks/useTrades";
import { clamp, InstrumentCard, plain, signed } from "../shared";
import type { Trade } from "../../types/api";

const W = 268;
const H = 300;
const AXIS_X = 40;
const SCALE = 0.115; // px per dollar → about ±$1,150 visible

function idIndex(sid: string | null | undefined): number {
  if (!sid) return 7;
  let h = 0;
  for (let i = 0; i < sid.length; i++) h = (h * 31 + sid.charCodeAt(i)) >>> 0;
  return h % 8;
}

function unrealized(t: Trade): number {
  if (typeof t.pnl === "number") return t.pnl;
  return 0;
}

export function PositionsAxis() {
  const { data } = useTrades({ status: "OPEN", limit: 50 }, { refetchIntervalMs: 4_000 });
  const open = useMemo(
    () => (data ?? []).filter((t) => t.status === "OPEN"),
    [data],
  );

  const twin = (
    <div className="ins-scroll">
      <table className="ins-tw">
        <thead>
          <tr>
            <th>SYM</th>
            <th>STRAT</th>
            <th className="r">QTY</th>
            <th className="r">ENTRY</th>
            <th className="r">P&amp;L</th>
          </tr>
        </thead>
        <tbody>
          {open.length === 0 ? (
            <tr>
              <td colSpan={5} style={{ color: "var(--text-tertiary)" }}>
                Flat — no open positions.
              </td>
            </tr>
          ) : (
            open.map((t) => (
              <tr key={t.id}>
                <td>
                  <b>{t.symbol}</b>
                </td>
                <td style={{ color: `var(--id${idIndex(t.strategy_id)})` }}>
                  {t.strategy_id ?? "—"}
                </td>
                <td className="r">{t.qty}</td>
                <td className="r">{plain(t.entry_price)}</td>
                <td
                  className="r"
                  style={{
                    color: unrealized(t) >= 0 ? "var(--pos)" : "var(--neg)",
                  }}
                >
                  {t.pnl == null ? "—" : signed(t.pnl)}
                </td>
              </tr>
            ))
          )}
        </tbody>
      </table>
    </div>
  );

  return (
    <InstrumentCard sectionId="positions" title="Open positions" twin={twin}>
      <Axis open={open} />
    </InstrumentCard>
  );
}

function Axis({ open }: { open: Trade[] }) {
  const cy = H / 2;
  const sorted = [...open].sort((a, b) => unrealized(b) - unrealized(a));

  const chips: JSX.Element[] = [];
  let lastY = -999;
  let xoff = 0;

  for (const t of sorted) {
    const pnl = unrealized(t);
    let y = clamp(cy - pnl * SCALE, 22, H - 22);
    if (Math.abs(y - lastY) < 27) xoff += 1;
    else xoff = 0;
    lastY = y;
    // Wrap into 2 columns; max right edge 40+24+78+88 = 230 < 268.
    y = clamp(y + Math.floor(xoff / 2) * 28, 22, H - 22);
    const x = AXIS_X + 24 + (xoff % 2) * 78;
    const col = pnl >= 0 ? "var(--pos)" : "var(--neg)";
    const idc = `var(--id${idIndex(t.strategy_id)})`;
    chips.push(
      <g key={t.id}>
        <title>{`${t.symbol} · ${t.strategy_id ?? "—"} · ${t.qty} sh @ ${plain(t.entry_price)} · ${t.pnl == null ? "no mark" : signed(t.pnl)}`}</title>
        <line x1={AXIS_X} y1={y} x2={x} y2={y} stroke={idc} strokeWidth={0.9} opacity={0.65} />
        <rect x={x} y={y - 12} width={88} height={24} rx={3} fill="var(--bg-panel-elevated)" stroke={col} strokeWidth={1.4} />
        <rect x={x} y={y - 12} width={4} height={24} fill={idc} />
        <text x={x + 10} y={y + 3.8} fontFamily="var(--font-mono)" fontSize={10.5} fontWeight={700} fill="var(--text-primary)">
          {t.symbol}
        </text>
        <text x={x + 82} y={y + 3.8} textAnchor="end" fontFamily="var(--font-mono)" fontSize={10} fill={col}>
          {t.pnl == null ? "—" : signed(t.pnl, 0)}
        </text>
      </g>,
    );
  }

  return (
    <svg viewBox={`0 0 ${W} ${H}`} style={{ maxWidth: W, margin: "0 auto" }} aria-hidden="true">
      <line x1={AXIS_X} y1={12} x2={AXIS_X} y2={H - 12} stroke="var(--text-secondary)" strokeWidth={1.2} />
      <line x1={AXIS_X - 8} y1={cy} x2={W - 8} y2={cy} stroke="var(--text-primary)" strokeWidth={1.6} />
      <text x={AXIS_X - 12} y={cy + 3.5} textAnchor="end" fontFamily="var(--font-mono)" fontSize={9} fill="var(--text-secondary)">
        0
      </text>
      {[-1, 1].flatMap((s) =>
        [250, 500, 750, 1000].map((d) => {
          const y = cy - s * d * SCALE;
          return (
            <g key={`${s}-${d}`}>
              <line x1={AXIS_X - 5} y1={y} x2={AXIS_X} y2={y} stroke="var(--text-secondary)" strokeWidth={0.8} />
              <text x={AXIS_X - 8} y={y + 3} textAnchor="end" fontFamily="var(--font-mono)" fontSize={8.5} fill="var(--text-tertiary)">
                {`${s > 0 ? "+" : "−"}${d >= 1000 ? "1k" : d}`}
              </text>
            </g>
          );
        }),
      )}
      <text x={AXIS_X + 6} y={16} fontFamily="var(--font-mono)" fontSize={9} letterSpacing="1.2" fill="var(--text-tertiary)">
        UNREALIZED $ / POSITION
      </text>
      {chips.length === 0 ? (
        <text x={W / 2 + 14} y={cy - 8} textAnchor="middle" fontFamily="var(--font-mono)" fontSize={11} fill="var(--text-tertiary)">
          flat — no open positions
        </text>
      ) : (
        chips
      )}
    </svg>
  );
}
