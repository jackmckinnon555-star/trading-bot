/**
 * P.58.D — "Why this trade made / lost money".
 *
 * Shown in TradeChartModal when the operator clicks a trade. Renders a
 * plain-English deterministic explanation built from the trade's own data
 * + the SPY move during the hold (`/api/analytics/why-pnl`), plus an
 * optional AI paragraph when an Anthropic key is connected. Open by
 * default so the insight is right there on click.
 */
import type { Trade } from "../../types/api";
import { useWhyPnl } from "../../lib/hooks/useAttribution";

function pctText(v: unknown): string | null {
  if (typeof v !== "number" || !Number.isFinite(v)) return null;
  const s = v >= 0 ? "+" : "−";
  return `${s}${Math.abs(v * 100).toFixed(2)}%`;
}

function holdText(seconds: unknown): string | null {
  if (typeof seconds !== "number" || seconds <= 0) return null;
  const m = seconds / 60;
  if (m < 60) return `${Math.round(m)}m`;
  const h = m / 60;
  return h < 24 ? `${h.toFixed(1)}h` : `${(h / 24).toFixed(1)}d`;
}

export function TradeOutcomeExplainer({ trade }: { trade: Trade }) {
  const { data, isLoading, error } = useWhyPnl(trade.id, true);
  const d = (data?.drivers ?? {}) as Record<string, unknown>;

  const chips: { label: string; value: string }[] = [];
  const move = pctText(d.price_move_pct);
  if (move) chips.push({ label: "Price move", value: move });
  const hold = holdText(d.hold_seconds);
  if (hold) chips.push({ label: "Held", value: hold });
  const spy = pctText(d.spy_move_pct);
  if (spy) chips.push({ label: "SPY (hold)", value: spy });
  if (typeof d.slippage_bps === "number")
    chips.push({ label: "Slippage", value: `${Math.round(d.slippage_bps)} bps` });

  return (
    <div
      style={{
        border: "1px solid var(--border-subtle)",
        borderRadius: "var(--r-sm)",
        padding: "10px 12px",
        display: "flex",
        flexDirection: "column",
        gap: 8,
      }}
    >
      <div
        style={{
          fontFamily: "var(--font-mono)",
          fontSize: "10px",
          letterSpacing: "0.10em",
          textTransform: "uppercase",
          fontWeight: 700,
          color: "var(--text-primary)",
        }}
      >
        Why this trade made / lost money
      </div>

      {isLoading ? (
        <div style={{ color: "var(--text-tertiary)", fontSize: "var(--fs-xs)" }}>
          Analyzing…
        </div>
      ) : error || data?.status === "not_found" ? (
        <div style={{ color: "var(--text-tertiary)", fontSize: "var(--fs-xs)" }}>
          No explanation available yet.
        </div>
      ) : (
        <>
          <p
            style={{
              margin: 0,
              fontFamily: "var(--font-sans)",
              fontSize: "var(--fs-sm)",
              lineHeight: 1.55,
              color: "var(--text-primary)",
            }}
          >
            {data?.narrative}
          </p>

          {data?.llm_narrative ? (
            <p
              data-llm-narrative
              style={{
                margin: 0,
                fontFamily: "var(--font-sans)",
                fontStyle: "italic",
                fontSize: "var(--fs-xs)",
                lineHeight: 1.55,
                color: "var(--text-secondary)",
                borderLeft: "2px solid var(--accent)",
                paddingLeft: 8,
              }}
            >
              <span
                style={{
                  fontStyle: "normal",
                  fontWeight: 700,
                  fontSize: "9px",
                  letterSpacing: "0.08em",
                  color: "var(--text-tertiary)",
                }}
              >
                AI ·{" "}
              </span>
              {data.llm_narrative}
            </p>
          ) : null}

          {chips.length ? (
            <div style={{ display: "flex", flexWrap: "wrap", gap: 12 }}>
              {chips.map((c) => (
                <span
                  key={c.label}
                  style={{
                    fontFamily: "var(--font-mono)",
                    fontSize: "var(--fs-xs)",
                    color: "var(--text-tertiary)",
                  }}
                >
                  {c.label}{" "}
                  <span style={{ color: "var(--text-secondary)", fontWeight: 700 }}>
                    {c.value}
                  </span>
                </span>
              ))}
            </div>
          ) : null}
        </>
      )}
    </div>
  );
}
