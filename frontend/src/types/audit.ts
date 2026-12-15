/**
 * Audit log types — mirror /api/audit/* responses.
 */
export interface AuditEntry {
  id: number;
  ts: string | null;
  action: string;
  user: string;
  payload: Record<string, unknown>;
}

export interface AuditRecentResponse {
  status: "ok" | "no_db";
  items: AuditEntry[];
}

export type LlmCostAction = "OK" | "WARN" | "DISABLE";

export interface LlmCostStatus {
  status: "ok" | "no_governor";
  cumulative_usd?: number;
  budget_usd?: number;
  pct_of_budget?: number;
  action?: LlmCostAction;
  reason?: string | null;
  daily?: Record<string, number>;
}
