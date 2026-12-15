/**
 * PnlHeaderScopePanel (P.98 H, P.99) — what every P&L headline describes.
 *
 * "This system" (the default) shows only trades this app placed, with one bar
 * per trading day. "Whole account (previous view)" shows the broker account,
 * including anything else on it. P.99 — the switch drives every P&L headline
 * (the top-right corner, the hero card, the quick rundown, the tab title and
 * the instrument view), not only the header. The choice is stored in this
 * browser (usePnlScope) and applies immediately.
 */
import { usePnlScope, type PnlScope } from "../../lib/hooks/usePnlScope";

const OPTIONS: { value: PnlScope; id: string; label: string; help: string }[] = [
  {
    value: "system",
    id: "pnl-scope-system",
    label: "This system (default)",
    help:
      "Only trades this app placed: its total since your P/L baseline (your " +
      "last reset, or when this app first recorded it), today's result, and " +
      "one bar per trading day. Dates follow this PC's clock.",
  },
  {
    value: "account",
    id: "pnl-scope-account",
    label: "Whole account (previous view)",
    help:
      "The broker account's total and today, including anything else on the " +
      "account (such as other installs on a shared key).",
  },
];

export function PnlHeaderScopePanel(): JSX.Element {
  const [scope, setScope] = usePnlScope();

  return (
    <section
      id="fld-pnl-header-scope"
      tabIndex={-1}
      style={{
        border: "1px solid var(--border-subtle)",
        borderRadius: "var(--r-md)",
        padding: 12,
        marginTop: 12,
      }}
    >
      <div
        style={{
          display: "flex",
          alignItems: "center",
          gap: 8,
          marginBottom: 6,
        }}
      >
        <span className="panel-header">📈 Header P/L</span>
      </div>
      <p
        style={{
          fontSize: "var(--fs-xs)",
          color: "var(--text-tertiary)",
          margin: "0 0 8px",
        }}
      >
        Choose what every P/L headline describes: the top-right corner, the
        dashboard&apos;s hero card, the quick rundown, the browser tab title
        and the instrument view all follow this switch. Charts of the
        account&apos;s equity stay labelled “whole account”.
      </p>
      <fieldset style={{ border: 0, margin: 0, padding: 0 }}>
        <legend
          style={{
            position: "absolute",
            width: 1,
            height: 1,
            overflow: "hidden",
            clip: "rect(0 0 0 0)",
          }}
        >
          P/L headlines show
        </legend>
        {OPTIONS.map((o) => (
          <div
            key={o.value}
            style={{
              display: "flex",
              alignItems: "flex-start",
              gap: 8,
              marginTop: 6,
            }}
          >
            <input
              type="radio"
              id={o.id}
              name="pnl-header-scope"
              value={o.value}
              checked={scope === o.value}
              onChange={() => setScope(o.value)}
            />
            <label htmlFor={o.id} style={{ fontSize: "var(--fs-sm)" }}>
              {o.label}
              <span
                style={{
                  display: "block",
                  fontSize: "var(--fs-xs)",
                  color: "var(--text-tertiary)",
                }}
              >
                {o.help}
              </span>
            </label>
          </div>
        ))}
      </fieldset>
    </section>
  );
}
