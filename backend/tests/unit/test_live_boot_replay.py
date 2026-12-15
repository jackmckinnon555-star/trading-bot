"""P.91 Batch 4 — `live_enable.replay_live_overrides` (the LIVE boot /
soft_restart replay of `strategy_enabled_overrides_live`).

  * reads ONLY the `_live` key — a flat PAPER `strategy_enabled_overrides`
    entry never enables anything in LIVE ("connect only" day 1)
  * enabled entry + gate ALLOWED (real inputs) → enabled
  * enabled entry + gate failing + operator `override` marker → enabled
    (that decision was audited CRITICAL when it was made)
  * enabled entry + gate failing + no marker → left DISABLED +
    `LIVE_ENABLE_REPLAY_REFUSED`
  * disabled entry → disabled
  * a structural blocker (attrs OR sticky slot reason, review C6) → refused
    even with the override marker
  * missing repo / orchestrator / non-dict value → no-op
  * `orchestrator=` override targets a rebuilt engine (soft_restart)
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.db.repos.trades_repo import TradesRepo
from app.modules.risk.live_ceilings import LiveCeilingConfig
from app.modules.strategies.live_enable import (
    LIVE_OVERRIDES_KEY,
    replay_live_overrides,
)
from app.modules.strategies.live_ramp import LiveRampAllocator
from app.modules.strategies.orchestrator import (
    OPTIONS_ROUTING_UNAVAILABLE,
    StrategyOrchestrator,
    StrategySlot,
)


# P.100 B4 — a typed override expires after 7 days; these fixtures
# exercise the marker path, so they stamp it fresh.
def _fresh_stamp() -> str:
    from datetime import UTC, datetime

    return datetime.now(UTC).isoformat()


class _ES:
    def __init__(self, **initial):
        self.d: dict = dict(initial)

    async def get(self, key):
        return self.d.get(key)

    async def set(self, key, value):
        self.d[key] = value


class _Breaches:
    """P.91 Batch 4 review R5 — a READABLE, empty breaker history. The gate
    now fails CLOSED when the history cannot be read (absent repo or query
    error), so "no breaker fired" must be positively established."""

    def __init__(self, rows=None):
        self._rows = list(rows or [])

    async def range(self, *, tenant_id, window_start, window_end):
        return list(self._rows)


class _Audit:
    def __init__(self):
        self.rows: list[tuple[str, dict]] = []

    async def record(self, *, action, user, payload):
        self.rows.append((action, payload))

    def actions(self):
        return [a for a, _ in self.rows]


class _Strat:
    requires: list = []
    sleeve_pct = 0.1
    timeframe = "MULTI_DAY"
    requires_options_routing = False
    requires_shorting = False

    def __init__(self, sid, **kw):
        self.id = sid
        for k, v in kw.items():
            setattr(self, k, v)

    def health(self):
        return {}


def _orch(*strats: _Strat, enabled=False) -> StrategyOrchestrator:
    o = StrategyOrchestrator.__new__(StrategyOrchestrator)
    o.slots = {s.id: StrategySlot(strategy=s, enabled=enabled) for s in strats}
    return o


def _state(*, orch, db=None, es=None, audit=None, tmp_path=None, alert_ok=True):
    """P.91 Batch 4 review R2 — the replay now enforces the SAME
    alert-channel gate `guarded_enable` does (a strategy is never armed for
    real money with nobody reachable on a CRITICAL), so the default state
    carries a fresh verification. `alert_ok=False` builds the
    nobody-reachable state the regression test needs."""
    es = es if es is not None else _ES()
    if alert_ok:
        es.d.setdefault(
            "alert_channel_verified",
            {"channel": "slack", "at": (datetime.now(UTC) - timedelta(days=1)).isoformat()},
        )
    return SimpleNamespace(
        settings=SimpleNamespace(mode="LIVE", email_reports_to=""),
        orchestrator=orch, db=db,
        engine_state_repo=es,
        audit_logger=audit if audit is not None else _Audit(),
        alert_sink=SimpleNamespace(
            slack_webhook_url="https://hooks.slack.test/x" if alert_ok else None,
            email_alerts_to="",
        ),
        live_ramp=LiveRampAllocator(),
        live_ceiling_config=LiveCeilingConfig(),
        risk_breaches_repo=_Breaches(),
        track_record_writer=SimpleNamespace(backtest_results_dir=tmp_path) if tmp_path else None,
        promotion_gate=None,
    )


def _naive(days_ago: float, hour: int = 15) -> datetime:
    return (datetime.now(UTC) - timedelta(days=days_ago)).replace(
        hour=hour, minute=0, second=0, microsecond=0, tzinfo=None
    )


async def _seed_passing(db, sid: str, tmp_path) -> None:
    import json

    repo = TradesRepo(db)
    for i in range(34):
        tid = await repo.insert({
            "symbol": "AAPL", "side": "BUY", "qty": 10, "entry_time": _naive(45 - i, 10),
            "entry_price": 100.0, "status": "OPEN", "source": "PAPER",
            "signal_tags": [f"strat:{sid}"], "slippage_bps": 4.0,
        })
        pnl = 25.0 if i % 4 else -8.0
        await repo.mark_closed(tid, exit_time=_naive(45 - i, 15), exit_price=100.0 + pnl / 10.0,
                               pnl=pnl, pnl_pct=pnl / 1000.0, reason="TARGET")
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / f"{sid.lower()}-results.json").write_text(json.dumps({
        "strategy_id": sid, "sharpe_net_annualized": 0.8, "bar_source": "daily_replay",
        "verdict": "NO_EDGE", "dsr": 0.3, "n_trades": 100,
        "finished_at": "2026-07-01T00:00:00+00:00",
    }), encoding="utf-8")


@pytest.mark.asyncio
async def test_no_op_without_repo_or_orchestrator_or_key(tmp_path):
    st = _state(orch=_orch(_Strat("A")), tmp_path=tmp_path)
    assert await replay_live_overrides(st) == {}
    st.engine_state_repo.d[LIVE_OVERRIDES_KEY] = "garbage"
    assert await replay_live_overrides(st) == {}
    st.engine_state_repo = None
    assert await replay_live_overrides(st) == {}
    st2 = _state(orch=None, tmp_path=tmp_path)
    assert await replay_live_overrides(st2) == {}


@pytest.mark.asyncio
async def test_flat_paper_key_never_enables_in_live(db, tmp_path):
    """The historical flat key holds the operator's PAPER enables — a fresh
    LIVE must not inherit them."""
    es = _ES(strategy_enabled_overrides={"A": True})
    st = _state(orch=_orch(_Strat("A")), db=db, es=es, tmp_path=tmp_path)
    assert await replay_live_overrides(st) == {}
    assert st.orchestrator.slots["A"].enabled is False


@pytest.mark.asyncio
async def test_gate_allowed_entry_is_enabled(db, tmp_path):
    await _seed_passing(db, "A", tmp_path)
    es = _ES(**{LIVE_OVERRIDES_KEY: {"A": {"enabled": True, "override": False}}})
    audit = _Audit()
    st = _state(orch=_orch(_Strat("A")), db=db, es=es, audit=audit, tmp_path=tmp_path)
    out = await replay_live_overrides(st)
    assert out == {"A": "enabled"}
    assert st.orchestrator.slots["A"].enabled is True
    assert "LIVE_ENABLE_REPLAY_REFUSED" not in audit.actions()


@pytest.mark.asyncio
async def test_failing_gate_with_override_marker_is_enabled(db, tmp_path):
    es = _ES(**{LIVE_OVERRIDES_KEY: {"A": {"enabled": True, "override": True, "at": _fresh_stamp()}}})
    st = _state(orch=_orch(_Strat("A")), db=db, es=es, tmp_path=tmp_path)
    out = await replay_live_overrides(st)
    assert out == {"A": "enabled_via_override"}
    assert st.orchestrator.slots["A"].enabled is True


@pytest.mark.asyncio
async def test_failing_gate_without_marker_is_refused_and_audited(db, tmp_path):
    es = _ES(**{LIVE_OVERRIDES_KEY: {"A": {"enabled": True, "override": False}}})
    audit = _Audit()
    # the slot was somehow ON (e.g. a stale in-memory state) → replay turns it OFF
    st = _state(orch=_orch(_Strat("A"), enabled=True), db=db, es=es, audit=audit,
                tmp_path=tmp_path)
    out = await replay_live_overrides(st)
    assert out == {"A": "refused"}
    assert st.orchestrator.slots["A"].enabled is False
    row = next(p for a, p in audit.rows if a == "LIVE_ENABLE_REPLAY_REFUSED")
    assert row["strategy_id"] == "A" and "no_paper_start_date" in row["reasons"]


@pytest.mark.asyncio
async def test_disabled_entry_disables_and_unknown_is_reported(db, tmp_path):
    es = _ES(**{LIVE_OVERRIDES_KEY: {"A": {"enabled": False}, "GHOST": {"enabled": True}}})
    st = _state(orch=_orch(_Strat("A"), enabled=True), db=db, es=es, tmp_path=tmp_path)
    out = await replay_live_overrides(st)
    assert out == {"A": "disabled", "GHOST": "unknown"}
    assert st.orchestrator.slots["A"].enabled is False
    assert st.orchestrator.disabled_reason_for("A") == "restored_operator_override"


@pytest.mark.asyncio
async def test_structural_blocker_refuses_even_with_override_marker(db, tmp_path):
    es = _ES(**{LIVE_OVERRIDES_KEY: {"E": {"enabled": True, "override": True, "at": _fresh_stamp()}}})
    audit = _Audit()
    st = _state(orch=_orch(_Strat("E", requires_options_routing=True)), db=db, es=es,
                audit=audit, tmp_path=tmp_path)
    out = await replay_live_overrides(st)
    assert out == {"E": "refused"}
    assert st.orchestrator.slots["E"].enabled is False
    row = next(p for a, p in audit.rows if a == "LIVE_ENABLE_REPLAY_REFUSED")
    assert row["reasons"] == ["requires_options_routing"]


@pytest.mark.asyncio
async def test_sticky_slot_structural_reason_refuses(db, tmp_path):
    """Review C6 — the slot carries the registry's structural reason but
    the strategy attrs alone would pass: still refused, honestly reported."""
    orch = _orch(_Strat("E"))
    orch.disable("E", reason=OPTIONS_ROUTING_UNAVAILABLE)
    es = _ES(**{LIVE_OVERRIDES_KEY: {"E": {"enabled": True, "override": True, "at": _fresh_stamp()}}})
    audit = _Audit()
    st = _state(orch=orch, db=db, es=es, audit=audit, tmp_path=tmp_path)
    out = await replay_live_overrides(st)
    assert out == {"E": "refused"}
    assert orch.slots["E"].enabled is False
    assert "LIVE_ENABLE_REPLAY_REFUSED" in audit.actions()


@pytest.mark.asyncio
async def test_orchestrator_override_targets_a_rebuilt_engine(db, tmp_path):
    """soft_restart replays onto the REBUILT orchestrator before publishing
    it on app.state; the stale `state.orchestrator` must not be touched."""
    await _seed_passing(db, "A", tmp_path)
    es = _ES(**{LIVE_OVERRIDES_KEY: {"A": {"enabled": True, "override": False}}})
    stale = _orch(_Strat("A"))
    fresh = _orch(_Strat("A"))
    st = _state(orch=stale, db=db, es=es, tmp_path=tmp_path)
    out = await replay_live_overrides(st, orchestrator=fresh)
    assert out == {"A": "enabled"}
    assert fresh.slots["A"].enabled is True
    assert stale.slots["A"].enabled is False


# ─────────── P.91 Batch 4 review R2 — the replay is an ARMING path ───────────


@pytest.mark.asyncio
async def test_replay_refuses_when_no_alert_channel_is_verified(db, tmp_path):
    """Found by THREE independent review finders. `guarded_enable` refuses to
    arm real money without a verified, still-configured alert channel (plan
    decision B), but the replay skipped that check — so a boot / mode switch /
    ~2h keep-alive relaunch re-armed with NOBODY reachable on a CRITICAL. The
    stamp goes stale on its own (nothing re-stamps it) and changing the Slack
    webhook clears it outright, so this state is reached without any operator
    error."""
    await _seed_passing(db, "A", tmp_path)
    es = _ES(**{LIVE_OVERRIDES_KEY: {"A": {"enabled": True, "override": True, "at": _fresh_stamp()}}})
    audit = _Audit()
    orch = _orch(_Strat("A"))
    st = _state(orch=orch, db=db, es=es, audit=audit, tmp_path=tmp_path, alert_ok=False)
    out = await replay_live_overrides(st)
    assert out == {"A": "refused"}
    assert orch.slots["A"].enabled is False
    assert "LIVE_ENABLE_REPLAY_REFUSED" in audit.actions()
    row = [p for a, p in audit.rows if a == "LIVE_ENABLE_REPLAY_REFUSED"][0]
    assert any("alert_channel" in r for r in row["reasons"])


@pytest.mark.asyncio
async def test_replay_refuses_on_a_STALE_alert_verification(db, tmp_path):
    """A channel IS configured and WAS verified — 30 days ago. Past
    ALERT_MAX_AGE_DAYS that is not a reachable channel any more."""
    await _seed_passing(db, "A", tmp_path)
    es = _ES(**{
        LIVE_OVERRIDES_KEY: {"A": {"enabled": True, "override": True, "at": _fresh_stamp()}},
        "alert_channel_verified": {
            "channel": "slack",
            "at": (datetime.now(UTC) - timedelta(days=30)).isoformat(),
        },
    })
    audit = _Audit()
    orch = _orch(_Strat("A"))
    st = _state(orch=orch, db=db, es=es, audit=audit, tmp_path=tmp_path)
    out = await replay_live_overrides(st)
    assert out == {"A": "refused"}
    assert orch.slots["A"].enabled is False


@pytest.mark.asyncio
async def test_replay_leaves_a_persisted_safety_standdown_off(db, tmp_path):
    """P.91 Batch 4 review R1, end to end: once an automated stand-down is
    persisted (`enabled: False`), the replay honours it instead of re-arming
    — even though the operator's ORIGINAL decision carried an override."""
    await _seed_passing(db, "A", tmp_path)
    es = _ES(**{
        LIVE_OVERRIDES_KEY: {
            "A": {
                "enabled": False,
                "override": True,
                "disabled_by": "auto",
                "disable_reason": "tier3_auto_disable: rolling drawdown",
                "armed_at": "2026-08-01T14:00:00+00:00",
            }
        }
    })
    orch = _orch(_Strat("A"))
    st = _state(orch=orch, db=db, es=es, tmp_path=tmp_path)
    out = await replay_live_overrides(st)
    assert out == {"A": "disabled"}
    assert orch.slots["A"].enabled is False
