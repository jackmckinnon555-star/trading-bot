/**
 * RefetchHint (P.41.G G5) — small "Waiting for backend…" + retry control
 * for stateful empty/error states.
 *
 * Reuses each panel's existing React Query `refetch()` to force a
 * round-trip; idempotent. The query layer handles dedupe so spamming
 * the button is safe.
 */

interface Props {
  /** Status text rendered above the button. Defaults to a neutral hint. */
  message?: string;
  /** Forwarded from `useQuery().refetch`. */
  onRetry: () => void;
  /** Disabled while a fetch is already in flight. */
  pending?: boolean;
}

export function RefetchHint({
  message = "Waiting for backend…",
  onRetry,
  pending = false,
}: Props) {
  return (
    <div
      role="status"
      style={{
        padding: "var(--sp-4)",
        color: "var(--text-tertiary)",
        fontSize: "var(--fs-xs)",
        textAlign: "center",
        display: "flex",
        flexDirection: "column",
        gap: "var(--sp-2)",
        alignItems: "center",
      }}
    >
      <span>{message}</span>
      <button
        type="button"
        onClick={onRetry}
        disabled={pending}
        aria-label="Refetch"
        title="Force a refetch now"
        style={{
          padding: "3px 12px",
          background: "transparent",
          color: "var(--text-secondary)",
          border: "1px solid var(--border-default)",
          borderRadius: "var(--r-sm)",
          fontFamily: "var(--font-mono)",
          fontSize: "10px",
          letterSpacing: "0.10em",
          textTransform: "uppercase",
          fontWeight: 600,
          cursor: pending ? "not-allowed" : "pointer",
          opacity: pending ? 0.5 : 1,
        }}
      >
        {pending ? "…" : "⟳ Refetch"}
      </button>
    </div>
  );
}
