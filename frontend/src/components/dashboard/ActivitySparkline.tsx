/**
 * ActivitySparkline — last-N-minutes decision rate as a tiny inline line.
 *
 * Lives inside StatusCard. The sparkline answers "is the bot actually
 * doing things?" at a glance, even before the operator reads any
 * decision lines. Bins audit-feed timestamps into 1-minute buckets and
 * draws the last 30 buckets.
 */
import { useMemo } from "react";
import { Sparkline } from "../primitives";
import { useAuditRecent } from "../../lib/hooks/useAudit";

const RELEVANT_PREFIXES = ["STRATEGY_", "HITL_", "LLM_THESIS_"];
const BUCKETS = 30;
const BUCKET_MS = 60_000;

export function ActivitySparkline() {
  const { data } = useAuditRecent({
    limit: 200,
    refetchIntervalMs: 5000,
  });

  const series = useMemo(() => {
    const items = data?.items ?? [];
    const now = Date.now();
    const counts = new Array(BUCKETS).fill(0) as number[];
    for (const it of items) {
      if (!RELEVANT_PREFIXES.some((p) => it.action.startsWith(p))) continue;
      if (!it.ts) continue;
      const ageMs = now - new Date(it.ts).getTime();
      if (ageMs < 0 || ageMs >= BUCKETS * BUCKET_MS) continue;
      const idx = BUCKETS - 1 - Math.floor(ageMs / BUCKET_MS);
      if (idx >= 0 && idx < BUCKETS) {
        counts[idx] = (counts[idx] ?? 0) + 1;
      }
    }
    return counts;
  }, [data]);

  const total = series.reduce((a, b) => a + b, 0);

  return (
    <div
      style={{
        display: "flex",
        flexDirection: "column",
        gap: 2,
      }}
    >
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "baseline",
        }}
      >
        <span
          className="label"
          style={{ color: "var(--text-tertiary)", fontSize: "10px" }}
        >
          ACTIVITY · 30 MIN
        </span>
        <span
          className="num"
          style={{
            color: "var(--text-secondary)",
            fontSize: "var(--fs-xs)",
            fontWeight: 600,
          }}
        >
          {total} decision{total === 1 ? "" : "s"}
        </span>
      </div>
      <Sparkline data={series} height={28} area tone="neutral" />
    </div>
  );
}
