/**
 * SkeletonRows (P.64.B) — animated placeholder rows for a table/list that is
 * loading its first data. Prevents the "blank for 3-12s then populates"
 * flash on cold boot / high-latency deployments, so the panel reads as
 * loading rather than empty.
 */
export interface SkeletonRowsProps {
  rows?: number;
  /** Row height in px. */
  height?: number;
}

export function SkeletonRows({ rows = 5, height = 18 }: SkeletonRowsProps) {
  return (
    <div role="status" aria-label="Loading…" style={{ display: "grid", gap: 6, padding: "var(--sp-2)" }}>
      {Array.from({ length: rows }, (_, i) => (
        <div
          key={i}
          data-testid="skeleton-row"
          style={{
            height,
            borderRadius: "var(--r-sm)",
            // Reuse the established `skeleton-shimmer` keyframe (globals.css).
            background:
              "linear-gradient(90deg, var(--bg-panel) 25%, var(--bg-panel-elevated) 50%, var(--bg-panel) 75%)",
            backgroundSize: "200% 100%",
            animation: "skeleton-shimmer 1.4s linear infinite",
            animationDelay: `${i * 0.12}s`,
          }}
        />
      ))}
    </div>
  );
}
