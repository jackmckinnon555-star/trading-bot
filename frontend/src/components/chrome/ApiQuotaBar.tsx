/**
 * ApiQuotaBar — header strip showing provider quota usage.
 *
 * Reads /api/quotas every 30 seconds. Cells turn amber at 80%, red at 100%.
 */
import { useQuery } from "@tanstack/react-query";
import { api } from "../../lib/api";

type Quotas = Record<string, string>;

function parse(s: string): { used: number; cap: number | null } {
  const [u, c] = s.split("/");
  const used = Number(u ?? 0);
  const cap = c === "—" || c === undefined ? null : Number(c);
  return { used, cap };
}

function variant(used: number, cap: number | null): "ok" | "warn" | "err" {
  if (cap == null || cap <= 0) return "ok";
  const ratio = used / cap;
  if (ratio >= 1) return "err";
  if (ratio >= 0.8) return "warn";
  return "ok";
}

export function ApiQuotaBar() {
  const { data } = useQuery<Quotas>({
    queryKey: ["quotas"],
    queryFn: () => api.get<Quotas>("/api/quotas"),
    refetchInterval: 30_000,
    staleTime: 25_000,
  });
  if (!data) return null;
  return (
    <span
      style={{
        display: "inline-flex",
        gap: "var(--sp-2)",
        fontSize: "var(--fs-xs)",
        color: "var(--text-tertiary)",
      }}
    >
      {Object.entries(data).map(([provider, usage]) => {
        const { used, cap } = parse(usage);
        const v = variant(used, cap);
        return (
          <span
            key={provider}
            title={`${provider}: ${usage}`}
            style={{
              padding: "0 6px",
              borderRadius: "var(--r-sm)",
              background:
                v === "err"
                  ? "var(--chip-err)"
                  : v === "warn"
                  ? "var(--chip-warn)"
                  : "var(--chip-neutral)",
              color:
                v === "err"
                  ? "var(--chip-err-text)"
                  : v === "warn"
                  ? "var(--chip-warn-text)"
                  : "var(--text-secondary)",
            }}
          >
            {provider} {usage}
          </span>
        );
      })}
    </span>
  );
}
