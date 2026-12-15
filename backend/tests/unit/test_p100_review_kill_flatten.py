"""P.100 review — the emergency flatten: re-press, residual entries, breaker.

  * U2 — a second KILL press while the first flatten is still running paged
    the operator with a false KILL_SWITCH_INCOMPLETE (its zeros read as an
    incomplete kill). It now reports `in_progress` and audits nothing.
  * U1 — an incomplete flatten could not be retried from the app: every
    re-press returned "already engaged". An OPERATOR re-press now
    re-attempts it from the last attempt's per-row record — a close that
    timed out is never re-sent (it may have landed), a submitted close is
    verified instead of duplicated, and only closes that provably did not
    go out are tried again. Automated callers keep the plain no-op.
  * S00 — the per-row pass only cancels orders on symbols with an OPEN row,
    so when the book read failed (or the budget stopped the pass) an
    unfilled entry order stamped by this install stayed live and could
    fill after the kill. Such entry PARENTS are now cancelled; protective
    legs (broker ids) and partially filled parents are left alone.
  * S01 — once the broker's circuit breaker opened mid-flatten, every
    remaining row was refused within milliseconds while budget remained.
    The flatten now waits the cooldown out when the budget allows, and says
    `breaker_open` when it cannot.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.api.control import kill
from app.modules.executor.kill_switch import KillSwitch
from app.modules.market_data.alpaca_client import AlpacaCircuitOpen, BrokerCallTimeout
from tests.unit.test_p100_kill_switch_bounded import (
    _Broker,
    _order,
    _our_prefix,
    _Repo,
    _row,
)


def _ks(broker, repo=None, *, mode="LIVE") -> KillSwitch:
    ks = KillSwitch(alpaca=broker, trades_repo=repo, mode=mode)  # type: ignore[arg-type]
    ks._verify_delay_s = 0.0
    return ks


class _Audit:
    def __init__(self):
        self.rows: list[tuple[str, dict]] = []

    async def record(self, *, action, user, payload):
        self.rows.append((action, payload))

    def actions(self):
        return [a for a, _ in self.rows]


class _Orch:
    async def pause(self):
        return None


def _req(ks, audit):
    state = SimpleNamespace(
        kill_switch=ks, orchestrator=_Orch(), audit_logger=audit, engine_state_repo=None
    )
    return SimpleNamespace(app=SimpleNamespace(state=state))


# ───────────────────── U2 — a press during a running flatten ─────────────────


@pytest.mark.asyncio
async def test_a_press_during_a_running_flatten_is_in_progress_not_incomplete():
    broker = _Broker(close_delay_s=0.3)
    ks = _ks(broker, _Repo([_row("AAA")]))
    audit = _Audit()
    first = asyncio.create_task(kill(_req(ks, audit)))
    await asyncio.sleep(0.05)
    second = await kill(_req(ks, audit))
    assert second["in_progress"] is True
    assert second["complete"] is False
    assert "still running" in second["note"]
    await first
    # the running flatten (clean) wrote no incomplete row; the second press
    # must not have written one either
    assert "KILL_SWITCH_INCOMPLETE" not in audit.actions()


@pytest.mark.asyncio
async def test_an_automated_call_on_an_engaged_switch_stays_a_no_op():
    broker = _Broker()
    ks = _ks(broker, _Repo([_row("AAA")]))
    await ks.engage(reason="DAILY_LOSS_5PCT")
    before = list(broker.close_calls)
    res = await ks.engage(reason="DAILY_LOSS_7PCT")
    assert res["already_engaged"] is True
    assert broker.close_calls == before


# ───────────────────── U1 — an operator re-press re-attempts ─────────────────


class _FlakyBroker(_Broker):
    """close_position fails (refused) for symbols in `refuse` until cleared."""

    def __init__(self, *, refuse=(), **kw):
        super().__init__(**kw)
        self.refuse = set(refuse)

    async def close_position(self, symbol, qty=None):
        if symbol in self.refuse:
            self.events.append(("close", symbol))
            self.close_calls.append((symbol, int(qty or 0)))
            raise RuntimeError("broker 500")
        return await super().close_position(symbol, qty=qty)

    async def list_orders(self, *, status="all", limit=100):
        return []  # nothing to free → the refused close is not retried


@pytest.mark.asyncio
async def test_a_re_press_retries_only_the_closes_that_did_not_go_out():
    broker = _FlakyBroker(refuse={"BBB"}, hang_symbols={"CCC"})
    repo = _Repo([_row("AAA"), _row("BBB"), _row("CCC")])
    ks = _ks(broker, repo)
    first = await ks.engage(reason="operator_kill_via_ui")
    assert first["unverified"] and first["unverified"] > 0
    assert sorted(s for s, _ in broker.close_calls) == ["AAA", "BBB", "BBB", "BBB", "CCC"]

    broker.refuse.clear()
    broker.close_calls.clear()
    again = await ks.engage(reason="operator_kill_via_ui", retry_incomplete=True)
    assert again["retry"] is True
    # BBB (refused, never went out) is tried again; AAA (submitted and
    # filled) is not duplicated; CCC (timed out, may have landed) is NOT
    # re-sent and still counts as unverified.
    assert [s for s, _ in broker.close_calls] == ["BBB"]
    assert again["skipped_prior_timeouts"] == 1
    assert again["unverified"] == 1


@pytest.mark.asyncio
async def test_a_re_press_keeps_the_original_kill_reason():
    class _ES:
        def __init__(self):
            self.d = {}

        async def get(self, k):
            return self.d.get(k)

        async def set(self, k, v):
            self.d[k] = v

    es = _ES()
    broker = _Broker()
    ks = KillSwitch(alpaca=broker, trades_repo=_Repo([_row("AAA")]), mode="LIVE",
                    engine_state_repo=es)  # type: ignore[arg-type]
    ks._verify_delay_s = 0.0
    await ks.engage(reason="DAILY_LOSS_5PCT")
    await ks.engage(reason="operator_kill_via_ui", retry_incomplete=True)
    assert es.d["kill_paused"]["reason"] == "DAILY_LOSS_5PCT"


@pytest.mark.asyncio
async def test_the_api_re_press_re_attempts_and_says_so():
    broker = _FlakyBroker(refuse={"AAA"})
    ks = _ks(broker, _Repo([_row("AAA")]))
    audit = _Audit()
    first = await kill(_req(ks, audit))
    assert first["complete"] is False
    broker.refuse.clear()
    second = await kill(_req(ks, audit))
    assert second["retry"] is True
    assert second["complete"] is True


@pytest.mark.asyncio
async def test_lifting_the_kill_forgets_the_per_row_record():
    broker = _Broker(hang_symbols={"AAA"})
    ks = _ks(broker, _Repo([_row("AAA")]))
    await ks.engage(reason="TEST")
    assert ks._row_outcomes
    await ks.reset()
    assert ks._row_outcomes == {}


# ───────────────────── S00 — residual entry orders ─────────────────────


class _FailingRepo:
    async def list_open(self, **kw):
        raise RuntimeError("database is locked")


@pytest.mark.asyncio
async def test_a_failed_book_read_still_cancels_our_unfilled_entries():
    p = _our_prefix()
    orders = [
        _order("entry-1", symbol="AAA", coid=p + "e1"),
        # a protective leg (broker id) and someone else's order stay live
        _order("leg-1", symbol="BBB", coid="2b7c1d0e-uuid"),
        _order("manual-1", symbol="CCC", coid="web-order"),
    ]
    broker = _Broker(orders=orders)
    res = await _ks(broker, _FailingRepo()).engage(reason="TEST")
    assert broker.canceled == ["entry-1"]
    assert res["residual_entries_canceled"] == 1
    assert res["orders_canceled"] == 1
    assert res["own_book_read_failed"] is True


@pytest.mark.asyncio
async def test_a_partially_filled_entry_is_left_alone():
    p = _our_prefix()
    part = _order("entry-p", symbol="AAA", coid=p + "ep")
    part.status = "partially_filled"
    broker = _Broker(orders=[part])
    res = await _ks(broker, _FailingRepo()).engage(reason="TEST")
    assert broker.canceled == []
    assert res["residual_entries_canceled"] == 0


@pytest.mark.asyncio
async def test_an_entry_on_a_reached_symbol_is_not_cancelled_twice():
    p = _our_prefix()
    broker = _Broker(orders=[_order("entry-1", symbol="AAA", coid=p + "e1")])
    res = await _ks(broker, _Repo([_row("AAA")])).engage(reason="TEST")
    assert broker.canceled == ["entry-1"]
    assert res["residual_entries_canceled"] == 0


# ───────────────────── S01 — the breaker opens mid-flatten ───────────────────


class _BreakerBroker(_Broker):
    """Its circuit is open for `open_s` from the first close; closes are
    refused while it is open."""

    def __init__(self, *, open_s: float, **kw):
        super().__init__(**kw)
        self.open_s = open_s
        self._cb_open_until = 0.0
        self.refused = 0

    async def close_position(self, symbol, qty=None):
        now = asyncio.get_running_loop().time()
        if self._cb_open_until == 0.0:
            self._cb_open_until = now + self.open_s
        if now < self._cb_open_until:
            self.refused += 1
            raise AlpacaCircuitOpen("Alpaca REST circuit open (3 failures)")
        return await super().close_position(symbol, qty=qty)


@pytest.mark.asyncio
async def test_the_flatten_waits_out_the_breaker_when_the_budget_allows():
    broker = _BreakerBroker(open_s=0.2)
    res = await _ks(broker, _Repo([_row("AAA"), _row("BBB")])).engage(reason="TEST")
    assert broker.refused == 1
    assert [s for s, _ in broker.close_calls] == ["AAA", "BBB"]
    assert res["unverified"] == 0
    assert res["breaker_open"] is False


@pytest.mark.asyncio
async def test_a_breaker_that_outlasts_the_budget_is_reported(monkeypatch):
    from app.modules.executor import kill_switch as ks_mod

    monkeypatch.setattr(ks_mod, "KILL_FLATTEN_BUDGET_S", 0.1)
    broker = _BreakerBroker(open_s=30.0)
    res = await _ks(broker, _Repo([_row("AAA"), _row("BBB")])).engage(reason="TEST")
    assert res["breaker_open"] is True
    assert res["budget_expired"] is True
    assert res["not_attempted"] >= 1
    assert res["unverified"] >= 2
    # it did not hammer the open breaker once per row
    assert broker.refused == 1


def test_a_timed_out_close_is_still_recorded_as_a_timeout():
    ks = KillSwitch(alpaca=SimpleNamespace(), mode="LIVE")  # type: ignore[arg-type]

    async def _run():
        class _B:
            async def close_position(self, symbol, qty=None):
                raise BrokerCallTimeout("hung")

        ks.alpaca = _B()  # type: ignore[assignment]
        await ks._close_own_positions([_row("AAA")])

    asyncio.run(_run())
    assert ks._row_outcomes == {"AAA:10": ("timeout", None)}
