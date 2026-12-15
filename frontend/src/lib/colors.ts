/**
 * Color helpers for chart series + log levels + regime banners.
 *
 * All colors are CSS variable references so the theme stays in tokens.css.
 * Returning the variable string (not a hex) lets callers pass the result
 * straight to inline styles or canvas contexts (after resolving via
 * getComputedStyle if needed).
 */
import type { LogEvent } from "../types/ws";

export type Sign = "pos" | "neg" | "neutral";

export function signOf(v: number | null | undefined): Sign {
  if (typeof v !== "number" || !Number.isFinite(v) || v === 0) return "neutral";
  return v > 0 ? "pos" : "neg";
}

export function pctColor(v: number | null | undefined): string {
  const s = signOf(v);
  if (s === "pos") return "var(--pos)";
  if (s === "neg") return "var(--neg)";
  return "var(--text-tertiary)";
}

export function regimeColor(regime: string | null | undefined): string {
  switch (regime) {
    case "BULL":
      return "var(--pos)";
    case "BEAR":
      return "var(--neg)";
    case "CHOPPY":
      return "var(--amber)";
    case "RISK_OFF":
      return "var(--neg-strong)";
    case "BACKTEST":
      return "var(--violet)";
    default:
      return "var(--text-tertiary)";
  }
}

export function reasonColor(reason: string | null | undefined): string {
  if (!reason) return "var(--text-tertiary)";
  if (reason.startsWith("TARGET")) return "var(--pos)";
  if (reason.startsWith("STOP")) return "var(--neg)";
  if (reason.startsWith("TIME")) return "var(--amber)";
  if (reason.includes("KILL")) return "var(--neg-strong)";
  if (reason.includes("DAILY_LOSS")) return "var(--neg-strong)";
  return "var(--text-secondary)";
}

export function levelColor(level: LogEvent["level"]): string {
  switch (level) {
    case "DEBUG":
      return "var(--text-tertiary)";
    case "INFO":
      return "var(--text-secondary)";
    case "WARN":
      return "var(--amber)";
    case "ERROR":
      return "var(--neg)";
    case "CRITICAL":
      return "var(--neg-strong)";
    case "NOTIFY":
      return "var(--cyan)";
    default:
      return "var(--text-secondary)";
  }
}

export function tierColor(
  tier:
    | "TIER_1_LEARNING"
    | "TIER_2_DEVELOPING"
    | "TIER_3_CONFIDENT"
    | "FULL"
    | null
    | undefined,
): string {
  switch (tier) {
    case "TIER_1_LEARNING":
      return "var(--amber)";
    case "TIER_2_DEVELOPING":
      return "var(--cyan)";
    case "TIER_3_CONFIDENT":
      return "var(--pos)";
    case "FULL":
      return "var(--pos-strong)";
    default:
      return "var(--text-tertiary)";
  }
}
