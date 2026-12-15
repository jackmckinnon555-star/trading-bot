"""pending_review table — HITL gate for strategies that require operator approval

Per pivot plan §T1.D / §P.13.3. When a Strategy declares `requires_hitl=True`,
the orchestrator does NOT submit its proposals to the executor; instead it
parks them as `pending_review` rows and emits a `HITL_REVIEW_REQUESTED` audit
entry + UI notification. The operator approves or rejects via UI. Stale
parks (default 15 min) auto-expire so the queue doesn't grow unbounded.

Hard prerequisite for `LlmEventStrategy` (P.C). Without HITL the operator
cannot review the LLM's thesis before real (or virtual) capital commits.

Schema:
  - id                        autoinc PK
  - tenant_id                 default 'default'
  - strategy_id               which strategy emitted the proposal
  - symbol / side             trade direction
  - proposed_at               when the strategy emitted (UTC)
  - decision_window_until     when the park expires (UTC; auto-reject after)
  - decision                  PENDING / APPROVED / REJECTED / EXPIRED
  - decided_at                (nullable until decision)
  - decided_by                operator user label (default 'operator')
  - decided_reason            optional human note
  - proposal_json             full TradeProposal serialization
  - rationale                 strategy's rationale string (denormalized for
                              fast list rendering)
  - confidence                proposal.confidence (denormalized)
  - extra_json                proposal.extra blob

Indexes:
  - (tenant_id, decision)     fast list_pending lookup
  - decision_window_until     fast expire_stale scan

Revision ID: 0009_pending_review
Revises: 0008_p11_methodology
Create Date: 2026-04-29
"""
from __future__ import annotations
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0009_pending_review"
down_revision: Union[str, None] = "0008_p11_methodology"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "pending_review",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "tenant_id", sa.String(), nullable=False, server_default="default"
        ),
        sa.Column("strategy_id", sa.String(), nullable=False),
        sa.Column("symbol", sa.String(), nullable=False),
        sa.Column("side", sa.String(), nullable=False),
        sa.Column(
            "proposed_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.func.current_timestamp(),
        ),
        sa.Column("decision_window_until", sa.DateTime(), nullable=False),
        sa.Column(
            "decision",
            sa.String(),
            nullable=False,
            server_default="PENDING",
        ),
        sa.Column("decided_at", sa.DateTime(), nullable=True),
        sa.Column(
            "decided_by", sa.String(), nullable=True
        ),
        sa.Column("decided_reason", sa.String(), nullable=True),
        sa.Column("proposal_json", sa.JSON(), nullable=True),
        sa.Column("rationale", sa.String(), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=True),
        sa.Column("extra_json", sa.JSON(), nullable=True),
        sa.CheckConstraint(
            "decision IN ('PENDING','APPROVED','REJECTED','EXPIRED')",
            name="ck_pending_review_decision",
        ),
        sa.CheckConstraint(
            "side IN ('BUY','SELL')", name="ck_pending_review_side"
        ),
    )
    op.create_index(
        "idx_pending_review_tenant_decision",
        "pending_review",
        ["tenant_id", "decision"],
    )
    op.create_index(
        "idx_pending_review_window",
        "pending_review",
        ["decision_window_until"],
    )


def downgrade() -> None:
    op.drop_index("idx_pending_review_window", table_name="pending_review")
    op.drop_index(
        "idx_pending_review_tenant_decision", table_name="pending_review"
    )
    op.drop_table("pending_review")
