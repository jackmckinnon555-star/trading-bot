"""LiveRampAllocator — per-strategy live capital ramp.

Per pivot plan §P.13.8 / §P.G. Once a strategy has cleared paper
validation (`PromotionGate`) AND the operator has gone live, this
allocator decides the per-trade-risk-pct it gets each day:

  Week 1 (days 1-7):    0.25%   per trade
  Week 2 (days 8-14):   0.50%
  Week 3 (days 15-21):  0.75%
  Week 4+ (day 22+):    1.00%   default ongoing operation

Per-strategy ramp dates so different strategies can start live on
different days. Operator can:

  - `start(strategy_id)` — begin the ramp NOW (pivot plan §P.G).
  - `pause(strategy_id)` — freeze at current week (e.g. after a
    breaker fire — operator inspects before resuming).
  - `set_override(strategy_id, pct)` — pin a strategy to a specific
    pct (e.g. 0.50% if a week-3 ramp triggered an unexpected drawdown).
  - `current_pct(strategy_id)` — read the active per-trade risk.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

import structlog

log = structlog.get_logger("strategy.live_ramp")


DEFAULT_WEEK_CAPS: tuple[float, ...] = (0.0025, 0.0050, 0.0075, 0.0100)


@dataclass(slots=True)
class StrategyRampState:
    """Per-strategy ramp state. Persistable as JSON for engine_state."""
    strategy_id: str
    started_at: date | None = None
    paused_at: date | None = None
    override_pct: float | None = None

    def to_dict(self) -> dict:
        return {
            "strategy_id": self.strategy_id,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "paused_at": self.paused_at.isoformat() if self.paused_at else None,
            "override_pct": self.override_pct,
        }

    @classmethod
    def from_dict(cls, d: dict) -> StrategyRampState:
        return cls(
            strategy_id=str(d["strategy_id"]),
            started_at=(date.fromisoformat(d["started_at"]) if d.get("started_at") else None),
            paused_at=(date.fromisoformat(d["paused_at"]) if d.get("paused_at") else None),
            override_pct=(float(d["override_pct"]) if d.get("override_pct") is not None else None),
        )


@dataclass(slots=True)
class LiveRampAllocator:
    """Stateless calculator + per-strategy state container.

    Construct once, persist `dump()`'s output to engine_state, restore
    via `restore()` on next boot.
    """
    week_caps: tuple[float, ...] = DEFAULT_WEEK_CAPS
    states: dict[str, StrategyRampState] = field(default_factory=dict)

    # ─────────────────────── operator commands ───────────────────────

    def start(self, strategy_id: str, *, today: date | None = None) -> None:
        today = today or _today()
        st = self.states.setdefault(
            strategy_id, StrategyRampState(strategy_id=strategy_id)
        )
        st.started_at = today
        st.paused_at = None
        st.override_pct = None
        log.info("live_ramp.started", strategy=strategy_id, day=today.isoformat())

    def pause(self, strategy_id: str, *, today: date | None = None) -> None:
        today = today or _today()
        st = self.states.get(strategy_id)
        if st is None:
            return
        st.paused_at = today
        log.info("live_ramp.paused", strategy=strategy_id, day=today.isoformat())

    def resume(self, strategy_id: str, *, today: date | None = None) -> None:
        st = self.states.get(strategy_id)
        if st is None:
            return
        # Roll the start date forward by however long we were paused so
        # the operator effectively resumes at the same week.
        if st.paused_at and st.started_at:
            paused_days = ((today or _today()) - st.paused_at).days
            if paused_days > 0:
                st.started_at = st.started_at + timedelta(days=paused_days)
        st.paused_at = None
        log.info("live_ramp.resumed", strategy=strategy_id)

    def set_override(self, strategy_id: str, pct: float) -> None:
        if not (0.0 < pct <= 0.05):
            raise ValueError(
                f"override pct must be in (0, 0.05], got {pct}"
            )
        st = self.states.setdefault(
            strategy_id, StrategyRampState(strategy_id=strategy_id)
        )
        st.override_pct = pct
        log.info("live_ramp.override", strategy=strategy_id, pct=pct)

    def clear_override(self, strategy_id: str) -> None:
        st = self.states.get(strategy_id)
        if st is None:
            return
        st.override_pct = None
        log.info("live_ramp.override_cleared", strategy=strategy_id)

    def revert(self, strategy_id: str, *, weeks: int = 1) -> None:
        """Move ramp BACK by `weeks`. Used after a failed week per
        pivot plan §P.G: `PF < 0.95 OR breaker fired OR slippage > 15bps`
        reverts that strategy one week."""
        st = self.states.get(strategy_id)
        if st is None or st.started_at is None:
            return
        # P.107 — clamp. `revert` moves `started_at` FORWARD, which walks
        # the ramp BACK. A negative `weeks` moves it backward instead,
        # jumping the week index forward: `weeks=-4` takes a strategy armed
        # today from week 1 (0.25% per-trade risk) to week 4 (1.00%) — a 4x
        # increase in real-money risk, from a call whose name, log line and
        # response all say "reverted". Clamped here so NO caller can do it,
        # not only the HTTP one.
        weeks = max(1, int(weeks))
        st.started_at = st.started_at + timedelta(days=7 * weeks)
        log.warning(
            "live_ramp.reverted",
            strategy=strategy_id,
            weeks=weeks,
            new_start=st.started_at.isoformat(),
        )

    # ─────────────────────── reads ───────────────────────

    def current_pct(
        self, strategy_id: str, *, today: date | None = None
    ) -> float:
        """Per-trade risk pct for this strategy today.

        Returns 0.0 when the strategy hasn't started the ramp yet (i.e.
        no live trades allowed). Returns the override when one is set.
        Otherwise returns the week-cap based on `today - started_at`.
        Paused strategies return their last-week cap (frozen).
        """
        st = self.states.get(strategy_id)
        if st is None:
            return 0.0
        # Explicit override always wins — operator can pin a strategy
        # without going through `start()` (e.g. as a hold-at-week-2
        # safety after a breaker).
        if st.override_pct is not None:
            return float(st.override_pct)
        if st.started_at is None:
            return 0.0
        today = today or _today()
        anchor = (
            st.paused_at if st.paused_at is not None else today
        )
        days_in = (anchor - st.started_at).days
        if days_in < 0:
            return 0.0
        week_idx = min(len(self.week_caps) - 1, days_in // 7)
        return float(self.week_caps[week_idx])

    def status(
        self,
        strategy_ids: Iterable[str] | None = None,
        *,
        today: date | None = None,
    ) -> list[dict]:
        ids = list(strategy_ids) if strategy_ids else list(self.states.keys())
        out: list[dict] = []
        for sid in ids:
            st = self.states.get(sid)
            today_d = today or _today()
            if st is None or st.started_at is None:
                out.append({
                    "strategy_id": sid,
                    "started_at": None,
                    "paused": False,
                    "override_pct": None,
                    "week": 0,
                    "current_pct": 0.0,
                })
                continue
            anchor = st.paused_at or today_d
            days_in = max(0, (anchor - st.started_at).days)
            week = days_in // 7 + 1
            out.append({
                "strategy_id": sid,
                "started_at": st.started_at.isoformat(),
                "paused": st.paused_at is not None,
                "paused_at": (
                    st.paused_at.isoformat() if st.paused_at else None
                ),
                "override_pct": st.override_pct,
                "week": week,
                "current_pct": self.current_pct(sid, today=today_d),
            })
        return out

    # ─────────────────────── persistence ───────────────────────

    def dump(self) -> dict:
        return {
            "week_caps": list(self.week_caps),
            "states": [s.to_dict() for s in self.states.values()],
        }

    @classmethod
    def restore(cls, raw: dict | None) -> LiveRampAllocator:
        if not raw:
            return cls()
        caps = tuple(raw.get("week_caps") or DEFAULT_WEEK_CAPS)
        states_raw = raw.get("states") or []
        states = {
            d["strategy_id"]: StrategyRampState.from_dict(d)
            for d in states_raw
            if isinstance(d, dict) and "strategy_id" in d
        }
        return cls(week_caps=caps, states=states)


def _today() -> date:
    return datetime.now(UTC).date()
