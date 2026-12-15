/**
 * BreakerBoard (P.94) — the strategy roster as an electrical panel.
 *
 * Two orthogonal axes, kept visibly separate because conflating them is
 * exactly how an honesty claim gets smuggled in:
 *
 *   STATE      armed / engaged / blocked — is this strategy switched on?
 *              (AFCS grammar: white = armed, green = engaged.)
 *   CONVICTION PROVEN / UNLOCKED / LOCKED — what the paper-consistency
 *              gate says about its record. PROVEN means it cleared that
 *              consistency check. It is NOT a claim of edge.
 *
 * The sparkline colour follows the sector grammar, honestly applied:
 *   green  beat its own baseline
 *   purple best on its own record
 *   yellow below its own baseline
 *   WHITE  sample too small to grade at all
 *
 * That last slot is the point. `n` is printed beside every Sharpe, and a
 * thin record renders as "n=7 — too small to grade" rather than as a
 * flattering number.
 */
import { useStrategies } from "../../lib/hooks/useStrategies";
import type { CSSProperties } from "react";

import { InstrumentCard } from "../shared";
import type { StrategySummary } from "../../types/strategies";

type Lamp = "engaged" | "armed" | "blocked";

function lampOf(s: StrategySummary): Lamp {
  if (s.registered === false) return "blocked";
  return s.enabled ? "engaged" : "armed";
}

function convictionLabel(s: StrategySummary): string {
  if (s.registered === false) return "BLOCKED";
  return s.conviction?.status ?? "—";
}

/** The performance colour, honest about small samples. */
function perfColour(s: StrategySummary): string {
  const c = s.conviction;
  if (!c || c.sample_n == null || c.sample_n < 10) return "var(--noref)";
  const sharpe = c.realized_sharpe;
  if (sharpe == null) return "var(--noref)";
  if (sharpe < 0) return "var(--warn)";
  if (c.status === "PROVEN") return "var(--purple)";
  return "var(--pos)";
}

function sharpeText(s: StrategySummary): string {
  const c = s.conviction;
  if (!c) return "no conviction record";
  const n = c.sample_n ?? 0;
  if (c.realized_sharpe == null || n < 10) {
    return `n=${n} — too small to grade`;
  }
  const v = c.realized_sharpe;
  return `Sharpe ${v >= 0 ? "" : "−"}${Math.abs(v).toFixed(2)} (n=${n})`;
}

export function BreakerBoard() {
  const { data } = useStrategies();
  const rows: StrategySummary[] = data?.strategies ?? [];

  const twin = (
    <div className="ins-scroll">
      <table className="ins-tw">
        <thead>
          <tr>
            <th>STRATEGY</th>
            <th>STATE</th>
            <th>CONVICTION</th>
            <th className="r">SHARPE (n)</th>
            <th>NOTE</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((s) => (
            <tr key={s.id}>
              <td>{s.id}</td>
              <td>{lampOf(s).toUpperCase()}</td>
              <td>{convictionLabel(s)}</td>
              <td className="r">{sharpeText(s)}</td>
              <td style={{ color: "var(--text-tertiary)" }}>
                {s.blocked_reason ??
                  s.conviction?.readiness?.summary ??
                  (s.conviction?.holds_capital ? "holds capital" : "")}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );

  return (
    <InstrumentCard
      sectionId="strategies"
      title="Strategies — breaker board"
      twin={twin}
    >
      {rows.length === 0 ? (
        <div className="ins-empty">No strategies registered.</div>
      ) : (
        <div className="ins-brk">
          {rows.map((s) => {
            const lamp = lampOf(s);
            return (
              <div
                key={s.id}
                className="ins-tile"
                title={`${s.id} — ${lamp.toUpperCase()} · ${convictionLabel(s)}`}
              >
                <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                  <span className={`ins-lamp`} style={lampStyle(lamp)} />
                  <span className="ins-tile-id">{shortId(s.id)}</span>
                  {s.sleeve_pct != null ? (
                    <span
                      style={{
                        marginLeft: "auto",
                        fontFamily: "var(--font-mono)",
                        fontSize: 10,
                        color: "var(--text-tertiary)",
                      }}
                    >
                      {(s.sleeve_pct * 100).toFixed(0)}%
                    </span>
                  ) : null}
                </div>
                <div
                  className="ins-tile-state"
                  style={{
                    color:
                      lamp === "engaged"
                        ? "var(--pos)"
                        : lamp === "blocked"
                          ? "var(--text-tertiary)"
                          : "var(--text-secondary)",
                  }}
                >
                  {lamp.toUpperCase()} · {convictionLabel(s)}
                </div>
                <div
                  className="ins-tile-stats"
                  style={
                    (s.conviction?.sample_n ?? 0) < 10
                      ? { color: "var(--noref)" }
                      : undefined
                  }
                >
                  {s.registered === false
                    ? (s.blocked_reason ?? "blocked")
                    : sharpeText(s)}
                </div>
                <Bar colour={perfColour(s)} on={lamp !== "blocked"} />
              </div>
            );
          })}
        </div>
      )}
    </InstrumentCard>
  );
}

function lampStyle(l: Lamp): CSSProperties {
  if (l === "engaged") {
    return { background: "var(--pos)", borderColor: "var(--pos)" };
  }
  if (l === "blocked") {
    return { background: "transparent", borderColor: "var(--text-tertiary)", borderStyle: "dashed" };
  }
  return { background: "transparent", borderColor: "var(--text-primary)" };
}

/** A conviction bar, not a fabricated performance curve. */
function Bar({ colour, on }: { colour: string; on: boolean }) {
  return (
    <div
      aria-hidden="true"
      style={{
        height: 4,
        marginTop: 6,
        borderRadius: 2,
        background: on ? colour : "var(--border-default)",
        opacity: on ? 1 : 0.5,
      }}
    />
  );
}

function shortId(id: string): string {
  const parts = id.split("_");
  if (parts.length <= 2) return id;
  return parts.map((p) => p.slice(0, 4)).join("_");
}
