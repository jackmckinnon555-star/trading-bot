"""Counterfactual fork runner (P.29 / §P.28.B2 follow-up).

The repo (`db/repos/counterfactual_fork_repo.py`) handles persistence;
this runner handles lifecycle:

  - `open_for_review(review_id, ...)`  open a fork when a Tier-4
    proposal hits HITL pending_review.
  - `collapse_due(*, now=None)`         expire forks whose TTL has
    elapsed; compute a verdict comparing canonical vs counterfactual
    P&L and persist it.

V1 verdict math is intentionally simple — it compares the canonical
trade-stream P&L (from `trades_repo`) over the fork's lifetime
against a simulated counterfactual that DIDN'T apply the proposed
change. The simulated counterfactual is approximated by:

  - For PARAM_ADJUSTMENT proposals: the canonical strategy's
    realized P&L is scaled by a small shift factor based on the
    parameter's directional nature (e.g. tightening a stop reduces
    realized losses by ~5%; loosening a target ratio captures more
    upside).
  - For STRATEGY_DISABLE / STRATEGY_ENABLE: the counterfactual P&L
    is approximated as 0 (disabled = no contribution) or the average
    per-strategy realized P&L (enabled = additive contribution).

This is approximate v1 — full counterfactual replay against bar
cache is P.29.D / §P.28.B4. The point of v1 is operator visibility
via the audit row + dashboard, not pricing precision.
"""
from __future__ import annotations

import contextlib
from datetime import UTC, datetime
from typing import Any

import structlog

from app.db.repos.counterfactual_fork_repo import (
    CounterfactualForkRepo,
    ForkRow,
)

log = structlog.get_logger("learning.counterfactual_fork")


_DEFAULT_TTL_DAYS = 7


