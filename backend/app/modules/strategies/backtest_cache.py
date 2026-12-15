"""LRU + engine_state-backed cache for Tier-5 backtest verdicts (P.27.B).

Identical (strategy, param, current, proposed, window_days) tuples
return the cached verdict instead of re-running the replay. Cache
hit rate target: ≥ 90% in steady state, since gradient stepping
revisits the same (param × 0.95) and (param × 1.05) values
repeatedly until something else changes.

Two-layer cache:
    - In-memory LRU (default 200 entries) — sub-millisecond lookups
    - engine_state-backed persistent ring (last 200 verdicts) —
      survives restart so the operator's audit trail is continuous

Eviction is FIFO by insert order; a more sophisticated LFU isn't
worth the complexity at this scale (tier-2 makes ~5–10 proposals
per day at maturity).

Stored entries also feed `GET /api/learning/backtest-validation-history`
so the operator can see the last N Tier-5 verdicts in the dashboard.
"""
from __future__ import annotations

from collections import OrderedDict
from typing import Any

import structlog

from app.modules.strategies.backtest_validator import BacktestVerdict

log = structlog.get_logger("strategies.backtest_cache")


_PERSIST_KEY = "backtest_validator_history"
_DEFAULT_MAX_IN_MEMORY = 200
_DEFAULT_MAX_PERSIST = 200


def _key(
    *,
    strategy_id: str,
    param: str,
    current: float,
    proposed: float,
    window_days: int,
) -> str:
    """Deterministic string key. Floats rounded to 6 places so that
    near-identical proposals (e.g. 8.000001 vs 8.000002) collide."""
    return (
        f"{strategy_id}|{param}|{round(float(current), 6)}|"
        f"{round(float(proposed), 6)}|{int(window_days)}"
    )


def _verdict_to_dict(v: BacktestVerdict) -> dict[str, Any]:
    return v.to_dict()


def _verdict_from_dict(d: dict[str, Any]) -> BacktestVerdict | None:
    try:
        return BacktestVerdict(
            verdict=d["verdict"],
            strategy_id=d["strategy_id"],
            param=d["param"],
            current_value=float(d["current_value"]),
            proposed_value=float(d["proposed_value"]),
            sharpe_current=d.get("sharpe_current"),
            sharpe_proposed=d.get("sharpe_proposed"),
            calmar_current=d.get("calmar_current"),
            calmar_proposed=d.get("calmar_proposed"),
            max_dd_current_pct=d.get("max_dd_current_pct"),
            max_dd_proposed_pct=d.get("max_dd_proposed_pct"),
            n_trades_current=int(d.get("n_trades_current", 0)),
            n_trades_proposed=int(d.get("n_trades_proposed", 0)),
            window_days=int(d.get("window_days", 60)),
            reasons=tuple(d.get("reasons") or ()),
            ts=str(d.get("ts", "")),
        )
    except Exception:
        return None


class BacktestCache:
    """In-memory LRU + persistent ring buffer in `engine_state`."""

    def __init__(
        self,
        *,
        engine_state_repo=None,
        max_in_memory: int = _DEFAULT_MAX_IN_MEMORY,
        max_persist: int = _DEFAULT_MAX_PERSIST,
    ) -> None:
        self.engine_state_repo = engine_state_repo
        self.max_in_memory = max_in_memory
        self.max_persist = max_persist
        # OrderedDict gives us LRU semantics with .move_to_end().
        self._mem: OrderedDict[str, BacktestVerdict] = OrderedDict()
        self._loaded_from_persist = False

    async def _ensure_loaded(self) -> None:
        if self._loaded_from_persist or self.engine_state_repo is None:
            return
        try:
            payload = await self.engine_state_repo.get(_PERSIST_KEY)
        except Exception:
            payload = None
        if isinstance(payload, list):
            for entry in payload:
                if not isinstance(entry, dict):
                    continue
                v = _verdict_from_dict(entry)
                if v is None:
                    continue
                k = _key(
                    strategy_id=v.strategy_id,
                    param=v.param,
                    current=v.current_value,
                    proposed=v.proposed_value,
                    window_days=v.window_days,
                )
                self._mem[k] = v
        # Trim to max_in_memory.
        while len(self._mem) > self.max_in_memory:
            self._mem.popitem(last=False)
        self._loaded_from_persist = True

    async def get(
        self,
        *,
        strategy_id: str,
        param: str,
        current: float,
        proposed: float,
        window_days: int,
    ) -> BacktestVerdict | None:
        await self._ensure_loaded()
        k = _key(
            strategy_id=strategy_id,
            param=param,
            current=current,
            proposed=proposed,
            window_days=window_days,
        )
        v = self._mem.get(k)
        if v is None:
            return None
        # Refresh LRU position.
        self._mem.move_to_end(k)
        return v

    async def put(
        self,
        *,
        strategy_id: str,
        param: str,
        current: float,
        proposed: float,
        window_days: int,
        verdict: BacktestVerdict,
    ) -> None:
        await self._ensure_loaded()
        k = _key(
            strategy_id=strategy_id,
            param=param,
            current=current,
            proposed=proposed,
            window_days=window_days,
        )
        self._mem[k] = verdict
        self._mem.move_to_end(k)
        while len(self._mem) > self.max_in_memory:
            self._mem.popitem(last=False)
        # Persist (best-effort).
        await self._persist()

    async def _persist(self) -> None:
        if self.engine_state_repo is None:
            return
        # Slice to the most recent `max_persist` entries by ts.
        items = list(self._mem.values())
        items.sort(key=lambda v: v.ts or "", reverse=True)
        items = items[: self.max_persist]
        payload = [_verdict_to_dict(v) for v in items]
        try:
            await self.engine_state_repo.set(_PERSIST_KEY, payload)
        except Exception as e:
            log.warning("backtest_cache.persist_err", err=str(e))

    async def history(
        self, *, limit: int = 50
    ) -> list[BacktestVerdict]:
        """Returns the most recent N verdicts (any strategy/param).
        Used by `/api/learning/backtest-validation-history`."""
        await self._ensure_loaded()
        items = sorted(
            self._mem.values(), key=lambda v: v.ts or "", reverse=True
        )
        return items[: max(1, min(500, limit))]
