/**
 * PdtSlots (P.94) — pattern-day-trader headroom as three physical slots.
 *
 * Honesty note that matters here: the backend returns `headroom: null`
 * when it cannot establish the day-trade count (no broker figure and no
 * own-book floor). Rendering that as "3 free" would be inventing
 * headroom the operator may not have, so an unknown count renders as
 * UNKNOWN and the slots go indeterminate.
 *
 * `useLiveReadiness` is drawer-gated at 15s foreground-only in its normal
 * home; this shell shows it permanently, so it is enabled and polls in
 * the background.
 */
import { useLiveReadiness } from "../../lib/hooks/useLiveReadiness";
import { InstrumentCard } from "../shared";

export function PdtSlots() {
  const { data, isError } = useLiveReadiness({ enabled: true });
  const pdt = data?.pdt;

  const applies = pdt?.applies ?? false;
  const count = pdt?.count ?? null;
  const headroom = pdt?.headroom ?? null;
  const known = count !== null && headroom !== null;
  // P.94 review fix - the slots used to fill from `count`. But the backend
  // forces `headroom` to 0 when the broker's own PDT flag is set on a
  // sub-$25k account (the closing leg gets refused outright), so a flagged
  // account with count=1 drew two free-looking slots it cannot use.
  // Filling from headroom makes the picture match what is enforced.
  const used = known ? Math.max(0, Math.min(3, 3 - headroom!)) : 0;
  const flagged = known && pdt?.pattern_day_trader === true && headroom === 0;

  const twin = (
    <table className="ins-tw">
      <tbody>
        <tr>
          <td style={{ color: "var(--text-tertiary)" }}>Rule applies</td>
          <td className="r">{applies ? "yes" : "no"}</td>
        </tr>
        <tr>
          <td style={{ color: "var(--text-tertiary)" }}>Day trades used</td>
          <td className="r">{known ? `${count} of 3` : "unknown"}</td>
        </tr>
        <tr>
          <td style={{ color: "var(--text-tertiary)" }}>Headroom</td>
          <td className="r">
            {known ? (
              flagged ? (
                <span style={{ color: "var(--neg)" }}>
                  0 — broker PDT flag set
                </span>
              ) : (
                headroom
              )
            ) : (
              "unknown"
            )}
          </td>
        </tr>
        <tr>
          <td style={{ color: "var(--text-tertiary)" }}>Count source</td>
          <td className="r">{pdt?.count_source ?? "unknown"}</td>
        </tr>
        <tr>
          <td style={{ color: "var(--text-tertiary)" }}>Account type</td>
          <td className="r">{pdt?.account_type ?? "unknown"}</td>
        </tr>
        <tr>
          <td style={{ color: "var(--text-tertiary)" }}>Window</td>
          <td className="r">{pdt?.window ?? "5 rolling business days"}</td>
        </tr>
      </tbody>
    </table>
  );

  return (
    <InstrumentCard title="PDT day trades" twin={twin}>
      <div
        style={{ display: "flex", gap: "var(--sp-2)", alignItems: "center" }}
        role="img"
        aria-label={
          known
            ? `${used} of 3 day-trade slots unavailable`
            : "Day-trade count unknown"
        }
      >
        {[0, 1, 2].map((i) => (
          <div
            key={i}
            style={{
              width: 44,
              height: 20,
              borderRadius: 3,
              border: `1.5px ${known ? "solid" : "dashed"} var(--text-secondary)`,
              background: known && i < used ? "var(--text-primary)" : "transparent",
            }}
          />
        ))}
      </div>
      <div
        style={{
          fontFamily: "var(--font-mono)",
          fontSize: "var(--fs-xs)",
          color: "var(--text-tertiary)",
          marginTop: "var(--sp-2)",
        }}
      >
        {isError
          ? "Readiness unavailable."
          : !applies
            ? "Rule not in force (over $25k, cash account, or disabled)."
            : known
              ? `${count} of 3 used · ${headroom} left · 5 rolling business days`
              : "Count UNKNOWN — headroom not asserted."}
      </div>
    </InstrumentCard>
  );
}
