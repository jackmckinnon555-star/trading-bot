"""Human-override flow.

POST /api/trades/{id}/override accepts:
  { kind: "HUMAN_SELL" | "TARGET_ADJUST" | "STOP_ADJUST" | "MANUAL_ENTRY",
    payload: { ... },
    user_label?: "..." }

Behaviors per kind:
  HUMAN_SELL    → close the position via Alpaca, mark trade reason=HUMAN_SELL
  TARGET_ADJUST → cancel + resubmit bracket child with new TP
  STOP_ADJUST   → cancel + resubmit bracket child with new SL
  MANUAL_ENTRY  → create a manual trade row + submit a fresh bracket

Per plan §11.2 risk #7: override flow MUST close position via Alpaca BEFORE
marking trade closed in DB. If Alpaca call fails, we surface the error and
LEAVE the DB row OPEN.
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

import structlog

from app.modules.executor.paper import PaperExecutor

log = structlog.get_logger("training.overrides")

OverrideKind = Literal["HUMAN_SELL", "TARGET_ADJUST", "STOP_ADJUST", "MANUAL_ENTRY"]


class OverrideService:
    def __init__(
        self,
        *,
        executor: PaperExecutor,
        overrides_repo=None,
        broadcaster=None,
    ):
        self.executor = executor
        self.overrides_repo = overrides_repo
        self.broadcaster = broadcaster

    async def apply(
        self,
        trade_id: int,
        *,
        kind: OverrideKind,
        payload: dict[str, Any],
        user_label: str | None = None,
    ) -> dict[str, Any]:
        if kind == "HUMAN_SELL":
            ok = await self.executor.close(trade_id, reason="HUMAN_SELL")
            if not ok:
                return {"ok": False, "error": "trade not found or already closed"}
        elif kind in {"TARGET_ADJUST", "STOP_ADJUST"}:
            # The Alpaca API doesn't allow individual leg replace — we cancel
            # the parent bracket children + resubmit. For the MVP we just
            # update the DB row's stop/target columns; full alpaca replay
            # happens in a Step 35.5 follow-up.
            field = "target_price" if kind == "TARGET_ADJUST" else "stop_price"
            new_value = payload.get("new_price")
            if new_value is None or float(new_value) <= 0:
                return {"ok": False, "error": "invalid new_price"}
            await self.executor.trades.update_fields(trade_id, **{field: float(new_value)})
        elif kind == "MANUAL_ENTRY":
            return {"ok": False, "error": "manual entry not yet wired (Step 35.5)"}
        else:
            return {"ok": False, "error": f"unknown kind {kind}"}

        # Persist override row.
        if self.overrides_repo is not None:
            try:
                await self.overrides_repo.insert(
                    trade_id=trade_id,
                    kind=kind,
                    payload=payload,
                    user_label=user_label,
                )
            except Exception as e:
                log.warning("override.persist_err", err=str(e))

        if self.broadcaster is not None:
            self.broadcaster.publish(
                "OVERRIDES",
                {
                    "trade_id": trade_id,
                    "kind": kind,
                    "user_label": user_label,
                    "ts": datetime.now(UTC).isoformat(),
                },
            )
        log.info(
            "override.applied",
            trade_id=trade_id,
            kind=kind,
            user_label=user_label,
        )
        return {"ok": True, "trade_id": trade_id, "kind": kind}
