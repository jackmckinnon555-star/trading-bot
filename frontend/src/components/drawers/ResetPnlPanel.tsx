/**
 * ResetPnlPanel (P.65) — "Reset total P/L" operator action.
 *
 * Rebases the account-P&L baseline to the CURRENT broker equity so the
 * whole-account total reads $0 and counts up/down from here ("start from
 * here"). The equity-curve chart history is preserved (it re-anchors to the
 * new zero but keeps its shape). Gated behind a confirm dialog + audited
 * server-side (ACCOUNT_PNL_BASELINE_RESET).
 *
 * P.99 — the copy follows the P/L scope. With the headlines on this system,
 * the reset restarts this system's total (a still-open position keeps its
 * open P/L in it), so neither the paragraph nor the success line promises a
 * $0 that the header won't show.
 */
import { useState } from "react";
import { ConfirmModal } from "../chrome/ConfirmModal";
import { useAccount, useResetBaseline } from "../../lib/hooks/useAccount";
import { usePnlScope } from "../../lib/hooks/usePnlScope";
import { fmtMoney } from "../../lib/format";

// P.98 H — the this-system total counts from the same baseline anchor, so a
// reset restarts it too; an open position keeps its open P/L in that figure.
const SYSTEM_SCOPE_NOTE =
  "The headlines show this system's P/L: its total counts from the reset " +
  "too, but a position that is still open keeps its open P/L in that figure, " +
  "so it may not read exactly $0.";

export function ResetPnlPanel() {
  const { data: account } = useAccount();
  const reset = useResetBaseline();
  const [scope] = usePnlScope();
  const [confirmOpen, setConfirmOpen] = useState(false);

  // P.74 — `available` is now also true during the stale last-known-equity
  // fallback (a transient broker outage). A reset must rebase to the LIVE
  // equity (the endpoint re-reads it and 502s if the broker is still down), so
  // gate the control on a genuinely-live read — never present a 30-min-old
  // "last known" figure as "the current equity" in the confirm dialog.
  const stale = account?.stale === true;
  const live = account?.available === true && !stale;
  const total = account?.total_pnl ?? 0;
  const equity = account?.equity ?? 0;
  const isSystem = scope === "system";

  return (
    <div
      // P.96 — a `tra:settings-focus` anchor so the command palette can
      // land the operator here (the panel existed since P.65 but nothing
      // pointed at it — the operator asked for the feature not knowing it
      // was already shipped). P.99 — focusable, so the jump lands on it.
      id="fld-reset-pnl"
      tabIndex={-1}
      style={{
        marginTop: "var(--sp-3)",
        padding: "var(--sp-3)",
        border: "1px solid var(--border-subtle)",
        borderRadius: "var(--r-sm)",
        background: "var(--bg-app)",
      }}
    >
      <div
        style={{
          color: "var(--text-tertiary)",
          fontSize: "var(--fs-xs)",
          letterSpacing: "0.06em",
          textTransform: "uppercase",
          marginBottom: "var(--sp-2)",
        }}
      >
        Reset total P/L
      </div>
      <p
        style={{
          color: "var(--text-tertiary)",
          fontSize: "var(--fs-xs)",
          margin: "0 0 var(--sp-2) 0",
          lineHeight: 1.5,
        }}
      >
        {isSystem ? (
          <>
            Rebase the P/L baseline to your current account equity. The
            whole-account total starts again at $0, and this system&apos;s
            total counts only what happens from here. The equity-curve chart
            keeps its history. This does not place, close, or modify any
            trades. {SYSTEM_SCOPE_NOTE}
          </>
        ) : (
          <>
            Rebase the headline total P/L to your current account equity so it
            starts at $0 and counts from here. The equity-curve chart keeps its
            history. This does not place, close, or modify any trades.
          </>
        )}
      </p>
      <button
        type="button"
        onClick={() => setConfirmOpen(true)}
        disabled={!live || reset.isPending}
        title={
          stale
            ? "Broker reconnecting — reset available once the live account is reachable"
            : !live
              ? "No broker connected"
              : "Reset total P/L to $0 from now"
        }
      >
        {reset.isPending ? "Resetting…" : "Reset total P/L"}
      </button>
      {reset.isSuccess ? (
        <span
          role="status"
          style={{
            marginLeft: "var(--sp-2)",
            color: "var(--pos)",
            fontSize: "var(--fs-xs)",
          }}
        >
          {isSystem
            ? "✓ Reset — this system's total now counts from here."
            : "✓ Reset — counting from $0 now."}
        </span>
      ) : null}
      {reset.isError ? (
        <span
          role="alert"
          style={{
            marginLeft: "var(--sp-2)",
            color: "var(--neg)",
            fontSize: "var(--fs-xs)",
          }}
        >
          Reset failed — try again.
        </span>
      ) : null}

      <ConfirmModal
        open={confirmOpen}
        title="Reset total P/L?"
        body={
          <span>
            This rebases your total P/L baseline to the current equity{" "}
            <strong>{fmtMoney(equity)}</strong>, so{" "}
            {isSystem ? "the whole-account total" : "the headline"}{" "}
            (now <strong>{fmtMoney(total)}</strong>) will read{" "}
            <strong>$0</strong> and count from here. The equity-curve chart
            keeps its history. No trades are affected.
            {isSystem ? <> {SYSTEM_SCOPE_NOTE}</> : null}
          </span>
        }
        confirmLabel="Reset to $0"
        onConfirm={() => {
          setConfirmOpen(false);
          reset.mutate();
        }}
        onCancel={() => setConfirmOpen(false)}
      />
    </div>
  );
}
