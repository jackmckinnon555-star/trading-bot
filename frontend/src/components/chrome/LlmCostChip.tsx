/**
 * LlmCostChip (P.41.E E4) — header chip showing this month's LLM
 * burn vs the global cap.
 *
 *   🤖 $42 / $250
 *
 * Tiers:
 *   green  — < 50% of budget
 *   amber  — 50–80%
 *   red    — > 80% (subtle pulse at > 95%)
 *
 * Click → opens Audit drawer (LlmCostSection inside LearningCard
 * already shows per-feature breakdown via existing useLlmCost hook).
 *
 * Reads `/api/audit/llm-cost` via existing `useLlmCost()` hook in
 * `lib/hooks/useAudit.ts`.
 */
import { Pill } from "../primitives";
import { useLlmCost } from "../../lib/hooks/useAudit";

export function LlmCostChip() {
  const { data } = useLlmCost({ failFast: true });

  if (!data || data.status !== "ok") return null;
  const cumulative = Number(data.cumulative_usd ?? 0);
  const budget = Number(data.budget_usd ?? 0);
  if (budget <= 0) return null; // no governor wired

  const pct = data.pct_of_budget ?? cumulative / budget;
  const variant =
    pct >= 0.8 ? "err" : pct >= 0.5 ? "warn" : "ok";
  const pulsing = pct >= 0.95;

  const fmtMoney = (n: number) =>
    n >= 100 ? `$${Math.round(n)}` : `$${n.toFixed(2)}`;

  const handleClick = () => {
    // Reuse the existing drawer event bus pattern (P.41.C).
    window.dispatchEvent(
      new CustomEvent("tra:open-drawer", { detail: "audit" }),
    );
  };

  return (
    <button
      type="button"
      onClick={handleClick}
      title="Trailing 30-day LLM spend (click for breakdown)"
      aria-label={`LLM spend ${fmtMoney(cumulative)} of ${fmtMoney(budget)}`}
      className={pulsing ? "llm-cost-chip-pulse" : undefined}
      style={{
        background: "transparent",
        border: 0,
        padding: 0,
        cursor: "pointer",
        font: "inherit",
      }}
    >
      <Pill variant={variant} dot>
        🤖 {fmtMoney(cumulative)} / {fmtMoney(budget)}
      </Pill>
    </button>
  );
}
