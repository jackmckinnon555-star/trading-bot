/**
 * Pending review types — mirror /api/pending-review responses.
 *
 * HITL queue per pivot plan §T1.D / §P.13.3.
 */
export type PendingReviewDecision =
  | "PENDING"
  | "APPROVED"
  | "REJECTED"
  | "EXPIRED";

export type ProposalType =
  | "TRADE"
  | "PARAM_ADJUSTMENT"
  | "STRATEGY_DISABLE"
  | "STRATEGY_ENABLE";

export interface PendingReviewItem {
  id: number;
  tenant_id: string;
  strategy_id: string;
  symbol: string;
  side: "BUY" | "SELL";
  proposed_at: string;
  decision_window_until: string;
  decision: PendingReviewDecision;
  decided_at: string | null;
  decided_by: string | null;
  decided_reason: string | null;
  rationale: string | null;
  confidence: number | null;
  extra: Record<string, unknown> | null;
  /** P.26 — discriminates trade vs Tier-4 meta proposals.
   *  Defaults to 'TRADE' on older backends. */
  proposal_type: ProposalType;
  /** P.101 B3 — the mode the proposal was made in (null on pre-p50.1 rows).
   *  An approval dispatches only in this mode. */
  mode?: string | null;
}

export interface PendingReviewListResponse {
  status: "ok" | "no_db";
  tenant_id?: string;
  items: PendingReviewItem[];
}

export interface PendingReviewDecideResponse {
  ok: boolean;
  id: number;
  decision: PendingReviewDecision;
  decided_at: string | null;
  /** P.26 — present when the approved row was a non-trade proposal
   *  that the backend applied immediately. */
  proposal_type?: ProposalType;
  applied?: {
    kind?: ProposalType;
    strategy_id?: string;
    param?: string;
    to_value?: number;
  };
}