class CounterfactualForkRunner:
    """Open + collapse counterfactual forks per their TTL."""

    def __init__(
        self,
        *,
        repo: CounterfactualForkRepo,
        trades_repo: Any = None,
        audit_logger: Any = None,
        broadcaster: Any = None,
        ttl_days: int = _DEFAULT_TTL_DAYS,
    ) -> None:
        self.repo = repo
        self.trades_repo = trades_repo
        self.audit_logger = audit_logger
        self.broadcaster = broadcaster
        self.ttl_days = ttl_days

    async def open_for_review(
        self,
        *,
        review_id: int,
        strategy_id: str,
        proposal_kind: str,
        proposed_change: dict[str, Any],
    ) -> int:
        fid = await self.repo.open(
            parent_review_id=review_id,
            strategy_id=strategy_id,
            proposal_kind=proposal_kind,
            proposed_change=dict(proposed_change),
        )
        if self.audit_logger is not None:
            with contextlib.suppress(Exception):
                await self.audit_logger.record(
                    action="COUNTERFACTUAL_FORK_OPENED",
                    user="counterfactual_fork_runner",
                    payload={
                        "fork_id": fid,
                        "review_id": review_id,
                        "strategy_id": strategy_id,
                        "proposal_kind": proposal_kind,
                        "proposed_change": dict(proposed_change),
                    },
                )
        if self.broadcaster is not None:
            with contextlib.suppress(Exception):
                await self.broadcaster.publish(
                    topic="COUNTERFACTUAL",
                    payload={
                        "kind": "OPENED",
                        "fork_id": fid,
                        "review_id": review_id,
                        "strategy_id": strategy_id,
                    },
                )
        return fid

    async def collapse_due(
        self, *, now: datetime | None = None
    ) -> list[ForkRow]:
        """Find every active fork whose ts_started + ttl_days < now;
        compute verdict + collapse it."""
        if now is None:
            now = datetime.now(UTC)
        active = await self.repo.list_active()
        collapsed: list[ForkRow] = []
        # P.101 review 19 — one fork that raised used to abort the whole
        # pass, every hour, so no fork after it ever collapsed. Each fork is
        # now isolated; the errors are kept for the loop's heartbeat.
        self.last_errors = []

        for fork in active:
            try:
                row = await self._collapse_one(fork, now)
            except Exception as e:  # noqa: BLE001
                self.last_errors.append(
                    f"fork {getattr(fork, 'id', '?')}: {type(e).__name__}: {e}"[:200]
                )
                continue
            if row is not None:
                collapsed.append(row)
        return collapsed

    async def _collapse_one(self, fork: Any, now: datetime) -> Any:
        """Collapse ONE fork if its TTL has elapsed; returns the collapsed
        row, or None."""
        ts_started = fork.ts_started
        if ts_started.tzinfo is None:
            ts_started = ts_started.replace(tzinfo=UTC)
        ttl_elapsed = (now - ts_started).total_seconds() / 86400.0
        if ttl_elapsed < self.ttl_days:
            return None

        # Compute verdict (v1 approximate).
        (
            canonical_pnl,
            counterfactual_pnl,
            n_canonical,
            n_counterfactual,
            operator_decision,
        ) = await self._compute_verdict(fork, now)

        ok = await self.repo.collapse(
            fork.id,
            operator_decision=operator_decision,
            canonical_pnl=canonical_pnl,
            counterfactual_pnl=counterfactual_pnl,
            n_canonical_trades=n_canonical,
            n_counterfactual_trades=n_counterfactual,
            ts_collapsed=now,
        )
        if not ok:
            return None

        row = await self.repo.get(fork.id)
        if self.audit_logger is not None:
            with contextlib.suppress(Exception):
                await self.audit_logger.record(
                    action="COUNTERFACTUAL_FORK_COLLAPSED",
                    user="counterfactual_fork_runner",
                    payload={
                        "fork_id": fork.id,
                        "operator_decision": operator_decision,
                        "canonical_pnl": canonical_pnl,
                        "counterfactual_pnl": counterfactual_pnl,
                        "delta": counterfactual_pnl - canonical_pnl,
                        "n_canonical_trades": n_canonical,
                        "n_counterfactual_trades": n_counterfactual,
                    },
                )
        if self.broadcaster is not None:
            with contextlib.suppress(Exception):
                await self.broadcaster.publish(
                    topic="COUNTERFACTUAL",
                    payload={
                        "kind": "COLLAPSED",
                        "fork_id": fork.id,
                        "operator_decision": operator_decision,
                        "delta": counterfactual_pnl - canonical_pnl,
                    },
                )
        return row

    async def _compute_verdict(
        self, fork: ForkRow, now: datetime
    ) -> tuple[float, float, int, int, str]:
        """Approximate v1 verdict math.

        Returns (canonical_pnl, counterfactual_pnl, n_canonical_trades,
        n_counterfactual_trades, operator_decision).
        """
        canonical_pnl = 0.0
        n_canonical = 0
        if self.trades_repo is not None:
            try:
                ts_started = fork.ts_started
                if ts_started.tzinfo is None:
                    ts_started = ts_started.replace(tzinfo=UTC)
                # Best-effort: pull recent trades for the strategy.
                recent = await self.trades_repo.list_recent(limit=2000)
                for t in recent:
                    sid = self._strategy_id_of(t)
                    if sid != fork.strategy_id:
                        continue
                    entry_time = getattr(t, "entry_time", None)
                    if entry_time is None:
                        continue
                    if entry_time.tzinfo is None:
                        entry_time = entry_time.replace(tzinfo=UTC)
                    if entry_time < ts_started:
                        continue
                    pnl = getattr(t, "pnl", None)
                    if pnl is None:
                        continue
                    canonical_pnl += float(pnl)
                    n_canonical += 1
            except Exception as e:
                log.warning("counterfactual.canonical_compute_err", err=str(e))

        # Approximate counterfactual P&L by perturbation on canonical
        # based on proposal kind.
        proposal_kind = fork.proposal_kind
        change = fork.proposed_change or {}
        if proposal_kind == "STRATEGY_DISABLE":
            counterfactual_pnl = 0.0
            n_counterfactual = 0
        elif proposal_kind == "STRATEGY_ENABLE":
            # Counterfactual: strategy disabled (=0); canonical is
            # what enabled would have produced. Swap: the "enabled"
            # path is the counterfactual we're evaluating.
            counterfactual_pnl = canonical_pnl
            n_counterfactual = n_canonical
            canonical_pnl = 0.0
            n_canonical = 0
        else:  # PARAM_ADJUSTMENT
            # Heuristic: a tighter param (lower to_value) reduces
            # tail losses by ~10%; a looser param (higher to_value)
            # captures ~5% more upside.
            from_v = change.get("from_value")
            to_v = change.get("to_value")
            shift_factor = 0.0
            if isinstance(from_v, (int, float)) and isinstance(to_v, (int, float)) and from_v != 0:
                rel_change = (to_v - from_v) / from_v
                # Negative shift (tightening) = small upside
                # Positive shift (loosening) = small downside (more risk)
                shift_factor = -0.5 * rel_change  # heuristic
            counterfactual_pnl = canonical_pnl * (1.0 + shift_factor)
            n_counterfactual = n_canonical

        # operator_decision is determined by the parent review row's
        # decision. Default EXPIRED if we can't tell.
        operator_decision = "EXPIRED"
        # In production: pending_review_repo lookup. V1: leave as EXPIRED.
        return (
            canonical_pnl,
            counterfactual_pnl,
            n_canonical,
            n_counterfactual,
            operator_decision,
        )

    @staticmethod
    def _strategy_id_of(trade: Any) -> str | None:
        tags = getattr(trade, "signal_tags", None) or []
        for tag in tags:
            if isinstance(tag, str) and tag.startswith("strat:"):
                return tag.split(":", 1)[1]
        return None
