"""P.91 Batch 4 — `live_enable.guarded_enable` / `guarded_disable` / the
`live_verdict` read-only half — the ONE path that arms real money.

Gate order pinned (each refusal is exact + audited where the design says):
  not LIVE → unknown strategy → structural (options / shorting / sticky
  slot reason) → alert channel (verified ≤7d AND still configured) → gate
  allowed needs `confirm` / gate failing needs `override` + `typed==sid`
  (CRITICAL `LIVE_PROMOTION_OVERRIDE`) → orchestrator.enable → ramp
  start/resume + persist → `_live` override entry → `STRATEGY_ENABLED_LIVE`.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.db.repos.trades_repo import TradesRepo
from app.modules.risk.live_ceilings import LiveCeilingConfig
from app.modules.strategies.live_enable import (
    LIVE_OVERRIDES_KEY,
    REASON_ALERT_STALE,
    REASON_ALERT_UNCONFIGURED,
    REASON_ALERT_UNVERIFIED,
    REASON_NEEDS_CONFIRM,
    REASON_NEEDS_OVERRIDE,
    REASON_NOT_LIVE,
    REASON_OPTIONS,
    REASON_SHORTING,
    REASON_TYPED_MISMATCH,
    REASON_UNKNOWN_STRATEGY,
    guarded_disable,
    guarded_enable,
    live_verdict,
    structural_blockers,
)
from app.modules.strategies.live_ramp import LiveRampAllocator
from app.modules.strategies.orchestrator import (
    OPTIONS_ROUTING_UNAVAILABLE,
    REQUIRES_SHORTING_LIVE_LONG_ONLY,
    StrategyOrchestrator,
    StrategySlot,
)

# ───────────────────────── fakes ─────────────────────────


class _ES:
    """engine_state_repo double."""

    def __init__(self, **initial):
        self.d: dict = dict(initial)

    async def get(self, key):
        return self.d.get(key)

    async def set(self, key, value):
        self.d[key] = value


class _Breaches:
    """P.91 Batch 4 review R5 — a READABLE, empty breaker history. The gate
    now fails CLOSED when the history cannot be read, so "no breaker fired"
    has to be positively established rather than assumed."""

    async def range(self, *, tenant_id, window_start, window_end):
        return []


class _Audit:
    def __init__(self):
        self.rows: list[tuple[str, str, dict]] = []

    async def record(self, *, action, user, payload):
        self.rows.append((action, user, payload))

    def actions(self):
        return [a for a, _, _ in self.rows]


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


def _orch(*strats: _Strat) -> StrategyOrchestrator:
    o = StrategyOrchestrator.__new__(StrategyOrchestrator)
    o.slots = {s.id: StrategySlot(strategy=s, enabled=False) for s in strats}
    return o


def _state(*, mode="LIVE", orch=None, db=None, es=None, audit=None,
           alert_verified_days_ago=1.0, alert_channel="slack",
           slack_configured=True, ramp=True, tmp_path=None):
    es = es if es is not None else _ES()
    if alert_verified_days_ago is not None:
        es.d.setdefault(
            "alert_channel_verified",
            {"channel": alert_channel,
             "at": (datetime.now(UTC) - timedelta(days=alert_verified_days_ago)).isoformat()},
        )
    return SimpleNamespace(
        settings=SimpleNamespace(mode=mode, email_reports_to=""),
        orchestrator=orch,
        db=db,
        engine_state_repo=es,
        audit_logger=audit if audit is not None else _Audit(),
        alert_sink=SimpleNamespace(
            slack_webhook_url="https://hooks.slack/x" if slack_configured else None,
            email_alerts_to="",
        ),
        live_ramp=LiveRampAllocator() if ramp else None,
        live_ceiling_config=LiveCeilingConfig(),
        risk_breaches_repo=_Breaches(),
        # point the backtest dir at an empty tmp dir so no real results leak in
        track_record_writer=SimpleNamespace(backtest_results_dir=tmp_path) if tmp_path else None,
        promotion_gate=None,
    )


def _naive(days_ago: float, hour: int = 15) -> datetime:
    return (datetime.now(UTC) - timedelta(days=days_ago)).replace(
        hour=hour, minute=0, second=0, microsecond=0, tzinfo=None
    )


async def _seed_passing_paper(db, sid: str, *, n: int = 34, span_days: int = 45) -> None:
    """A PAPER record that clears 30 days / 30 trades with a positive
    realized Sharpe. (backtest_sharpe stays None → the gate still FAILS
    on `no_backtest_sharpe_recorded`; tests that need a PASSING gate also
    write a results JSON.)"""
    repo = TradesRepo(db)
    for i in range(n):
        tid = await repo.insert({
            "symbol": "AAPL", "side": "BUY", "qty": 10,
            "entry_time": _naive(span_days - i, 10), "entry_price": 100.0,
            "status": "OPEN", "source": "PAPER", "signal_tags": [f"strat:{sid}"],
            "slippage_bps": 4.0,
        })
        pnl = 25.0 if i % 4 else -8.0
        await repo.mark_closed(tid, exit_time=_naive(span_days - i, 15),
                               exit_price=100.0 + pnl / 10.0, pnl=pnl,
                               pnl_pct=pnl / 1000.0, reason="TARGET")


def _write_backtest(dir_, sid: str, sharpe: float = 0.8) -> None:
    import json

    dir_.mkdir(parents=True, exist_ok=True)
    (dir_ / f"{sid.lower()}-results.json").write_text(json.dumps({
        "strategy_id": sid, "sharpe_net_annualized": sharpe, "bar_source": "daily_replay",
        "verdict": "NO_EDGE", "dsr": 0.3, "n_trades": 100,
        "finished_at": "2026-07-01T00:00:00+00:00",
    }), encoding="utf-8")


# ───────────────────────── refusals ─────────────────────────


@pytest.mark.asyncio
async def test_not_live_is_refused(tmp_path):
    st = _state(mode="PAPER", orch=_orch(_Strat("A")), tmp_path=tmp_path)
    out = await guarded_enable(st, "A", confirm=True)
    assert out.ok is False and out.status == "refused"
    assert out.reasons == [REASON_NOT_LIVE]
    assert st.orchestrator.slots["A"].enabled is False


@pytest.mark.asyncio
async def test_unknown_strategy_is_refused(tmp_path):
    st = _state(orch=_orch(_Strat("A")), tmp_path=tmp_path)
    out = await guarded_enable(st, "ZZZ", confirm=True)
    assert out.ok is False and out.reasons == [REASON_UNKNOWN_STRATEGY]


@pytest.mark.asyncio
async def test_structural_options_and_shorting_refused(tmp_path):
    st = _state(
        orch=_orch(_Strat("E", requires_options_routing=True),
                   _Strat("P", requires_shorting=True)),
        tmp_path=tmp_path,
    )
    e = await guarded_enable(st, "E", confirm=True, override=True, typed="E")
    assert e.ok is False and e.reasons == [REASON_OPTIONS]
    p = await guarded_enable(st, "P", confirm=True, override=True, typed="P")
    assert p.ok is False and p.reasons == [REASON_SHORTING]
    # allow_shorts=True re-admits the shorting strategy past the STRUCTURAL
    # gate (it then hits the alert/gate gates like everyone else)
    st.live_ceiling_config = LiveCeilingConfig(allow_shorts=True)
    p2 = await guarded_enable(st, "P", confirm=True)
    assert REASON_SHORTING not in p2.reasons


@pytest.mark.asyncio
async def test_sticky_slot_structural_reason_is_a_blocker(tmp_path):
    """Review C6 — the orchestrator slot's structural disable (recorded by
    the registry) blocks even when the strategy attrs alone would not
    (e.g. allow_shorts flipped True at runtime; slot registered long-only)."""
    orch = _orch(_Strat("P", requires_shorting=True))
    orch.disable("P", reason=REQUIRES_SHORTING_LIVE_LONG_ONLY)
    st = _state(orch=orch, tmp_path=tmp_path)
    st.live_ceiling_config = LiveCeilingConfig(allow_shorts=True)
    assert structural_blockers(st, orch.slots["P"].strategy) == [REASON_SHORTING]
    out = await guarded_enable(st, "P", confirm=True)
    assert out.ok is False and out.reasons == [REASON_SHORTING]
    orch2 = _orch(_Strat("E"))
    orch2.disable("E", reason=OPTIONS_ROUTING_UNAVAILABLE)
    st2 = _state(orch=orch2, tmp_path=tmp_path)
    assert structural_blockers(st2, orch2.slots["E"].strategy) == [REASON_OPTIONS]


@pytest.mark.asyncio
async def test_alert_channel_gate(tmp_path):
    # unverified
    st = _state(orch=_orch(_Strat("A")), alert_verified_days_ago=None, tmp_path=tmp_path)
    out = await guarded_enable(st, "A", confirm=True)
    assert out.ok is False and out.reasons == [REASON_ALERT_UNVERIFIED]
    # stale (> 7 days)
    st = _state(orch=_orch(_Strat("A")), alert_verified_days_ago=8.0, tmp_path=tmp_path)
    out = await guarded_enable(st, "A", confirm=True)
    assert out.reasons == [REASON_ALERT_STALE]
    # verified but the channel is no longer configured
    st = _state(orch=_orch(_Strat("A")), slack_configured=False, tmp_path=tmp_path)
    out = await guarded_enable(st, "A", confirm=True)
    assert out.reasons == [REASON_ALERT_UNCONFIGURED]
    assert out.verdict is not None and out.verdict.alert["ok"] is False


# ───────────────────────── confirm / override ─────────────────────────


@pytest.mark.asyncio
async def test_failing_gate_needs_override_and_typed_id(db, tmp_path):
    audit = _Audit()
    st = _state(orch=_orch(_Strat("A")), db=db, audit=audit, tmp_path=tmp_path)
    # no override
    out = await guarded_enable(st, "A", confirm=True)
    assert out.ok is False and out.status == "needs_override"
    assert out.reasons[0] == REASON_NEEDS_OVERRIDE
    assert "no_paper_start_date" in out.reasons
    # override without the typed id
    out = await guarded_enable(st, "A", confirm=True, override=True, typed="a")
    assert out.status == "needs_override" and out.reasons[0] == REASON_TYPED_MISMATCH
    assert "LIVE_PROMOTION_OVERRIDE" not in audit.actions()
    assert st.orchestrator.slots["A"].enabled is False
    # override + exact typed id → CRITICAL audit + enabled
    out = await guarded_enable(st, "A", override=True, typed="A", reason_note="ok")
    assert out.ok is True and out.status == "enabled" and out.override_used is True
    assert st.orchestrator.slots["A"].enabled is True
    acts = audit.actions()
    assert acts.index("LIVE_PROMOTION_OVERRIDE") < acts.index("STRATEGY_ENABLED_LIVE")
    ov_row = next(p for a, _, p in audit.rows if a == "LIVE_PROMOTION_OVERRIDE")
    assert ov_row["strategy_id"] == "A" and "no_paper_start_date" in ov_row["reasons"]
    assert ov_row["note"] == "ok"
    en_row = next(p for a, _, p in audit.rows if a == "STRATEGY_ENABLED_LIVE")
    assert en_row["override"] is True and en_row["gate_allowed"] is False
    # persisted under the LIVE-scoped key with the override marker
    saved = st.engine_state_repo.d[LIVE_OVERRIDES_KEY]["A"]
    assert saved["enabled"] is True and saved["override"] is True
    assert "no_paper_start_date" in saved["reasons"]
    # ramp started + persisted
    assert st.live_ramp.states["A"].started_at is not None
    assert "live_ramp_state" in st.engine_state_repo.d


@pytest.mark.asyncio
async def test_passing_gate_needs_confirm_only(db, tmp_path):
    await _seed_passing_paper(db, "A")
    _write_backtest(tmp_path, "A", 0.8)
    audit = _Audit()
    st = _state(orch=_orch(_Strat("A")), db=db, audit=audit, tmp_path=tmp_path)
    v = await live_verdict(st, "A")
    assert v.gate_allowed is True, v.gate
    assert v.can_enable_without_override is True
    assert v.record["paper"]["n"] == 34
    assert v.inputs["backtest_sharpe"] == 0.8
    # no confirm → needs_confirm, nothing enabled
    out = await guarded_enable(st, "A")
    assert out.ok is False and out.status == "needs_confirm"
    assert out.reasons == [REASON_NEEDS_CONFIRM]
    assert st.orchestrator.slots["A"].enabled is False
    # confirm → enabled, NO override audit
    out = await guarded_enable(st, "A", confirm=True)
    assert out.ok is True and out.override_used is False
    assert "LIVE_PROMOTION_OVERRIDE" not in audit.actions()
    assert "STRATEGY_ENABLED_LIVE" in audit.actions()
    saved = st.engine_state_repo.d[LIVE_OVERRIDES_KEY]["A"]
    assert saved == {**saved, "enabled": True, "override": False, "reasons": []}


@pytest.mark.asyncio
async def test_disable_pauses_ramp_and_persists(db, tmp_path):
    audit = _Audit()
    st = _state(orch=_orch(_Strat("A")), db=db, audit=audit, tmp_path=tmp_path)
    assert (await guarded_enable(st, "A", override=True, typed="A")).ok
    # P.91 Batch 7 — guarded_disable now returns a DisableOutcome that is
    # truthy on `ok` (it must distinguish "unknown strategy" from
    # "disabled fine but the record did not persist").
    assert bool(await guarded_disable(st, "A", reason="operator")) is True
    assert st.orchestrator.slots["A"].enabled is False
    assert st.live_ramp.states["A"].paused_at is not None
    saved = st.engine_state_repo.d[LIVE_OVERRIDES_KEY]["A"]
    assert saved["enabled"] is False and saved["disable_reason"] == "operator"
    assert "STRATEGY_DISABLED_LIVE" in audit.actions()
    _unknown = await guarded_disable(st, "ZZZ")
    assert bool(_unknown) is False
    # ... and the endpoint can now tell this apart from a persist
    # failure, which must NOT answer HTTP 404 "strategy not found".
    assert _unknown.unknown is True
    # re-enable RESUMES (does not restart) the ramp
    assert (await guarded_enable(st, "A", override=True, typed="A")).ok
    assert st.live_ramp.states["A"].paused_at is None


@pytest.mark.asyncio
async def test_verdict_as_dict_is_honest_shape(db, tmp_path):
    st = _state(orch=_orch(_Strat("A")), db=db, tmp_path=tmp_path)
    d = (await live_verdict(st, "A")).as_dict()
    assert d["gate_label"].startswith("paper-consistency gate")
    assert "not an edge claim" in d["gate_label"]
    assert d["gate"]["allowed"] is False
    assert d["record"]["paper"]["n"] == 0
    assert d["record"]["backtest"] is None
    assert d["ramp"]["week1_pct"] is not None
    assert d["can_enable_without_override"] is False
    for k in ("realized_sharpe", "backtest_sharpe"):
        assert d["inputs"][k] is None  # never invented
