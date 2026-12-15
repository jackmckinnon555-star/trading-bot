"""P.100 review — the test-quality findings, pinned against REAL code paths.

Each case here replaces a test that exercised a helper, a hand-built result
shape, or an assertion the code under test swallowed:

  * C12 — a kill whose OPEN-book read failed returns own_rows=0 and
    unverified=None; the breaker's automated path read that as "nothing to
    close" and never audited it. (A real defect — fixed with the test.)
  * C13 — the P0.4 refusal is proven through the REAL LIVE submit path, not
    the `_live_counters_block` helper production never calls.
  * C14 — a replayed override is audited LIVE_PROMOTION_OVERRIDE_REPLAYED.
  * C15 — gate 7's production probe (build_live_lock) reads the live kill
    switch and fails closed during a soft_restart.
  * C17 — the LIVE ramp reaches the sizer as a CEILING and clamps a
    fixed-quantity plan, through the orchestrator itself.
  * C18 — the operator KILL endpoint writes KILL_SWITCH_INCOMPLETE.
  * C19 — the ntfy channel is un-verified by a topic change and stamped only
    by a push the server accepted.
  * C27/C28 — the flatten's cancel-timeout and verify-phase guards run.
  * C29 — an ATR-only bracket is priced from market data by a gate
    evaluation that SUCCEEDS in LIVE.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.modules.executor.kill_switch import KillSwitch
from app.modules.market_data.alpaca_client import BrokerCallTimeout
from tests.unit.test_p100_kill_switch_bounded import (
    _Broker,
    _order,
    _our_prefix,
    _Repo,
    _row,
)

# drives the real ntfy sender against a fake httpx client (tests/conftest.py)
USES_REAL_ALERT_SENDERS = True


def _ks(broker, repo=None) -> KillSwitch:
    ks = KillSwitch(alpaca=broker, trades_repo=repo, mode="LIVE")  # type: ignore[arg-type]
    ks._verify_delay_s = 0.0
    return ks


class _FailingRepo:
    async def list_open(self, **kw):
        raise RuntimeError("database is locked")


class _Audit:
    def __init__(self):
        self.rows: list[tuple[str, dict]] = []

    async def record(self, *, action, user, payload):
        self.rows.append((action, payload))

    def actions(self):
        return [a for a, _ in self.rows]


# ───────────────────────── C12 ─────────────────────────


@pytest.mark.asyncio
async def test_the_breaker_audits_a_kill_whose_book_read_failed():
    from app.modules.risk.daily_loss_breaker import (
        _kill_incomplete,
        build_daily_loss_breaker,
    )

    ks = _ks(_Broker(), _FailingRepo())
    audit = _Audit()

    class _Orch:
        async def pause(self):
            return None

    b = build_daily_loss_breaker(kill_switch=ks, orchestrator=_Orch(), audit_logger=audit)
    await b.engage_kill("DAILY_LOSS_5PCT")
    assert audit.actions() == ["KILL_SWITCH_INCOMPLETE"]
    # the REAL shape the switch returns on a DB outage
    payload = audit.rows[0][1]
    assert payload["own_rows"] == 0 and payload["unverified"] is None
    assert payload["own_book_read_failed"] is True
    assert _kill_incomplete({"in_progress": True, "already_engaged": True}) is False


# ───────────────────────── C13 ─────────────────────────


@pytest.mark.asyncio
async def test_unknown_daily_counters_refuse_a_real_live_submit():
    from tests.unit._live_executor_harness import live_executor, live_plan, live_submit

    class _BoomState:
        async def get(self, key):
            raise RuntimeError("database is locked")

        async def set(self, key, value):
            raise RuntimeError("database is locked")

    ex = live_executor(engine_state_repo=_BoomState())
    audit = []

    async def _audit(action, payload):
        audit.append(action)

    ex._audit = _audit  # type: ignore[method-assign]
    out = await live_submit(ex, live_plan(entry=10.0, stop=9.5))
    assert out is None
    # the real gate reports it under the ceiling prefix
    assert ex.last_block_reasons == ["live_ceiling:daily_counters_unavailable(RuntimeError)"]
    ex.alpaca.submit_bracket.assert_not_called()
    assert "LIVE_DAILY_COUNTERS_UNAVAILABLE" in audit


# ───────────────────────── C14 ─────────────────────────


@pytest.mark.asyncio
async def test_a_replayed_override_is_audited(db, tmp_path):
    from app.modules.strategies.live_enable import LIVE_OVERRIDES_KEY, replay_live_overrides
    from tests.unit.test_live_boot_replay import (
        _ES,
        _fresh_stamp,
        _orch,
        _state,
        _Strat,
    )

    es = _ES(**{LIVE_OVERRIDES_KEY: {"A": {"enabled": True, "override": True,
                                          "at": _fresh_stamp()}}})
    audit = _Audit()
    st = _state(orch=_orch(_Strat("A")), db=db, es=es, audit=audit, tmp_path=tmp_path)
    assert await replay_live_overrides(st) == {"A": "enabled_via_override"}
    row = next(p for a, p in audit.rows if a == "LIVE_PROMOTION_OVERRIDE_REPLAYED")
    assert row["strategy_id"] == "A" and row["reasons"]


# ───────────────────────── C15 ─────────────────────────


def _gate(report, key):
    return next(g for g in report.gates if g.key == key)


@pytest.mark.asyncio
async def test_gate_seven_reads_the_live_kill_switch_through_build_live_lock():
    from app.lifespan import build_live_lock

    class _Repo:
        async def get(self, key):
            return None

    state = SimpleNamespace(
        settings=SimpleNamespace(live_trading_enabled=False),
        alpaca=None,
        trading_venue=None,
        kill_switch=SimpleNamespace(killed=False),
    )
    lock = build_live_lock(SimpleNamespace(state=state), engine_state_repo=_Repo())
    assert _gate(await lock.is_unlocked(), "engine_kill").passing is True

    state.kill_switch = SimpleNamespace(killed=True)  # a rebuilt, killed switch
    assert _gate(await lock.is_unlocked(), "engine_kill").passing is False

    state.kill_switch = SimpleNamespace(killed=False)
    state.soft_restart_in_progress = True
    assert _gate(await lock.is_unlocked(), "engine_kill").passing is False


# ───────────────────────── C17 ─────────────────────────


@pytest.mark.asyncio
async def test_the_live_ramp_reaches_the_sizer_as_a_ceiling():
    from app.modules.strategies.live_ramp import LiveRampAllocator
    from tests.unit.test_live_ramp_sizing import (
        RecordingSmartSizer,
        _ctx,
        _orch,
        _proposal,
    )

    ramp = LiveRampAllocator()
    ramp.start("RSI2_REVERSION")  # week 1 -> 0.25%
    sz = RecordingSmartSizer()
    o = _orch(mode="LIVE", sizer=sz, ramp=ramp)
    assert await o._size_proposal(_proposal(), _ctx(o.md)) is not None
    assert sz.calls[-1].risk_pct_ceiling == pytest.approx(0.0025)

    sz2 = RecordingSmartSizer()
    o2 = _orch(mode="PAPER", sizer=sz2, ramp=ramp)
    await o2._size_proposal(_proposal(), _ctx(o2.md))
    assert sz2.calls[-1].risk_pct_ceiling is None


@pytest.mark.asyncio
async def test_the_live_ramp_clamps_a_fixed_quantity_plan():
    from app.modules.strategies.base import BracketSpec, SizeHint, TradeProposal
    from app.modules.strategies.live_ramp import LiveRampAllocator
    from tests.unit.test_live_ramp_sizing import _ctx, _orch

    def _fixed():
        return TradeProposal(
            strategy_id="RSI2_REVERSION", tenant_id="default", symbol="AAPL",
            side="BUY", size_hint=SizeHint.fixed(1000),
            bracket=BracketSpec(entry_price=100.0, atr_stop_mult=2.0,
                                atr_target_mult=4.0, max_hold_seconds=3600),
            rationale="t", confidence=0.6,
        )

    ramp = LiveRampAllocator()
    ramp.start("RSI2_REVERSION")
    no_caps = {"notional_caps_enabled": False}
    live = _orch(mode="LIVE", ramp=ramp, sizing_flags=no_caps)
    plan = await live._size_proposal(_fixed(), _ctx(live.md))
    # $100k x 0.25% = $250 of risk / $2 stop distance (ATR 1 x 2) = 125 sh
    assert plan is not None and plan.qty == 125

    paper = _orch(mode="PAPER", ramp=ramp, sizing_flags=no_caps)
    plan_p = await paper._size_proposal(_fixed(), _ctx(paper.md))
    assert plan_p is not None and plan_p.qty == 1000


# ───────────────────────── C18 ─────────────────────────


def _req(ks, audit):
    class _Orch:
        async def pause(self):
            return None

    state = SimpleNamespace(
        kill_switch=ks, orchestrator=_Orch(), audit_logger=audit, engine_state_repo=None
    )
    return SimpleNamespace(app=SimpleNamespace(state=state))


@pytest.mark.asyncio
async def test_the_kill_endpoint_audits_a_timed_out_flatten():
    from app.api.control import kill

    audit = _Audit()
    ks = _ks(_Broker(hang_symbols={"AAA"}), _Repo([_row("AAA")]))
    body = await kill(_req(ks, audit))
    assert body["complete"] is False
    assert "KILL_SWITCH_INCOMPLETE" in audit.actions()


@pytest.mark.asyncio
async def test_the_kill_endpoint_audits_a_failed_book_read():
    from app.api.control import kill

    audit = _Audit()
    body = await kill(_req(_ks(_Broker(), _FailingRepo()), audit))
    assert body["complete"] is False
    assert "could not be read" in body["note"]
    assert "KILL_SWITCH_INCOMPLETE" in audit.actions()


@pytest.mark.asyncio
async def test_a_clean_kill_writes_no_incomplete_row():
    from app.api.control import kill

    audit = _Audit()
    body = await kill(_req(_ks(_Broker(), _Repo([_row("AAA")])), audit))
    assert body["complete"] is True
    assert "KILL_SWITCH_INCOMPLETE" not in audit.actions()


# ───────────────────────── C19 ─────────────────────────


class _ES:
    def __init__(self, **d):
        self.d = dict(d)

    async def get(self, k):
        return self.d.get(k)

    async def set(self, k, v):
        self.d[k] = v


@pytest.mark.asyncio
async def test_changing_the_ntfy_topic_unverifies_the_channel(fake_keyring):  # noqa: F811
    from app.api.settings import store_credentials
    from tests.unit.test_settings_api_credentials import _bulk

    es = _ES(alert_channel_verified={"channel": "ntfy", "at": "2026-09-13T00:00:00+00:00"})
    state = SimpleNamespace(
        audit_logger=None,
        engine_state_repo=es,
        alert_sink=SimpleNamespace(ntfy_topic="old", ntfy_server=None, ntfy_token=None,
                                   slack_webhook_url=None, email_alerts_to=None),
    )
    req = SimpleNamespace(app=SimpleNamespace(state=state))
    await store_credentials(_bulk(ntfy_topic="tra-new-topic-0001"), req)
    assert es.d["alert_channel_verified"] is None
    assert state.alert_sink.ntfy_topic == "tra-new-topic-0001"


def _fake_httpx(monkeypatch, status: int):
    import httpx

    class _Resp:
        status_code = status
        text = "nope"

    class _Client:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, *a, **k):
            return _Resp()

    monkeypatch.setattr(httpx, "AsyncClient", _Client)


@pytest.mark.asyncio
@pytest.mark.parametrize("status,stamped", [(200, True), (429, False), (500, False)])
async def test_only_an_accepted_ntfy_push_stamps_the_channel(
    fake_keyring, monkeypatch, status, stamped  # noqa: F811
):
    from app.api.settings import test_credential
    from app.modules import secrets

    secrets.store("default", "ntfy_topic", "tra-topic-under-test")
    _fake_httpx(monkeypatch, status)
    es = _ES()
    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(engine_state_repo=es)))
    out = await test_credential("ntfy", req)
    assert out["ok"] is stamped
    assert ("alert_channel_verified" in es.d) is stamped
    if stamped:
        assert es.d["alert_channel_verified"]["channel"] == "ntfy"
    assert "tra-topic-under-test" not in str(out)


# ───────────────────────── C27 / C28 ─────────────────────────


@pytest.mark.asyncio
async def test_a_cancel_timeout_is_counted_and_the_close_still_goes_through():
    """P.101 review 17 — the residual sweep now READS an own-prefixed order
    after its cancel is accepted (an accepted cancel is not an ended order:
    it may sit in pending_cancel and fill, or have filled before it). The
    fake used to answer "filled 10" for ANY id, so `leg-1` — an unfilled
    order the kill cancelled — read as an entry that filled with no open
    trade (residual_entries_filled_unowned, unverified 1). The fake now
    answers for `leg-1` what the broker would (working until its cancel
    lands, then canceled with nothing filled); the close still reads
    filled. The intent is unchanged — the cancel timeout is counted, the
    close still goes through, the kill is confirmed — and the post-cancel
    read of `leg-1` is pinned."""
    p = _our_prefix()

    class _B(_Broker):
        def __init__(self):
            super().__init__(orders=[_order("leg-1", symbol="AAA", coid=p + "x")])
            self.leg_live = True
            self.cancels = 0

        async def cancel_order(self, oid):
            self.cancels += 1
            if self.cancels == 1:
                raise BrokerCallTimeout("cancel hung")
            self.leg_live = False
            await super().cancel_order(oid)

        async def close_position(self, symbol, qty=None):
            if self.leg_live:
                self.close_calls.append((symbol, int(qty or 0)))
                raise RuntimeError("insufficient qty available for order")
            return await super().close_position(symbol, qty=qty)

        async def get_order(self, oid, *, nested=False):
            self.events.append(("read", str(oid)))
            if str(oid) == "leg-1":
                return SimpleNamespace(
                    status="new" if self.leg_live else "canceled", filled_qty=0
                )
            return await super().get_order(oid, nested=nested)

    broker = _B()
    res = await _ks(broker, _Repo([_row("AAA")])).engage(reason="TEST")
    assert res["cancel_timeouts"] == 1
    assert res["positions_closed"] == 1
    assert res["unverified"] == 0
    # P.101 review 17 — the sweep's accepted cancel of `leg-1` is followed by
    # a read of it, which shows it ended with nothing filled.
    ev = broker.events
    last_cancel = max(i for i, e in enumerate(ev) if e == ("cancel", "leg-1"))
    assert ("read", "leg-1") in ev[last_cancel + 1:]
    assert res["residual_entries_canceled"] == 1
    assert res["residual_entries_filled_unowned"] == 0
    assert res["residual_entries_unread"] == 0
    assert res["residual_entries_uncancelled"] == 0


class _NoFillBroker(_Broker):
    async def get_order(self, oid, *, nested=False):
        return SimpleNamespace(status="canceled", filled_qty=0, filled_avg_price=None)


@pytest.mark.asyncio
async def test_no_re_close_after_the_budget_expired(monkeypatch):
    from app.modules.executor import kill_switch as ks_mod

    monkeypatch.setattr(ks_mod, "KILL_FLATTEN_BUDGET_S", 0.05)
    broker = _NoFillBroker(close_delay_s=0.1)
    res = await _ks(broker, _Repo([_row("AAA"), _row("BBB")])).engage(reason="TEST")
    assert res["budget_expired"] is True
    assert broker.close_calls == [("AAA", 10)]  # never re-sent
    assert res["unverified"] == 2  # AAA pending + BBB not attempted


@pytest.mark.asyncio
async def test_a_timed_out_retry_is_counted_and_not_sent_again():
    class _B(_NoFillBroker):
        async def close_position(self, symbol, qty=None):
            if self.close_calls:
                self.close_calls.append((symbol, int(qty or 0)))
                raise BrokerCallTimeout("retry hung")
            return await super().close_position(symbol, qty=qty)

    broker = _B()
    res = await _ks(broker, _Repo([_row("AAA")])).engage(reason="TEST")
    assert len(broker.close_calls) == 2
    assert res["timeouts"] == 1
    assert res["unverified"] == 1


# ───────────────────────── C29 ─────────────────────────


@pytest.mark.asyncio
async def test_an_atr_only_bracket_is_priced_from_market_data_and_passes_in_live(
    monkeypatch,
):
    from app.modules.risk import entry_gates
    from app.modules.strategies.orchestrator import StrategyOrchestrator
    from tests.unit.test_p100_sizing_correctness import _Orch, _proposal

    seen = []
    real = entry_gates.evaluate_entry_gates

    def _spy(inp):
        seen.append(inp)
        return real(inp)

    monkeypatch.setattr(entry_gates, "evaluate_entry_gates", _spy)
    o = _Orch("LIVE")
    ctx = SimpleNamespace(
        market_data=SimpleNamespace(atr=lambda sym: 1.25),
        open_positions={},
    )
    proceed = await StrategyOrchestrator._entry_gate_block(o, _proposal(), ctx)
    assert proceed is True
    assert o.skips == []
    assert seen and seen[0].bracket_distance_dollars == pytest.approx(2.5)
    assert "SPY" in o._entry_attempt_at


# keep the fixture importable for the C19 cases
from tests.unit.test_settings_api_credentials import fake_keyring  # noqa: E402,F401

_ = AsyncMock
